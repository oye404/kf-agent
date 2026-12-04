"""定时任务（P2-3）。

把调度器当作独立进程运行：

    uv run python -m kf_agent.cron --once
    uv run python -m kf_agent.cron --interval 15
    uv run python -m kf_agent.cron --once --job outbox.inspection
    uv run python -m kf_agent.cron --list

每次执行都会写入 ``t_cron_job_run``；Postgres 咨询锁（advisory lock）保证
多副本下不会重复执行；失败会写日志，并在配置了 ``KF_AGENT_CRON_ALERT_WEBHOOK``
时向外告警。
"""

from kf_agent.cron import jobs as jobs  # noqa: F401 - 导入即注册内置任务
from kf_agent.cron.registry import (
    CronJob,
    get_job,
    job_names,
    register_job,
    registered_jobs,
)
from kf_agent.cron.runner import due_jobs, run_due, run_job

__all__ = [
    "CronJob",
    "due_jobs",
    "get_job",
    "job_names",
    "register_job",
    "registered_jobs",
    "run_due",
    "run_job",
]
