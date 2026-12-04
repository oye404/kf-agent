"""AI 回复编排服务的兼容入口（实现已迁移到独立模块）。

保留这个薄壳是为了让既有的 ``kf_agent.services.ai_reply_service`` 导入路径继续有效，
避免调用方跟着内部重构一起改。
"""

from kf_agent.services import build_messages, stream_ai_reply

__all__ = ["build_messages", "stream_ai_reply"]
