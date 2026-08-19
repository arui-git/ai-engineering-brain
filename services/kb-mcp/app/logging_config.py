"""安全的单行 JSON 日志配置。"""
import json
import logging
from datetime import datetime, timezone

from config import LOG_LEVEL


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "event": getattr(record, "event", record.getMessage()),
            "service": "kb-mcp",
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    service_logger = logging.getLogger("kb_mcp")
    service_logger.handlers.clear()
    service_logger.addHandler(handler)
    service_logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
    service_logger.propagate = False


def log_event(logger, level: int, event: str, **fields) -> None:
    """只接收调用方筛选后的 JSON-safe 非敏感字段。"""
    logger.log(level, event, extra={"event": event, "fields": fields})
