# -*- coding: utf-8 -*-
"""S10-A1.2 算法版本加固测试：不可变性触发器、digest 可复现、limit 统一。

临时算法版本行全部在事务内构造并回滚，不触碰 rank-r1 与业务数据。
"""
import asyncio
import hashlib
import importlib.util
import sys
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from src.services.score_service import DEFAULT_LIMIT, MAX_LIMIT, clamp_limit

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{(' ' + extra) if extra else ''}")


async def expect_fail(db, sql, params=None, keyword=None):
    """执行期望失败的语句（savepoint 隔离，失败不污染外层事务）。返回 (failed, message)。"""
    try:
        async with db.begin_nested():
            await db.execute(text(sql), params or {})
        return False, ""
    except Exception as e:
        msg = str(e)
        if keyword and keyword not in msg:
            return False, msg
        return True, msg


async def main():
    engine = create_async_engine(test_db_url())
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        # ===== 1) 算法版本不可变性（事务内） =====
        async with maker() as db:
            try:
                # 新记录默认 draft（不传 status）
                await db.execute(text(
                    "INSERT INTO score_algo_versions (algo_version, algo_name, params, code_digest) "
                    "VALUES ('__T_ALGO__','t','{}'::jsonb, repeat('a',64))"))
                st = (await db.execute(text(
                    "SELECT status FROM score_algo_versions WHERE algo_version='__T_ALGO__'"))).scalar_one()
                check("A1 新记录默认 status=draft", st == "draft", f"实际 {st}")

                # published 缺 published_at 失败（CHECK）
                ok, msg = await expect_fail(
                    db, "UPDATE score_algo_versions SET status='published' WHERE algo_version='__T_ALGO__'")
                check("A2 draft->published 缺 published_at 被拒", ok,
                      msg.split("\n")[0][:60] if ok else "未拒绝")

                # draft -> published 带时间成功
                await db.execute(text(
                    "UPDATE score_algo_versions SET status='published', published_at=now() "
                    "WHERE algo_version='__T_ALGO__'"))
                st2 = (await db.execute(text(
                    "SELECT status FROM score_algo_versions WHERE algo_version='__T_ALGO__'"))).scalar_one()
                check("A3 draft->published（带 published_at）成功", st2 == "published", f"实际 {st2}")

                # published 改 params 失败
                ok, msg = await expect_fail(
                    db, "UPDATE score_algo_versions SET params = jsonb_build_object('x', 1) "
                        "WHERE algo_version='__T_ALGO__'", keyword="已发布版本")
                check("A4 published 修改 params 被拒", ok, msg.split("\n")[0][:60] if ok else "未拒绝")

                # published 改 code_digest 失败
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_versions SET code_digest=repeat('b',64) "
                        "WHERE algo_version='__T_ALGO__'", keyword="已发布版本")
                check("A5 published 修改 code_digest 被拒", ok)

                # published 删除失败
                ok, msg = await expect_fail(
                    db, "DELETE FROM score_algo_versions WHERE algo_version='__T_ALGO__'",
                    keyword="禁止删除")
                check("A6 published 删除被拒", ok, msg.split("\n")[0][:60] if ok else "未拒绝")

                # published -> retired 成功
                await db.execute(text(
                    "UPDATE score_algo_versions SET status='retired' WHERE algo_version='__T_ALGO__'"))
                st = (await db.execute(text(
                    "SELECT status FROM score_algo_versions WHERE algo_version='__T_ALGO__'"))).scalar_one()
                check("A7 published->retired 成功", st == "retired")

                # retired 改 params 失败
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_versions SET params='{}'::jsonb "
                        "WHERE algo_version='__T_ALGO__'", keyword="已退役")
                check("A8 retired 修改被拒", ok)

                # retired 删除失败
                ok, _ = await expect_fail(
                    db, "DELETE FROM score_algo_versions WHERE algo_version='__T_ALGO__'",
                    keyword="禁止删除")
                check("A9 retired 删除被拒", ok)

                # retired -> published 失败
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_versions SET status='published' WHERE algo_version='__T_ALGO__'",
                    keyword="已退役")
                check("A10 retired->published 被拒", ok)

                # ===== 组合更新（S10-A1.4）：published -> retired 时不得夹带字段修改 =====
                await db.execute(text(
                    "INSERT INTO score_algo_versions (algo_version, algo_name, params, code_digest) "
                    "VALUES ('__T_ALGO2__','t','{}'::jsonb, repeat('a',64))"))
                await db.execute(text(
                    "UPDATE score_algo_versions SET status='published', published_at=now() "
                    "WHERE algo_version='__T_ALGO2__'"))
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_versions SET status='retired', "
                        "params = jsonb_build_object('z', 9) WHERE algo_version='__T_ALGO2__'",
                    keyword="禁止修改算法定义字段")
                check("A11 published->retired 同时改 params 被拒", ok)
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_versions SET status='retired', code_digest=repeat('e',64) "
                        "WHERE algo_version='__T_ALGO2__'", keyword="禁止修改算法定义字段")
                check("A12 published->retired 同时改 code_digest 被拒", ok)
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_versions SET status='retired', algo_version='__T_RENAMED__' "
                        "WHERE algo_version='__T_ALGO2__'", keyword="禁止修改算法定义字段")
                check("A13 published->retired 同时改主键被拒（主键冻结）", ok)
                # 纯状态退役仍然允许
                await db.execute(text(
                    "UPDATE score_algo_versions SET status='retired' WHERE algo_version='__T_ALGO2__'"))
                st3 = (await db.execute(text(
                    "SELECT status FROM score_algo_versions WHERE algo_version='__T_ALGO2__'"))).scalar_one()
                check("A14 纯状态 published->retired 仍允许", st3 == "retired")
            finally:
                await db.rollback()

        # ===== 2) digest 可复现与敏感性 =====
        spec = importlib.util.spec_from_file_location(
            "score_algo_digest", str(LANGCHAT / "scripts" / "score_algo_digest.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        r1 = mod.compute()
        r2 = mod.compute()
        check("D1 两次计算结果一致", r1["digest"] == r2["digest"])
        sys.path.insert(0, str(LANGCHAT / "scripts"))
        import score_algo_spec as _spec_mod
        check("D2 规范化含 strip（首尾空白不影响结果）",
              _spec_mod.normalize("  abc  def\n") == _spec_mod.normalize("abc  def"))
        check("D3 覆盖 14 段源码", len(r1["segments"]) == 14, f"实际 {len(r1['segments'])}")
        # 敏感性：改动任一字符 digest 必变
        base = _spec_mod.normalize("RANK() OVER x")
        changed = _spec_mod.normalize("RANK() OVER y")
        check("D4 文本变化会改变摘要",
              hashlib.sha256(base.encode()).hexdigest() != hashlib.sha256(changed.encode()).hexdigest())

        # ===== 3) limit 统一 =====
        check("L1 默认 50", DEFAULT_LIMIT == 50 and clamp_limit(None) == 50)
        check("L2 上限 200", MAX_LIMIT == 200 and clamp_limit(9999) == 200)
        check("L3 0/负数回落默认", clamp_limit(0) == 50 and clamp_limit(-5) == 50)
        check("L4 正常值透传", clamp_limit(100) == 100)

        # API 层与 Service 使用同一常量（OpenAPI schema 校验）
        from src.main import app
        q = app.openapi()["paths"]["/api/v1/scores/rankings"]["get"]["parameters"]
        lim = next(p for p in q if p["name"] == "limit")["schema"]
        check("L5 API limit 默认/上限与常量一致",
              lim.get("default") == DEFAULT_LIMIT and lim.get("maximum") == MAX_LIMIT,
              f"schema={lim}")

        # ===== 4) 注册表与 rank-r1 原样 =====
        async with maker() as db:
            row = (await db.execute(text(
                "SELECT code_digest FROM score_algo_digest_registry "
                "WHERE algo_version='rank-r1' AND spec_version='v2'"))).scalar_one()
            check("R1 注册表 v2 摘要与脚本一致", row == r1["digest"],
                  f"{row[:16]}… vs {r1['digest'][:16]}…")
            orig = (await db.execute(text(
                "SELECT code_digest, status FROM score_algo_versions WHERE algo_version='rank-r1'"
            ))).mappings().one()
            check("R2 rank-r1 本体未变（v1 摘要 + published）",
                  orig["code_digest"] == "bca7d63ee7302f54492cd08e4c09d422fb9bbc9431a5824bdfa4524b9c2bc7f4"
                  and orig["status"] == "published")
            left = (await db.execute(text(
                "SELECT count(*) FROM score_algo_versions WHERE algo_version LIKE '__T_%'"))).scalar_one()
            check("R3 临时算法版本零残留", left == 0)

        # ===== 5) 摘要注册表追加型保护（S10-A1.4）=====
        async with maker() as db:
            try:
                await db.execute(text(
                    "INSERT INTO score_algo_versions (algo_version, algo_name, params, code_digest) "
                    "VALUES ('__T_REG__','t','{}'::jsonb, repeat('a',64))"))
                await db.execute(text(
                    "INSERT INTO score_algo_digest_registry "
                    "(algo_version, spec_version, code_digest, coverage) "
                    "VALUES ('__T_REG__','v2', repeat('b',64), '{}'::jsonb)"))
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_digest_registry SET code_digest=repeat('c',64) "
                        "WHERE algo_version='__T_REG__'", keyword="追加型注册表")
                check("R4 registry UPDATE 被拒", ok)
                ok, _ = await expect_fail(
                    db, "DELETE FROM score_algo_digest_registry WHERE algo_version='__T_REG__'",
                    keyword="追加型注册表")
                check("R5 registry DELETE 被拒", ok)
                ok, _ = await expect_fail(
                    db,
                    "INSERT INTO score_algo_digest_registry "
                    "(algo_version, spec_version, code_digest, coverage) "
                    "VALUES ('__T_REG__','v2', repeat('d',64), '{}'::jsonb)",
                    keyword="duplicate key")
                check("R6 同键不同 digest 被唯一约束拒绝", ok)
            finally:
                await db.rollback()

        # ===== 6) 规范指纹固定（S10-A1.4）=====
        sys.path.insert(0, str(LANGCHAT / "scripts"))
        import score_algo_spec as spec

        fp = spec.spec_fingerprint()
        check("S1 规范指纹与本文件常量一致（改动规范必须升级版本）",
              fp == "40e89f7012ea35b9fa69fe897fa7c422f40235cfb1aaff66cc6ab7ddd834d6ff",
              f"实际 {fp[:16]}…")
        check("S2 spec 版本仍为 v2", spec.SPEC_VERSION == "v2")
        check("S3 规范覆盖 14 段", len(spec.SEGMENTS) == 14)
        async with maker() as db:
            db_fp = (await db.execute(text(
                "SELECT spec_fingerprint FROM score_algo_specs WHERE spec_version='v2'"))).scalar_one()
            check("S4 数据库登记的 v2 指纹与脚本一致", db_fp == fp)
            seg_cnt = (await db.execute(text(
                "SELECT jsonb_array_length(definition->'segments') FROM score_algo_specs "
                "WHERE spec_version='v2'"))).scalar_one()
            check("S5 数据库中的段定义与脚本一致（14 段）", seg_cnt == 14)

        # ===== 7) 0009：specs 不可变 + canonical/fingerprint 绑定 =====
        import json as _json

        async with maker() as db:
            try:
                # T1/T2/T3：canonical_definition 与 Python canonical 逐字节一致、语义一致、摘要匹配
                canonical = _json.dumps(
                    _spec_mod.spec_definition(), ensure_ascii=False,
                    sort_keys=True, separators=(",", ":"))
                row = (await db.execute(text(
                    "SELECT canonical_definition, definition::text, spec_fingerprint "
                    "FROM score_algo_specs WHERE spec_version='v2'"))).mappings().one()
                check("T1 canonical_definition 与 Python canonical 逐字节一致",
                      row["canonical_definition"] == canonical)
                check("T2 canonical 解析结果与 JSONB definition 语义一致",
                      _json.loads(row["canonical_definition"]) == _json.loads(row["definition"]))
                calc_fp = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                check("T3 sha256(canonical) == 登记 fingerprint",
                      calc_fp == row["spec_fingerprint"])

                # T4：v2 指纹常量未变
                check("T4 v2 fingerprint 未变",
                      row["spec_fingerprint"] == "40e89f7012ea35b9fa69fe897fa7c422f40235cfb1aaff66cc6ab7ddd834d6ff")

                # T7：合法 INSERT 新规范版本成功
                new_def = _json.loads(canonical)
                new_def["spec_version"] = "__T_V3__"
                canon_new = _json.dumps(new_def, ensure_ascii=False,
                                        sort_keys=True, separators=(",", ":"))
                fp_new = hashlib.sha256(canon_new.encode("utf-8")).hexdigest()
                await db.execute(text(
                    "INSERT INTO score_algo_specs "
                    "(spec_version, spec_fingerprint, definition, canonical_definition) "
                    "VALUES ('__T_V3__', :fp, CAST(:cdj AS jsonb), :cdt)"),
                    {"fp": fp_new, "cdj": canon_new, "cdt": canon_new})
                n = (await db.execute(text(
                    "SELECT count(*) FROM score_algo_specs WHERE spec_version='__T_V3__'"))).scalar_one()
                check("T7 合法 INSERT 新规范版本成功", n == 1)

                # T5/T6：UPDATE / DELETE 被拒
                ok, _ = await expect_fail(
                    db, "UPDATE score_algo_specs SET spec_fingerprint=repeat('0',64) "
                        "WHERE spec_version='__T_V3__'", keyword="追加型规范登记表")
                check("T5 specs UPDATE 被拒绝", ok)
                ok, _ = await expect_fail(
                    db, "DELETE FROM score_algo_specs WHERE spec_version='__T_V3__'",
                    keyword="追加型规范登记表")
                check("T6 specs DELETE 被拒绝", ok)

                # T8：重复 spec_version 被唯一约束拒绝
                ok, _ = await expect_fail(
                    db, "INSERT INTO score_algo_specs "
                        "(spec_version, spec_fingerprint, definition, canonical_definition) "
                        "VALUES ('__T_V3__', :fp, CAST(:cdj AS jsonb), :cdt)",
                    {"fp": fp_new, "cdj": canon_new, "cdt": canon_new},
                    keyword="duplicate key")
                check("T8 重复 spec_version 被唯一约束拒绝", ok)

                # T9：definition 与 canonical 不一致被 CHECK 拒绝
                bad_def = _json.dumps({"x": 1}, ensure_ascii=False)
                ok, _ = await expect_fail(
                    db, "INSERT INTO score_algo_specs "
                        "(spec_version, spec_fingerprint, definition, canonical_definition) "
                        "VALUES ('__T_BAD1__', :fp, CAST(:bd AS jsonb), :cdt)",
                    {"fp": fp_new, "bd": bad_def, "cdt": canon_new},
                    keyword="ck_spec_definition_consistent")
                check("T9 definition 与 canonical 不一致被 CHECK 拒绝", ok)

                # T10：fingerprint 与 canonical 不匹配被 CHECK 拒绝
                ok, _ = await expect_fail(
                    db, "INSERT INTO score_algo_specs "
                        "(spec_version, spec_fingerprint, definition, canonical_definition) "
                        "VALUES ('__T_BAD2__', repeat('0',64), CAST(:cdj AS jsonb), :cdt)",
                    {"cdj": canon_new, "cdt": canon_new}, keyword="ck_spec_fingerprint_matches")
                check("T10 fingerprint 与 canonical 不匹配被 CHECK 拒绝", ok)
            finally:
                await db.rollback()

        # 清理核验
        async with maker() as db:
            left = (await db.execute(text(
                "SELECT count(*) FROM score_algo_specs WHERE spec_version LIKE '__T_%'"))).scalar_one()
            check("T11 临时规范记录零残留", left == 0)
    finally:
        await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
