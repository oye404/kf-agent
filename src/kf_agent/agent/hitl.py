"""人工确认（HITL）检查点服务（对应里程碑 M3，需求 P-14）。

问题背景：建工单、退款这类写操作一旦出错，代价是真实的。让模型直接执行风险太高，
让模型"先问问客户再执行"又不可靠（它可能问完就当已经执行了）。

这里的解法是把确认动作从模型手里收走：写工具命中确认策略时，平台立刻把这一轮
挂起，落一条检查点记录，然后向客户发一句确认话术。客户回复"确认/取消"后，
由服务层按检查点找回现场，再决定是否真正执行。

检查点持久化在 ``t_conversation_interrupt`` 表，"挂起"因此可以跨进程、跨重启存在。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.conversation import ConversationInterrupt


@dataclass
class CheckpointResult:
    checkpoint_id: str         # 检查点唯一标识，形如 cp-xxxxxxxx
    prompt_text: str           # 发给客户的确认话术
    status: str = "pending"    # 状态，创建时恒为待处理


def _as_dict(raw: str | dict | None) -> dict:
    """把 JSON 列的值解成字典。

    需要容忍三种历史遗留形态：已经是字典、是 JSON 字符串、以及被编码了两次的
    JSON 字符串（早期写入方在不同层各序列化过一次）。解析不出来时返回空字典，
    而不是抛异常——确认流程读到一个坏字段不应该整体崩掉。
    """
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    if isinstance(value, str):
        # 二次编码：解出来仍是字符串，再解一层；仍失败则把原文塞进 raw 字段留证。
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return {"raw": value[:200]}
    return value if isinstance(value, dict) else {}


class HITLService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def build_prompt(self, tool_name: str, args: dict) -> str:
        """生成面向客户的确认话术。

        注意这是运行时文本，不是注释，保持原样。两个细节：
        1. 过滤掉 token/secret/password 等敏感键，确认话术会展示给客户，不能泄露凭据；
        2. 只暴露工具名与业务参数，不暴露工具内部实现细节。
        """
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except json.JSONDecodeError:
                args = {"raw": args[:200]}
        safe_args = {k: v for k, v in (args or {}).items() if k not in ("token", "secret", "password")}
        return (
            f"To continue, please confirm this action: {tool_name} "
            f"with {json.dumps(safe_args, ensure_ascii=False)}. Reply 确认 or 取消."
        )

    async def create_checkpoint(
        self,
        conversation_id: int,
        agent_run_id: int | None,
        source_message_id: int | None,
        tool_name: str,
        tool_args: dict,
        check_point_data: dict | None = None,
        ttl_minutes: int = 30,
    ) -> CheckpointResult:
        """创建一个待处理的确认检查点。

        默认 30 分钟过期：客户半夜发起的动作不该在第二天早上被"确认"，
        过期后需要重新走一遍完整流程。这里只 flush 不 commit，事务边界交给调用方。
        """
        cp_id = f"cp-{uuid.uuid4().hex[:16]}"
        tool_args = _as_dict(tool_args)
        prompt = self.build_prompt(tool_name, tool_args)
        interrupt = ConversationInterrupt(
            conversation_id=conversation_id,
            agent_run_id=agent_run_id,
            source_message_id=source_message_id,
            workflow_node_id=tool_name,
            check_point_id=cp_id,
            interrupt_id=f"int-{uuid.uuid4().hex[:12]}",
            interrupt_type="tool_confirmation",
            status=0,  # 0 表示待处理，1 通过，2 拒绝
            prompt_text=prompt,
            request_data=json.dumps(tool_args, ensure_ascii=False),
            check_point_data=json.dumps(_as_dict(check_point_data), ensure_ascii=False),
            expires_at=datetime.now(UTC) + timedelta(minutes=ttl_minutes),
        )
        self.session.add(interrupt)
        await self.session.flush()
        return CheckpointResult(checkpoint_id=cp_id, prompt_text=prompt)

    async def get_pending(self, conversation_id: int) -> ConversationInterrupt | None:
        """取该会话最新的待处理检查点。

        按 id 倒序取一条，隐含前提是"一个会话同一时刻只有一个待确认动作"——
        因为挂起时整轮就返回了，不会并发产生多个检查点。
        """
        result = await self.session.execute(
            select(ConversationInterrupt)
            .where(
                ConversationInterrupt.conversation_id == conversation_id,
                ConversationInterrupt.status == 0,
            )
            .order_by(ConversationInterrupt.id.desc())
        )
        return result.scalar_one_or_none()

    @staticmethod
    def parse_confirmation(text: str) -> bool | None:
        """解析客户的确认/取消回复，中英双语，无法判断时返回 None。

        返回 None 而不是默认值很关键：无法判断时应当重新询问，
        而不是替客户默认"同意"——默许执行写操作是绝不能出现的事故。
        """
        t = text.strip().lower()
        if t in ("确认", "好的", "yes", "y", "confirm", "同意", "1"):
            return True
        if t in ("取消", "否", "no", "n", "cancel", "拒绝", "0"):
            return False
        return None

    async def resume(
        self, conversation_id: int, approved: bool, reason: str | None = None
    ) -> dict | None:
        """用客户的决策恢复最新待处理检查点。

        返回恢复现场所需的全部信息（工具名 + 原始参数 + 检查点数据），
        没有待处理检查点时返回 None，由调用方当作"无事可做"处理。
        """
        cp = await self.get_pending(conversation_id)
        if not cp:
            return None
        cp.status = 1 if approved else 2  # 1 表示通过，2 表示拒绝
        cp.resume_count = (cp.resume_count or 0) + 1
        if reason:
            # 决策原因写进 check_point_data 而不是 request_data：
            # request_data 存的是工具入参，工具对多余字段是严格校验的，塞进去会报错。
            cp.check_point_data = json.dumps(
                {**_as_dict(cp.check_point_data), "resume_reason": reason},
                ensure_ascii=False,
            )
        await self.session.flush()
        return {
            "checkpoint_id": cp.check_point_id,
            "approved": approved,
            "tool_name": cp.workflow_node_id,
            "tool_args": _as_dict(cp.request_data),
            "check_point_data": _as_dict(cp.check_point_data),
        }
