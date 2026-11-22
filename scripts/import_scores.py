# -*- coding: utf-8 -*-
"""综合测评成绩导入脚本（第五阶段）。

数据源： rag训练知识库/processed/comprehensive_scores/v1/scores.jsonl（第二阶段清洗产物）
规则：
  - 排除软件24级 (3) 非正式版本
  - 排除 review_status != 'ok' 的非学生行
  - 缺失值 -> NULL，不补 0；原始名次原样进 rank_raw
  - 幂等：正式记录走 uk_score_records_official 唯一索引，ON CONFLICT DO NOTHING
  - 不打印姓名 / 学号 / 成绩

用法：
    python scripts/import_scores.py --dry-run     # 只预演，不写库
    python scripts/import_scores.py               # 正式导入
"""
import argparse
import hashlib
import io
import json
import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
LANGCHAT = os.path.dirname(HERE)
PROJECT = os.path.dirname(LANGCHAT)
V1 = os.path.join(PROJECT, "rag训练知识库", "processed", "comprehensive_scores", "v1")

sys.path.insert(0, LANGCHAT)
sys.path.insert(0, HERE)


def db_conninfo():
    """导入使用 postgres 管理账号：连接串必须来自 LANGCHAT_IMPORT_DATABASE_URL。

    应用运行账号（conf.yaml 中的 langchat_app）没有 score_* 表的写权限，
    所以这里不回退到 conf.yaml；变量缺失时直接报错。
    """
    import urllib.parse
    url = os.getenv("LANGCHAT_IMPORT_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit(
            "缺少 LANGCHAT_IMPORT_DATABASE_URL（postgres 管理账号连接串）。"
            "导入不使用 conf.yaml，避免误用应用账号 langchat_app。")
    url = url.replace("+asyncpg", "").replace("+psycopg", "")
    p = urllib.parse.urlparse(url)
    return " ".join([
        f"user={p.username}",
        f"password={p.password}",
        f"host={p.hostname}",
        f"port={p.port or 5432}",
        f"dbname={p.path.lstrip('/')}",
    ])

BATCH_CODE = "20261115-01"

SEM_MAP = {
    "2024-2025学年第一学期": ("2024-2025-1", "2024-2025学年第一学期", "2024-2025", 1),
    "2024-2025学年第二学期": ("2024-2025-2", "2024-2025学年第二学期", "2024-2025", 2),
    "2025-2026学年第一学期": ("2025-2026-1", "2025-2026学年第一学期", "2025-2026", 1),
    "2025-2026学年第二学期": ("2025-2026-2", "2025-2026学年第二学期", "2025-2026", 2),
}

# jsonl 中文键 -> DB 列
COLMAP = {
    "名次": "rank_raw",
    "班级": "class_name_snapshot",
    "德育考核基础分": "de_base",
    "德育奖励加分": "de_bonus",
    "德育处理减分": "de_penalty",
    "德育合计": "de_total",
    "德育20%折合积分": "de_weighted",
    "本学期平均学分绩点": "gpa",
    "智育折合百分制分数": "gpa_100",
    "智育65%折合积分": "zhi_weighted",
    "体育基础分": "ti_base",
    "体育5%折合积分": "ti_weighted",
    "劳动基础分": "lao_base",
    "劳动5%折合积分": "lao_weighted",
    "美育基础分": "mei_base",
    "美育5%折合积分": "mei_weighted",
    "附加分": "extra",
    "综合测评总分": "total_score",
    "补考科数": "makeup_count",
    "奖学金等级": "scholarship",
    "上学期平均学分绩点": "prev_gpa",
    "本学期较上学期增加绩点": "gpa_delta",
    "是否获得学业进步奖学金": "progress_scholarship",
    "入伍复学年月": "enlist_date",
    "备注": "remark",
}


def load_formal():
    """返回 (正式记录列表, 统计字典)。"""
    all_recs = [json.loads(l) for l in io.open(os.path.join(V1, "scores.jsonl"), encoding="utf-8")]
    st = dict(total=len(all_recs))
    no_formal = [r for r in all_recs if "(3)" not in r["source_file"]]
    st["excluded_version"] = len(all_recs) - len(no_formal)
    formal = [r for r in no_formal if r.get("review_status") == "ok"]
    st["excluded_nonstudent"] = len(no_formal) - len(formal)
    st["formal"] = len(formal)
    st["files"] = len({r["source_file"] for r in formal})
    st["excluded_files"] = len({r["source_file"] for r in all_recs}) - st["files"]
    st["students"] = len({r["学号"] for r in formal})
    st["semesters"] = Counter(r["semester"] for r in formal)
    dup = defaultdict(int)
    for r in formal:
        dup[(r["学号"], r["semester"])] += 1
    st["dup_student_sem"] = sum(1 for v in dup.values() if v > 1)
    st["major_grade"] = Counter((r["major"], r["grade"]) for r in formal)
    st["null_gpa"] = sum(1 for r in formal if r.get("本学期平均学分绩点") is None)
    st["null_rank"] = sum(1 for r in formal if r.get("名次") is None)
    st["software24_versions"] = Counter(
        r["source_version"] for r in all_recs if "软件24级" in r["source_file"])
    return formal, st


def manifest_hash():
    p = os.path.join(V1, "manifest.json")
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def db_state(conn):
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM score_records")
            return cur.fetchone()[0]
    except Exception:
        return None  # 表不存在


def do_dry_run(conn):
    formal, st = load_formal()
    print("=== Dry Run ===")
    print(f"正式文件: {st['files']}  排除文件: {st['excluded_files']}")
    print(f"清洗总记录: {st['total']}")
    print(f"排除非正式版本(3): {st['excluded_version']}")
    print(f"排除非学生行: {st['excluded_nonstudent']}")
    print(f"正式成绩记录: {st['formal']}")
    print(f"学生去重: {st['students']}")
    print(f"学期数: {len(st['semesters'])}")
    for k, v in sorted(st["semesters"].items()):
        print(f"  {k}: {v}")
    print(f"同学生同学期多条: {st['dup_student_sem']}")
    print(f"GPA 为空: {st['null_gpa']}   原始名次为空: {st['null_rank']}")
    print("软件24 版本分布:", dict(st["software24_versions"]))
    print("专业×年级前 8:", [(k, v) for k, v in st["major_grade"].most_common(8)])
    print("manifest 哈希:", manifest_hash()[:16], "…")
    existing = db_state(conn)
    print("数据库中已有成绩记录:", "表不存在" if existing is None else existing)
    expect = dict(files=33, excluded_files=1, formal=4881, excluded_version=163,
                  excluded_nonstudent=5, dup_student_sem=0)
    ok = (st["files"] == expect["files"] and st["excluded_files"] == expect["excluded_files"]
          and st["formal"] == expect["formal"] and st["excluded_version"] == expect["excluded_version"]
          and st["excluded_nonstudent"] == expect["excluded_nonstudent"]
          and st["dup_student_sem"] == expect["dup_student_sem"])
    print("\n预期核对:", "全部吻合" if ok else "!!! 不吻合，停止 !!!")
    if not ok:
        print("期望:", expect)
        print("实际:", {k: st[k] for k in expect})
    return ok


def do_import(conn):
    formal, st = load_formal()
    with conn.cursor() as cur:
        cur.execute("SELECT id, status FROM score_import_batches WHERE batch_code = %s", (BATCH_CODE,))
        row = cur.fetchone()
        if row and row[1] == "success":
            print(f"批次 {BATCH_CODE} 已成功导入过，跳过")
            return 0
    mhash = manifest_hash()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO score_import_batches(batch_code, source_manifest_hash, "
                "source_record_count, status, created_by) VALUES (%s,%s,%s,'running',%s) "
                "ON CONFLICT (batch_code) DO UPDATE SET status='running' RETURNING id",
                (BATCH_CODE, mhash, st["total"], "import_scores.py"))
            batch_id = cur.fetchone()[0]

            # 学期
            sem_ids = {}
            for name, (code, sname, ay, num) in SEM_MAP.items():
                cur.execute(
                    "INSERT INTO score_semesters(semester_code, semester_name, academic_year, "
                    "semester_number) VALUES (%s,%s,%s,%s) "
                    "ON CONFLICT (semester_code) DO UPDATE SET semester_name=EXCLUDED.semester_name "
                    "RETURNING id",
                    (code, sname, ay, num))
                sem_ids[name] = cur.fetchone()[0]

            # 学生主档：取最新学期的姓名/专业/班级
            latest = {}
            for r in sorted(formal, key=lambda x: x["semester"]):
                latest[r["学号"]] = r
            for sid, r in latest.items():
                cur.execute(
                    "INSERT INTO score_students(student_id, student_name, major, grade, class_name) "
                    "VALUES (%s,%s,%s,%s,%s) "
                    "ON CONFLICT (student_id) DO UPDATE SET "
                    "student_name=EXCLUDED.student_name, major=EXCLUDED.major, "
                    "grade=EXCLUDED.grade, class_name=EXCLUDED.class_name, updated_at=now()",
                    (str(sid), r["姓名"], r["major"], r["grade"], r.get("班级")))

            # 成绩记录
            inserted = 0
            cols = list(COLMAP.values())
            for r in formal:
                vals = [r.get(k) if k in ("名次", "班级") else r.get(k) for k in COLMAP]
                vals = []
                for k in COLMAP:
                    v = r.get(k)
                    vals.append(v)
                cur.execute(
                    f"INSERT INTO score_records(student_id, semester_id, source_version, version_status, "
                    f"{', '.join(cols)}, major_snapshot, grade_snapshot, "
                    f"source_file, source_sheet, source_row, source_sha256, import_batch_id) "
                    f"VALUES (%s,%s,'default','approved',"
                    f"{', '.join(['%s'] * len(cols))}, %s, %s, %s, %s, %s, %s, %s) "
                    f"ON CONFLICT DO NOTHING",
                    [str(r["学号"]), sem_ids[r["semester"]]] + vals
                    + [r["major"], r["grade"], r["source_file"], r["source_sheet"],
                       r["source_row"], r["source_sha256"], batch_id])
                inserted += cur.rowcount

            cur.execute(
                "UPDATE score_import_batches SET imported_record_count=%s, status='success' WHERE id=%s",
                (inserted, batch_id))
        conn.commit()
    except Exception:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("UPDATE score_import_batches SET status='failed' WHERE batch_code=%s", (BATCH_CODE,))
        conn.commit()
        raise
    print(f"导入完成：本批次写入 {inserted} 条（预期 {st['formal']}）")
    return inserted


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    import psycopg
    conn = psycopg.connect(db_conninfo())
    try:
        if args.dry_run:
            ok = do_dry_run(conn)
            return 0 if ok else 2
        return 0 if do_import(conn) else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
