"""Agent 的多知识库只读检索工具。

- 知识库目录由服务端生成（ToolContext.authorized_collections），工具只接受 kb1/kb2 这类别名。
- 每个别名在执行前映射回 UUID，并再次调用 CollectionAuthService.can_access。
- 复用普通 RAG 的检索与上下文构建逻辑（ChatModelHandler 的检索方法），
  不修改受保护的 chat_model_handler.py，也不另写一套检索 SQL。
- 每个知识库独立 try/except：单库失败不影响其他库，失败与空结果分开报告。
"""
import asyncio

from langchain_core.tools import tool
from sqlalchemy import text as sql_text

from src.core.constant import (
    SEARCH_MODE,
    THRESHOLD_FULLTEXT,
    THRESHOLD_VECTOR,
    TOP_N,
)
from src.handler.agent.context import (
    MAX_COLLECTIONS_PER_CALL,
    MAX_COLLECTION_SEARCHES,
    ToolContext,
    ToolOutcome,
    run_tool,
)
from src.handler.chat_model_handler import ChatModelHandler
from src.services.collection_auth import CollectionAuthService
from src.services.data_dictionary_service import DataDictionaryService
from src.utils.logger import get_logger

logger = get_logger(__name__)

TOOL_NAME = "search_knowledge_base"
MAX_QUERY_CHARS = 1000

MSG_EMPTY_QUERY = "检索词为空，请给出要检索的问题。"
MSG_NO_COLLECTION = "当前账号没有可检索的知识库，本次没有执行检索。"
MSG_EMPTY = "检索已完成，但所选知识库都没有命中相关内容。请如实说明没有找到依据，不要自行编造。"
MSG_FAILED = "知识库检索失败，本次没有拿到任何结果。请如实告诉用户检索服务暂时不可用，不要猜测知识库内容。"
MSG_ALL_DENIED = "所选知识库都没有访问权限，本次没有执行检索。请如实告诉用户无权限，不要猜测知识库内容。"
MSG_BUDGET_USED = (
    "本轮知识库检索预算已用完，本次没有执行检索。"
    "请基于已经拿到的信息回答，并如实说明可能不完整。"
)

RAG_RESULT_HEADER = "以下是知识库检索结果（按知识库分段，片段按相关性排序），只能依据这些内容回答："


def make_rag_tool(ctx: ToolContext):
    """按请求创建工具。ctx 由闭包捕获，模型无法通过参数改写用户身份或知识库范围。"""

    @tool(TOOL_NAME)
    async def search_knowledge_base(query: str, collection_aliases: list[str]) -> str:
        """在已授权的知识库中检索与问题相关的原文片段。

        用户的问题需要依据知识库文档（制度、流程、课程资料、办事指南等）回答时使用。
        闲聊、计算和与知识库无关的问题不要调用。
        先根据系统提示词里的知识库目录判断需要哪些库，选 1-3 个别名，不要无意义地全选。
        一次只检索一个问题；需要多个角度时可以分多次调用。

        Args:
            query: 检索用的中文问题或关键词，保留用户原意，不要编造专有名词。
            collection_aliases: 知识库别名数组，只能使用目录里的 kb1、kb2 等，最多 3 个。
        """
        return await _search(ctx, query, collection_aliases)

    return search_knowledge_base


async def _search(ctx: ToolContext, query: str, collection_aliases) -> str:
    q = (query or "").strip()
    if not q:
        return MSG_EMPTY_QUERY
    if len(q) > MAX_QUERY_CHARS:
        q = q[:MAX_QUERY_CHARS]

    aliases, error = _normalize_aliases(ctx, collection_aliases)
    if error:
        return error

    return await run_tool(
        ctx,
        name=TOOL_NAME,
        summary=f"检索：{q[:50]}（{','.join(aliases)}）",
        failure_text=MSG_FAILED,
        body=lambda: _search_body(ctx, q, aliases),
    )


def _normalize_aliases(ctx: ToolContext, raw):
    """校验别名列表。返回 (aliases, error_text)；参数不合法时不消耗工具调用预算。"""
    if not ctx.authorized_collections:
        return None, MSG_NO_COLLECTION
    if not isinstance(raw, list) or not raw:
        return None, '必须提供 collection_aliases，例如 ["kb1"]。'

    aliases = []
    for item in raw:
        if not isinstance(item, str):
            return None, "collection_aliases 只能是字符串数组。"
        alias = item.strip().lower()
        if alias and alias not in aliases:
            aliases.append(alias)
    if not aliases:
        return None, '必须提供 collection_aliases，例如 ["kb1"]。'
    if len(aliases) > MAX_COLLECTIONS_PER_CALL:
        return None, (
            f"一次最多检索 {MAX_COLLECTIONS_PER_CALL} 个知识库，本次传了 {len(aliases)} 个："
            f"{'、'.join(aliases)}。请缩小范围后重新调用。"
        )

    allowed = [c.get("alias") for c in ctx.authorized_collections]
    unknown = [a for a in aliases if ctx.find_collection(a) is None]
    if unknown:
        return None, (
            f"知识库别名不存在或无权访问：{'、'.join(unknown)}。"
            f"只能使用目录里的别名：{'、'.join(allowed)}。"
        )
    return aliases, None


async def _search_body(ctx: ToolContext, q: str, aliases: list[str]) -> ToolOutcome:
    # run_tool 已经持有 tool_gate，下面的预算检查与扣减是原子的
    remaining = MAX_COLLECTION_SEARCHES - ctx.collection_searches
    if remaining <= 0:
        return ToolOutcome(MSG_BUDGET_USED, "未执行：知识库检索预算已用完", ok=False)

    prepared = aliases if len(aliases) <= remaining else aliases[:remaining]
    skipped = aliases[len(prepared):]
    granted = ctx.reserve_collection_searches(len(prepared))
    if granted < len(prepared):
        # 理论上不会发生（同一临界区内），保守处理：只检索真正扣到预算的部分
        skipped = prepared[granted:] + skipped
        prepared = prepared[:granted]
    if not prepared:
        return ToolOutcome(MSG_BUDGET_USED, "未执行：知识库检索预算已用完", ok=False)

    handler = ChatModelHandler()
    dict_service = DataDictionaryService(ctx.db)

    # 与 ChatModelHandler._get_rag_response_with_chain 读取同一组字典项，
    # 保证 Agent 检索和普通 RAG 用同一套模式、阈值和 top_n。
    search_mode_dict = await dict_service.get_by_key(SEARCH_MODE)
    top_dict = await dict_service.get_by_key(TOP_N)
    threshold_vector_dict = await dict_service.get_by_key(THRESHOLD_VECTOR)
    threshold_fulltext_dict = await dict_service.get_by_key(THRESHOLD_FULLTEXT)

    search_mode = search_mode_dict.value if search_mode_dict else None
    top_n = int(top_dict.value) if top_dict else 5
    threshold_vector = (
        float(threshold_vector_dict.value)
        if threshold_vector_dict and threshold_vector_dict.value else 0.5
    )
    threshold_fulltext = (
        float(threshold_fulltext_dict.value)
        if threshold_fulltext_dict and threshold_fulltext_dict.value else 0.05
    )

    opts = await handler._load_retrieval_options(dict_service, top_n)
    search_top_n = opts["rerank_candidates"] if opts["rerank_enabled"] else top_n

    # search.py 会把 SQL 异常吞成空列表（既有行为，本轮不修）。先探一次当前会话，
    # 把「库不可用」和「确实没查到」尽量分开。
    await ctx.db.execute(sql_text("SELECT 1"))

    sections = []   # [(name, context_str, hit_count)]
    empty = []      # name
    denied = []     # name
    failed = []     # name
    total_hits = 0

    for alias in prepared:
        item = ctx.find_collection(alias)
        if item is None:
            continue
        collection_id = item["uuid"]
        name = item.get("name") or collection_id[:8]

        access = await CollectionAuthService(ctx.db).can_access(ctx.user_id, collection_id)
        if not access.allowed:
            logger.warning(
                "Agent 多知识库检索授权拒绝: user_id=%s, collection_id=%s, reason=%s",
                ctx.user_id, collection_id, access.reason,
            )
            denied.append(name)
            continue

        try:
            ctx.searched_collections.add(collection_id)
            chunk_ids = await handler._retrieve_chunk_ids(
                collection_id, q, search_mode, search_top_n,
                threshold_vector, threshold_fulltext, opts=opts,
            )
            context_str, chunk_dict, context_list = await handler._build_context(
                chunk_ids, ctx.db, collection_id, message=q, top_n=top_n, opts=opts,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Agent 多知识库检索单库失败: collection_id=%s", collection_id
            )
            failed.append(name)
            continue

        if not context_str:
            if chunk_ids:
                # 命中了 chunk 但取不到可用正文（归属过滤 / 正文为空）：
                # 这是「上下文不可用」，不能报告成正常无命中
                logger.warning(
                    "Agent 检索命中 %d 个 chunk 但上下文为空: collection_id=%s",
                    len(chunk_ids), collection_id,
                )
                failed.append(name)
            else:
                empty.append(name)
            continue

        # 给每条来源补上知识库信息，合并时不丢失
        for info in chunk_dict.values():
            info["collection_id"] = collection_id
            info["collection_name"] = name
        ctx.add_sources(chunk_dict)

        sections.append((name, context_str, len(context_list)))
        total_hits += len(context_list)

    detail_lines = []
    for name in empty:
        detail_lines.append(f"【知识库：{name}】未找到相关内容")
    for name in denied:
        detail_lines.append(f"【知识库：{name}】没有访问权限，未检索")
    for name in failed:
        detail_lines.append(f"【知识库：{name}】检索失败，本次没有结果")
    for alias in skipped:
        item = ctx.find_collection(alias)
        display = (item.get("name") if item else None) or alias
        detail_lines.append(f"【未检索】知识库「{display}」：本轮知识库检索预算不足")

    bits = []
    if sections:
        bits.append(f"{len(sections)} 个库命中 {total_hits} 段")
    if empty:
        bits.append(f"{len(empty)} 个库无结果")
    if denied:
        bits.append(f"{len(denied)} 个库无权限")
    if failed:
        bits.append(f"{len(failed)} 个库失败")
    if skipped:
        bits.append(f"{len(skipped)} 个库未检索")
    summary = "；".join(bits) or "无结果"

    # 一个片段都没拿到：区分「全部失败」「全部无权限」和「正常空结果」
    if not sections and not empty:
        if denied and not failed:
            return ToolOutcome(
                MSG_ALL_DENIED + "\n" + "\n".join(detail_lines), summary, ok=False
            )
        return ToolOutcome(
            MSG_FAILED + "\n" + "\n".join(detail_lines), summary, ok=False
        )

    header = RAG_RESULT_HEADER if sections else MSG_EMPTY
    parts = [header]
    for name, text, hits in sections:
        parts.append(f"【知识库：{name}】命中 {hits} 段\n{text}")
    parts.extend(detail_lines)
    return ToolOutcome(
        "\n\n".join(parts),
        summary,
        ok=not failed and not denied,
    )
