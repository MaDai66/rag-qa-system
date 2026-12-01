from dataclasses import dataclass


@dataclass(frozen=True)
class CloseReport:
    """一次 aclose 批次的结构化关闭结果。

    计数只统计本次批次中真正发起过关闭尝试的 Entry；
    timeout 是等待状态，不折算成任何连接状态。
    """

    manager: str

    attempted: int
    closed: int
    failed: int
    pending: int
    unknown: int
    unresolved: int
    registration_failed: int

    timed_out: bool
    complete: bool
    ok: bool

    elapsed_ms: float
    pending_closes: int
    pending_entries: int
    active_leases: int
    opens_in_progress: int
    tracked_tasks: int
    live_tasks: int
    unattributed_pending: int

    errors: tuple[str, ...] = ()
