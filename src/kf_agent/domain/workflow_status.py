"""工作流运行状态码（唯一真相来源）。

看板的运行记录页（``web/app/(dashboard)/dashboard/ai-workflow-runs``）用 1/2/3
作为筛选值，并按 ``statusName`` 给状态徽标上色。因此整数与名称两套表示必须
在"写入处"和"投影处"同时一致，任何一侧单独改动都会让筛选与配色错位。
"""

from __future__ import annotations

from typing import Final


class WorkflowRunStatus:
    COMPLETED: Final[int] = 1
    INTERRUPTED: Final[int] = 2
    FAILED: Final[int] = 3


#: 状态码到英文名称的映射。这里的名称是前端配色逻辑依赖的契约值，不可翻译。
NAMES: dict[int, str] = {
    WorkflowRunStatus.COMPLETED: "completed",
    WorkflowRunStatus.INTERRUPTED: "interrupted",
    WorkflowRunStatus.FAILED: "failed",
}


def name(status: int | None) -> str:
    """状态徽标所用的名称；未知码或 0 在页面上会渲染成 ``-``。"""
    return NAMES.get(int(status or 0), "")


def from_result(status: str, error_message: str = "") -> int:
    """把执行器返回的结果字符串（``completed`` / ``failed`` / ``invalid``）折算成状态码。

    判定顺序即优先级：只要带了错误信息，无论执行器自报什么结果一律算失败——
    有异常还声称成功，是不可采信的状态。``interrupted`` 单独识别，因为它不是
    错误而是"被主动打断"，语义上要区分开，否则运营统计里的中断率会失真。
    """
    if (error_message or "").strip() or (status or "").strip() in {"failed", "invalid", "error"}:
        return WorkflowRunStatus.FAILED
    if (status or "").strip() == "interrupted":
        return WorkflowRunStatus.INTERRUPTED
    return WorkflowRunStatus.COMPLETED
