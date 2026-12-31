"""串行控制台: 救机器通道 + 控制台历史 + 浏览器图形控制台(VNC)。"""
import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, WebSocket
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import vnc as V
from ..config import DATA_DIR
from ..deps import get_current_user, verify_ws_token
from ..db import User
from ..oci import console as CC
from . import _util as U

router = APIRouter(prefix="/api/console")
log = logging.getLogger("oci-pilot")


class ConnIn(BaseModel):
    account_id: int
    instance_id: str


@router.post("/connections")
async def create(data: ConnIn, user: User = Depends(get_current_user)):
    return await U.oci_call(CC.create_console_connection,
                            data.account_id, data.instance_id)


@router.delete("/connections/{conn_id}")
async def delete(conn_id: str, account_id: int,
                 user: User = Depends(get_current_user)):
    return await U.oci_call(CC.delete_console_connection,
                            account_id, conn_id)


@router.get("/key/{filename}")
def download_key(filename: str, user: User = Depends(get_current_user)):
    p = DATA_DIR / Path(filename).name
    if not p.exists() or not filename.startswith("console_"):
        from fastapi import HTTPException
        raise HTTPException(404, "文件不存在")
    return FileResponse(p, filename=filename)


@router.post("/history")
async def capture(data: ConnIn, user: User = Depends(get_current_user)):
    return await U.oci_call(CC.capture_console_history,
                            data.account_id, data.instance_id)


@router.get("/history/{history_id}")
async def history(history_id: str, account_id: int,
                  user: User = Depends(get_current_user)):
    return await U.oci_call(CC.get_console_history, account_id, history_id)


# ---------------- 浏览器图形控制台 (VNC) ----------------

class VncIn(BaseModel):
    account_id: int
    instance_id: str


@router.post("/vnc-sessions")
async def vnc_create(data: VncIn, user: User = Depends(get_current_user)):
    """创建控制台连接并登记一个 VNC 会话, 返回会话 ID(新窗口用它连 WS)。"""
    conn = await U.oci_call(CC.create_connection_ephemeral,
                            data.account_id, data.instance_id)
    sess = V.register(user.username, data.account_id, data.instance_id, conn)
    return {"session_id": sess.id}


@router.delete("/vnc-sessions/{sid}")
async def vnc_delete(sid: str, user: User = Depends(get_current_user)):
    # 先验归属再销毁: 原先无条件 V.drop(sid), 任意登录用户凭会话 ID 就能
    # 销毁他人会话, 且因归属不符跳过 close_session, 隧道与 OCI 侧控制台
    # 连接还会被遗弃成孤儿 (只剩 15 分钟 TTL 的 sweeper 兜底)。
    sess = V.get(sid)
    if not sess or sess.username != user.username:
        raise HTTPException(404, "会话不存在")
    V.drop(sid)
    await asyncio.to_thread(V.close_session, sess)
    return {"ok": True}


@router.websocket("/vnc/ws")
async def vnc_ws(ws: WebSocket, session: str = "", token: str = ""):
    username = verify_ws_token(token)
    sess = V.get(session) if username else None
    if not sess or sess.username != username or not V.claim(sess):
        await ws.close(code=4401)
        return
    await ws.accept()
    # 控制台连接刚创建时还在 CREATING, 立刻建隧道会被拒; 先等它 ACTIVE
    # (尽力而为: 等不到也照常尝试, 隧道自身的错误才是准信)
    ready = await asyncio.to_thread(
        CC.wait_connection_active, sess.account_id, sess.connection_id)
    if not ready:
        log.warning("VNC 控制台连接未在时限内 ACTIVE (会话 %s), 仍尝试建隧道",
                    sess.id)
    outer = inner = chan = None
    tunnel = None
    err = None
    for attempt in range(2):
        try:
            tunnel = await asyncio.to_thread(V.open_vnc_tunnel, sess)
            err = None
            break
        except Exception as e:
            err = e
            if attempt == 0 and ("Permission denied" in str(e)
                                 or "Authentication" in str(e)):
                log.info("VNC 隧道首次认证失败, 3 秒后重试 (会话 %s)", sess.id)
                await asyncio.sleep(3)
    if err is not None:
        log.warning("VNC 隧道建立失败 (会话 %s): %s", sess.id, err)
        await ws.close(code=4502)
        V.drop(sess.id)
        await asyncio.to_thread(V.close_session, sess)
        return
    sess.attach(tunnel)
    log.info("VNC 图形控制台已连接: 实例 %s (会话 %s)",
             sess.instance_id[-12:], sess.id)

    import time as _time
    _t0 = _time.monotonic()
    _bytes = {"in": 0, "out": 0}   # in: 浏览器->实例, out: 实例->浏览器
    _ended = {"side": "?", "detail": ""}

    async def ws_to_chan():
        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    _ended.update(side="浏览器",
                                  detail=f"disconnect code={msg.get('code')}")
                    return
                data = msg.get("bytes") or (msg.get("text") or "").encode()
                if data:
                    _bytes["in"] += len(data)
                    await asyncio.to_thread(tunnel.sendall, data)
        except Exception as e:
            _ended.update(side="浏览器", detail=f"{type(e).__name__}: {e}")

    async def chan_to_ws():
        try:
            while True:
                data = await asyncio.to_thread(tunnel.recv, 65536)
                if not data:
                    _ended.update(side="实例隧道", detail="recv EOF")
                    return
                _bytes["out"] += len(data)
                await ws.send_bytes(data)
        except Exception as e:
            _ended.update(side="实例隧道", detail=f"{type(e).__name__}: {e}")

    t1 = asyncio.ensure_future(ws_to_chan())
    t2 = asyncio.ensure_future(chan_to_ws())
    try:
        await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (t1, t2):
            t.cancel()
        _rc = None
        try:
            _rc = tunnel._proc.poll()
        except Exception:
            pass
        log.info("VNC 会话结束 (会话 %s): 持续 %.1fs, 先断开=%s (%s), "
                 "浏览器->实例 %dB, 实例->浏览器 %dB, ssh rc=%s",
                 sess.id, _time.monotonic() - _t0, _ended["side"],
                 _ended["detail"], _bytes["in"], _bytes["out"], _rc)
        V.drop(sess.id)
        await asyncio.to_thread(V.close_session, sess)
        try:
            await ws.close()
        except Exception:
            pass
