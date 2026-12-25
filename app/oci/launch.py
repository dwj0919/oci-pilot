"""抢机引擎: 后台循环重试开机, 直到成功 / 取消 / 配额失败。

甲骨文免费 ARM 长期缺货, 提交后按随机延迟间隔一直重试。
结果通过 notifier 推送(由 Bot 模块注册)。
"""
import asyncio
import json
import logging
import random
from datetime import datetime, timezone
from typing import Callable

from sqlmodel import delete, select

from ..db import LaunchAttempt, LaunchTask, get_session
from . import compute as _compute
from .base import CapacityError, QuotaError, OCIError

log = logging.getLogger("oci-pilot")

_notifier: Callable[[str], None] | None = None
_tasks: dict[int, asyncio.Task] = {}


def set_notifier(fn: Callable[[str], None]):
    global _notifier
    _notifier = fn


def _notify(text: str):
    if _notifier:
        try:
            _notifier(text)
        except Exception:
            pass


def create_task(name: str, account_id: int, params: dict,
                delay_min: int = 5, delay_max: int = 15) -> int:
    with get_session() as s:
        t = LaunchTask(name=name, account_id=account_id,
                       params_json=json.dumps(params),
                       delay_min=delay_min, delay_max=delay_max)
        s.add(t)
        s.commit()
        s.refresh(t)
        return t.id


def list_tasks() -> list[dict]:
    with get_session() as s:
        tasks = s.exec(select(LaunchTask).order_by(
            LaunchTask.created_at.desc())).all()
        return [{"id": t.id, "name": t.name, "account_id": t.account_id,
                 "status": t.status, "attempts": t.attempts,
                 "last_error": t.last_error,
                 "created_at": str(t.created_at)} for t in tasks]


def _record_attempt(task_id: int, attempts_no: int, outcome: str,
                    message: str = ""):
    """落库一次尝试日志; 每任务只保留最近 20000 条, 防无限增长。"""
    try:
        with get_session() as s:
            s.add(LaunchAttempt(task_id=task_id, outcome=outcome,
                                message=(message or "")[:500]))
            s.commit()
            if attempts_no % 1000 == 0:
                keep = s.exec(select(LaunchAttempt.id)
                              .where(LaunchAttempt.task_id == task_id)
                              .order_by(LaunchAttempt.id.desc())
                              .limit(20000)).all()
                if len(keep) >= 20000:
                    s.exec(delete(LaunchAttempt).where(
                        LaunchAttempt.task_id == task_id,
                        LaunchAttempt.id < keep[-1]))
                    s.commit()
    except Exception:  # noqa: BLE001 日志落库失败绝不能拖垮抢机本身
        log.exception("抢机尝试日志落库失败 task=%d", task_id)


def cancel_task(task_id: int):
    with get_session() as s:
        t = s.get(LaunchTask, task_id)
        if t and t.status == "running":
            t.status = "cancelled"
            t.finished_at = datetime.now(timezone.utc)
            s.add(t)
            s.commit()
    task = _tasks.pop(task_id, None)
    if task:
        task.cancel()


async def _run_task(task_id: int):
    with get_session() as s:
        t = s.get(LaunchTask, task_id)
        if not t:
            return
        params = json.loads(t.params_json)
        account_id = t.account_id
        delay_min, delay_max = t.delay_min, t.delay_max
        name = t.name
    log.info("抢机任务 #%d [%s] 启动 (shape=%s)", task_id, name,
             params.get("shape"))

    attempts = 0
    while True:
        attempts += 1
        with get_session() as s:
            t = s.get(LaunchTask, task_id)
            if not t or t.status != "running":
                log.info("抢机任务 #%d 已停止(取消/完成)", task_id)
                return
            t.attempts = attempts
            s.add(t)
            s.commit()
        try:
            result = await asyncio.to_thread(
                _compute.launch_instance, account_id, params)
            inst_id = result["instance_id"]
            _record_attempt(task_id, attempts, "success",
                            f"实例 {inst_id}")
            with get_session() as s:
                t = s.get(LaunchTask, task_id)
                t.status = "done"
                t.finished_at = datetime.now(timezone.utc)
                t.result_json = json.dumps(result)
                s.add(t)
                s.commit()
            info = await asyncio.to_thread(
                _compute.wait_for_ip, account_id, inst_id, 300)
            log.info("抢机任务 #%d [%s] 成功: 实例 %s, 共尝试 %d 次",
                     task_id, name, info.get("name"), attempts)
            _notify(f"🎉 抢机成功 [{name}]\n"
                    f"实例: {info.get('name')}\n"
                    f"公网 IP: {info.get('public_ip')}\n"
                    f"内网 IP: {info.get('private_ip')}\n"
                    f"尝试 {attempts} 次")
            return
        except CapacityError as e:
            err = f"缺货({attempts}次): {e}"
            _record_attempt(task_id, attempts, "capacity", str(e))
        except QuotaError as e:
            _record_attempt(task_id, attempts, "quota", str(e))
            with get_session() as s:
                t = s.get(LaunchTask, task_id)
                t.status = "failed"
                t.last_error = str(e)
                t.finished_at = datetime.now(timezone.utc)
                s.add(t)
                s.commit()
            log.warning("抢机任务 #%d [%s] 终止: %s", task_id, name, e)
            _notify(f"❌ 抢机终止 [{name}]: 配额不足, 重试无用\n{e}")
            return
        except OCIError as e:
            err = f"API 错误({attempts}次): {e}"
            _record_attempt(task_id, attempts, "api_error", str(e))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            err = f"未知错误({attempts}次): {e}"
            _record_attempt(task_id, attempts, "error", str(e))

        with get_session() as s:
            t = s.get(LaunchTask, task_id)
            if t:
                t.last_error = err
                s.add(t)
                s.commit()
        delay = random.randint(delay_min, delay_max)
        log.info("抢机任务 #%d [%s] %s, %d 秒后重试",
                 task_id, name, err, delay)
        await asyncio.sleep(delay)


async def resume_all():
    """启动时恢复未完成的抢机任务。"""
    with get_session() as s:
        tasks = s.exec(select(LaunchTask).where(
            LaunchTask.status == "running")).all()
        ids = [t.id for t in tasks]
    for tid in ids:
        _tasks[tid] = asyncio.create_task(_run_task(tid))


def submit(task_id: int):
    _tasks[task_id] = asyncio.create_task(_run_task(task_id))


# ---------- 日志分析 ----------

def _agg_attempts(rows: list[LaunchAttempt]) -> dict:
    """一组尝试记录的分布统计(小时按 UTC, 前端转本地时区)。"""
    outcomes: dict[str, int] = {}
    by_hour = [0] * 24
    success_by_hour = [0] * 24
    for a in rows:
        outcomes[a.outcome] = outcomes.get(a.outcome, 0) + 1
        h = a.ts.hour if a.ts else 0
        by_hour[h] += 1
        if a.outcome == "success":
            success_by_hour[h] += 1
    return {"outcomes": outcomes, "attempts_by_hour_utc": by_hour,
            "success_by_hour_utc": success_by_hour}


def analyze(task_id: int | None = None) -> dict:
    """抢机日志分析: 全局统计 + (可选)单任务明细。"""
    with get_session() as s:
        tasks = s.exec(select(LaunchTask)).all()
        all_attempts = s.exec(select(LaunchAttempt)).all()

        done = [t for t in tasks if t.status == "done"]
        finished = [t for t in tasks
                    if t.status in ("done", "failed", "cancelled")]
        g = _agg_attempts(all_attempts)
        global_stats = {
            "tasks": len(tasks),
            "running": sum(1 for t in tasks if t.status == "running"),
            "done": len(done),
            "failed": sum(1 for t in tasks if t.status == "failed"),
            "cancelled": sum(1 for t in tasks if t.status == "cancelled"),
            "success_rate": (round(len(done) / len(finished), 3)
                             if finished else None),
            "avg_attempts_to_success": (
                round(sum(t.attempts for t in done) / len(done), 1)
                if done else None),
            "total_attempts_recorded": len(all_attempts),
            **g,
        }

        task_stats = None
        if task_id is not None:
            t = s.get(LaunchTask, task_id)
            if t:
                rows = [a for a in all_attempts if a.task_id == task_id]
                rows.sort(key=lambda a: a.id or 0)
                err_counts: dict[str, int] = {}
                for a in rows:
                    if a.outcome != "success" and a.message:
                        key = a.message[:160]
                        err_counts[key] = err_counts.get(key, 0) + 1
                top_errors = [{"message": m, "count": n} for m, n in
                              sorted(err_counts.items(),
                                     key=lambda kv: -kv[1])[:5]]
                def _aware(dt):
                    if dt and dt.tzinfo is None:
                        return dt.replace(tzinfo=timezone.utc)
                    return dt
                end = _aware(t.finished_at) or datetime.now(timezone.utc)
                created = _aware(t.created_at)
                duration = (int((end - created).total_seconds())
                            if created else None)
                avg_interval = None
                if len(rows) >= 2 and rows[0].ts and rows[-1].ts:
                    span = (rows[-1].ts - rows[0].ts).total_seconds()
                    avg_interval = round(span / (len(rows) - 1), 1)
                task_stats = {
                    "id": t.id, "name": t.name, "status": t.status,
                    "attempts": t.attempts, "recorded": len(rows),
                    "created_at": str(t.created_at),
                    "finished_at": str(t.finished_at) if t.finished_at else None,
                    "duration_sec": duration,
                    "avg_interval_sec": avg_interval,
                    "first_attempt_at": str(rows[0].ts) if rows else None,
                    "last_attempt_at": str(rows[-1].ts) if rows else None,
                    "top_errors": top_errors,
                    "recent": [{"ts": str(a.ts), "outcome": a.outcome,
                                "message": a.message}
                               for a in reversed(rows[-50:])],
                    **_agg_attempts(rows),
                }
        return {"global": global_stats, "task": task_stats}
