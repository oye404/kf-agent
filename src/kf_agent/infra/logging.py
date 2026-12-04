"""日志初始化：structlog 结构化输出 + PII 脱敏钩子接入。

曾经的问题：``structlog`` 在 worker/cron 里被零散使用但从未 configure，
实际输出是 stdlib 默认格式；``middleware/pii.py`` 里写好的 ``pii_processor``
脱敏钩子从未接入管道（死代码）。这里统一收口：

- JSON 输出（``log_json=true``，容器环境推荐）或控制台美化（本地开发）。
- ``pii_processor`` 接在管道里，所有字符串字段写日志前自动脱敏
  （手机号/邮箱/身份证/银行卡）——消息内容进入日志前不再裸奔。
- 同时给 stdlib logging 挂接 structlog 渲染，uvicorn 等第三方日志
  也走同一份格式，否则容器里两套格式混杂没法采集。
"""

from __future__ import annotations

import logging
import sys

import structlog

from kf_agent.config import settings

_configured = False


def setup_logging() -> None:
    """幂等的全局日志初始化，在应用工厂里最先调用。"""
    global _configured
    if _configured:
        return
    _configured = True

    level = getattr(logging, (settings.log_level or "INFO").upper(), logging.INFO)

    shared_processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        # PII 脱敏接进管道：消息内容等字符串字段进日志前统一打码。
        __import__("kf_agent.middleware.pii", fromlist=["pii_processor"]).pii_processor,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    renderer: structlog.typing.Processor
    if settings.log_json:
        renderer = structlog.processors.JSONRenderer(ensure_ascii=False)
    else:
        renderer = structlog.dev.ConsoleRenderer()

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )

    # stdlib 日志（uvicorn/sqlalchemy 等）转发给 structlog 的统一渲染，
    # 避免容器里出现两套日志格式。
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(level)
    stream_handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared_processors,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                renderer,
            ],
        )
    )
    root = logging.getLogger()
    root.handlers[:] = [stream_handler]
    root.setLevel(level)
    for noisy in ("uvicorn.access", "uvicorn.error", "sqlalchemy.engine"):
        logging.getLogger(noisy).handlers[:] = []
        logging.getLogger(noisy).propagate = True


def get_logger(name: str) -> structlog.typing.FilteringBoundLogger:
    """项目统一的 logger 获取入口（替代散落的 ``structlog.get_logger``）。"""
    return structlog.get_logger(name)
