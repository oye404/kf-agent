"""工作流接口（对应里程碑 M5）：把节点规格暴露给可视化编辑器。"""

from __future__ import annotations

from fastapi import APIRouter

from kf_agent.schemas.common import JsonResult
from kf_agent.workflow import to_flowgram_node_specs

router = APIRouter()


@router.get("/node-specs", response_model=JsonResult)
async def get_node_specs() -> JsonResult:
    """返回由**执行器所用同一个注册表**生成的节点规格。

    前端 FlowGram 编辑器消费这份数据，从而保证"编辑器能摆的节点"与
    "后端能跑的节点"永远一致。

    这是从 agent-desk 继承下来的修复：旧实现在编辑器里提供 loop/http/code 等节点，
    但后端执行器根本不支持，用户拼好的流程一运行就报错。
    """
    return JsonResult(data={"nodes": to_flowgram_node_specs()})
