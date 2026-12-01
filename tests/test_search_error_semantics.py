# -*- coding: utf-8 -*-
"""A-1 离线测试：检索失败不再伪装成空结果。

不连数据库、不调模型：检索 handler、embeddings、DAO 全部用内存替身。
可以 pytest 收集，也可以直接 python tests/test_search_error_semantics.py 运行。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

LANGCHAT = Path(__file__).resolve().parents[1]
if str(LANGCHAT) not in sys.path:
    sys.path.insert(0, str(LANGCHAT))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

import src.api.v1.chat as chat_api  # noqa: E402
import src.handler.chat_model_handler as cmh  # noqa: E402
import src.handler.search as search_mod  # noqa: E402
from src.core.exception_handler import register_exception_handlers  # noqa: E402
from src.core.security import CurrentUser  # noqa: E402
from src.handler.agent.context import ToolContext  # noqa: E402
from src.handler.agent.tools_rag import MSG_EMPTY, MSG_FAILED, make_rag_tool  # noqa: E402
from src.handler.search import (  # noqa: E402
    EmbeddingSearch,
    FullTextSearch,
    SearchMode,
    SearchUnavailable,
    search_handler_map,
)
from src.services.collection_auth import CollectionAuthService  # noqa: E402
from src.services.data_dictionary_service import DataDictionaryService  # noqa: E402

REAL_HANDLER = type(cmh.ChatModelHandler())
OPTS = {"keep_order": True, "rerank_enabled": False, "rerank_candidates": 20,
        "rerank_model_path": "", "rrf_enabled": False}

VALUES = {
    "search_mode": "hybrid",
    "top_n": "5",
    "threshold_vector": "0.6",
    "threshold_fulltext": "0",
}


class FakeSession:
    def __init__(self, exc=None):
        self.exc = exc

    async def execute(self, *args, **kwargs):
        if self.exc is not None:
            raise self.exc
        return None


class FakeHandler:
    def __init__(self, rows=None, exc=None):
        self.rows = rows or []
        self.exc = exc

    async def handle(self, *args, **kwargs):
        if self.exc is not None:
            raise self.exc
        return self.rows


class FakeEmbeddings:
    def __init__(self, exc=None):
        self.exc = exc

    def embed_query(self, text):
        if self.exc is not None:
            raise self.exc
        return [0.1, 0.2]


class FakeDB:
    async def execute(self, *args, **kwargs):
        return None


def _patch_handlers(embedding, fulltext):
    search_handler_map[SearchMode.EMBEDDING] = embedding
    search_handler_map[SearchMode.FULLTEXT] = fulltext


def _restore_handlers(orig):
    search_handler_map[SearchMode.EMBEDDING] = orig[0]
    search_handler_map[SearchMode.FULLTEXT] = orig[1]


def _retrieve(mode="hybrid"):
    return cmh.ChatModelHandler()._retrieve_chunk_ids(
        "cid", "query", mode, 5, 0.6, 0.0, opts=OPTS
    )


# ---------- handler 层 ----------


def test_embedding_handler_raises():
    async def run():
        orig_get_db = search_mod.get_db

        async def fake_get_db():
            yield FakeSession(exc=SQLAlchemyError("db down"))

        search_mod.get_db = fake_get_db
        try:
            try:
                await EmbeddingSearch().handle("cid", "q", [0.1], 5, 0.6, "embedding")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert exc.channels == ["embedding"]
        finally:
            search_mod.get_db = orig_get_db

    asyncio.run(run())


def test_fulltext_handler_raises():
    async def run():
        orig_get_db = search_mod.get_db

        async def fake_get_db():
            yield FakeSession(exc=SQLAlchemyError("db down"))

        search_mod.get_db = fake_get_db
        try:
            try:
                await FullTextSearch().handle("cid", "q", None, 5, 0.0, "fulltext")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert exc.channels == ["fulltext"]
        finally:
            search_mod.get_db = orig_get_db

    asyncio.run(run())


# ---------- 混合检索 ----------


def test_hybrid_both_succeed_merges():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(
            FakeHandler(rows=[{"chunk_id": "v1"}]),
            FakeHandler(rows=[{"chunk_id": "f1"}]),
        )
        cmh.get_embeddings = lambda: FakeEmbeddings()
        try:
            ids = await _retrieve("hybrid")
            assert ids == ["v1", "f1"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_hybrid_vector_fails_fulltext_succeeds():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(
            FakeHandler(exc=SearchUnavailable(["embedding"])),
            FakeHandler(rows=[{"chunk_id": "f1"}, {"chunk_id": "f2"}]),
        )
        cmh.get_embeddings = lambda: FakeEmbeddings()
        try:
            ids = await _retrieve("hybrid")
            assert ids == ["f1", "f2"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_hybrid_fulltext_fails_vector_succeeds():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(
            FakeHandler(rows=[{"chunk_id": "v1"}]),
            FakeHandler(exc=SearchUnavailable(["fulltext"])),
        )
        cmh.get_embeddings = lambda: FakeEmbeddings()
        try:
            ids = await _retrieve("hybrid")
            assert ids == ["v1"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_hybrid_both_fail_raises():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(
            FakeHandler(exc=SearchUnavailable(["embedding"])),
            FakeHandler(exc=SearchUnavailable(["fulltext"])),
        )
        cmh.get_embeddings = lambda: FakeEmbeddings()
        try:
            try:
                await _retrieve("hybrid")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert set(exc.channels) == {"embedding", "fulltext"}
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_hybrid_embedding_prep_fails_fulltext_succeeds():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(FakeHandler(rows=[{"chunk_id": "never"}]), FakeHandler(rows=[{"chunk_id": "f1"}]))
        cmh.get_embeddings = lambda: FakeEmbeddings(exc=RuntimeError("model down"))
        try:
            ids = await _retrieve("hybrid")
            assert ids == ["f1"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_hybrid_get_embeddings_fails_fulltext_succeeds():
    """embeddings 未初始化（get_embeddings 抛错）也要降级到全文。"""
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(FakeHandler(rows=[{"chunk_id": "never"}]), FakeHandler(rows=[{"chunk_id": "f1"}]))

        def boom():
            raise RuntimeError("embeddings not initialized")

        cmh.get_embeddings = boom
        try:
            ids = await _retrieve("hybrid")
            assert ids == ["f1"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_embedding_mode_get_embeddings_fails_raises():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(FakeHandler(), FakeHandler())

        def boom():
            raise RuntimeError("embeddings not initialized")

        cmh.get_embeddings = boom
        try:
            try:
                await _retrieve("embedding")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert exc.channels == ["embedding"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_hybrid_embedding_prep_and_fulltext_fail_raises():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(
            FakeHandler(rows=[{"chunk_id": "never"}]),
            FakeHandler(exc=SearchUnavailable(["fulltext"])),
        )
        cmh.get_embeddings = lambda: FakeEmbeddings(exc=RuntimeError("model down"))
        try:
            try:
                await _retrieve("hybrid")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert set(exc.channels) == {"embedding", "fulltext"}
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_hybrid_partial_failure_with_zero_results_raises():
    """一路失败、另一路成功但没命中：不能当作「知识库没有资料」。"""
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(FakeHandler(exc=SearchUnavailable(["embedding"])), FakeHandler(rows=[]))
        cmh.get_embeddings = lambda: FakeEmbeddings()
        try:
            try:
                await _retrieve("hybrid")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert exc.channels == ["embedding"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


# ---------- 单路与配置 ----------


def test_embedding_mode_failure_raises():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(FakeHandler(exc=SearchUnavailable(["embedding"])), FakeHandler())
        cmh.get_embeddings = lambda: FakeEmbeddings()
        try:
            try:
                await _retrieve("embedding")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert exc.channels == ["embedding"]
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


def test_fulltext_mode_failure_raises():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        _patch_handlers(FakeHandler(), FakeHandler(exc=SearchUnavailable(["fulltext"])))
        try:
            try:
                await _retrieve("fulltext")
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable as exc:
                assert exc.channels == ["fulltext"]
        finally:
            _restore_handlers(orig)

    asyncio.run(run())


def test_unknown_search_mode_raises():
    async def run():
        try:
            await _retrieve("bogus")
            assert False, "应当抛出 SearchUnavailable"
        except SearchUnavailable as exc:
            assert exc.channels == ["config"]

    asyncio.run(run())


def test_cancelled_error_propagates():
    async def run():
        orig = (search_handler_map[SearchMode.EMBEDDING], search_handler_map[SearchMode.FULLTEXT])
        orig_emb = cmh.get_embeddings
        _patch_handlers(
            FakeHandler(exc=asyncio.CancelledError()),
            FakeHandler(rows=[{"chunk_id": "f1"}]),
        )
        cmh.get_embeddings = lambda: FakeEmbeddings()
        try:
            try:
                await _retrieve("hybrid")
                assert False, "CancelledError 应当传播"
            except asyncio.CancelledError:
                pass
        finally:
            _restore_handlers(orig)
            cmh.get_embeddings = orig_emb

    asyncio.run(run())


# ---------- Agent 工具 ----------


def _ctx():
    return ToolContext(
        user_id="u-test", user_name="测试", role="member", db=FakeDB(),
        authorized_collections=[
            {"alias": "kb1", "uuid": "cid-1", "name": "知识库甲"},
            {"alias": "kb2", "uuid": "cid-2", "name": "知识库乙"},
        ],
    )


def _patch_agent(retrieve, build):
    async def fake_access(self, user_id, collection_id):
        return SimpleNamespace(allowed=True, reason="granted")

    async def fake_get_by_key(self, key):
        value = VALUES.get(key)
        return SimpleNamespace(value=value) if value is not None else None

    async def fake_opts(self, dict_service, top_n):
        return dict(OPTS)

    CollectionAuthService.can_access = fake_access
    DataDictionaryService.get_by_key = fake_get_by_key
    REAL_HANDLER._load_retrieval_options = fake_opts
    REAL_HANDLER._retrieve_chunk_ids = retrieve
    REAL_HANDLER._build_context = build


def _restore_agent(orig):
    CollectionAuthService.can_access = orig["access"]
    DataDictionaryService.get_by_key = orig["dict"]
    REAL_HANDLER._load_retrieval_options = orig["opts"]
    REAL_HANDLER._retrieve_chunk_ids = orig["retrieve"]
    REAL_HANDLER._build_context = orig["build"]


def _agent_orig():
    return {
        "access": CollectionAuthService.can_access,
        "dict": DataDictionaryService.get_by_key,
        "opts": REAL_HANDLER._load_retrieval_options,
        "retrieve": REAL_HANDLER._retrieve_chunk_ids,
        "build": REAL_HANDLER._build_context,
    }


def test_agent_one_kb_fails_other_succeeds():
    async def run():
        orig = _agent_orig()

        async def retrieve(self, collection_id, *args, **kwargs):
            if collection_id == "cid-1":
                raise SearchUnavailable(["embedding", "fulltext"])
            return ["c-2"]

        async def build(self, chunk_ids, db, collection_id, **kwargs):
            if collection_id == "cid-1":
                return "", {}, []
            return "乙的正文", {"c-2": {"file_id": "f-2", "file_name": "b.txt", "chunk_id": "c-2"}}, ["乙的正文"]

        _patch_agent(retrieve, build)
        try:
            ctx = _ctx()
            out = await make_rag_tool(ctx).ainvoke(
                {"query": "问题", "collection_aliases": ["kb1", "kb2"]})
            assert "知识库甲】检索失败" in out
            assert "乙的正文" in out
            assert ctx.trace[-1]["ok"] is False
            assert ctx.sources["c-2"]["collection_name"] == "知识库乙"
        finally:
            _restore_agent(orig)

    asyncio.run(run())


def test_agent_normal_no_hit_stays_empty():
    async def run():
        orig = _agent_orig()

        async def retrieve(self, collection_id, *args, **kwargs):
            return []

        async def build(self, chunk_ids, db, collection_id, **kwargs):
            return "", {}, []

        _patch_agent(retrieve, build)
        try:
            ctx = _ctx()
            out = await make_rag_tool(ctx).ainvoke(
                {"query": "问题", "collection_aliases": ["kb1"]})
            assert out.startswith(MSG_EMPTY)
            assert ctx.trace[-1]["ok"] is True
        finally:
            _restore_agent(orig)

    asyncio.run(run())


def test_agent_chunk_ids_without_context_is_failure():
    async def run():
        orig = _agent_orig()

        async def retrieve(self, collection_id, *args, **kwargs):
            return ["c-1"]

        async def build(self, chunk_ids, db, collection_id, **kwargs):
            return "", {}, []

        _patch_agent(retrieve, build)
        try:
            ctx = _ctx()
            out = await make_rag_tool(ctx).ainvoke(
                {"query": "问题", "collection_aliases": ["kb1"]})
            assert out.startswith(MSG_FAILED)
            assert "知识库甲" in out
            assert ctx.trace[-1]["ok"] is False
        finally:
            _restore_agent(orig)

    asyncio.run(run())


# ---------- 普通聊天 ----------


def test_chat_returns_503_on_search_unavailable():
    orig_access = CollectionAuthService.can_access
    orig_get = REAL_HANDLER.get_rag_response

    async def fake_access(self, user_id, collection_id):
        return SimpleNamespace(allowed=True, reason="granted")

    async def boom(self, *args, **kwargs):
        raise SearchUnavailable(["embedding"])

    CollectionAuthService.can_access = fake_access
    REAL_HANDLER.get_rag_response = boom
    try:
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(chat_api.router)
        app.dependency_overrides[chat_api.get_current_user] = lambda: CurrentUser(
            id="u-1", name="n", role="member")
        app.dependency_overrides[chat_api.get_db] = lambda: None

        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(
            "/chat/",
            json={"message": "问题", "collection_id": "11111111-1111-1111-1111-111111111111"},
            headers={"Authorization": "Bearer test"},
        )
        body = resp.json()
        assert resp.status_code == 503
        assert body["message"] == "知识库检索服务暂时不可用，请稍后重试"
        assert "embedding" not in resp.text
    finally:
        CollectionAuthService.can_access = orig_access
        REAL_HANDLER.get_rag_response = orig_get


def test_retrieval_failure_skips_model_call():
    async def run():
        inst = cmh.ChatModelHandler()
        counters = {"ainvoke": 0}

        class FakeChain:
            async def ainvoke(self, *args, **kwargs):
                counters["ainvoke"] += 1
                return AIMessage(content="x")

        orig_dict = DataDictionaryService.get_by_key
        orig_opts = REAL_HANDLER._load_retrieval_options
        orig_retrieve = REAL_HANDLER._retrieve_chunk_ids

        async def fake_get_by_key(self, key):
            return SimpleNamespace(value=VALUES.get(key))

        async def fake_opts(self, dict_service, top_n):
            return dict(OPTS)

        async def fake_retrieve(self, *args, **kwargs):
            raise SearchUnavailable(["embedding", "fulltext"])

        DataDictionaryService.get_by_key = fake_get_by_key
        REAL_HANDLER._load_retrieval_options = fake_opts
        REAL_HANDLER._retrieve_chunk_ids = fake_retrieve
        try:
            try:
                await inst._get_rag_response_with_chain("u", "cid", "q", None, FakeChain())
                assert False, "应当抛出 SearchUnavailable"
            except SearchUnavailable:
                pass
            assert counters["ainvoke"] == 0
        finally:
            DataDictionaryService.get_by_key = orig_dict
            REAL_HANDLER._load_retrieval_options = orig_opts
            REAL_HANDLER._retrieve_chunk_ids = orig_retrieve

    asyncio.run(run())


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
