"""工作流引擎：注册表（单一事实来源）＋有向无环图（DAG）执行器。

对外只暴露三组能力：节点规格注册表、DAG 执行、以及"按智能体绑定跑一轮并落审计"
的运行时封装。编辑器与后端校验器共用同一份注册表，是避免"编辑器能连、后端不认"
这类漂移（drift）的根本手段。
"""

from kf_agent.workflow.executor import (
    DEFAULT_HANDLERS,
    WorkflowDef,
    WorkflowExecutor,
    WorkflowResult,
    create_default_executor,
)
from kf_agent.workflow.registry import (
    NodeSpec,
    all_specs,
    get_spec,
    to_flowgram_node_specs,
    validate_node_type,
)
from kf_agent.workflow.runtime import (
    WorkflowExecution,
    binding_for,
    execute_bound_workflow,
    resolve_definition,
    to_workflow_def,
)

__all__ = [
    "WorkflowDef", "WorkflowExecutor", "WorkflowResult", "DEFAULT_HANDLERS",
    "create_default_executor", "NodeSpec", "get_spec", "all_specs",
    "to_flowgram_node_specs", "validate_node_type",
    "WorkflowExecution", "binding_for", "execute_bound_workflow",
    "resolve_definition", "to_workflow_def",
]
