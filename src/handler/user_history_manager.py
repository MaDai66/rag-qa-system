import asyncio
import threading

from src.services.ai_ext_message_service import AiExtMessageService
from singleton_decorator import singleton
from src.db.pg_db import get_db,get_db_conn_url,create_psycopg_connection
from langchain_postgres import PostgresChatMessageHistory
from langchain_core.messages import AIMessage
import psycopg
import urllib.parse
from src.db.pg_db import engine  # 添加这个导入
from src.core.close_report import CloseReport
from src.utils.logger import get_logger
logger = get_logger(__name__)


class _HistoryEntry:
    """一个用户的聊天历史及其独立 psycopg 连接。"""

    __slots__ = (
        "user_id", "history", "connection", "active", "retired",
        "close_started", "close_counted", "closed", "close_failed",
        "close_finalized", "close_task", "close_owner_task",
        "close_attempted", "close_registration_failed", "op_lock",
    )

    def __init__(self, user_id, history=None, connection=None):
        self.user_id = user_id
        self.history = history
        self.connection = connection
        self.active = 0
        self.retired = False
        self.close_started = False
        # 是否已占用 _pending_closes；只有 _finalize_close_locked 能把它置回 False。
        self.close_counted = False
        self.closed = False
        self.close_failed = False
        self.close_finalized = False
        # 当前唯一关闭执行者；close_task 是登记的后台任务。
        self.close_task = None
        self.close_owner_task = None
        # 单向：已经发起过关闭尝试，不允许普通流程再次发起。
        self.close_attempted = False
        # 关闭 task 登记失败，entry 属于 unresolved，不能当作正常完成。
        self.close_registration_failed = False
        self.op_lock = asyncio.Lock()


@singleton
class UserHistoryManager:
    CLOSE_TIMEOUT = 5.0

    def __init__(self):
        self._history_entries = {}
        # 临界区没有 await，使用同步锁避免任务取消造成 active 计数不归零。
        self._state_lock = threading.Lock()
        self._closing = False
        self._lifespan_started = False
        self._active_total = 0
        self._active_entries = set()
        self._pending_closes = 0
        self._pending_close_entries = set()
        self._opens_in_progress = 0
        self._close_tasks = set()
        self._close_task_entries = {}
        self._unresolved_close_entries = set()
        self._active_close_batch = None
        self._aclose_lock = asyncio.Lock()
        self._idle_event = asyncio.Event()
        self._idle_event.set()

    # ---------- active/pending/close 状态 ----------
    def _refresh_idle_locked(self):
        if (self._active_total == 0 and self._pending_closes == 0
                and self._opens_in_progress == 0
                and not self._unresolved_close_entries):
            self._idle_event.set()
        else:
            self._idle_event.clear()

    def _check_pending_consistency_locked(self, context):
        if self._pending_closes != len(self._pending_close_entries):
            logger.critical(
                "user_history pending 计数不一致(%s): pending_closes=%s pending_entries=%s",
                context, self._pending_closes, len(self._pending_close_entries),
            )

    def assert_can_start_lifespan(self):
        """方案 A：同一进程只支持一次 lifespan，拒绝复用已使用/已关闭的 singleton。"""
        with self._state_lock:
            if self._lifespan_started:
                raise RuntimeError(
                    "UserHistoryManager 的 lifespan 已经启动过；同一进程不支持重复 lifespan，请重启进程"
                )
            if (self._closing or self._history_entries or self._active_total
                    or self._pending_closes or self._opens_in_progress
                    or self._unresolved_close_entries):
                raise RuntimeError(
                    "UserHistoryManager 已使用或已关闭；同一进程不支持重复 lifespan，请重启进程"
                )
            self._lifespan_started = True

    def _activate_locked(self, entry):
        entry.active += 1
        self._active_total += 1
        self._active_entries.add(entry)
        self._refresh_idle_locked()

    def _claim_close_locked(self, entry):
        if entry.close_started:
            return False
        entry.close_started = True
        entry.close_counted = True
        self._pending_closes += 1
        self._pending_close_entries.add(entry)
        if self._active_close_batch is not None:
            self._active_close_batch.add(entry)
        self._check_pending_consistency_locked("claim")
        self._refresh_idle_locked()
        return True

    def _finalize_close_locked(self, entry, ok):
        """结算一次关闭尝试；调用方必须持有 _state_lock。

        close_counted 是 pending 占用的唯一凭证：同一个 entry 无论被多少个
        task 或直接 await 路径尝试关闭，都只允许在这里减少一次 pending。
        """
        if not entry.close_counted:
            return False
        if self._pending_closes <= 0:
            # 内部不变量破坏：entry 仍占用 pending，但计数已为 0。
            # 保留证据，不修改 entry 状态、不减计数、不返回成功。
            logger.critical(
                "user_history pending/close_counted 不一致: user_id=%s pending_closes=%s",
                entry.user_id, self._pending_closes,
            )
            self._check_pending_consistency_locked("finalize_invariant")
            return False
        entry.close_counted = False
        entry.closed = bool(ok)
        entry.close_failed = not bool(ok)
        entry.close_finalized = True
        self._pending_closes -= 1
        self._pending_close_entries.discard(entry)
        self._check_pending_consistency_locked("finalize")
        self._unresolved_close_entries.discard(entry)
        self._refresh_idle_locked()
        return True

    async def _close_entry(self, entry):
        current = asyncio.current_task()
        with self._state_lock:
            if not entry.close_counted:
                return
            if entry.close_owner_task is not None and entry.close_owner_task is not current:
                return
            if entry.close_task is not current:
                # 只有首次直接 await 的候选关闭可以走这里；已经尝试过
                # 关闭但当前 task 不是登记 task 时，拒绝再次底层 close。
                if entry.close_attempted:
                    return
                entry.close_attempted = True
            else:
                entry.close_attempted = True
            entry.close_owner_task = current

        ok = False
        try:
            await entry.connection.close()
            ok = True
        except asyncio.CancelledError:
            logger.warning("关闭 user_history 连接被取消: %s", entry.user_id)
            raise
        except Exception:
            logger.exception("关闭 user_history 连接失败: %s", entry.user_id)
        except BaseException:
            logger.exception("关闭 user_history 连接被中断: %s", entry.user_id)
            raise
        finally:
            with self._state_lock:
                if entry.close_owner_task is current:
                    finalized = False
                    try:
                        try:
                            finalized = self._finalize_close_locked(entry, ok)
                        except BaseException:
                            logger.critical(
                                "user_history close finalize 失败，未按成功处理: %s",
                                entry.user_id, exc_info=True,
                            )
                        if not finalized and entry.close_counted:
                            logger.critical(
                                "user_history close finalize 返回 False 且 close_counted=True: %s",
                                entry.user_id,
                            )
                            self._mark_close_unresolved_locked(entry)
                    finally:
                        entry.close_owner_task = None

    def _on_close_task_done(self, task, entry=None):
        with self._state_lock:
            mapped = self._close_task_entries.pop(task, None)
            self._close_tasks.discard(task)
            if entry is None:
                entry = mapped
            if entry is None:
                return
            entry.close_attempted = True
            if entry.close_task is task:
                entry.close_task = None
            if entry.close_finalized:
                return
            if entry.close_owner_task is task:
                entry.close_owner_task = None
            elif entry.close_owner_task is not None:
                # 另一个 task 仍持有 owner；不能抢结算。
                return
            finalized = False
            try:
                # 正常路径已在 _close_entry 的 finally 结算；这里覆盖
                # 启动前取消、owner 丢失或 finalize 失败后的兜底。
                finalized = self._finalize_close_locked(entry, ok=False)
            except BaseException:
                logger.critical(
                    "user_history close task 兜底 finalize 失败，未按成功处理: %s",
                    entry.user_id, exc_info=True,
                )
            if not finalized and entry.close_counted:
                logger.critical(
                    "user_history close task 兜底 finalize 返回 False 且 close_counted=True: %s",
                    entry.user_id,
                )
                self._mark_close_unresolved_locked(entry)
        if task.cancelled():
            logger.warning("user_history 连接关闭任务被取消")
        else:
            exc = task.exception()
            if exc is not None:
                logger.error("user_history 连接关闭任务异常: %s", type(exc).__name__)

    def _start_close(self, entry):
        with self._state_lock:
            if not entry.close_counted:
                return None
            if entry.close_task is not None:
                return entry.close_task
            if entry.close_owner_task is not None:
                return None
            if entry.close_attempted:
                # 已经发起过关闭尝试；本批不提供 retry，禁止再次 close。
                return None
            entry.close_attempted = True

            coro = self._close_entry(entry)
            try:
                task = asyncio.create_task(coro)
            except BaseException as exc:
                try:
                    coro.close()
                except BaseException:
                    logger.critical(
                        "user_history 关闭未调度 coroutine 失败: %s",
                        entry.user_id, exc_info=True,
                    )
                finalized = False
                try:
                    finalized = self._finalize_close_locked(entry, ok=False)
                except BaseException:
                    logger.critical(
                        "user_history 创建 close task 失败后 finalize 异常，未按成功处理: %s",
                        entry.user_id, exc_info=True,
                    )
                if not finalized and entry.close_counted:
                    logger.critical(
                        "user_history 创建 close task 失败后 finalize 返回 False 且 close_counted=True: %s",
                        entry.user_id,
                    )
                    self._mark_close_unresolved_locked(entry)
                if isinstance(exc, RuntimeError):
                    logger.exception("无法创建 user_history 关闭任务: %s", entry.user_id)
                    return None
                raise

            try:
                # 锁内完成检查、创建、登记和回调注册；create_task 不会在此
                # 临界区内执行协程，避免“检查—创建—登记”之间出现竞争窗口。
                entry.close_task = task
                # 先注册 done callback，再登记 map；即使后续 map 登记失败，
                # callback 仍持有 entry，可以完成兜底结算。
                task.add_done_callback(
                    lambda t: self._on_close_task_done(t, entry)
                )
                self._close_tasks.add(task)
                self._close_task_entries[task] = entry
                return task
            except asyncio.CancelledError:
                self._mark_close_registration_failed_locked(entry, task)
                task.cancel()
                logger.critical(
                    "user_history 登记 close task 被取消，entry 标记为 unresolved: %s",
                    entry.user_id, exc_info=True,
                )
                raise
            except Exception:
                self._mark_close_registration_failed_locked(entry, task)
                task.cancel()
                logger.critical(
                    "user_history 登记 close task 失败，entry 标记为 unresolved: %s",
                    entry.user_id, exc_info=True,
                )
                return None
            except BaseException:
                self._mark_close_registration_failed_locked(entry, task)
                task.cancel()
                logger.critical(
                    "user_history 登记 close task 被中断，entry 标记为 unresolved: %s",
                    entry.user_id, exc_info=True,
                )
                raise

    def _keep_close_task_tracked_locked(self, entry, task):
        """登记失败后尽量保留 task 引用；不改变 pending/entry 结算。"""
        try:
            if entry.close_task is not task:
                entry.close_task = task
        except BaseException:
            logger.critical(
                "user_history 登记失败后无法写回 entry.close_task: %s",
                entry.user_id, exc_info=True,
            )
        try:
            self._close_tasks.add(task)
        except BaseException:
            logger.critical(
                "user_history 登记失败后无法保留 task 引用: %s",
                entry.user_id, exc_info=True,
            )

    def _mark_close_registration_failed_locked(self, entry, task):
        """登记失败：标记 unresolved、保留 task 引用，不做提前 finalize。"""
        entry.close_registration_failed = True
        try:
            self._unresolved_close_entries.add(entry)
        except BaseException:
            logger.critical(
                "user_history 登记失败后无法加入 unresolved 集合: %s",
                entry.user_id, exc_info=True,
            )
        try:
            self._refresh_idle_locked()
        except BaseException:
            logger.critical(
                "user_history 登记失败后刷新 idle 事件异常: %s",
                entry.user_id, exc_info=True,
            )
        self._keep_close_task_tracked_locked(entry, task)

    def _mark_close_unresolved_locked(self, entry):
        """finalize 不变量破坏时保留 entry，避免 _wait_idle 误报 idle。"""
        try:
            self._unresolved_close_entries.add(entry)
        except BaseException:
            logger.critical(
                "user_history 无法把 entry 加入 unresolved 集合: %s",
                entry.user_id, exc_info=True,
            )
        try:
            self._refresh_idle_locked()
        except BaseException:
            logger.critical(
                "user_history 标记 unresolved 后刷新 idle 事件异常: %s",
                entry.user_id, exc_info=True,
            )

    def _release_entry(self, entry):
        close_needed = False
        with self._state_lock:
            if entry.active <= 0:
                logger.error("user_history entry active 计数异常: %s", entry.user_id)
                return
            entry.active -= 1
            self._active_total -= 1
            if entry.active == 0:
                self._active_entries.discard(entry)
            if entry.retired and entry.active == 0:
                close_needed = self._claim_close_locked(entry)
            self._refresh_idle_locked()
        if close_needed:
            self._start_close(entry)

    async def _discard_candidate(self, entry):
        """丢弃未入缓存的候选；等待关闭尝试完成后调用方再释放 opens。"""
        with self._state_lock:
            close_needed = self._claim_close_locked(entry)
            self._refresh_idle_locked()
        if close_needed:
            try:
                await self._close_entry(entry)
            finally:
                # 防御性兜底：协程未执行或未完成 finalize 时结算 pending。
                # 若已有其他 task 持有 owner，不能抢结算。
                with self._state_lock:
                    if (entry.close_counted
                            and entry.close_owner_task is None
                            and entry.close_task is None):
                        entry.close_attempted = True
                        finalized = False
                        try:
                            finalized = self._finalize_close_locked(entry, ok=False)
                        except BaseException:
                            logger.critical(
                                "user_history discard candidate 兜底 finalize 失败: %s",
                                entry.user_id, exc_info=True,
                            )
                        if not finalized and entry.close_counted:
                            logger.critical(
                                "user_history discard candidate 兜底 finalize 返回 False 且 close_counted=True: %s",
                                entry.user_id,
                            )
                            self._mark_close_unresolved_locked(entry)

    async def _wait_idle(self, timeout):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            with self._state_lock:
                if (self._active_total == 0 and self._pending_closes == 0
                        and self._opens_in_progress == 0
                        and not self._unresolved_close_entries):
                    return True
                # 事件可能刚刚被置位后又被新候选清掉，等待返回后必须重新核对计数。
                self._idle_event.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(self._idle_event.wait(), remaining)
            except asyncio.TimeoutError:
                break

        with self._state_lock:
            if (self._active_total == 0 and self._pending_closes == 0
                    and self._opens_in_progress == 0
                    and not self._unresolved_close_entries):
                return True
            active = len(self._active_entries)
            keys = {e.user_id for e in self._active_entries}
            pending = self._pending_closes
            opens = self._opens_in_progress
        logger.warning(
            "UserHistoryManager shutdown 等待超时: active_entries=%s pending_closes=%s "
            "opens_in_progress=%s keys=%s",
            active, pending, opens, sorted(keys)[:20],
        )
        return False

    async def _create_history_entry(self, user_id):
        connection = await create_psycopg_connection()
        try:
            history = PostgresChatMessageHistory(
                "user_history",
                user_id,
                async_connection=connection,
            )
            return _HistoryEntry(user_id, history=history, connection=connection)
        except BaseException:
            try:
                await connection.close()
            except BaseException as exc:  # 取消也要等关闭尝试结束，opens 才能释放
                if isinstance(exc, asyncio.CancelledError):
                    logger.warning("关闭候选 user_history 连接被取消: %s", user_id)
                else:
                    logger.exception("关闭候选 user_history 连接失败: %s", user_id)
            raise

    async def _acquire_history(self, user_id):
        with self._state_lock:
            if self._closing:
                raise RuntimeError("UserHistoryManager is shutting down")
            entry = self._history_entries.get(user_id)
            if entry is not None:
                self._activate_locked(entry)
                return entry
            self._opens_in_progress += 1
            self._refresh_idle_locked()

        candidate = None
        result = None
        opens_held = True
        try:
            candidate = await self._create_history_entry(user_id)

            with self._state_lock:
                if self._closing:
                    result = None
                else:
                    entry = self._history_entries.get(user_id)
                    if entry is not None:
                        self._activate_locked(entry)
                        result = entry
                    else:
                        self._history_entries[user_id] = candidate
                        self._activate_locked(candidate)
                        self._opens_in_progress -= 1
                        opens_held = False
                        self._refresh_idle_locked()
                        return candidate

            # 候选不能入缓存：先等待关闭尝试结束后，再释放 opens。
            try:
                await self._discard_candidate(candidate)
            finally:
                with self._state_lock:
                    self._opens_in_progress -= 1
                    opens_held = False
                    self._refresh_idle_locked()

            if self._closing:
                raise RuntimeError("UserHistoryManager is shutting down")
            return result
        except BaseException:
            if result is not None:
                self._release_entry(result)
                result = None
            if candidate is not None and opens_held:
                try:
                    await self._discard_candidate(candidate)
                except BaseException:
                    logger.exception("放弃候选 user_history 时关闭失败: %s", user_id)
            raise
        finally:
            if opens_held:
                with self._state_lock:
                    self._opens_in_progress -= 1
                    opens_held = False
                    self._refresh_idle_locked()

    def _retire_entry(self, user_id, expected_entry):
        """只退休本次操作对应的 entry，不能误删后来创建的新 entry。"""
        close_needed = False
        with self._state_lock:
            if self._history_entries.get(user_id) is not expected_entry:
                self._refresh_idle_locked()
                return
            self._history_entries.pop(user_id, None)
            expected_entry.retired = True
            if expected_entry.active == 0:
                close_needed = self._claim_close_locked(expected_entry)
            self._refresh_idle_locked()
        if close_needed:
            self._start_close(expected_entry)

    async def get_user_history(self, user_id: str):
        """兼容旧调用：返回 history 对象；请求级使用请走消息/清空方法。"""
        entry = await self._acquire_history(user_id)
        try:
            return entry.history
        finally:
            self._release_entry(entry)

    async def get_user_history_messages(self, user_id: str):
        entry = await self._acquire_history(user_id)
        try:
            async with entry.op_lock:
                messages = await entry.history.aget_messages()
                logger.info(f"用户ID: {user_id}, 历史消息: {messages}")

                if messages is None or len(messages) == 0:
                    return []

                run_ids = []
                for message in messages:
                    if isinstance(message, AIMessage):
                       run_ids.append(message.id)

                logger.info(f"用户ID: {user_id}, 历史消息ai run_ids: {run_ids}")

                if len(run_ids) > 0:
                    async for db_session in get_db():
                        ai_ext_message_service = AiExtMessageService(db_session)
                        ai_ext_messages = await ai_ext_message_service.get_by_run_ids(run_ids)

                        logger.info(f"用户ID: {user_id}, 历史消息ai ai_ext_messages: {ai_ext_messages}")

                        for message in messages:
                            if isinstance(message, AIMessage):
                                run_id = message.id
                                for ai_ext_message in ai_ext_messages:
                                    if ai_ext_message.run_id == run_id:
                                        import re
                                        import json
                                        import ast
                                        logger.info(f"用户ID: {user_id}, 历史消息ai ai_exai_ext_message.ext_contextt_messages: {ai_ext_message.ext_context}")
                                        # ext_context_str = re.sub(r"UUID\(['\"]([^'\"]*)['\"]\)", r'"\1"', ai_ext_message.ext_context)
                                        ext_context_str = ai_ext_message.ext_context
                                        # logger.info(f"用户ID: {user_id}, 历史消息ai ext_context_str: {ext_context_str}")
                                        # 在 json.loads 之前添加处理逻辑
                                        # ext_context_str = re.sub(r"'([^']*)':", r'"\1":', ext_context_str)  # 替换键的单引号
                                        # ext_context_str = re.sub(r":\s*'([^']*)'", r': "\1"', ext_context_str)  # 替换值的单引号
                                        ext_dict = ast.literal_eval(ext_context_str)
                                        logger.info(f"用户ID: {user_id}, 历史消息解析后: {ext_dict}")
                                        file_info_list = []
                                        for key, value in ext_dict.items():
                                            file_info = value
                                            file_info_list.append(file_info)
                                        logger.info(f"用户ID: {user_id}, 历史消息解析后file_info_list: {file_info_list}")
                                        message.response_metadata["file_info_list"] = file_info_list
                                        break

                return messages
        finally:
            self._release_entry(entry)

    async def delete_user_history_messages(self, user_id: str):
        entry = await self._acquire_history(user_id)
        try:
            async with entry.op_lock:
                await entry.history.aclear()
        finally:
            self._release_entry(entry)
        self._retire_entry(user_id, entry)

    async def append_exchange(self, user_id: str, human_message, ai_message) -> None:
        """追加一问一答：一次 aadd_messages 提交，失败回滚，不产生半截记录。

        与 get_user_history_messages / delete_user_history_messages 共用 entry.op_lock；
        连接取自历史管理器自己的 entry，不新开连接，关闭统计沿用 acquire/release。
        """
        entry = await self._acquire_history(user_id)
        try:
            async with entry.op_lock:
                await entry.history.aadd_messages([human_message, ai_message])
        except BaseException:
            # aadd_messages 异常时库本身不回滚，连接会停在 aborted transaction，
            # 不清掉的话后续读写都会失败。
            try:
                await entry.connection.rollback()
            except BaseException as rollback_exc:
                if isinstance(rollback_exc, asyncio.CancelledError):
                    raise
                logger.exception("回滚 user_history 追加失败: %s", user_id)
            raise
        finally:
            self._release_entry(entry)

    async def aclose_user(self, user_id: str):
        close_needed = False
        with self._state_lock:
            entry = self._history_entries.pop(user_id, None)
            if entry is None:
                return
            entry.retired = True
            if entry.active == 0:
                close_needed = self._claim_close_locked(entry)
            self._refresh_idle_locked()
        if close_needed:
            self._start_close(entry)

    def _build_close_report_locked(self, batch, started, waited):
        loop = asyncio.get_running_loop()
        errors = []
        attempted = closed = failed = pending = unknown = registration_failed = 0

        for entry in batch:
            if not entry.close_attempted:
                continue
            attempted += 1
            if entry.close_finalized:
                if entry.closed:
                    closed += 1
                elif entry.close_failed:
                    failed += 1
                else:
                    unknown += 1
                    errors.append(f"finalize 状态异常: {entry.user_id}")
                continue

            live = (
                (entry.close_owner_task is not None
                 and not entry.close_owner_task.done())
                or (entry.close_task is not None
                    and not entry.close_task.done())
            )
            if live:
                pending += 1
            else:
                unknown += 1
            if entry.close_registration_failed:
                registration_failed += 1

        unresolved = pending + unknown
        if attempted != closed + failed + pending + unknown:
            errors.append("attempted 分类等式不成立")
            logger.critical(
                "user_history CloseReport attempted 分类不一致: attempted=%s closed=%s "
                "failed=%s pending=%s unknown=%s",
                attempted, closed, failed, pending, unknown,
            )

        pending_closes = self._pending_closes
        pending_entries = len(self._pending_close_entries)
        unattributed = abs(pending_closes - pending_entries)
        if unattributed:
            errors.append(
                f"pending 计数与 Entry 集合不一致: {pending_closes}/{pending_entries}"
            )
            logger.critical(
                "user_history CloseReport pending 不一致: pending_closes=%s pending_entries=%s",
                pending_closes, pending_entries,
            )

        active_leases = self._active_total
        opens = self._opens_in_progress
        tracked_tasks = len(self._close_tasks)
        live_tasks = sum(1 for task in self._close_tasks if not task.done())
        timed_out = not waited
        complete = (
            not timed_out
            and not errors
            and pending == 0
            and unknown == 0
            and unattributed == 0
            and live_tasks == 0
            and pending_closes == 0
            and pending_entries == 0
            and active_leases == 0
            and opens == 0
        )
        ok = complete and failed == 0 and closed == attempted
        elapsed_ms = (loop.time() - started) * 1000.0

        return CloseReport(
            manager="UserHistoryManager",
            attempted=attempted,
            closed=closed,
            failed=failed,
            pending=pending,
            unknown=unknown,
            unresolved=unresolved,
            registration_failed=registration_failed,
            timed_out=timed_out,
            complete=complete,
            ok=ok,
            elapsed_ms=elapsed_ms,
            pending_closes=pending_closes,
            pending_entries=pending_entries,
            active_leases=active_leases,
            opens_in_progress=opens,
            tracked_tasks=tracked_tasks,
            live_tasks=live_tasks,
            unattributed_pending=unattributed,
            errors=tuple(errors),
        )

    async def aclose_all(self) -> CloseReport:
        """应用关闭：退休全部 history entry，等待关闭完成，并返回本批次 CloseReport。"""
        async with self._aclose_lock:
            loop = asyncio.get_running_loop()
            started = loop.time()
            batch = set()
            try:
                with self._state_lock:
                    batch.update(self._history_entries.values())
                    batch.update(self._pending_close_entries)
                    batch.update(self._close_task_entries.values())
                    batch.update(self._unresolved_close_entries)
                    self._active_close_batch = batch
                    self._closing = True
                    entries = list(self._history_entries.values())
                    self._history_entries.clear()
                    close_list = []
                    for entry in entries:
                        entry.retired = True
                        if entry.active == 0 and self._claim_close_locked(entry):
                            close_list.append(entry)
                    self._refresh_idle_locked()
                for entry in close_list:
                    self._start_close(entry)
                waited = await self._wait_idle(self.CLOSE_TIMEOUT)
                with self._state_lock:
                    report = self._build_close_report_locked(batch, started, waited)
                    self._active_close_batch = None
                return report
            finally:
                with self._state_lock:
                    self._active_close_batch = None
