# -*- coding: utf-8 -*-
"""第五阶段 B 离线测试：多知识库检索、目录注入、预算与来源合并。

不连数据库：权限、字典、检索全部用内存替身。
可以 pytest 收集，也可以直接 python tests/agent/test_multi_kb.py 运行。
"""
import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

LANGCHAT = Path(__file__).resolve().parents[2]
if str(LANGCHAT) not in sys.path:
    sys.path.insert(0, str(LANGCHAT))

from src.core.constant import (
    SEARCH_MODE,
    THRESHOLD_FULLTEXT,
    THRESHOLD_VECTOR,
    TOP_N,
)
from src.handler.agent.context import (
    MAX_COLLECTION_SEARCHES,
    MAX_COLLECTIONS_PER_CALL,
    MAX_TOOL_CALLS,
    ToolContext,
    ToolOutcome,
    run_tool,
)
from src.handler.agent.handler import AgentHandler
from src.handler.agent.tools_rag import (
    MSG_ALL_DENIED,
    MSG_EMPTY,
    MSG_FAILED,
    make_rag_tool,
)
from src.handler.agent.tools_score import make_score_tools
from src.handler.chat_model_handler import ChatModelHandler
from src.services.collection_auth import CollectionAuthService
from src.services.data_dictionary_service import DataDictionaryService

REAL_HANDLER = type(ChatModelHandler())

CATALOG = [
    {"alias": "kb1", "uuid": "11111111-1111-1111-1111-111111111111", "name": "知识库甲"},
    {"alias": "kb2", "uuid": "22222222-2222-2222-2222-222222222222", "name": "知识库乙"},
    {"alias": "kb3", "uuid": "33333333-3333-3333-3333-333333333333", "name": "知识库丙"},
    {"alias": "kb4", "uuid": "44444444-4444-4444-4444-444444444444", "name": "知识库丁"},
]

VALUES = {
    SEARCH_MODE: "hybrid",
    TOP_N: "5",
    THRESHOLD_VECTOR: "0.6",
    THRESHOLD_FULLTEXT: "0",
}

ORIG = {
    "can_access": CollectionAuthService.can_access,
    "list_accessible": CollectionAuthService.list_accessible,
    "get_by_key": DataDictionaryService.get_by_key,
    "load_opts": REAL_HANDLER._load_retrieval_options,
    "retrieve": REAL_HANDLER._retrieve_chunk_ids,
    "build": REAL_HANDLER._build_context,
}


def restore_all():
    CollectionAuthService.can_access = ORIG["can_access"]
    CollectionAuthService.list_accessible = ORIG["list_accessible"]
    DataDictionaryService.get_by_key = ORIG["get_by_key"]
    REAL_HANDLER._load_retrieval_options = ORIG["load_opts"]
    REAL_HANDLER._retrieve_chunk_ids = ORIG["retrieve"]
    REAL_HANDLER._build_context = ORIG["build"]


def with_restore(fn):
    def wrapper(*args, **kwargs):
        restore_all()
        try:
            return fn(*args, **kwargs)
        finally:
            restore_all()
    return wrapper


class FakeDB:
    def __init__(self, rows=None):
        self.rows = rows or []

    async def execute(self, *args, **kwargs):
        return FakeResult(self.rows)


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


def make_ctx(catalog=None, collection_searches=0):
    return ToolContext(
        user_id="u-test",
        user_name="测试",
        role="member",
        db=FakeDB(),
        authorized_collections=list(catalog or []),
        collection_searches=collection_searches,
    )


def patch_access(allowed=True):
    reason = "granted" if allowed else "no_read_grant"

    async def fake(self, user_id, collection_id):
        return SimpleNamespace(allowed=allowed, reason=reason)

    CollectionAuthService.can_access = fake


def patch_dict():
    async def fake(self, key):
        value = VALUES.get(key)
        return SimpleNamespace(value=value) if value is not None else None

    DataDictionaryService.get_by_key = fake


def patch_retrieval(behavior):
    """behavior: {collection_id: (mode, text, chunks)}
    mode: ok / empty / raise
    """
    calls = []

    async def fake_retrieve(self, collection_id, message, search_mode, top_n,
                            threshold_vector, threshold_fulltext, opts=None):
        calls.append(collection_id)
        # empty 模式模拟「检索没命中」：必须返回空 ids；
        # 返回 ids 再让上下文为空，在新语义下属于「上下文不可用」，不是正常无命中。
        if behavior.get(collection_id, ("ok", "", {}))[0] == "empty":
            return []
        return [f"chunk-{collection_id[:4]}"]

    async def fake_build(self, chunk_ids, db, collection_id, message=None,
                         top_n=None, opts=None):
        mode, text, chunks = behavior.get(collection_id, ("ok", "正文", {}))
        if mode == "raise":
            raise RuntimeError("simulated retrieval failure")
        if mode == "empty":
            return "", {}, []
        return text, chunks, list(chunks.keys())

    async def fake_opts(self, dict_service, top_n):
        return {"keep_order": True, "rerank_enabled": False,
                "rerank_candidates": 20, "rerank_model_path": "", "rrf_enabled": True}

    REAL_HANDLER._retrieve_chunk_ids = fake_retrieve
    REAL_HANDLER._build_context = fake_build
    REAL_HANDLER._load_retrieval_options = fake_opts
    return calls


async def call_tool(ctx, query="测试问题", aliases=None):
    tool = make_rag_tool(ctx)
    return await tool.ainvoke({"query": query, "collection_aliases": aliases or ["kb1"]})


# ---------- 目录注入 ----------


@with_restore
def test_catalog_injected_into_prompt():
    prompt = AgentHandler._with_catalog("BASE", CATALOG)
    assert "kb1：知识库甲" in prompt
    assert "kb4：知识库丁" in prompt
    assert "只能使用上面的别名" in prompt
    assert f"1-{MAX_COLLECTIONS_PER_CALL}" in prompt


@with_restore
def test_empty_catalog_prompt():
    prompt = AgentHandler._with_catalog("BASE", [])
    assert "没有可检索的知识库" in prompt
    assert "kb1" not in prompt


@with_restore
def test_member_catalog_uses_read_grants():
    async def run():
        collection = SimpleNamespace(uuid=uuid.UUID(CATALOG[0]["uuid"]), name="知识库甲")
        db = FakeDB([collection])
        svc = CollectionAuthService(db)
        svc.user_dao = SimpleNamespace(
            get_by_primary_key=lambda _uid: _async(SimpleNamespace(role="member", status=1))
        )
        result = await svc.list_accessible("u-member")
        assert result == [collection]
        assert db.rows == [collection]

    asyncio.run(run())


@with_restore
def test_admin_catalog_returns_all():
    async def run():
        collections = [
            SimpleNamespace(uuid=uuid.UUID(CATALOG[0]["uuid"]), name="甲"),
            SimpleNamespace(uuid=uuid.UUID(CATALOG[1]["uuid"]), name="乙"),
        ]
        db = FakeDB()

        async def get_all():
            return collections

        svc = CollectionAuthService(db)
        svc.user_dao = SimpleNamespace(
            get_by_primary_key=lambda _uid: _async(SimpleNamespace(role="admin", status=1))
        )
        svc.collection_dao = SimpleNamespace(get_all=get_all)
        result = await svc.list_accessible("u-admin")
        assert result == collections

    asyncio.run(run())


async def _async(value):
    return value


@with_restore
def test_load_catalog_maps_aliases_and_sanitizes_names():
    async def run():
        items = [
            SimpleNamespace(uuid=uuid.UUID(CATALOG[0]["uuid"]), name=" 甲\n库  "),
            SimpleNamespace(uuid=uuid.UUID(CATALOG[1]["uuid"]), name=None),
        ]

        async def fake_list(self, user_id):
            assert user_id == "u-1"
            return items

        CollectionAuthService.list_accessible = fake_list
        catalog = await AgentHandler()._load_catalog(FakeDB(), "u-1")
        assert [c["alias"] for c in catalog] == ["kb1", "kb2"]
        assert catalog[0]["name"] == "甲 库"
        assert catalog[1]["name"].startswith("未命名知识库-")

    asyncio.run(run())


@with_restore
def test_catalog_failure_degrades_without_rag_tool():
    async def run():
        async def boom(self, user_id):
            raise RuntimeError("db down")

        CollectionAuthService.list_accessible = boom
        catalog = await AgentHandler()._load_catalog(FakeDB(), "u-1")
        assert catalog == []

        ctx = make_ctx(catalog)
        tools = AgentHandler._build_tools(ctx)
        names = [t.name for t in tools]
        assert "search_knowledge_base" not in names
        assert len(names) == 6 and "get_my_scores" in names

    asyncio.run(run())


@with_restore
def test_catalog_present_registers_rag_tool():
    ctx = make_ctx(CATALOG)
    names = [t.name for t in AgentHandler._build_tools(ctx)]
    assert names[-1] == "search_knowledge_base"
    assert len(names) == 7


# ---------- 别名与权限 ----------


@with_restore
def test_alias_maps_to_uuid():
    async def run():
        patch_access(True)
        patch_dict()
        calls = patch_retrieval({CATALOG[1]["uuid"]: ("ok", "乙的正文", {"c-b": {"file_id": "f2", "file_name": "b.txt", "chunk_id": "c-b"}})})
        ctx = make_ctx(CATALOG)
        out = await call_tool(ctx, aliases=["KB2"])
        assert calls == [CATALOG[1]["uuid"]]
        assert "知识库乙" in out and "乙的正文" in out

    asyncio.run(run())


@with_restore
def test_unknown_alias_rejected_without_tool_budget():
    async def run():
        patch_access(True)
        patch_dict()
        calls = patch_retrieval({})
        ctx = make_ctx(CATALOG)
        out = await call_tool(ctx, aliases=["kb9"])
        assert "不存在或无权访问" in out
        assert calls == []
        assert ctx.tool_calls == 0

    asyncio.run(run())


@with_restore
def test_permission_rechecked_before_retrieval():
    async def run():
        patch_access(False)
        patch_dict()
        calls = patch_retrieval({})
        ctx = make_ctx(CATALOG)
        out = await call_tool(ctx, aliases=["kb1"])
        assert out.startswith(MSG_ALL_DENIED)
        assert "知识库甲" in out and "没有访问权限" in out
        assert calls == []
        assert ctx.trace[-1]["ok"] is False

    asyncio.run(run())


@with_restore
def test_max_three_collections_per_call():
    async def run():
        patch_access(True)
        patch_dict()
        calls = patch_retrieval({})
        ctx = make_ctx(CATALOG)
        out = await call_tool(ctx, aliases=["kb1", "kb2", "kb3", "kb4"])
        assert f"最多检索 {MAX_COLLECTIONS_PER_CALL} 个" in out
        assert calls == []
        assert ctx.tool_calls == 0

    asyncio.run(run())


# ---------- 预算 ----------


@with_restore
def test_collection_budget_exhausted():
    async def run():
        patch_access(True)
        patch_dict()
        calls = patch_retrieval({})
        ctx = make_ctx(CATALOG, collection_searches=MAX_COLLECTION_SEARCHES)
        out = await call_tool(ctx, aliases=["kb1"])
        assert "检索预算已用完" in out
        assert calls == []
        assert ctx.collection_searches == MAX_COLLECTION_SEARCHES

    asyncio.run(run())


@with_restore
def test_collection_budget_partial_and_reports_skipped():
    async def run():
        patch_access(True)
        patch_dict()
        calls = patch_retrieval({
            CATALOG[0]["uuid"]: ("ok", "甲的正文", {"c-a": {"file_id": "f1", "file_name": "a.txt", "chunk_id": "c-a"}}),
        })
        ctx = make_ctx(CATALOG, collection_searches=MAX_COLLECTION_SEARCHES - 1)
        out = await call_tool(ctx, aliases=["kb1", "kb2"])
        assert calls == [CATALOG[0]["uuid"]]
        assert ctx.collection_searches == MAX_COLLECTION_SEARCHES
        assert "未检索" in out and "知识库乙" in out
        assert "甲的正文" in out

    asyncio.run(run())


@with_restore
def test_tool_budget_still_shared():
    async def run():
        ctx = make_ctx()
        for _ in range(MAX_TOOL_CALLS):
            out = await run_tool(ctx, name="search_knowledge_base", summary="s",
                                 failure_text="f", body=_ok)
            assert out == "ok"
        out = await run_tool(ctx, name="get_my_scores", summary="s",
                             failure_text="f", body=_ok)
        assert "上限" in out
        assert ctx.tool_calls == MAX_TOOL_CALLS

    asyncio.run(run())


async def _ok():
    return ToolOutcome("ok", "ok")


# ---------- 合并、去重与失败隔离 ----------


@with_restore
def test_sources_dedup_and_collection_fields():
    async def run():
        patch_access(True)
        patch_dict()
        shared = {"c-1": {"file_id": "f1", "file_name": "同名.txt", "chunk_id": "c-1"}}
        patch_retrieval({
            CATALOG[0]["uuid"]: ("ok", "甲正文", shared),
            CATALOG[1]["uuid"]: ("ok", "乙正文", shared),
        })
        ctx = make_ctx(CATALOG)
        await call_tool(ctx, aliases=["kb1", "kb2"])
        assert len(ctx.sources) == 1
        item = ctx.sources["c-1"]
        assert item["collection_id"] == CATALOG[0]["uuid"]
        assert item["collection_name"] == "知识库甲"
        assert set(item) >= {"file_id", "file_name", "chunk_id", "collection_id", "collection_name"}

    asyncio.run(run())


@with_restore
def test_add_sources_backward_compatible():
    ctx = make_ctx()
    ctx.add_sources({"c-9": {"file_id": "f", "file_name": "x", "chunk_id": "c-9"}})
    assert ctx.sources["c-9"] == {"file_id": "f", "file_name": "x", "chunk_id": "c-9"}


@with_restore
def test_single_kb_failure_does_not_break_others():
    async def run():
        patch_access(True)
        patch_dict()
        patch_retrieval({
            CATALOG[0]["uuid"]: ("raise", "", {}),
            CATALOG[1]["uuid"]: ("ok", "乙的正文", {"c-b": {"file_id": "f2", "file_name": "b.txt", "chunk_id": "c-b"}}),
        })
        ctx = make_ctx(CATALOG)
        out = await call_tool(ctx, aliases=["kb1", "kb2"])
        assert "知识库甲】检索失败" in out
        assert "乙的正文" in out
        assert ctx.trace[-1]["ok"] is False
        assert "c-b" in ctx.sources

    asyncio.run(run())


@with_restore
def test_all_failed_vs_all_empty():
    async def run():
        patch_access(True)
        patch_dict()

        patch_retrieval({CATALOG[0]["uuid"]: ("raise", "", {})})
        ctx = make_ctx(CATALOG)
        out = await call_tool(ctx, aliases=["kb1"])
        assert out.startswith(MSG_FAILED)
        assert "检索失败" in out
        assert ctx.trace[-1]["ok"] is False

        patch_retrieval({CATALOG[0]["uuid"]: ("empty", "", {})})
        ctx2 = make_ctx(CATALOG)
        out2 = await call_tool(ctx2, aliases=["kb1"])
        assert out2.startswith(MSG_EMPTY)
        assert "未找到相关内容" in out2
        assert ctx2.trace[-1]["ok"] is True
        assert out != out2

    asyncio.run(run())


@with_restore
def test_score_tools_unaffected():
    ctx = make_ctx(CATALOG)
    names = [t.name for t in make_score_tools(ctx)]
    assert names == ["get_my_scores", "get_my_gpa_trend", "get_my_ranking_trend",
                     "get_semester_rankings", "get_score_stats", "get_student_scores"]


def _run_all():
    failures = 0
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        try:
            fn()
            print(f"[PASS] {name}")
        except AssertionError as exc:
            failures += 1
            print(f"[FAIL] {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[ERROR] {name}: {type(exc).__name__}: {exc}")
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return failures


if __name__ == "__main__":
    raise SystemExit(1 if _run_all() else 0)
