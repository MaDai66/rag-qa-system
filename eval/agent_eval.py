"""从仓库根运行 python eval/agent_eval.py --tag v1 [--cases A02 A07 A09]。"""
import argparse
import asyncio
import inspect
import json
import logging
import os
import re
import secrets
import sys
import time
from datetime import datetime
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agent_cases import CASES, KB, grade
from agent_sandbox import CONFIG, sandbox, seed

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
logging.disable(logging.CRITICAL)

from src.main import app
from src.core import auth_config
from src.core.security import create_token
from src.core.score_algo_guard import verify_score_algo
from src.handler.agent.handler import AgentHandler, logger as agent_logger
from src.handler.chat_model_handler import ChatModelHandler
from src.handler.search import SearchUnavailable
from src.handler.user_history_manager import UserHistoryManager
from src.services.data_dictionary_service import DataDictionaryService
from tests.db_isolation import redirect_app_db
from tests.db_config import test_db_url


def observe(tool, aliases, row):
    original = tool.coroutine

    @wraps(original)
    async def capture(*args, **kwargs):
        bound = inspect.signature(original).bind(*args, **kwargs)
        bound.apply_defaults()
        event = dict(tool=tool.name, args=bound.arguments)
        if tool.name == KB:
            event["libraries"] = [aliases.get(k, "?") for k in kwargs.get("collection_aliases", [])]
        row["calls"].append(event)
        return await original(*args, **kwargs)

    tool.coroutine = capture


async def ask(client, case, i, uid, labels):
    spec = CASES[case]
    question = spec["turns"][i]["question"]
    row = dict(case=case, turn=i+1, question=question, calls=[], injected=[], searched=[])
    original_build = AgentHandler._build_tools
    handler = ChatModelHandler()
    original_retrieve = handler._retrieve_chunk_ids

    def build(ctx):
        aliases = {v["alias"]: labels[v["uuid"]] for v in ctx.authorized_collections}
        row["visible"] = list(aliases.values())
        tools = original_build(ctx)
        for tool in tools:
            observe(tool, aliases, row)
        return tools

    async def retrieve(collection_id, *args, **kwargs):
        label = labels[str(collection_id)]
        row["searched"].append(label)
        if label in spec.get("fail", []):
            row["injected"].append(label)
            raise SearchUnavailable(["embedding", "fulltext"])
        return await original_retrieve(collection_id, *args, **kwargs)

    headers = {"Authorization": "Bearer " + create_token(uid, "评测"+case, "member")}
    payload = {"message": question}
    def report_error(*args, **kwargs):
        # 仅记录异常类型与 HTTP 状态，避免打印密钥、请求正文或连接串。
        exc = sys.exception()
        print("Agent 异常", type(exc).__name__, getattr(exc, "status_code", ""),
              type(exc.__cause__).__name__, flush=True)

    with patch.object(AgentHandler, "_build_tools", staticmethod(build)), \
            patch.object(agent_logger, "exception", report_error), \
            patch.object(handler, "_retrieve_chunk_ids", retrieve):
        start = time.perf_counter()
        response = await asyncio.wait_for(client.post("/api/v1/agent/chat", headers=headers,
                                                      json=payload), 150)
        row["elapsed_s"] = round(time.perf_counter() - start, 3)
    if response.status_code != 200:
        raise RuntimeError(f"{case} HTTP {response.status_code}，评测中断")
    data = response.json()["data"]
    history = await UserHistoryManager().get_user_history_messages(uid)
    row.update(answer=data["content"], trace=data["tool_trace"],
               sources=[labels[s["collection_id"]] for s in data["file_info_list"]],
               score_sources=data["score_sources"],
               history_match=(len(history) == 2*(i+1) and history[-2].content == question
                              and history[-1].content == data["content"]))
    row["checks"] = grade(case, i, row)
    return row


async def evaluate(url, cases, key, output):
    get_config = DataDictionaryService.get_by_key

    async def config(self, name):
        if name == "deepseek_api_key":
            return SimpleNamespace(value=key)
        return await get_config(self, name)

    model_path = os.environ.get("EMBEDDING_MODEL_PATH", "D:/HuggingFace/bge-large-zh-v1.5")
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    auth_config._secret = secrets.token_bytes(32)
    result = dict(started=datetime.now().astimezone().isoformat(), model="deepseek-chat",
                  embedding=Path(model_path).name, config=CONFIG, rows=[])
    try:
        async with redirect_app_db(app, maker, url), maker() as db:
            if not (await verify_score_algo(db))["ok"]:
                raise RuntimeError("算法版本不一致，已停止")
            users, labels = await seed(db, cases, model_path)
            for uid in users.values():
                granted = await AgentHandler()._load_catalog(db, uid)
                if {v["uuid"] for v in granted} != set(labels):
                    raise RuntimeError("合成账号授权目录异常")
            print("空库、合成数据、算法和向量模型就绪", flush=True)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://testserver") as client:
                with patch.object(DataDictionaryService, "get_by_key", config):
                    for case, spec in cases.items():
                        for i in range(len(spec["turns"])):
                            row = await ask(client, case, i, users[case], labels)
                            result["rows"].append(row)
                            output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
                            failed = [k for k, v in row["checks"].items() if not v]
                            print(case, i+1, row["elapsed_s"], failed or "PASS", flush=True)
    finally:
        await UserHistoryManager().aclose_all()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", choices=list(CASES), nargs="+", default=list(CASES))
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.tag):
        parser.error("请使用字母、数字、短横或下划线")
    path = ROOT / "eval" / "results" / f"agent_{args.tag}.json"
    if path.exists():
        parser.error("同名结果已存在，请更换 tag")
    key = os.getenv("DEEPSEEK_API_KEY") or dotenv_values(ROOT.parent / ".env").get("DEEPSEEK_API_KEY")
    if not key:
        parser.error("缺少 DEEPSEEK_API_KEY")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    with sandbox() as target, patch.dict(os.environ, LANGCHAT_TEST_DATABASE_URL=target):
        selected = {c: CASES[c] for c in args.cases}
        asyncio.run(evaluate(test_db_url(), selected, key, path))
