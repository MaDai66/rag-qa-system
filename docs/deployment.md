# LangChat 部署与数据库迁移

[返回项目首页](../README.md)

从空库体验请看[合成数据演示](#synthetic-demo)。本页其余迁移说明涵盖已有的正式数据集和数据库升级。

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

<a id="synthetic-demo"></a>

### 3. 空库演示（合成数据）

需要 Docker、Python 3.12、uv、Node.js/npm 及 PostgreSQL 客户端 `psql`。下面用 Docker 启动一个独立的 PostgreSQL 17 / pgvector 演示库。将密码替换为本地演示专用密码，并在后续连接串中使用相同的密码。

```bash
docker run -d --name langchat-demo-pg --publish 127.0.0.1:55432:5432 \
  --env POSTGRES_DB=langchat_demo --env POSTGRES_PASSWORD='<password>' \
  pgvector/pgvector:pg17
docker exec langchat-demo-pg pg_isready -U postgres -d langchat_demo
```

数据库就绪后，从仓库根目录运行 `cp conf.example.yaml conf.yaml`，确认 `db.url` 使用 `$PG_DATABASE_URL`。使用已有 PostgreSQL 时可手动创建独立的 `langchat_demo`，并相应修改连接串端口。

以下为 Bash 示例。将连接串中的密码换成演示数据库账号的密码，特殊字符按 URL 规则编码。

```bash
set -e
uv sync --locked
export PG_DATABASE_URL='postgresql+asyncpg://postgres:<password>@127.0.0.1:55432/langchat_demo'
export PG_MIGRATION_URL='postgresql://postgres:<password>@127.0.0.1:55432/langchat_demo'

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

保持上述数据库环境变量，在仓库根目录启动后端。使用 Agent 时先按需设置 `DEEPSEEK_API_KEY`，知识库检索还需要可用的 BGE 向量模型。

```bash
uv run --no-sync python server.py --host 127.0.0.1 --port 8000
```

另开终端，从仓库根目录启动前端。

```bash
cd web
npm ci
npm run dev -- --host 127.0.0.1
```

打开 `http://127.0.0.1:5173`，用 `demo_admin` 和初始化时设置的密码登录。在 Agent 对话里可查询「虚构甲」的演示成绩。初始化步骤针对新建演示库，导入合成数据后无需重跑迁移。

知识库演示可从评测使用的合成竞赛材料起步，见 [评测环境与合成文档](../eval/agent_sandbox.py)。将所需材料作为文本上传到对应知识库，等索引完成后再提问。[媒体演示步骤](demo.md)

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
