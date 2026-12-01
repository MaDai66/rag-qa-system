# -*- coding: utf-8 -*-
"""第一批修复的针对性测试：DAO 异常传播、全局异常状态码、调度器容错。

不连接数据库：DAO 使用内存替身，FastAPI 应用只注册异常处理器和测试路由。
可以 pytest 收集，也可以直接 python tests/test_error_handling.py 运行。
"""
import asyncio
import logging
import sys
from io import StringIO
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[1]
if str(LANGCHAT) not in sys.path:
    sys.path.insert(0, str(LANGCHAT))

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

import src.job.scheduler_setup as scheduler_setup  # noqa: E402
from src.core.api_contract import APIContract  # noqa: E402
from src.core.exception_handler import register_exception_handlers  # noqa: E402
from src.dao.chunk_dao import ChunkDAO  # noqa: E402
from src.dao.file_dao import FileDAO  # noqa: E402
from src.services.chunk_service import ChunkService  # noqa: E402


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def keys(self):
        return ["uuid", "context"]

    def fetchall(self):
        return self._rows


class FakeDB:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.rollbacks = 0

    async def execute(self, *args, **kwargs):
        if self.exc is not None:
            raise self.exc
        return self.result

    async def rollback(self):
        self.rollbacks += 1


# ---------- DAO ----------


def test_file_dao_returns_rows():
    async def run():
        dao = FileDAO(FakeDB(FakeResult([("u1", "ctx")])))
        rows = await dao.query_files(None)
        assert rows == [{"uuid": "u1", "context": "ctx"}]

    asyncio.run(run())


def test_file_dao_empty_result():
    async def run():
        dao = FileDAO(FakeDB(FakeResult([])))
        assert await dao.query_files(None) == []

    asyncio.run(run())


def test_file_dao_propagates_db_error():
    async def run():
        db = FakeDB(exc=SQLAlchemyError("boom"))
        dao = FileDAO(db)
        try:
            await dao.query_files(None)
            assert False, "应当抛出 SQLAlchemyError"
        except SQLAlchemyError:
            pass
        assert db.rollbacks == 1

    asyncio.run(run())


def test_chunk_dao_empty_result():
    async def run():
        dao = ChunkDAO(FakeDB(FakeResult([])))
        assert await dao.query_embedding_chunks() == []

    asyncio.run(run())


def test_chunk_dao_propagates_db_error():
    async def run():
        db = FakeDB(exc=SQLAlchemyError("boom"))
        dao = ChunkDAO(db)
        try:
            await dao.query_embedding_chunks()
            assert False, "应当抛出 SQLAlchemyError"
        except SQLAlchemyError:
            pass
        assert db.rollbacks == 1

    asyncio.run(run())


# ---------- 调度器 ----------


def test_scheduler_survives_single_failure():
    async def run():
        class FakeSession:
            pass

        async def fake_get_db():
            yield FakeSession()

        orig_get_db = scheduler_setup.get_db
        orig_query = ChunkService.query_embedding_chunks

        async def boom(self):
            raise SQLAlchemyError("down")

        scheduler_setup.get_db = fake_get_db
        ChunkService.query_embedding_chunks = boom
        try:
            # 单次失败不抛出，循环可以继续下一轮
            assert await scheduler_setup.do_embedding_chunks() == []
            assert await scheduler_setup.do_embedding_chunks() == []
        finally:
            scheduler_setup.get_db = orig_get_db
            ChunkService.query_embedding_chunks = orig_query

    asyncio.run(run())


# ---------- 全局异常 ----------


def _app():
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/raise")
    async def raise_():
        raise RuntimeError("boom")

    @app.get("/db")
    async def db_error():
        raise SQLAlchemyError("db down")

    @app.get("/http")
    async def http_error():
        raise HTTPException(status_code=403, detail="无权访问")

    @app.get("/biz")
    async def biz_error():
        return APIContract.error(400, "参数错误")

    return app


def test_unhandled_exception_returns_500():
    client = TestClient(_app(), raise_server_exceptions=False)
    resp = client.get("/raise")
    body = resp.json()
    assert resp.status_code == 500
    assert body["status"] == "error"
    assert body["code"] == 500
    assert "unexpected" in body["message"].lower()


def test_sqlalchemy_exception_returns_500():
    client = TestClient(_app(), raise_server_exceptions=False)
    resp = client.get("/db")
    body = resp.json()
    assert resp.status_code == 500
    assert body["status"] == "error"
    assert body["code"] == 500
    assert "database" in body["message"].lower()


def test_error_log_omits_exception_payload_and_path_parameters():
    app = _app()

    @app.get("/records/{record_id}")
    async def read_record(record_id: str):
        raise SQLAlchemyError("synthetic-private-parameter")

    stream = StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("src.core.exception_handler")
    logger.addHandler(handler)
    try:
        response = TestClient(app, raise_server_exceptions=False).get(
            "/records/synthetic-private-id"
        )
    finally:
        logger.removeHandler(handler)
        handler.close()

    assert response.status_code == 500
    assert "synthetic-private" not in response.text
    assert "GET /records/{record_id} error=SQLAlchemyError" in stream.getvalue()
    assert "synthetic-private" not in stream.getvalue()


def test_http_exception_keeps_status():
    client = TestClient(_app(), raise_server_exceptions=False)
    resp = client.get("/http")
    body = resp.json()
    assert resp.status_code == 403
    assert body["code"] == 403
    assert body["message"] == "无权访问"


def test_business_error_envelope_unchanged():
    client = TestClient(_app(), raise_server_exceptions=False)
    resp = client.get("/biz")
    body = resp.json()
    assert resp.status_code == 200
    assert body == {"status": "error", "code": 400, "message": "参数错误"}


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
