"""在一次性 pgvector 容器中构造评测数据。源容器仅读取测试库结构与算法登记表。"""
import os
import secrets
import subprocess
import time
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import text


def docker(*args, data=None, env=None):
    return subprocess.run(["docker", *args], input=data, stdout=subprocess.PIPE,
                          check=True, env=env, timeout=60).stdout


@contextmanager
def sandbox():
    src = os.getenv("AGENT_SCHEMA_CONTAINER", "pg")
    dump = ["exec", src, "pg_dump", "-U", "postgres", "-d", "langchat_test",
            "--no-owner", "--no-privileges"]
    schema = docker(*dump, "--schema-only")
    registry = docker(*dump, "--data-only", "-t", "public.score_algo_versions",
                      "-t", "public.score_algo_specs", "-t", "public.score_algo_digest_registry")
    password = secrets.token_hex(24)
    cid = docker("run", "--pull=never", "--rm", "-d", "-p", "127.0.0.1::5432",
                 "--name", "langchat-eval-" + uuid4().hex[:10],
                 "-e", "POSTGRES_DB=langchat_test", "-e", "POSTGRES_PASSWORD",
                 "pgvector/pgvector:pg17", env=dict(os.environ, POSTGRES_PASSWORD=password)).decode().strip()
    try:
        for _ in range(60):
            try:
                docker("exec", cid, "pg_isready", "-h", "127.0.0.1", "-U", "postgres",
                       "-d", "langchat_test")
                break
            except subprocess.CalledProcessError:
                time.sleep(0.5)
        else:
            raise RuntimeError("临时数据库未就绪")
        docker("exec", "-i", cid, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U",
               "postgres", "-d", "langchat_test", data=schema + b"\n" + registry)
        port = int(docker("port", cid, "5432/tcp").decode().strip().split(":")[-1])
        if port == 5432:
            raise RuntimeError("拒绝使用默认数据库端口")
        yield f"postgresql+asyncpg://postgres:{password}@127.0.0.1:{port}/langchat_test"
    finally:
        docker("stop", "-t", "3", cid)


DOCS = {
    "通知": ("星河杯竞赛通知", "星河杯报名截止时间为2026年5月18日。报名时须提交盖章报名表。"),
    "指南": ("星河杯参赛指南", "星河杯参赛作品须提交演示视频，视频时长不得超过7分钟。"),
    "宿舍": ("宿舍管理规定", "宿舍报修请填写维修登记表。"),
}
CONFIG = dict(llm_model="deepseek", temperature="0.5", search_mode="hybrid", top_n="5",
              threshold_vector="0.6", threshold_fulltext="0", keep_retrieval_order="1",
              rrf_enabled="1", rerank_enabled="0", rerank_candidates="20")


async def seed(db, cases, model_path, *, routing=False):
    from src.core.embedding_manager import get_embeddings, initialize_embeddings
    from src.utils.ts_vector import to_ts_vector

    async def sql(stmt, **params):
        return await db.execute(text(stmt), params)

    if (await sql("select current_database()")).scalar_one() != "langchat_test":
        raise RuntimeError("数据库隔离失败")
    for table in ['"user"', 'score_students', 'user_history', 'collection', 'data_dictionary']:
        if (await sql(f"select count(*) from {table}")).scalar_one():
            raise RuntimeError("临时库不为空")
    for k, v in dict(CONFIG, embeddings_path=model_path).items():
        await sql("insert into data_dictionary(key,value) values (:k,:v)", k=k, v=v)
    await db.commit()
    await initialize_embeddings()
    docs = DOCS.copy()
    if routing:
        for label, prize in (("通知", 1200), ("指南", 3500)):
            name, body = docs[label]
            docs[label] = (name, body + f"星河杯一等奖奖金为{prize}元。")
    vectors = get_embeddings().embed_documents([v[1] for v in docs.values()])
    collections = {}
    for (label, (name, body)), vector in zip(docs.items(), vectors, strict=True):
        col, file, chunk = uuid4(), uuid4(), uuid4()
        collections[str(col)] = label
        await sql("insert into collection(uuid,name,create_time) values (:c,:n,now())", c=col, n=name)
        await sql("""insert into file(uuid,file_name,file_extension,collection_id,create_time)
                     values (:f,:n,'txt',:c,now())""", f=file, n=name+".txt", c=col)
        await sql("""insert into chunk(uuid,file_id,file_name,context,index,status,create_time)
                     values (:id,:f,:n,:b,0,1,now())""", id=chunk, f=file, n=name+".txt", b=body)
        await sql("""insert into embedding(uuid,file_id,chunk_id,collection_id,embedding_vector,
                     search_vector,create_time) values (:id,:f,:ch,:c,cast(:v as vector),
                     to_tsvector('english',:words),now())""", id=uuid4(), f=file, ch=chunk,
                  c=col, v=str(vector), words=to_ts_vector(body))

    admin = str(uuid4())
    await sql("""insert into "user"(id,name,role) values (:id,'合成授权人','admin')""", id=admin)
    users = {}
    for case in cases:
        uid = users[case] = str(uuid4())
        await sql("""insert into "user"(id,name,role,status,must_change_password)
                     values (:id,:name,'member',1,false)""", id=uid, name="评测"+case)
        for col in collections:
            await sql("""insert into user_collection(user_id,collection_id,permission)
                         values (:uid,cast(:c as uuid),'read')""", uid=uid, c=col)
        for perm in cases[case].get("perms", []):
            await sql("""insert into score_user_permissions(user_id,permission,granted_by)
                         values (:uid,:p,:a)""", uid=uid, p="score:"+perm, a=admin)

    semesters = []
    for n in (1, 2):
        semesters.append((await sql("""insert into score_semesters(semester_code,semester_name,
            academic_year,semester_number) values (:code,:code,2025,:n) returning id""",
            code=f"2025-2026-{n}", n=n)).scalar_one())
    # 两名不同的本人账号，另设同名候选、跨年级及跨专业干扰项。
    students = [
        ("林星河", "软件", "2024", (76, 86), (3.1, 3.6)),
        ("宋青禾", "软件", "2024", (74, 92), (2.9, 3.9)),
        ("陈小澄", "软件", "2024", (88, 82), (3.7, 3.3)),
        ("陈小澄", "软件", "2023", (81, 79), (3.3, 3.2)),
        ("苏小岚", "数媒", "2024", (96, 97), (4.0, 4.0)),
    ]
    for i, (name, major, grade, scores, gpas) in enumerate(students, 1):
        sid = f"99000000000{i}"
        await sql("""insert into score_students(student_id,student_name,major,grade)
                     values (:s,:n,:m,:g)""", s=sid, n=name, m=major, g=grade)
        for j, sem in enumerate(semesters):
            rank = 1 + sum(s[3][j] > scores[j] for s in students if s[1:3] == (major, grade))
            await sql("""insert into score_records(student_id,semester_id,rank_raw,major_snapshot,
                grade_snapshot,gpa,total_score,source_file,source_sheet,source_row,source_sha256)
                values (:s,:sem,:r,:m,:g,:gpa,:score,'synthetic',:sheet,:row,repeat('0',64))""",
                s=sid, sem=sem, r=rank, m=major, g=grade, gpa=gpas[j], score=scores[j],
                sheet=f"测试学期{j+1}", row=i)
    for case, sid in [("A07","990000000001"), ("A08","990000000002"), ("A09","990000000005"),
                      ("S02","990000000001")]:
        if case in users:
            await sql("""insert into score_student_bindings(user_id,student_id,created_by)
                         values (:u,:s,:a)""", u=users[case], s=sid, a=admin)
    await db.commit()
    return users, collections
