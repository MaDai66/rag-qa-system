"""把评测-基地的语料灌进 langchat 的知识库。

数据源是 评测-基地/work/corpus/ 下已经切好的两份 jsonl：
  docs_rechunk.jsonl  51 份大创/挑战杯文档，按 doc_id 合并到 700 字以内，562 段
  table.jsonl         12 份工作室学习路线，187 行

证书表 certs.jsonl 不在这里灌。784 行模板文本彼此向量极近，会挤爆 top-k，
基地评测里 A/B 组已经证明过：没有表路由时表查询最高只有 7/10。

用法：
    python scripts/ingest_base.py --dry-run     # 只打印计划，不写库
    python scripts/ingest_base.py               # 真写
    python scripts/ingest_base.py --collection-name 另一个名字
"""
import argparse
import contextlib
import io
import json
import sys
import urllib.parse
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

import yaml

LANGCHAT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LANGCHAT_DIR))

from src.utils.ts_vector import to_ts_vector  # noqa: E402

CORPUS_DIR = LANGCHAT_DIR.parent / "评测-基地" / "work" / "corpus"
SOURCES = [("docs_rechunk.jsonl", "docx"), ("table.jsonl", "xlsx")]
EMBEDDINGS_PATH_DEFAULT = "D:/HuggingFace/bge-large-zh-v1.5"


def db_conninfo():
    conf = yaml.safe_load((LANGCHAT_DIR / "conf.yaml").read_text(encoding="utf-8"))
    url = conf["db"]["url"].replace("+asyncpg", "").replace("+psycopg", "")
    p = urllib.parse.urlparse(url)
    return " ".join([
        f"user={p.username}",
        f"password={p.password}",
        f"host={p.hostname}",
        f"port={p.port or 5432}",
        f"dbname={p.path.lstrip('/')}",
    ])


def load_corpus():
    """按 doc_id 归并，保持 jsonl 里的原始顺序。"""
    grouped = OrderedDict()
    for fname, ext in SOURCES:
        path = CORPUS_DIR / fname
        if not path.exists():
            raise SystemExit(f"缺语料文件: {path}")
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            grouped.setdefault(rec["doc_id"], {"ext": ext, "texts": []})["texts"].append(rec["text"])
    return grouped


def file_name_of(doc_id):
    return doc_id.split("/", 1)[1] if "/" in doc_id else doc_id


def embedding_model_path(conn):
    with conn.cursor() as cur:
        cur.execute("select value from data_dictionary where key = 'embeddings_path'")
        row = cur.fetchone()
    return row[0] if row and row[0] else EMBEDDINGS_PATH_DEFAULT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--collection-name", default="创新创业基地")
    args = ap.parse_args()

    grouped = load_corpus()
    total_chunks = sum(len(v["texts"]) for v in grouped.values())
    print(f"文档 {len(grouped)} 份，切块 {total_chunks} 段")

    import psycopg

    conn = psycopg.connect(db_conninfo())
    try:
        with conn.cursor() as cur:
            cur.execute("select uuid, name from collection where name = %s", (args.collection_name,))
            hit = cur.fetchall()
        if hit:
            raise SystemExit(f"collection 「{args.collection_name}」 已存在（{hit[0][0]}），先删掉再灌")

        model_path = embedding_model_path(conn)
        print(f"向量模型: {model_path}")

        if args.dry_run:
            for doc_id, info in grouped.items():
                print(f"  {info['ext']:5s} {len(info['texts']):4d} 段  {doc_id}")
            print("dry-run，未写库")
            return

        from langchain_huggingface import HuggingFaceEmbeddings

        embeddings = HuggingFaceEmbeddings(
            model_name=model_path,
            model_kwargs={"device": "cpu", "trust_remote_code": True},
            encode_kwargs={"normalize_embeddings": True, "batch_size": 32},
        )

        collection_id = uuid.uuid4()
        now = datetime.now(timezone.utc)

        with conn.cursor() as cur:
            cur.execute(
                "insert into collection(uuid, name, cmetadata, create_time) values (%s,%s,%s,%s)",
                (collection_id, args.collection_name, json.dumps({"source": "评测-基地"}), now),
            )

            done = 0
            for doc_id, info in grouped.items():
                file_id = uuid.uuid4()
                cur.execute(
                    "insert into file(uuid, file_name, file_extension, cmetadata, collection_id, create_time)"
                    " values (%s,%s,%s,%s,%s,%s)",
                    (file_id, file_name_of(doc_id), info["ext"], json.dumps({"doc_id": doc_id}), collection_id, now),
                )
                chunk_ids = []
                for idx, text in enumerate(info["texts"]):
                    chunk_id = uuid.uuid4()
                    cur.execute(
                        'insert into chunk(uuid, file_id, file_name, context, "index", status, create_time)'
                        " values (%s,%s,%s,%s,%s,%s,%s)",
                        (chunk_id, file_id, file_name_of(doc_id), text, idx, 0, now),
                    )
                    chunk_ids.append(chunk_id)

                batch = embeddings.embed_documents(info["texts"])
                for idx, (chunk_id, vector) in enumerate(zip(chunk_ids, batch)):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        ts = to_ts_vector(info["texts"][idx])
                    cur.execute(
                        "insert into embedding(uuid, file_id, chunk_id, collection_id, embedding_vector,"
                        " search_vector, cmetadata, create_time)"
                        " values (%s,%s,%s,%s,%s::vector,%s::tsvector,%s,%s)",
                        (
                            uuid.uuid4(), file_id, chunk_id, collection_id,
                            "[" + ",".join(f"{x:.7f}" for x in vector) + "]",
                            ts, json.dumps({"doc_id": doc_id, "index": idx}), now,
                        ),
                    )
                cur.execute("update chunk set status = 1 where file_id = %s", (file_id,))
                conn.commit()

                done += len(chunk_ids)
                print(f"  [{done:4d}/{total_chunks}] {file_name_of(doc_id)}  {len(chunk_ids)} 段")

        print(f"完成。collection_id = {collection_id}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
