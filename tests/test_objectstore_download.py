"""对象存储下载回归测试: Content-Disposition 必须对对象名做 RFC 5987 编码。

背景: 下载接口曾把对象名最后一段直接拼进
`attachment; filename=<name>`。对象名是外部数据, 含引号/分号可注入
第二个 filename 参数 (改下载文件名), 含换行可响应拆分, 含非 ASCII
(如中文) 会让 Starlette 编码失败直接 500。

直接运行: python3 tests/test_objectstore_download.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.config as cfg  # noqa: E402

_tmp = tempfile.mkdtemp()
cfg.DB_PATH = Path(_tmp) / "test.db"

from app.db import User, get_session, init_db  # noqa: E402
from app.security import create_token  # noqa: E402

init_db()
with get_session() as s:
    s.add(User(username="objtester", telegram_user_id=7))
    s.commit()
TOKEN = create_token("objtester")

import app.routers.objectstore as R  # noqa: E402

R.O.download_object = lambda *a, **k: b"hello"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app, raise_server_exceptions=False)
H = {"Authorization": "Bearer " + TOKEN}


def _dl(name):
    return client.get("/api/objectstore/download",
                      params={"account_id": 1, "bucket": "b", "name": name},
                      headers=H)


# ---- 正常文件名: RFC 5987 编码 ----
r = _dl("dir/report.pdf")
assert r.status_code == 200, r.text
assert r.headers["content-disposition"] == \
    "attachment; filename*=UTF-8''report.pdf", r.headers["content-disposition"]
print("plain name: PASS")

# ---- 引号/分号: 不能注入第二个 filename 参数 ----
r = _dl('dir/evil"; filename="report.pdf')
assert r.status_code == 200, r.text
cd = r.headers["content-disposition"]
assert cd == "attachment; filename*=UTF-8''evil%22%3B%20filename%3D%22report.pdf", cd
assert '"' not in cd and cd.count(";") == 1, cd  # 引号/分号已编码, 无第二参数
print("quote/semicolon injection: PASS")

# ---- 换行: 响应头必须是单行, 不能拆分 ----
r = _dl("dir/a.txt\r\nX-Injected: evil")
assert r.status_code == 200, r.text
cd = r.headers["content-disposition"]
assert "\r" not in cd and "\n" not in cd, repr(cd)
assert "X-Injected" not in r.headers, "注入的响应头不应出现"
print("crlf injection: PASS")

# ---- 非 ASCII 文件名: 之前直接 500, 现在应正常下载 ----
r = _dl("dir/\u62a5\u544a.txt")
assert r.status_code == 200, r.text
assert r.headers["content-disposition"] == \
    "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.txt", \
    r.headers["content-disposition"]
print("non-ascii name: PASS")

print("test_objectstore_download: ALL PASS")
