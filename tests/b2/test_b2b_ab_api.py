# -*- coding: utf-8 -*-
"""B2-B A/B 双库隔离测试（L3 HTTP API 全链路 + 授权撤销即时生效）。

数据设计同 test_b2b_ab_isolation.py：colA/colB 两个假知识库，B 系正文含唯一假标记
B2B_SECRET_MARKER_9f3a；假 member 只授权 colA。

L3 HTTP 全链路（httpx2 + ASGITransport，patch 掉 LLM 链/reranker/embedding，不联网）：
- member: chat colA 200 / colB 403 / 不存在 403；chunk A1 200 / B1 403 / 不存在 403 / 非法格式 403。
- admin: chat colA、colB 均 200，不存在 403；chunk A1、B1 均 200，不存在 403。
- 未登录: chat 401 / chunk 401。
- 拒绝文案统一为「无权访问该知识库」，member 对 B 库的 403 响应不含任何 B 系正文。
授权撤销即时生效：同一 JWT，撤销 colA 授权后 member 再请求 colA 立即 403，
且没有新增 LLM / Reranker 调用（权限来自实时数据库授权，不是登录时缓存）。

真实 admin 只用于发 token 与撤销授权（只读其 id，不打印任何字段值）。
输出只有 [PASS]/[FAIL] + 状态码，绝不打印 chunk 正文、token、口令。

运行：PYTHONIOENCODING=utf-8 .venv/python.exe tests/b2/test_b2b_ab_api.py 2>&1 | grep -v "db url"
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

from src.config.loader import load_yaml_config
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
DENIED_MSG = "无权访问该知识库"

results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup(maker):
    """建虚拟数据 + 假 member 只授权 colA；取真实 admin id（只做布尔/鉴权用）。"""
    now = datetime.now(timezone.utc)
    async with maker() as db:
        admin_id = (await db.execute(
            select(User.id).where(User.role == "admin")
        )).scalar_one_or_none()
        assert admin_id is not None, "库中无 admin 账号"

        db.add_all([
            User(id=TEMP_MEMBER, name="b2b隔离测试会员", username=TEMP_MEMBER,
                 password_hash="b2b_fake_hash", role="member", status=1),
            Collection(uuid=COLA, name="b2b隔离测试库A", create_time=now),
            Collection(uuid=COLB, name="b2b隔离测试库B", create_time=now),
            File(uuid=FILEA, file_name="b2b测试文件A.txt", file_extension="txt",
                 cmetadata={}, collection_id=COLA, create_time=now),
            File(uuid=FILEB, file_name="b2b测试文件B.txt", file_extension="txt",
                 cmetadata={}, collection_id=COLB, create_time=now),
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
        db.add(UserCollection(user_id=TEMP_MEMBER, collection_id=COLA, permission="read"))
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

    return admin_id


class FakeChain:
    """替代真实 LLM 链：记录收到的 context；每次生成唯一 run_id。"""

    def __init__(self):
        self.calls = []
        self.run_ids = []

    async def ainvoke(self, inputs, config=None):
        self.calls.append(inputs.get("context", ""))
        rid = f"b2b_fake_{uuid4()}"
        self.run_ids.append(rid)
        return {"content": "FAKE_OK", "id": rid}


def install_patches(handler, fake_chain, rerank_inputs):
    """patch 单例 ChatModelHandler 实例 + chat_model_handler 模块级依赖。"""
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


async def run_api(admin_id):
    import httpx2
    import src.core.auth_config as auth_config
    from src.handler.chat_model_handler import ChatModelHandler
    from src.core.security import create_token
    from src.main import app  # noqa: F401 导入即建 engine（不连库）；db url 日志由运行方过滤

    fake_chain = FakeChain()
    rerank_inputs = []
    handler = ChatModelHandler()
    saved = install_patches(handler, fake_chain, rerank_inputs)
    try:
        member_h = {"Authorization": f"Bearer {create_token(TEMP_MEMBER, 'b2b_test', 'member')}"}
        admin_h = {"Authorization": f"Bearer {create_token(admin_id, 'b2b_test', 'admin')}"}
        ghost_col = str(uuid4())

        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:

            # ===== member 正向：chat colA =====
            r = await client.post("/api/v1/chat/",
                                  json={"message": "apple", "collection_id": str(COLA)},
                                  headers=member_h)
            data = r.json().get("data") or {}
            check(f"M1 member chat colA 200 (实际 {r.status_code})",
                  r.status_code == 200 and data.get("content") == "FAKE_OK")
            check("M2 member 响应 contexts 全属 colA 且不含 B 标记",
                  bool(data.get("contexts")) and all(
                      MARKER not in c and "apple" in c for c in data["contexts"]))
            fl = data.get("file_info_list") or []
            check("M3 member 引用只含 colA 的文件与 chunk",
                  bool(fl) and {x["file_id"] for x in fl} == {str(FILEA)})
            check("M4 member 响应整体不含 B 标记", MARKER not in r.text)

            # ===== member 负向：chat colB / 不存在 =====
            r = await client.post("/api/v1/chat/",
                                  json={"message": "apple", "collection_id": str(COLB)},
                                  headers=member_h)
            check(f"M5 member chat colB 403 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)
            check("M6 member colB 拒绝响应不含 B 标记正文", MARKER not in r.text)

            r = await client.post("/api/v1/chat/",
                                  json={"message": "apple", "collection_id": ghost_col},
                                  headers=member_h)
            check(f"M7 member chat 不存在的库 403 且文案一致 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)

            # ===== member 引用接口 =====
            r = await client.get(f"/api/v1/chunks/chunk/{A1}", headers=member_h)
            data = r.json().get("data") or {}
            check(f"M8 member 读 colA 的 chunk 200 (实际 {r.status_code})",
                  r.status_code == 200 and data.get("uuid") == str(A1))
            r = await client.get(f"/api/v1/chunks/chunk/{B1}", headers=member_h)
            check(f"M9 member 读 colB 的 chunk 403 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)
            r = await client.get(f"/api/v1/chunks/chunk/{ghost_col}", headers=member_h)
            check(f"M10 member 读不存在的 chunk 403 且文案一致 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)
            r = await client.get("/api/v1/chunks/chunk/not-a-uuid", headers=member_h)
            check(f"M11 member 读非法格式 chunk uuid 403 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)

            # ===== admin 全局访问 =====
            r = await client.post("/api/v1/chat/",
                                  json={"message": "apple", "collection_id": str(COLA)},
                                  headers=admin_h)
            check(f"A1 admin chat colA 200 (实际 {r.status_code})", r.status_code == 200)
            r = await client.post("/api/v1/chat/",
                                  json={"message": "banana", "collection_id": str(COLB)},
                                  headers=admin_h)
            data = r.json().get("data") or {}
            check(f"A2 admin chat colB 200 且可读到 B 内容 (实际 {r.status_code})",
                  r.status_code == 200 and bool(data.get("contexts"))
                  and any(MARKER in c for c in data["contexts"]))
            r = await client.post("/api/v1/chat/",
                                  json={"message": "apple", "collection_id": ghost_col},
                                  headers=admin_h)
            check(f"A3 admin chat 不存在的库 403 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)
            r = await client.get(f"/api/v1/chunks/chunk/{A1}", headers=admin_h)
            check(f"A4 admin 读 colA 的 chunk 200 (实际 {r.status_code})", r.status_code == 200)
            r = await client.get(f"/api/v1/chunks/chunk/{B1}", headers=admin_h)
            check(f"A5 admin 读 colB 的 chunk 200 (实际 {r.status_code})", r.status_code == 200)
            r = await client.get(f"/api/v1/chunks/chunk/{ghost_col}", headers=admin_h)
            check(f"A6 admin 读不存在的 chunk 403 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)

            # ===== 未登录 =====
            r = await client.post("/api/v1/chat/",
                                  json={"message": "apple", "collection_id": str(COLA)})
            check(f"U1 未登录 chat 401 (实际 {r.status_code})", r.status_code == 401)
            r = await client.get(f"/api/v1/chunks/chunk/{A1}")
            check(f"U2 未登录读 chunk 401 (实际 {r.status_code})", r.status_code == 401)

            # ===== 授权撤销即时生效 =====
            calls_before = len(fake_chain.calls)
            rerank_before = len(rerank_inputs)

            r = await client.delete("/api/v1/grants/",
                                    params={"user_id": TEMP_MEMBER, "collection_id": str(COLA)},
                                    headers=admin_h)
            check(f"R1 admin 撤销授权 200 且 revoked=True (实际 {r.status_code})",
                  r.status_code == 200 and (r.json().get("data") or {}).get("revoked") is True)

            r = await client.post("/api/v1/chat/",
                                  json={"message": "apple", "collection_id": str(COLA)},
                                  headers=member_h)
            check(f"R2 同一 JWT 撤销后 member chat colA 立即 403 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)
            check("R3 撤销后的拒绝没有新增 LLM 调用", len(fake_chain.calls) == calls_before)
            check("R4 撤销后的拒绝没有新增 Reranker 调用", len(rerank_inputs) == rerank_before)
            r = await client.get(f"/api/v1/chunks/chunk/{A1}", headers=member_h)
            check(f"R5 撤销后 member 读 colA 的 chunk 403 (实际 {r.status_code})",
                  r.status_code == 403 and r.json().get("message") == DENIED_MSG)

            return fake_chain
    finally:
        restore_patches(handler, saved)


async def cleanup(maker, fake_chain):
    from src.dao.collection_dao import CollectionDAO

    async with maker() as db:
        await CollectionDAO(db).delete_cascade(str(COLA))
        await CollectionDAO(db).delete_cascade(str(COLB))
        if fake_chain and fake_chain.run_ids:
            await db.execute(delete(AiExtMessage).where(AiExtMessage.run_id.in_(fake_chain.run_ids)))
        await db.execute(delete(User).where(User.id == TEMP_MEMBER))
        await db.commit()


def sync_zero_residue(url: str):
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


async def main():
    conf = load_yaml_config(str(LANGCHAT / "conf.yaml"))
    url = conf["db"]["url"]  # 含口令，绝不打印
    engine = create_async_engine(url, pool_pre_ping=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    fake_chain = None
    try:
        # auth_secret 从 data_dictionary 读入模块缓存（与 init_secret 路径一致），值绝不打印
        import src.core.auth_config as auth_config
        from src.services.data_dictionary_service import DataDictionaryService

        async with maker() as db:
            record = await DataDictionaryService(db).get_by_key(auth_config.AUTH_SECRET_KEY)
            assert record is not None and record.value, "data_dictionary 无 auth_secret"
            auth_config._secret = record.value.encode("utf-8")

        admin_id = await setup(maker)
        fake_chain = await run_api(admin_id)
    finally:
        try:
            await cleanup(maker, fake_chain)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
    conf = load_yaml_config(str(LANGCHAT / "conf.yaml"))
    sync_zero_residue(conf["db"]["url"])
    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
