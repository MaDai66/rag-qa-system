# RAG 知识库问答系统

中文 RAG 问答后端，FastAPI + PostgreSQL/pgvector + LangChain。
支持向量检索、全文检索、RRF 融合和交叉编码器重排，仓库里带了一套评测脚本，用来量化每次改动到底有没有用。

## 链路

```mermaid
flowchart LR
    subgraph ingest[入库]
        D[文档] --> P[切分<br/>优先段落边界]
        P --> V[bge-large-zh<br/>向量化]
        P --> T[全文索引]
        V --> DB[(PostgreSQL<br/>pgvector)]
        T --> DB
    end

    subgraph query[查询]
        Q[提问] --> S1[向量检索]
        Q --> S2[全文检索]
        S1 --> R[RRF 融合]
        S2 --> R
        R --> O[按检索顺序加载 chunk]
        O --> K[交叉编码器重排]
        K --> C[拼接上下文]
        C --> M[DeepSeek 生成]
        M --> A[答案 + 引用]
    end

    DB -.-> S1
    DB -.-> S2
```

两条检索并行发出，RRF 只调整顺序、不增删候选，重排失败时退回 RRF 的顺序，链路不会整体挂掉。四个开关都存在 `data_dictionary` 表里，改配置不用重启。

## 结论

在 45 题评测集上，保留检索顺序、混合检索、重新分块这三项叠起来，延迟只多 10%，前三项指标都有提升。重排能把上下文精确度做到最高，但耗时是原来的 3.6 倍。

| 配置 | 忠实度 | 答案相关性 | 上下文召回 | 上下文精确 | 平均耗时 |
|---|---|---|---|---|---|
| baseline | 0.930 | 0.860 | 0.937 | 0.412 | 1.14s |
| 保留检索顺序 | 0.964 | 0.911 | 0.883 | 0.613 | 1.22s |
| 混合检索（RRF） | 0.942 | 0.876 | 0.946 | 0.278 | 1.08s |
| 重新分块 | 0.972 | 0.933 | 0.946 | 0.350 | 1.20s |
| 三项叠加 | 0.953 | 0.928 | 0.919 | 0.618 | 1.26s |
| 加交叉编码器重排 | 0.976 | 0.900 | 0.896 | 0.671 | 4.06s |

8 道拒答题在所有配置下都是全部拒答正确。完整的对比、噪声带和逐项差值在 [eval/results/对比报告.md](eval/results/对比报告.md)。

关于噪声带：同一份数据重新打一次分，指标本身就会抖。报告里每个差值都标注了有没有落在噪声带内，落在带内的算作没有变化。

## 项目来源

工程骨架是 DeerFlow（字节跳动开源，MIT）的课程实战版本。在这个基础上我做的是：

- 检索链路改造，集中在 `src/handler/`，新增和改写约 200 行
- 评测脚本 `eval/`，包括评测集、打分、对比报告
- 环境搭建过程记在 [环境搭建记录.md](环境搭建记录.md)，踩过的坑都写在里面

原项目的 MIT 协议和版权声明保留在 [LICENSE.txt](LICENSE.txt)。

## 检索部分改了什么

四处改动，都在 `src/handler/`：

1. **检索顺序丢失**，[chat_model_handler.py:270](src/handler/chat_model_handler.py)
   检索算出来的相关性顺序，在拼上下文那一步被丢掉了，喂给模型的 5 段变成数据库的物理存储顺序。RAGAS 的 context_precision 按上下文顺序算 MAP，顺序一乱，这个指标测出来的是随机顺序下的下界。加了 `keep_retrieval_order` 开关。

2. **RRF 融合**，[chat_model_handler.py:226](src/handler/chat_model_handler.py)
   向量检索和全文检索的结果用 Reciprocal Rank Fusion 合并，`score = Σ 1/(k + rank)`，k 取 60。只改顺序，不增删候选。

3. **交叉编码器重排**，[rerank.py](src/handler/rerank.py)
   bge-reranker 精排，61 行。重排出错时退回原顺序，不会让整条检索挂掉。

4. **重新分块**，[partition_handler.py](src/handler/vector/partition_handler.py)
   原来的定长切分会把句子从中间切断，改成优先按段落边界切，不行再按句子边界。

检索参数（开关、top_n、阈值）存在 `data_dictionary` 表里，改配置不用重启。

## 评测

`eval/` 下有四个脚本，依赖不同，可以分开跑：

| 脚本 | 作用 | 依赖 |
|---|---|---|
| [a3_judge_test.py](eval/a3_judge_test.py) | 先验证裁判本身：确认 LLM 裁判认得出忠实答案，也抓得住编造 | LLM |
| [a5_eval.py](eval/a5_eval.py) | 采集和 RAGAS 打分，collect / score 分开 | LLM + 向量模型 |
| [a7_chunk_audit.py](eval/a7_chunk_audit.py) | 分块质量离线审计，看碎片率和词被切断的比例 | 不连库、不调 LLM |
| [a8_compare.py](eval/a8_compare.py) | 把多个 tag 拉平成对比表，带噪声带判定 | 只读文件 |

评测集 45 题（[eval/评估集.json](eval/评估集.json)）：30 道事实题、7 道对比题、8 道拒答题。拒答题问的是文档里没有的内容，看系统会不会老实说不知道。

打分口径：忠实度、答案相关性、上下文召回、上下文精确只算 37 道可答题，拒答题单独看拒答率。每题带 reference 和 source，答错了能定位到具体是哪一段。设计细节和踩的坑在 [eval/README.md](eval/README.md)。

## 技术栈

Python 3.12、FastAPI、SQLAlchemy(async)、PostgreSQL + pgvector、LangChain 1.x、bge-large-zh-v1.5（向量）、bge-reranker（重排）、DeepSeek（生成和裁判）、RAGAS（评测）。

## 跑起来

```bash
pip install -e .

# 需要 PostgreSQL + pgvector
export PG_DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/langchat"
cp conf.example.yaml conf.yaml

python scripts/init_db.py
```

## 数据库初始化与迁移

`init_db.py` 只负责基础表、对话历史、索引和数据字典：7 张业务表（file、collection、chunk、embedding、user、ai_ext_message、data_dictionary）、user_history、embedding/chunk 索引和数据字典初始配置。它不会创建 user_collection、score_* 表，也不会创建 `user.username` 的唯一索引。

### 1. 基础表与登录索引

新环境先运行：

```bash
python scripts/init_db.py
python scripts/migrate_add_auth.py
```

`init_db.py` 和 migrations/0001-0011 都不会创建 `uk_user_username`。这个部分唯一索引只由 `scripts/migrate_add_auth.py` 创建；缺失时数据库层不会阻止重复用户名，按用户名登录和账号创建都会受影响。该脚本幂等，可重复执行，同时会用 `IF NOT EXISTS` 补齐 username/password_hash/role/status/create_time 列。

`init_db.py` 和 `migrate_add_auth.py` 都通过 conf.yaml 连接数据库，需要建表/建索引权限；初始化时让 conf.yaml 指向 DDL 账号，完成后改回应用运行账号。迁移使用单独的 DDL 账号连接串，不要使用应用运行账号 `langchat_app`：

```bash
export PG_MIGRATION_URL="postgresql://postgres:<password>@127.0.0.1:5432/langchat"
```

### 2. 当前数据集的新环境顺序

对象依赖顺序不能调整。当前数据集还必须先导入成绩，再生成专业映射：

```bash
# 1) 授权基础表 + 成绩基础结构
psql "$PG_MIGRATION_URL" -v ON_ERROR_STOP=1 -f migrations/0001_create_user_collection.sql
psql "$PG_MIGRATION_URL" -v ON_ERROR_STOP=1 -f migrations/0002_create_score_tables.sql

# 2) 导入正式成绩（使用管理账号，不要用应用账号）
export LANGCHAT_IMPORT_DATABASE_URL="postgresql://postgres:<password>@127.0.0.1:5432/langchat"
python scripts/import_scores.py

# 3) 生成专业映射，再执行其余迁移
psql "$PG_MIGRATION_URL" -v ON_ERROR_STOP=1 -f migrations/0003_create_score_major_mappings.sql
for f in migrations/0004_*.sql migrations/0005_*.sql migrations/0006_*.sql \
         migrations/0007_*.sql migrations/0008_*.sql migrations/0009_*.sql \
         migrations/0010_*.sql migrations/0011_*.sql; do
  psql "$PG_MIGRATION_URL" -v ON_ERROR_STOP=1 -f "$f"
done
```

导入脚本的数据源按默认路径读取，当前数据集应导入 4881 条正式成绩；数据源不在本仓库内，需要先准备。

`0003` 从 `score_records` 预填 pending 映射。如果 `0003` 曾在导入前执行过，导入后重跑一次；`ON CONFLICT DO NOTHING` 不会修改已有映射。

依赖关系：

- 0001 创建 user_collection，依赖基础表 user / collection。
- 0002 创建成绩基础表；0003、0004、0005 依赖 0002。
- 0006-0009 创建算法版本、摘要登记和规范登记，并安装防篡改触发器；运行时 Guard 依赖这些表。
- 0010 增加 user.must_change_password 和学号绑定表，依赖 0002 的 score_students。
- 0011 创建成绩 RBAC 权限与审计表，依赖 user。

### 3. 空库演示（合成数据）

准备 PostgreSQL 17 和 pgvector，新建独立数据库 `langchat_demo`。在新的检出目录复制 `conf.example.yaml` 为 `conf.yaml`，确认其中的 `db.url` 使用 `$PG_DATABASE_URL`。以下步骤使用演示数据库所有者执行。

以下为 Bash 示例。将连接串中的密码换成演示数据库账号的密码，特殊字符按 URL 规则编码。

```bash
set -e
uv sync --locked
export PG_DATABASE_URL='postgresql+asyncpg://postgres:<password>@127.0.0.1:5432/langchat_demo'
export PG_MIGRATION_URL='postgresql://postgres:<password>@127.0.0.1:5432/langchat_demo'

psql "$PG_MIGRATION_URL" -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION IF NOT EXISTS vector'
uv run --no-sync python scripts/init_db.py
uv run --no-sync python scripts/migrate_add_auth.py
for f in migrations/000[1-5]_*.sql; do
  psql "$PG_MIGRATION_URL" -X -v ON_ERROR_STOP=1 -f "$f"
done
psql "$PG_MIGRATION_URL" -X -v ON_ERROR_STOP=1 -v langchat_demo=true -f migrations/0006_score_versioning.sql
for f in migrations/000[7-9]_*.sql migrations/001[01]_*.sql; do
  psql "$PG_MIGRATION_URL" -X -v ON_ERROR_STOP=1 -f "$f"
done
psql "$PG_MIGRATION_URL" -X -v ON_ERROR_STOP=1 -f scripts/seed_demo_scores.sql
uv run --no-sync python scripts/set_password.py --user-id c0dec0de-0000-4000-8000-000000000901 --username demo_admin --role admin
```

启动项目后，用 `demo_admin` 登录即可查询「虚构甲」的演示成绩。通过 Agent 查询还需要按项目配置有效的模型密钥。初始化步骤针对新建演示库，导入合成数据后无需重跑迁移。

### 4. 0006 的原始数据集校验

`0006_score_versioning.sql` 当前写死了当前数据集的数量断言：

- `score_records` 中 `version_status='approved'` 必须正好 **4881** 条；
- `score_major_mappings` 必须正好 **21** 条。

默认模式下，空库、不同数据集或尚未导入成绩/尚未生成映射的库不能直接执行通过。显式演示模式仅允许在成绩和映射表为空的 `langchat_demo` 使用，外键、算法登记和触发器等结构校验照常执行。`0006` 失败时会回滚它自己的结构变更；如果 `0006` 从未成功执行过，`0002` 建立的 `score_records.student_id ON DELETE CASCADE` 会保留。在 `0006` 成功执行前，不要删除 `score_students` 行。

### 5. 迁移的重复执行限制

- `0001`：不可重复执行。`user_collection` 已存在时会主动 `RAISE EXCEPTION`。
- `0002`、`0003`、`0004`、`0008`、`0010`、`0011`：正常状态下可重复执行。`0003` 重跑只会为新的原始专业补 pending 映射，不会改已有映射。
- `0005`：映射审核后不可重复执行。只要存在 `approved`/`rejected` 映射，`DO` 断言会中止。
- `0006`：只有在 `score_records` 正好 4881 条、映射正好 21 条时可重跑；其他数据集或数据量变化后不可重跑。
- `0007`：禁止在 `0008` 之后单独重跑。`0007` 会用旧版 `protect_algo_version()` 覆盖 `0008` 的主键冻结保护；如果误跑，必须随后重跑 `0008`。
- `0009`：正常状态下重跑会跳过已回填的 `canonical_definition`；如果该列为 `NULL` 且上一次执行的不可变触发器仍存在，重跑会被触发器拒绝。
- `0010`、`0011`：可重复执行。

### 6. 结构变更边界

`0002-0011` 不会直接删除旧表或成绩数据，但不全是纯新增结构：`0006` 替换 `score_records.student_id` 外键（CASCADE → RESTRICT），`0007` 调整算法版本默认状态，`0008/0009` 替换触发器和函数，`0009` 新增并回填 `canonical_definition`。迁移中没有实际执行的 `DELETE`、`TRUNCATE`、`DROP TABLE`、`DROP COLUMN` 或 `GRANT`。

已有数据库升级前先做全量备份，只执行尚未应用的迁移，不要直接套用 `for f in migrations/0*.sql`；已有 `user_collection` 时跳过 `0001`，已有审核映射时不要重跑 `0005`，数据量不是 4881/21 时不要重跑 `0006`。旧库如果 `user` 表还没有 username/password_hash/role/status，先用 DDL 账号补齐这些列，并确保 `uk_user_username` 存在（可参考/执行 `scripts/migrate_add_auth.py`）。

### 7. 关于 for f in migrations/0*.sql

不要直接使用这个循环。它只针对当前数据集的全新空库，不适用于已有数据库升级，也不是通用迁移框架。即使全新库，循环也会在 0003 之前执行完全部迁移，而 0003 需要先导入成绩、0006 需要 4881/21，因此裸循环会在 0006 失败。请按第 2 节逐条执行；已有库只执行缺失编号。

迁移完成后，由 DBA 按最小权限给应用账号授予新表的 DML 权限和序列 USAGE。不要用应用账号执行迁移。

运行时算法 Guard 依赖 `scripts/score_algo_digest.py` 和 `scripts/score_algo_spec.py`，两个脚本必须随代码部署。启动时会计算源码摘要，并与 score_algo_versions、score_algo_digest_registry、score_algo_specs 比对；校验失败不会阻止应用启动，但成绩算法类接口返回 503。

迁移完成后启动：

```bash
python server.py
```

`uploads/` 里有 8 份中文测试语料。

跑评测：

```bash
python eval/a5_eval.py all --tag baseline
python eval/a5_eval.py all --tag my_change
python eval/a8_compare.py baseline my_change
```

打分要 `DEEPSEEK_API_KEY`，放环境变量或根目录的 `.env`。向量模型默认从 HuggingFace 拉 `BAAI/bge-large-zh-v1.5`，本地有权重的话设 `EMBEDDING_MODEL_PATH` 指过去，省掉下载。

## 目录

```
src/
├── api/          FastAPI 路由
├── handler/      检索与生成
│   ├── search.py             向量检索、全文检索
│   ├── rerank.py             交叉编码器重排
│   ├── chat_model_handler.py RRF 融合、顺序保留、上下文拼装
│   └── vector/partition_handler.py  文档切分
├── dao/ models/ schemas/
└── core/
eval/             评测集、四个脚本、每次跑的结果
```

## License

MIT，沿用 DeerFlow 的协议，见 [LICENSE.txt](LICENSE.txt)。
