# -*- coding: utf-8 -*-
"""B2-B A/B 双库隔离测试（L1 检索 SQL 层 + L2 Handler/Context 层）。

数据设计：
- colA/colB 两个随机 uuid 假知识库，各挂 1 个 file + 3 个 chunk + 3 条 embedding。
- A 系正文只含 "apple"；B 系正文含唯一假标记 B2B_SECRET_MARKER_9f3a。
- 假 member 只获得 colA 的 read 授权。
- 全部数据为虚拟构造，结束清理并断言零残留。

L1 检索 SQL 隔离（真实 SQL，不经授权层）：
  向量检索 / 全文检索 对 colA 只返回 A 系 chunk；colB 负控能召回 B 系（证明数据有效）；
  RRF 最终候选不超出同一 collection_id 的候选集合。
L2 Handler/Context 隔离（FakeChain 替代 LLM，不联网、不加载 bge/reranker 模型）：
  正向：member 请求 colA 全链路通过，候选/Reranker 输入/最终 Context/引用 全属 A，不含 B 标记。
  负向：member 请求 colB 抛 CollectionAccessDenied，不执行检索、Reranker、LLM。
  防御：_build_context 传入 [A1, B1] + collection_id=colA，B1 被丢弃。

架构沿用 B1/B2：httpx 无关，单事件循环；import src.main 仅为初始化 pg_db 引擎
（search handler 用 get_db()），不跑 lifespan、不加载模型、不连外部网络。
输出只有 [PASS]/[FAIL]，绝不打印 chunk 正文、真实账号信息、token、口令。

运行：PYTHONIOENCODING=utf-8 .venv/python.exe tests/b2/test_b2b_ab_isolation.py 2>&1 | grep -v "db url"
"""
import asyncio
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from tests.db_isolation import redirect_app_db
from src.models.ai_ext_message import AiExtMessage
from src.models.chunk import Chunk
from src.models.collection import Collection
from src.models.embedding import Embedding
from src.models.file import File
from src.models.user import User
from src.models.user_collection import UserCollection

TEMP_MEMBER = "b2b_ab_member"
COLA, COLB = uuid4(), uuid4()
FILEA, FILEB = uuid4(), uuid4()
A1, A2, A3 = uuid4(), uuid4(), uuid4()
B1, B2, B3 = uuid4(), uuid4(), uuid4()
MARKER = "B2B_SECRET_MARKER_9f3a"
A_IDS = {A1, A2, A3}
B_IDS = {B1, B2, B3}

results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup(maker):
    """建两个虚拟知识库（A 无标记 / B 含标记）+ 假 member 只授权 colA。"""
    now = datetime.now(timezone.utc)
    async with maker() as db:
        db.add_all([
            User(id=TEMP_MEMBER, name="b2b隔离测试会员", username=TEMP_MEMBER,
                 password_hash="b2b_fake_hash", role="member", status=1),
            Collection(uuid=COLA, name="b2b隔离测试库A", create_time=now),
            Collection(uuid=COLB, name="b2b隔离测试库B", create_time=now),
            File(uuid=FILEA, file_name="b2b测试文件A.txt", file_extension="txt",
                 cmetadata={}, collection_id=COLA, create_time=now),
            File(uuid=FILEB, file_name="b2b测试文件B.txt", file_extension="txt",
                 cmetadata={}, collection_id=COLB, create_time=now),
        ])
        await db.commit()

    async with maker() as db:
        db.add_all([
            Chunk(uuid=A1, file_id=FILEA, file_name="b2b测试文件A.txt",
                  context="apple fruit juice 片段 1", index=0, status=1, create_time=now),
            Chunk(uuid=A2, file_id=FILEA, file_name="b2b测试文件A.txt",
                  context="apple fruit juice 片段 2", index=1, status=1, create_time=now),
            Chunk(uuid=A3, file_id=FILEA, file_name="b2b测试文件A.txt",
                  context="apple fruit juice 片段 3", index=2, status=1, create_time=now),
            Chunk(uuid=B1, file_id=FILEB, file_name="b2b测试文件B.txt",
                  context=f"banana {MARKER} 片段 1", index=0, status=1, create_time=now),
            Chunk(uuid=B2, file_id=FILEB, file_name="b2b测试文件B.txt",
                  context=f"banana {MARKER} 片段 2", index=1, status=1, create_time=now),
            Chunk(uuid=B3, file_id=FILEB, file_name="b2b测试文件B.txt",
                  context=f"banana {MARKER} 片段 3", index=2, status=1, create_time=now),
        ])
        await db.commit()

    async with maker() as db:
        db.add_all([
            UserCollection(user_id=TEMP_MEMBER, collection_id=COLA, permission="read"),
        ])
        emb_rows = []
        for cid, fid, col in ((A1, FILEA, COLA), (A2, FILEA, COLA), (A3, FILEA, COLA)):
            emb_rows.append(Embedding(
                uuid=uuid4(), file_id=fid, chunk_id=cid, collection_id=col,
                embedding_vector=[0.5] * 1024,
                # 与生产一致：入库/查询两侧都用数据库默认 english 配置（词干化）
                search_vector=func.to_tsvector("english", "apple fruit juice"),
                cmetadata={}, create_time=now))
        for cid, fid, col in ((B1, FILEB, COLB), (B2, FILEB, COLB), (B3, FILEB, COLB)):
            emb_rows.append(Embedding(
                uuid=uuid4(), file_id=fid, chunk_id=cid, collection_id=col,
                embedding_vector=[0.5] * 1024,
                search_vector=func.to_tsvector("english", "banana secret marker"),
                cmetadata={}, create_time=now))
        db.add_all(emb_rows)
        await db.commit()


async def run_l1(handler):
    """L1：直接调两路检索 handler（真实 SQL），验证 collection_id 下推隔离。"""
    from src.handler.search import SearchMode, search_handler_map

    import src.handler.chat_model_handler as chm

    class FakeEmbeddings:
        def embed_query(self, text):
            return [0.5] * 1024

    orig_ge = chm.get_embeddings
    chm.get_embeddings = lambda: FakeEmbeddings()
    try:
        emb = search_handler_map[SearchMode.EMBEDDING]
        ft = search_handler_map[SearchMode.FULLTEXT]

        # 1 向量检索 colA：只返回 A 系且非空
        rows = await emb.handle(COLA, "apple", [0.5] * 1024, 10, 2.0, SearchMode.EMBEDDING.value)
        ids = {r["chunk_id"] for r in rows}
        check("L1-1 向量检索 colA 只返回 A 系 chunk 且非空", bool(ids) and ids <= A_IDS)

        # 2 向量检索 colB 负控：能召回 B 系（证明测试数据有效）
        rows = await emb.handle(COLB, "apple", [0.5] * 1024, 10, 2.0, SearchMode.EMBEDDING.value)
        ids_b = {r["chunk_id"] for r in rows}
        check("L1-2 负控: 向量检索 colB 能召回 B 系数据", ids_b == B_IDS)

        # 3 全文检索 colA：只返回 A 系
        rows = await ft.handle(COLA, "apple", None, 10, 0.0, SearchMode.FULLTEXT.value)
        ids = {r["chunk_id"] for r in rows}
        check("L1-3 全文检索 colA 只返回 A 系 chunk 且非空", bool(ids) and ids <= A_IDS)

        # 4 全文检索 colB 负控：能召回 B 系
        rows = await ft.handle(COLB, "banana", None, 10, 0.0, SearchMode.FULLTEXT.value)
        ids_b = {r["chunk_id"] for r in rows}
        check("L1-4 负控: 全文检索 colB 能召回 B 系数据", ids_b == B_IDS)

        # 5 RRF 最终候选：hybrid 两路 + RRF 融合，不得超出 colA 的候选集合
        fused = await handler._retrieve_chunk_ids(
            COLA, "apple", SearchMode.HYBRID.value, 10, 2.0, 0.0,
            opts={"rrf_enabled": True, "rerank_enabled": False},
        )
        check("L1-5 RRF 候选非空且全部属于 colA",
              bool(fused) and set(fused) <= A_IDS and len(set(fused)) == len(fused))
    finally:
        chm.get_embeddings = orig_ge


class FakeChain:
    """替代真实 LLM 链：记录收到的 context，返回固定内容；每次生成唯一 run_id。"""

    def __init__(self):
        self.calls = []
        self.run_ids = []

    async def ainvoke(self, inputs, config=None):
        self.calls.append(inputs.get("context", ""))
        rid = f"b2b_fake_{uuid4()}"
        self.run_ids.append(rid)
        return {"content": "FAKE_OK", "id": rid}


def install_patches(handler, fake_chain, rerank_inputs):
    """patch ChatModelHandler（@singleton，chat.py 与测试拿同一实例）实例属性，
    以及 chat_model_handler 模块级的 DataDictionaryService / get_embeddings。
    FakeDictService 固定 search_mode=hybrid；rerank 替身只记录输入不加载模型。"""
    import src.handler.chat_model_handler as chm

    async def fake_init_chain(user_id, is_rag=False):
        return fake_chain

    async def fake_load_opts(dict_service, top_n):
        return {"keep_order": False, "rerank_enabled": True, "rerank_candidates": 10,
                "rerank_model_path": None, "rrf_enabled": True}

    def fake_rerank(query, chunks, top_n, opts):
        rerank_inputs.append([c.uuid for c in chunks])
        return chunks

    class FakeDictService:
        VALUES = {"search_mode": "hybrid", "top_n": "5",
                  "threshold_vector": "2.0", "threshold_fulltext": "0.0"}

        def __init__(self, db):
            self.db = db

        async def get_by_key(self, key):
            v = self.VALUES.get(key)
            return type("_D", (), {"value": v})() if v is not None else None

    class FakeEmbeddings:
        def embed_query(self, text):
            return [0.5] * 1024

    saved = {
        "init_chain": handler.init_chain,
        "load_opts": handler._load_retrieval_options,
        "rerank": handler._rerank_chunks,
        "dds": chm.DataDictionaryService,
        "ge": chm.get_embeddings,
    }
    handler.init_chain = fake_init_chain
    handler._load_retrieval_options = fake_load_opts
    handler._rerank_chunks = fake_rerank
    chm.DataDictionaryService = FakeDictService
    chm.get_embeddings = lambda: FakeEmbeddings()
    return saved


def restore_patches(handler, saved):
    import src.handler.chat_model_handler as chm

    handler.init_chain = saved["init_chain"]
    handler._load_retrieval_options = saved["load_opts"]
    handler._rerank_chunks = saved["rerank"]
    chm.DataDictionaryService = saved["dds"]
    chm.get_embeddings = saved["ge"]


def install_search_recorders():
    """记录两路检索各自收到的 collection_id，同时保留真实 SQL 执行。"""
    from src.handler.search import SearchMode, search_handler_map

    emb = search_handler_map[SearchMode.EMBEDDING]
    ft = search_handler_map[SearchMode.FULLTEXT]
    orig_emb, orig_ft = emb.handle, ft.handle
    emb_calls, ft_calls = [], []

    async def rec_emb(collection_id, query_text, query_embedding, top_n, threshold, mode):
        emb_calls.append(str(collection_id))
        return await orig_emb(collection_id, query_text, query_embedding, top_n, threshold, mode)

    async def rec_ft(collection_id, query_text, query_embedding, top_n, threshold, mode):
        ft_calls.append(str(collection_id))
        return await orig_ft(collection_id, query_text, query_embedding, top_n, threshold, mode)

    emb.handle = rec_emb
    ft.handle = rec_ft
    return emb, ft, orig_emb, orig_ft, emb_calls, ft_calls


def restore_search_recorders(emb, ft, orig_emb, orig_ft):
    emb.handle = orig_emb
    ft.handle = orig_ft


async def run_l2(maker):
    """L2：member 身份直调 handler，验证候选/重排输入/最终 Context/引用全属 colA。"""
    from src.handler.chat_model_handler import ChatModelHandler, CollectionAccessDenied

    handler = ChatModelHandler()
    fake_chain = FakeChain()
    rerank_inputs = []
    saved = install_patches(handler, fake_chain, rerank_inputs)
    emb, ft, orig_emb, orig_ft, emb_calls, ft_calls = install_search_recorders()
    try:
        # ===== 正向：member 请求 colA =====
        async with maker() as db:
            result = await handler.get_rag_response(TEMP_MEMBER, COLA, "apple", db)
        check("L2-1 Handler 正常执行且返回内容", isinstance(result, dict) and result.get("content") == "FAKE_OK")
        check("L2-2 最终 Context 不含 B 系标记且含 A 系内容",
              fake_chain.calls and MARKER not in fake_chain.calls[-1]
              and "apple" in fake_chain.calls[-1])
        check("L2-3 返回 contexts 全部属于 colA（无标记）",
              bool(result.get("contexts")) and all(
                  MARKER not in c and "apple" in c for c in result["contexts"]))
        check("L2-4 Reranker 输入全部属于 colA", rerank_inputs and set(rerank_inputs[-1]) <= A_IDS)
        check("L2-5 向量与全文检索收到同一个 collection_id=colA",
              emb_calls == [str(COLA)] and ft_calls == [str(COLA)])
        fl = result.get("file_info_list") or []
        check("L2-6 引用信息只来源于 colA 的 chunk",
              bool(fl) and {x["file_id"] for x in fl} == {str(FILEA)}
              and {x["chunk_id"] for x in fl} <= {str(c) for c in A_IDS})

        # ===== 负向：member 请求 colB =====
        calls_before = len(fake_chain.calls)
        emb_before, ft_before = len(emb_calls), len(ft_calls)
        rerank_before = len(rerank_inputs)
        raised = False
        reason = None
        try:
            async with maker() as db:
                await handler.get_rag_response(TEMP_MEMBER, COLB, "apple", db)
        except CollectionAccessDenied as e:
            raised = True
            reason = e.reason
        check("L2-7 member 请求 colB 抛 CollectionAccessDenied (reason=no_read_grant)",
              raised and reason == "no_read_grant")
        check("L2-8 拒绝时不执行检索（两路零调用）",
              len(emb_calls) == emb_before and len(ft_calls) == ft_before)
        check("L2-9 拒绝时不执行 Reranker", len(rerank_inputs) == rerank_before)
        check("L2-10 拒绝时不调用 LLM（FakeChain 零新增）", len(fake_chain.calls) == calls_before)

        # ===== Context 防御：直接向 _build_context 注入 [A1, B1] =====
        async with maker() as db:
            ctx_str, chunk_dict, ctx_list = await handler._build_context(
                [A1, B1], db, COLA, message="apple", top_n=2, opts={})
        check("L2-11 _build_context 丢弃跨库 chunk B1",
              set(chunk_dict.keys()) == {str(A1)} and len(ctx_list) == 1)
        check("L2-12 过滤后 Context 含 A 系内容且不含 B 标记",
              "apple" in ctx_str and MARKER not in ctx_str)

        return fake_chain
    finally:
        restore_search_recorders(emb, ft, orig_emb, orig_ft)
        restore_patches(handler, saved)


async def cleanup(maker, fake_chain):
    """级联删除两个假知识库（embedding/chunk/file/collection）与假账号、ai_ext_message。"""
    from src.dao.collection_dao import CollectionDAO

    async with maker() as db:
        await CollectionDAO(db).delete_cascade(str(COLA))
        await CollectionDAO(db).delete_cascade(str(COLB))
        if fake_chain and fake_chain.run_ids:
            await db.execute(delete(AiExtMessage).where(AiExtMessage.run_id.in_(fake_chain.run_ids)))
        await db.execute(delete(User).where(User.id == TEMP_MEMBER))
        await db.commit()


def sync_zero_residue(url: str):
    """同步 psycopg 清理断言：所有测试前缀数据归零。"""
    import psycopg
    parsed = urllib.parse.urlparse(url)
    conn_str = (f"user={parsed.username} password={parsed.password} "
                f"host={parsed.hostname} port={parsed.port} dbname={parsed.path.lstrip('/')}")
    with psycopg.connect(conn_str, autocommit=True) as conn:
        def cnt(sql, *args):
            return conn.execute(sql, args).fetchone()[0]

        check("清理后临时 collection 归零", cnt(
            "SELECT count(*) FROM collection WHERE uuid IN (%s, %s)", COLA, COLB) == 0)
        check("清理后临时 file 归零", cnt(
            "SELECT count(*) FROM file WHERE collection_id IN (%s, %s)", COLA, COLB) == 0)
        check("清理后临时 chunk 归零", cnt(
            "SELECT count(*) FROM chunk WHERE file_id IN (%s, %s)", FILEA, FILEB) == 0)
        check("清理后临时 embedding 归零", cnt(
            "SELECT count(*) FROM embedding WHERE collection_id IN (%s, %s)", COLA, COLB) == 0)
        check("清理后临时授权行归零", cnt(
            "SELECT count(*) FROM user_collection WHERE user_id = %s OR collection_id IN (%s, %s)",
            TEMP_MEMBER, COLA, COLB) == 0)
        check("清理后临时账号归零", cnt(
            'SELECT count(*) FROM "user" WHERE id = %s', TEMP_MEMBER) == 0)
        check("清理后 ai_ext_message 假 run_id 归零", cnt(
            "SELECT count(*) FROM ai_ext_message WHERE run_id LIKE 'b2b_fake_%%'") == 0)


async def run_redirected(maker, url, handler):
    """L1/L2 都在 app 和全局 pg_db 已重定向到 langchat_test 的上下文内执行。"""
    from src.main import app
    async with redirect_app_db(app, maker, url):
        await run_l1(handler)
        return await run_l2(maker)


async def main():
    url = test_db_url()
    engine = create_async_engine(url, pool_pre_ping=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    fake_chain = None
    try:
        await setup(maker)
        from src.handler.chat_model_handler import ChatModelHandler
        handler = ChatModelHandler()
        fake_chain = await run_redirected(maker, url, handler)
    finally:
        try:
            await cleanup(maker, fake_chain)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
    sync_zero_residue(test_db_url())
    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
