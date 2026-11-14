"""名单类数据的通用入库脚本：获奖名单、成员名单、设备台账都走它。

结构是固定的三层，加新数据只是多跑一条命令，不用改代码：

    collection 「名册与台账」        一个独立的索引，和基地文档库分开
      └─ file   一份数据一行          获奖名单 / 成员名单 / 设备台账 …
           └─ chunk 一条记录一块        正文前缀【数据集名】，一条记录一个实体

为什么单独一个索引：证书那 784 行是同一个模板套出来的，彼此向量极近。
混在基地库里会挤爆 top-k —— 问「工作室怎么招新」，返回的五条可能全是获奖记录。
基地评测的 A/B 组量过这个效应：没有表路由时表查询最高只有 7/10。

为什么一条记录一块、不合并：这是名册，一条记录就是一个可核对实体。
合并会让「某个证书号对应哪条记录」失去一一对应。既有的 table.jsonl 也这么切。

支持 .jsonl / .csv / .xlsx：
  .jsonl  有 text 字段就用 text，没有就把所有字段拼起来
  .csv/.xlsx  交给 table_loader，一行一条，正文自带表名和列名

用法：
    python scripts/ingest_roster.py --source ../../评测-基地/work/corpus/certs.jsonl --dataset 获奖名单 --dry-run
    python scripts/ingest_roster.py --source ... --dataset 获奖名单
    python scripts/ingest_roster.py --source ... --dataset 成员名单     # 之后加数据就这一条
"""
import argparse
import contextlib
import io
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

LANGCHAT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LANGCHAT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ingest_base import db_conninfo, embedding_model_path  # noqa: E402
from src.handler.vector.table_loader import SUPPORTED_TABLE_EXT, load_table_documents  # noqa: E402
from src.utils.ts_vector import to_ts_vector  # noqa: E402

DEFAULT_COLLECTION = "名册与台账"


def _join_fields(rec: dict) -> str:
    """没有 text 字段时，把有值的字段拼成一行「字段：值」。"""
    parts = [f"{k}：{v}" for k, v in rec.items() if v not in (None, "", []) and k != "text"]
    return "；".join(parts)


def load_records(source: Path) -> list[tuple[str, dict]]:
    """返回 [(正文, 元数据)]，一条记录一项。"""
    ext = source.suffix.lower()

    if ext == ".jsonl":
        out = []
        for line in source.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            text = (rec.get("text") or _join_fields(rec)).strip()
            if not text:
                continue
            meta = {k: v for k, v in rec.items() if k != "text"}
            out.append((text, meta))
        return out

    if ext in SUPPORTED_TABLE_EXT:
        return [(d.page_content, dict(d.metadata)) for d in load_table_documents(str(source), ext)]

    raise SystemExit(f"不支持的源文件类型：{ext}（只收 .jsonl / .csv / .xlsx）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="数据文件：.jsonl / .csv / .xlsx")
    ap.add_argument("--dataset", required=True, help="数据集名，同时作为 file 行和块前缀")
    ap.add_argument("--collection-name", default=DEFAULT_COLLECTION)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    source = Path(args.source).expanduser().resolve()
    if not source.exists():
        raise SystemExit(f"找不到源文件：{source}")

    records = load_records(source)
    prefix = f"【{args.dataset}】"
    print(f"{source.name}：{len(records)} 条记录，前缀 {prefix}")

    import psycopg

    conn = psycopg.connect(db_conninfo())
    try:
        with conn.cursor() as cur:
            cur.execute("select uuid from collection where name = %s", (args.collection_name,))
            hit = cur.fetchone()
        collection_id = hit[0] if hit else None

        if collection_id:
            with conn.cursor() as cur:
                cur.execute(
                    "select count(*) from file where collection_id = %s and file_name = %s",
                    (collection_id, args.dataset),
                )
                if cur.fetchone()[0]:
                    raise SystemExit(
                        f"「{args.collection_name}」里已经有数据集「{args.dataset}」了。\n"
                        f"要重灌就先在界面上把它删掉，或者换个 --dataset 名字。"
                    )
        print(f"目标集合：{args.collection_name}" + ("（已存在，追加）" if collection_id else "（新建）"))

        model_path = embedding_model_path(conn)
        print(f"向量模型: {model_path}")

        if args.dry_run:
            for text, _ in records[:5]:
                print("  " + prefix + text[:80])
            print(f"  ...共 {len(records)} 条\ndry-run，未写库")
            return

        from langchain_huggingface import HuggingFaceEmbeddings

        embeddings = HuggingFaceEmbeddings(
            model_name=model_path,
            model_kwargs={"device": "cpu", "trust_remote_code": True},
            encode_kwargs={"normalize_embeddings": True, "batch_size": 32},
        )

        file_id = uuid.uuid4()
        now = datetime.now(timezone.utc)
        texts = [prefix + t for t, _ in records]

        with conn.cursor() as cur:
            if not collection_id:
                collection_id = uuid.uuid4()
                cur.execute(
                    "insert into collection(uuid, name, cmetadata, create_time) values (%s,%s,%s,%s)",
                    (collection_id, args.collection_name, json.dumps({"kind": "roster"}), now),
                )
            cur.execute(
                "insert into file(uuid, file_name, file_extension, cmetadata, collection_id, create_time)"
                " values (%s,%s,%s,%s,%s,%s)",
                (file_id, args.dataset, source.suffix.lstrip("."),
                 json.dumps({"source": source.name}, ensure_ascii=False), collection_id, now),
            )

            chunk_ids = []
            for idx, text in enumerate(texts):
                chunk_id = uuid.uuid4()
                cur.execute(
                    'insert into chunk(uuid, file_id, file_name, context, "index", status, create_time)'
                    " values (%s,%s,%s,%s,%s,%s,%s)",
                    (chunk_id, file_id, args.dataset, text, idx, 0, now),
                )
                chunk_ids.append(chunk_id)
            # 整批放在一个事务里，中途不 commit。一旦先提交了 status=0 的 chunk，
            # 后台的向量化调度会看到它们并再嵌一遍，最后每条 chunk 挂两条向量。
            print(f"写入 {len(chunk_ids)} 条 chunk，开始算向量（CPU，需要一点时间）")

            done = 0
            for start in range(0, len(texts), 64):
                vectors = embeddings.embed_documents(texts[start:start + 64])
                for offset, vec in enumerate(vectors):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        ts = to_ts_vector(texts[start + offset])
                    cur.execute(
                        "insert into embedding(uuid, file_id, chunk_id, collection_id, embedding_vector,"
                        " search_vector, cmetadata, create_time)"
                        " values (%s,%s,%s,%s,%s::vector,%s::tsvector,%s,%s)",
                        (
                            uuid.uuid4(), file_id, chunk_ids[start + offset], collection_id,
                            "[" + ",".join(f"{x:.7f}" for x in vec) + "]",
                            ts,
                            json.dumps(records[start + offset][1], ensure_ascii=False),
                            now,
                        ),
                    )
                done += len(vectors)
                print(f"  [{done:4d}/{len(texts)}]")

            cur.execute("update chunk set status = 1 where file_id = %s", (file_id,))
            conn.commit()

        print(f"完成。collection_id = {collection_id}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
