"""日志脱敏: 自动打码日志里的私钥 / Bot Token / JWT, 防止密钥进日志文件。

用法: 在 app/main.py import 时和 lifespan 启动时各调一次
install_log_redaction() 即可, 幂等。
"""
import logging
import re

# PEM 私钥块 (跨行)
_PEM_RE = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----")
# Telegram Bot Token 形如 123456:AAH... (至少 30 位)。
# 注意: 日志里常以 https://api.telegram.org/bot<token>/ 形式出现,
# token 前的 "bot" 与数字连在一起, 所以数字前不能要求 \b。
_TG_TOKEN_RE = re.compile(r"\d{5,15}:[A-Za-z0-9_-]{30,}")
# JWT 三段式 (header.payload.signature, base64url; header 恒为 eyJ 开头)。
# WebSocket 鉴权把 JWT 放进 URL 查询串 (?token=...), uvicorn 访问日志会把
# 完整请求行(含查询串)原样记下来, 有效期 72 小时的 token 就此落盘。
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]*\.eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+")
# 兜底: URL 查询串里的 token 参数值 (不论 token 形态都打码)。
_TOKEN_PARAM_RE = re.compile(r"([?&]token=)[^&\s\"']+")

MASK_PEM = "[REDACTED PRIVATE KEY]"
MASK_TOKEN = "[REDACTED TG TOKEN]"
MASK_JWT = "[REDACTED JWT]"


def redact(text: str) -> str:
    if not isinstance(text, str):
        text = str(text)
    text = _PEM_RE.sub(MASK_PEM, text)
    text = _TG_TOKEN_RE.sub(MASK_TOKEN, text)
    text = _JWT_RE.sub(MASK_JWT, text)
    text = _TOKEN_PARAM_RE.sub(r"\1[REDACTED]", text)
    return text


class RedactingFormatter(logging.Formatter):
    """包住原 formatter, 对格式化后的完整字符串 (含 traceback) 做脱敏。"""

    def __init__(self, wrapped: logging.Formatter):
        super().__init__()
        self.wrapped = wrapped

    def format(self, record: logging.LogRecord) -> str:
        return redact(self.wrapped.format(record))


def install_log_redaction() -> None:
    """给 root + uvicorn 相关 logger 的所有 handler 换上脱敏 formatter。"""
    targets = [logging.getLogger(), logging.getLogger("uvicorn"),
               logging.getLogger("uvicorn.error"),
               logging.getLogger("uvicorn.access")]
    for lg in targets:
        for h in lg.handlers:
            fmt = h.formatter or logging.Formatter("%(message)s")
            if not isinstance(fmt, RedactingFormatter):
                h.setFormatter(RedactingFormatter(fmt))
