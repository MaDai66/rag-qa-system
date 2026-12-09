"""Agent 请求级上下文与工具执行护栏。

约定：
- 一个 HTTP 请求创建一个 ToolContext，工具通过闭包持有它，不跨请求共享。
- 所有工具必须经过 run_tool 执行：串行、次数上限、计时、轨迹、异常兜底都在这里，
  工具函数只负责业务本身。
- user_id / role / 授权知识库目录只从服务端上下文读取，任何工具参数都不能覆盖。
"""
import asyncio
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from src.utils.logger import get_logger

logger = get_logger(__name__)

# 每次请求最多执行的「真实」工具调用次数。超过后工具直接返回提示，不再执行业务。
MAX_TOOL_CALLS = 8
# 一次多知识库检索最多选几个库；一轮请求累计最多真正检索几次知识库。
# 这两个预算和工具调用预算是分开的：调用一次多库工具只消耗 1 次工具预算，
# 但每真正检索一个知识库消耗 1 次知识库检索预算。
MAX_COLLECTIONS_PER_CALL = 3
MAX_COLLECTION_SEARCHES = 8

LIMIT_MESSAGE = (
    f"工具调用次数已达到本次请求的上限（{MAX_TOOL_CALLS} 次），本次调用没有执行。"
    "请立即停止调用工具，基于已经拿到的信息回答；如果信息不足，如实说明缺什么。"
)


@dataclass
class ToolOutcome:
    """一次工具执行的结果：给模型看的文本 + 给轨迹看的一句话摘要。

    ok=False 表示工具正常执行但没能给出可用结果（无权限、未绑定、无数据等），
    轨迹里会如实标记，不影响模型继续基于已有信息回答。
    """

    text: str
    summary: str = ""
    ok: bool = True


@dataclass
class ToolContext:
    user_id: str
    user_name: str
    role: str
    db: AsyncSession
    # 显式锁库时，处理器在创建工具前将目录缩小到该库。
    collection_id: str | None = None
    # 服务端生成的知识库目录：[{alias, uuid, name}]，只含当前用户有权访问的库
    authorized_collections: list[dict] = field(default_factory=list)
    searched_collections: set[str] = field(default_factory=set)
    score_task: dict | None = None
    expected_score_task: dict = field(default_factory=dict)

    # chunk_id -> {file_id, file_name, chunk_id[, collection_id, collection_name]}
    sources: dict[str, dict] = field(default_factory=dict)
    score_sources: dict[tuple[str, str, int], dict] = field(default_factory=dict)
    ranking_requested: bool = False
    ranking_results: list[dict] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    # 本轮成绩工具实际确认过的学号；用于阻止模型输出工具未返回的学号。
    verified_student_ids: set[str] = field(default_factory=set)
    # 本轮工具收到的查询目标，用于防止旧历史把上一轮目标带入本轮。
    student_id_inputs: set[str] = field(default_factory=set)
    student_name_inputs: set[str] = field(default_factory=set)
    tool_calls: int = 0
    # 本轮已真正执行的知识库检索次数（不是工具调用次数）
    collection_searches: int = 0
    # 上限后的拒绝只记一次轨迹，避免模型连续试探时轨迹膨胀
    limit_recorded: bool = False
    # 同一请求内强制工具串行：即使模型一次返回多个 tool_call，
    # 多个工具也不能同时持有同一个 AsyncSession。
    tool_gate: asyncio.Lock = field(default_factory=asyncio.Lock)

    def accepts_score_scope(self, **scope) -> bool:
        return all(scope.get(key) == value for key, value in self.expected_score_task.items())

    def find_collection(self, alias: str) -> dict | None:
        """按别名查授权目录。别名大小写不敏感，查不到返回 None。"""
        wanted = (alias or "").strip().lower()
        for item in self.authorized_collections:
            if item.get("alias") == wanted:
                return item
        return None

    def reserve_collection_searches(self, count: int) -> int:
        """扣减知识库检索预算，返回实际可执行的次数。

        必须在 tool_gate 内调用（run_tool 的工具体天然持锁），
        检查和扣减在同一个临界区里完成，不会并发超额。
        """
        remaining = max(MAX_COLLECTION_SEARCHES - self.collection_searches, 0)
        granted = min(max(int(count), 0), remaining)
        self.collection_searches += granted
        return granted

    def add_sources(self, chunk_dict: dict) -> None:
        """合并本次检索命中的 chunk 信息，按 chunk_id 去重，保持首次出现顺序。

        collection_id / collection_name 存在时一并保留，用于区分不同知识库的同名文件；
        原有 file_id / file_name / chunk_id 三个字段不变。
        """
        for chunk_id, info in (chunk_dict or {}).items():
            key = str(chunk_id)
            if key in self.sources:
                continue
            info = info or {}
            entry = {
                "file_id": info.get("file_id"),
                "file_name": info.get("file_name"),
                "chunk_id": info.get("chunk_id", key),
            }
            if info.get("collection_id"):
                entry["collection_id"] = info["collection_id"]
            if info.get("collection_name"):
                entry["collection_name"] = info["collection_name"]
            self.sources[key] = entry

    def file_info_list(self) -> list[dict]:
        """与普通 RAG 的 file_info_list 结构一致，前端引用组件可直接复用。"""
        return list(self.sources.values())

    def record(self, tool: str, ok: bool, elapsed_ms: float, summary: str) -> None:
        self.trace.append({
            "tool": tool,
            "ok": ok,
            "elapsed_ms": round(elapsed_ms, 1),
            "summary": summary,
        })


async def run_tool(
    ctx: ToolContext,
    *,
    name: str,
    summary: str,
    failure_text: str,
    body: Callable[[], Awaitable[ToolOutcome]],
) -> str:
    """执行一个工具，统一处理串行、次数上限、计时、轨迹和异常。

    asyncio.CancelledError 原样抛出，不吞。
    """
    async with ctx.tool_gate:
        if ctx.tool_calls >= MAX_TOOL_CALLS:
            if not ctx.limit_recorded:
                ctx.limit_recorded = True
                ctx.record(name, False, 0.0, f"未执行：已达 {MAX_TOOL_CALLS} 次上限")
            return LIMIT_MESSAGE

        ctx.tool_calls += 1
        started = time.monotonic()
        ok = False
        detail = summary
        try:
            outcome = await body()
            ok = outcome.ok
            detail = outcome.summary or summary
            return outcome.text
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Agent 工具执行失败: tool=%s, user_id=%s", name, ctx.user_id)
            return failure_text
        finally:
            ctx.record(name, ok, (time.monotonic() - started) * 1000.0, detail)
