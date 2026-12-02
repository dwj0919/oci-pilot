"""日志脱敏回归测试: JWT / URL token 参数必须被打码, 不进日志文件。

背景: WebSocket 鉴权把 JWT 放进 URL 查询串 (?token=...), uvicorn 访问日志
会把完整请求行原样记下来; redact() 原先只认 PEM 与 Telegram Token,
72 小时有效的 JWT 会原样落盘。

直接运行: python3 tests/test_log_redaction.py
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logutil import install_log_redaction, redact, RedactingFormatter  # noqa: E402
from app.security import create_token  # noqa: E402

JWT = create_token("redact-tester")
assert JWT.startswith("eyJ"), "测试用 JWT 应为 eyJ 开头"

# ---- 1. 访问日志行里的 JWT 必须被打码 ----
line = (f'127.0.0.1:52341 - "GET /api/ssh/ws/ssh?token={JWT}'
        f'&session_id=abc123 HTTP/1.1" 403')
out = redact(line)
assert JWT not in out, "JWT 原文不应留在日志行里"
assert "eyJ" not in out, "JWT 前缀不应残留"
assert "session_id=abc123" in out, "无关查询参数应保留"
assert "/api/ssh/ws/ssh?token=" in out, "请求路径应保留"
print("jwt in access log line: PASS")

# ---- 2. 非 JWT 形态的 token 参数值也要打码 (兜底规则) ----
out = redact('GET /api/console/vnc/ws?session=xyz&token=opaque-value-123 HTTP/1.1')
assert "opaque-value-123" not in out
assert "token=[REDACTED]" in out
print("opaque token param: PASS")

# ---- 3. JWT 出现在查询串之外也要打码 ----
out = redact(f"websocket auth failed for token {JWT}")
assert JWT not in out and "[REDACTED JWT]" in out
print("jwt outside query string: PASS")

# ---- 4. 既有规则不受影响 ----
pem = ("-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n"
       "-----END RSA PRIVATE KEY-----")
assert "[REDACTED PRIVATE KEY]" in redact(f"key={pem}")
assert "[REDACTED TG TOKEN]" in redact(
    "https://api.telegram.org/bot123456:AAHabcdefghijklmnopqrstuvwxyz0123456789/getMe")
print("existing pem/tg rules intact: PASS")

# ---- 5. 正常日志行原样通过, 且 formatter 真的走 redact ----
assert redact("GET /api/health HTTP/1.1\" 200") == "GET /api/health HTTP/1.1\" 200"
fmt = RedactingFormatter(logging.Formatter("%(message)s"))
rec = logging.LogRecord("t", logging.INFO, __file__, 1, line, (), None)
assert JWT not in fmt.format(rec)
install_log_redaction()  # 幂等, 不应抛错
install_log_redaction()
print("formatter path + idempotent install: PASS")

print("test_log_redaction: ALL PASS")
