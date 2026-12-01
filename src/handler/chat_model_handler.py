import asyncio
import json
import threading
from langchain_core.runnables import RunnableWithMessageHistory
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_postgres import PostgresChatMessageHistory
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
import urllib
import psycopg
from src.schemas.ai_ext_message_dto import AiExtMessageDTO
from src.services.ai_ext_message_service import AiExtMessageService
from src.core.constant import (
    EMBEDDINGS_PATH, KEEP_RETRIEVAL_ORDER, LLM_MODEL, RAG_SUFFIX, RERANK_CANDIDATES,
    RERANK_ENABLED, RERANK_MODEL_PATH, RRF_ENABLED, SEARCH_MODE, THRESHOLD_FULLTEXT,
    THRESHOLD_VECTOR, TOP_N,
)
from src.db.pg_db import get_db,create_psycopg_connection
from src.handler.llm_model.llm_factory import LLMFactory
from src.handler.prompt.prompt_template import CustomPromptTemplate
from src.handler.search import EmbeddingSearch, SearchMode, search_handler_map
from src.services.chunk_service import ChunkService
from src.services.collection_auth import CollectionAuthService
from src.services.data_dictionary_service import DataDictionaryService
from singleton_decorator import singleton
from langchain_core.messages import AIMessage, HumanMessage
from src.core.close_report import CloseReport
from src.core.embedding_manager import get_embeddings
from src.utils.logger import get_logger
from src.utils.serializers import json_serializer
from sqlalchemy.ext.asyncio import AsyncSession
from src.handler.callback_handler import CustomCallbackHandler
logger = get_logger(__name__)


class _ChainEntry:
    """一条 user/RAG chain 及其独立 psycopg 连接。"""

    __slots__ = (
        "key", "chain", "connection", "active", "retired",
        "close_started", "close_counted", "closed", "close_failed", "close_finalized",
        "close_task", "close_owner_task", "close_attempted", "close_registration_failed",
    )

    def __init__(self, key, chain=None, connection=None):
        self.key = key
        self.chain = chain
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


class CollectionAccessDenied(Exception):
    """知识库访问被拒绝（B2-B，Handler 层二次授权失败）。

    reason 是内部授权原因（user_disabled / collection_not_found / no_read_grant 等），
    只允许写服务端日志，绝不回传客户端；客户端统一收到 HTTP 403 + 通用文案。
    其他模型调用异常、检索异常不得复用本异常，以免被路由层误判成权限拒绝。
    """

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Collection access denied: {reason}")


@singleton
class ChatModelHandler:
    CLOSE_TIMEOUT = 5.0

    def __init__(self):
        self.llm = None
        self.llm_model = None
        self.callbacks = [CustomCallbackHandler()]

        # chain key -> _ChainEntry
        self._chain_entries = {}
        # 保护 entries / active / retired / epoch / closing / pending 的短临界区。
        # 这里使用同步锁：临界区内没有 await，避免任务取消造成 active 计数不归零。
        self._state_lock = threading.Lock()
        self._init_meta_lock = threading.Lock()
        self._init_locks = {}  # chain_key -> [asyncio.Lock, refcount]
        self._epoch = 0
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
                "chain pending 计数不一致(%s): pending_closes=%s pending_entries=%s",
                context, self._pending_closes, len(self._pending_close_entries),
            )

    def assert_can_start_lifespan(self):
        """方案 A：同一进程只支持一次 lifespan，拒绝复用已使用/已关闭的 singleton。"""
        with self._state_lock:
            if self._lifespan_started:
                raise RuntimeError(
                    "ChatModelHandler 的 lifespan 已经启动过；同一进程不支持重复 lifespan，请重启进程"
                )
            if (self._closing or self._chain_entries or self._active_total
                    or self._pending_closes or self._opens_in_progress
                    or self._unresolved_close_entries):
                raise RuntimeError(
                    "ChatModelHandler 已使用或已关闭；同一进程不支持重复 lifespan，请重启进程"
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
                "chain pending/close_counted 不一致: key=%s pending_closes=%s",
                entry.key, self._pending_closes,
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
            logger.warning("关闭 chain 连接被取消: %s", entry.key)
            raise
        except Exception:
            logger.exception("关闭 chain 连接失败: %s", entry.key)
        except BaseException:
            logger.exception("关闭 chain 连接被中断: %s", entry.key)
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
                                "chain close finalize 失败，未按成功处理: %s",
                                entry.key, exc_info=True,
                            )
                        if not finalized and entry.close_counted:
                            logger.critical(
                                "chain close finalize 返回 False 且 close_counted=True: %s",
                                entry.key,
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
                    "chain close task 兜底 finalize 失败，未按成功处理: %s",
                    entry.key, exc_info=True,
                )
            if not finalized and entry.close_counted:
                logger.critical(
                    "chain close task 兜底 finalize 返回 False 且 close_counted=True: %s",
                    entry.key,
                )
                self._mark_close_unresolved_locked(entry)
        if task.cancelled():
            logger.warning("chain 连接关闭任务被取消")
        else:
            exc = task.exception()
            if exc is not None:
                logger.error("chain 连接关闭任务异常: %s", type(exc).__name__)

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
                        "chain 关闭未调度 coroutine 失败: %s",
                        entry.key, exc_info=True,
                    )
                finalized = False
                try:
                    finalized = self._finalize_close_locked(entry, ok=False)
                except BaseException:
                    logger.critical(
                        "chain 创建 close task 失败后 finalize 异常，未按成功处理: %s",
                        entry.key, exc_info=True,
                    )
                if not finalized and entry.close_counted:
                    logger.critical(
                        "chain 创建 close task 失败后 finalize 返回 False 且 close_counted=True: %s",
                        entry.key,
                    )
                    self._mark_close_unresolved_locked(entry)
                if isinstance(exc, RuntimeError):
                    logger.exception("无法创建 chain 连接关闭任务: %s", entry.key)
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
                    "chain 登记 close task 被取消，entry 标记为 unresolved: %s",
                    entry.key, exc_info=True,
                )
                raise
            except Exception:
                self._mark_close_registration_failed_locked(entry, task)
                task.cancel()
                logger.critical(
                    "chain 登记 close task 失败，entry 标记为 unresolved: %s",
                    entry.key, exc_info=True,
                )
                return None
            except BaseException:
                self._mark_close_registration_failed_locked(entry, task)
                task.cancel()
                logger.critical(
                    "chain 登记 close task 被中断，entry 标记为 unresolved: %s",
                    entry.key, exc_info=True,
                )
                raise

    def _keep_close_task_tracked_locked(self, entry, task):
        """登记失败后尽量保留 task 引用；不改变 pending/entry 结算。"""
        try:
            if entry.close_task is not task:
                entry.close_task = task
        except BaseException:
            logger.critical(
                "chain 登记失败后无法写回 entry.close_task: %s",
                entry.key, exc_info=True,
            )
        try:
            self._close_tasks.add(task)
        except BaseException:
            logger.critical(
                "chain 登记失败后无法保留 task 引用: %s",
                entry.key, exc_info=True,
            )

    def _mark_close_registration_failed_locked(self, entry, task):
        """登记失败：标记 unresolved、保留 task 引用，不做提前 finalize。"""
        entry.close_registration_failed = True
        try:
            self._unresolved_close_entries.add(entry)
        except BaseException:
            logger.critical(
                "chain 登记失败后无法加入 unresolved 集合: %s",
                entry.key, exc_info=True,
            )
        try:
            self._refresh_idle_locked()
        except BaseException:
            logger.critical(
                "chain 登记失败后刷新 idle 事件异常: %s",
                entry.key, exc_info=True,
            )
        self._keep_close_task_tracked_locked(entry, task)

    def _mark_close_unresolved_locked(self, entry):
        """finalize 不变量破坏时保留 entry，避免 _wait_idle 误报 idle。"""
        try:
            self._unresolved_close_entries.add(entry)
        except BaseException:
            logger.critical(
                "chain 无法把 entry 加入 unresolved 集合: %s",
                entry.key, exc_info=True,
            )
        try:
            self._refresh_idle_locked()
        except BaseException:
            logger.critical(
                "chain 标记 unresolved 后刷新 idle 事件异常: %s",
                entry.key, exc_info=True,
            )

    def _release_chain(self, entry):
        close_needed = False
        with self._state_lock:
            if entry.active <= 0:
                logger.error("chain entry active 计数异常: %s", entry.key)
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
                                "chain discard candidate 兜底 finalize 失败: %s",
                                entry.key, exc_info=True,
                            )
                        if not finalized and entry.close_counted:
                            logger.critical(
                                "chain discard candidate 兜底 finalize 返回 False 且 close_counted=True: %s",
                                entry.key,
                            )
                            self._mark_close_unresolved_locked(entry)

    # ---------- 初始化锁（按 chain key，引用计数清理） ----------
    def _get_init_lock(self, key):
        with self._init_meta_lock:
            slot = self._init_locks.get(key)
            if slot is None:
                slot = [asyncio.Lock(), 0]
                self._init_locks[key] = slot
            slot[1] += 1
            return slot[0]

    def _drop_init_lock(self, key, lock):
        with self._init_meta_lock:
            slot = self._init_locks.get(key)
            if slot is not None and slot[0] is lock:
                slot[1] -= 1
                if slot[1] <= 0:
                    self._init_locks.pop(key, None)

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
            keys = {e.key for e in self._active_entries}
            pending = self._pending_closes
            opens = self._opens_in_progress
        logger.warning(
            "ChatModelHandler shutdown 等待超时: active_entries=%s pending_closes=%s "
            "opens_in_progress=%s keys=%s",
            active, pending, opens, sorted(keys)[:20],
        )
        return False

    async def _init_llm_model(self):
        async for db_session in get_db():
            dict_service = DataDictionaryService(db_session)
            dict = await dict_service.get_by_key(LLM_MODEL)
            self.llm_model = dict.value if dict else None

        logger.info("init_chain")

        # 使用工厂创建模型实例
        llm_instance = LLMFactory.create_model(self.llm_model)
        self.llm = await llm_instance.init_llm_model()

    async def _create_chain_entry(self, user_id, chain_key, is_rag):
        await self._init_llm_model()

        prompt = await CustomPromptTemplate().create_prompt(is_rag)
        chain = prompt | self.llm

        connection = None
        try:
            connection = await create_psycopg_connection()
            entry = _ChainEntry(chain_key, connection=connection)
            entry.chain = RunnableWithMessageHistory(
                chain,
                lambda session_id: PostgresChatMessageHistory(
                    "user_history",
                    session_id,
                    async_connection=entry.connection,
                ),
                input_messages_key="question",
                history_messages_key="chat_history",
                vebose=True,
            )
            return entry
        except BaseException:
            if connection is not None:
                try:
                    await connection.close()
                except BaseException as exc:  # 取消也要等关闭尝试结束，opens 才能释放
                    if isinstance(exc, asyncio.CancelledError):
                        logger.warning("关闭候选 chain 连接被取消: %s", chain_key)
                    else:
                        logger.exception("关闭候选 chain 连接失败: %s", chain_key)
            raise

    async def _acquire_chain(self, user_id, is_rag=False):
        chain_key = user_id + (RAG_SUFFIX if is_rag else "")
        init_lock = self._get_init_lock(chain_key)
        try:
            async with init_lock:
                while True:
                    with self._state_lock:
                        if self._closing:
                            raise RuntimeError("ChatModelHandler is shutting down")
                        entry = self._chain_entries.get(chain_key)
                        if entry is not None:
                            self._activate_locked(entry)
                            return entry
                        self._opens_in_progress += 1
                        self._refresh_idle_locked()
                        epoch = self._epoch

                    candidate = None
                    result = None
                    opens_held = True
                    try:
                        candidate = await self._create_chain_entry(
                            user_id, chain_key, is_rag
                        )

                        with self._state_lock:
                            if self._closing or self._epoch != epoch:
                                result = None
                            else:
                                entry = self._chain_entries.get(chain_key)
                                if entry is not None:
                                    self._activate_locked(entry)
                                    result = entry
                                else:
                                    self._chain_entries[chain_key] = candidate
                                    self._activate_locked(candidate)
                                    self._opens_in_progress -= 1
                                    opens_held = False
                                    self._refresh_idle_locked()
                                    return candidate

                        # 候选不能入缓存：先等待关闭尝试结束，再释放 opens。
                        try:
                            await self._discard_candidate(candidate)
                        finally:
                            with self._state_lock:
                                self._opens_in_progress -= 1
                                opens_held = False
                                self._refresh_idle_locked()

                        if self._closing:
                            raise RuntimeError("ChatModelHandler is shutting down")
                        if result is not None:
                            return result
                        # epoch 已变化：清掉旧候选后在同一个 key lock 内重试
                    except BaseException:
                        if result is not None:
                            self._release_chain(result)
                            result = None
                        if candidate is not None and opens_held:
                            try:
                                await self._discard_candidate(candidate)
                            except BaseException:
                                logger.exception("放弃候选 chain 时关闭失败: %s", chain_key)
                        raise
                    finally:
                        if opens_held:
                            with self._state_lock:
                                self._opens_in_progress -= 1
                                opens_held = False
                                self._refresh_idle_locked()
        finally:
            self._drop_init_lock(chain_key, init_lock)

    async def init_chain(self, user_id, is_rag=False):
        """兼容旧调用：返回 chain；请求级使用请走 get_response/get_rag_response。"""
        entry = await self._acquire_chain(user_id, is_rag)
        try:
            return entry.chain
        finally:
            self._release_chain(entry)

    def _uses_patched_init_chain(self):
        """兼容测试对实例 init_chain 的 mock；真实运行时走 acquire/release。"""
        method = self.init_chain
        return not (
            getattr(method, "__self__", None) is self
            and getattr(method, "__func__", None) is type(self).init_chain
        )

    async def get_response(self, user_id, message):
        if self._uses_patched_init_chain():
            chain = await self.init_chain(user_id, False)
            return await self._get_response_with_chain(user_id, message, chain)

        entry = await self._acquire_chain(user_id, False)
        try:
            return await self._get_response_with_chain(user_id, message, entry.chain)
        finally:
            self._release_chain(entry)

    async def _get_response_with_chain(self, user_id, message, chain):
        user_message =  HumanMessage(content=message)

        config = {"configurable": {"session_id": user_id}}
        response = await chain.ainvoke({"question": user_message}, config=config)
        result = {}
        # 检查 response 类型并提取内容
        if isinstance(response, AIMessage):
            result["content"]=response.content  # 使用属性访问内容
        elif isinstance(response, dict) and "content" in response:
            result["content"]=response["content"]
        else:
            raise ValueError("Unexpected response type")
        result["file_info_list"] = ""
        return result
        
        
    async def get_rag_response(self, user_id, collection_id,message,db):
        # Handler 层二次授权（B2-B）：任何调用入口（含未来新增的脚本、定时任务、新路由）
        # 都必须先过这道闸。检查在初始化 LLM 链、向量/全文检索、RRF、重排、LLM 调用之前；
        # 拒绝时抛业务异常，由路由层统一转 HTTP 403，不在此处继续执行任何后续步骤。
        access = await CollectionAuthService(db).can_access(user_id, collection_id)
        if not access.allowed:
            raise CollectionAccessDenied(access.reason)

        if self._uses_patched_init_chain():
            chain = await self.init_chain(user_id, True)
            return await self._get_rag_response_with_chain(
                user_id, collection_id, message, db, chain
            )

        entry = await self._acquire_chain(user_id, True)
        try:
            return await self._get_rag_response_with_chain(
                user_id, collection_id, message, db, entry.chain
            )
        finally:
            self._release_chain(entry)

    async def _get_rag_response_with_chain(self, user_id, collection_id, message, db, chain):
        user_message =  HumanMessage(content=message)

        dict_service = DataDictionaryService(db)
        # 改为串行执行，避免并发访问同一个session
        search_mode_dict = await dict_service.get_by_key(SEARCH_MODE)
        top_dict = await dict_service.get_by_key(TOP_N)
        threshold_vector_dict = await dict_service.get_by_key(THRESHOLD_VECTOR)
        threshold_fulltext_dict = await dict_service.get_by_key(THRESHOLD_FULLTEXT)
            
        
        
        search_mode = search_mode_dict.value if search_mode_dict else None
        top_n = int(top_dict.value) if top_dict else 5
        threshold_vector = float(threshold_vector_dict.value) if threshold_vector_dict and threshold_vector_dict.value else 0.5
        threshold_fulltext = float(threshold_fulltext_dict.value) if threshold_fulltext_dict and threshold_fulltext_dict.value else 0.05

        logger.info("search_mode: %s, top_n: %s, threshold_vector: %s, threshold_fulltext: %s", search_mode, top_n, threshold_vector, threshold_fulltext)

        # 评测用的改造开关，全部读自 data_dictionary，关掉即回到原始行为
        opts = await self._load_retrieval_options(dict_service, top_n)
        logger.info("检索后处理开关: %s", opts)

        if opts["rrf_enabled"] and not opts["keep_order"]:
            logger.warning("rrf_enabled=1 但 keep_retrieval_order=0：RRF 的顺序会在 _build_context 被丢掉")

        # 重排要先多召回一些候选（精排是"大候选里挑 top_n"，不是重排原有的 5 条）
        search_top_n = opts["rerank_candidates"] if opts["rerank_enabled"] else top_n

        # 根据搜索模式检索相关chunk
        chunk_ids = await self._retrieve_chunk_ids(
            collection_id, message, search_mode, search_top_n,
            threshold_vector, threshold_fulltext, opts=opts
        )

        # 构建上下文（B2-B：collection_id 参与 chunk -> file -> collection 归属校验）
        context_str, chunk_dict, context_list = await self._build_context(
            chunk_ids, db, collection_id, message=message, top_n=top_n, opts=opts)

        config = {"configurable": {"session_id": user_id},"callbacks":self.callbacks}
        response = await chain.ainvoke({"question": user_message,"context": context_str}, config=config)

          # 提取响应内容和处理引用信息
        result = await self._process_response(response, user_id, chunk_dict,db)

        # 评测需要：把检索到的原文一并返回。
        # RAGAS 的 faithfulness / context_recall / context_precision 都要拿 retrieved_contexts 当输入，
        # 而原来的响应里只有答案文本和 file_info_list（那个只有文件名，没有正文），算不了。
        result["contexts"] = context_list
        return result
    
    
    async def _retrieve_chunk_ids(self, collection_id, message, search_mode, top_n,
                             threshold_vector, threshold_fulltext, opts=None):
        """
        根据搜索模式检索相关的chunk IDs

        检索失败不再伪装成空结果：
        - 单路模式失败 -> SearchUnavailable
        - 混合模式两路都失败 -> SearchUnavailable
        - 混合模式一路失败 -> 保留另一路结果并记录降级；两路都没有结果时仍抛错
        - 未知 search_mode -> SearchUnavailable（配置错误）
        """
        # 本轮只授权修改本方法，用局部导入避免改动模块顶部 import
        from src.handler.search import SearchUnavailable

        chunk_ids = []

        if search_mode == SearchMode.FULLTEXT.value:
            search_result = await search_handler_map[SearchMode.FULLTEXT].handle(
                collection_id, message, None, top_n, threshold_fulltext, search_mode
            )
            logger.info(f"FULLTEXT search_result: {search_result}")
            if search_result:
                chunk_ids.extend([item["chunk_id"] for item in search_result])

        elif search_mode == SearchMode.EMBEDDING.value:
            # 获取全局 embeddings 实例
            try:
                embeddings_model = get_embeddings()
                query_embedding = embeddings_model.embed_query(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("EMBEDDING 向量生成失败")
                raise SearchUnavailable([SearchMode.EMBEDDING.value]) from exc
            search_result = await search_handler_map[SearchMode.EMBEDDING].handle(
                collection_id, message, query_embedding, top_n, threshold_vector, search_mode
            )
            logger.info(f"EMBEDDING search_result: {search_result}")
            if search_result:
                chunk_ids.extend([item["chunk_id"] for item in search_result])

        elif search_mode == SearchMode.HYBRID.value:
            query_embedding = None
            failures = []

            # 向量生成失败（含 embeddings 未初始化）：不执行向量 SQL，但仍然执行全文检索
            try:
                embeddings_model = get_embeddings()
                query_embedding = embeddings_model.embed_query(message)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("HYBRID 向量生成失败，降级为仅全文检索")
                failures.append(SearchMode.EMBEDDING.value)

            search_vector_result = []
            search_fulltext_result = []

            if query_embedding is None:
                try:
                    search_fulltext_result = await search_handler_map[SearchMode.FULLTEXT].handle(
                        collection_id, message, None, top_n, threshold_fulltext, SearchMode.FULLTEXT.value
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("HYBRID 全文检索失败")
                    failures.append(SearchMode.FULLTEXT.value)
                    search_fulltext_result = []
            else:
                # return_exceptions=True 保留单路成功结果；CancelledError 单独处理，不打成检索失败
                results = await asyncio.gather(
                    search_handler_map[SearchMode.EMBEDDING].handle(
                        collection_id, message, query_embedding, top_n, threshold_vector, SearchMode.EMBEDDING.value
                    ),
                    search_handler_map[SearchMode.FULLTEXT].handle(
                        collection_id, message, None, top_n, threshold_fulltext, SearchMode.FULLTEXT.value
                    ),
                    return_exceptions=True,
                )
                for channel, result in zip(
                    (SearchMode.EMBEDDING.value, SearchMode.FULLTEXT.value), results
                ):
                    if isinstance(result, asyncio.CancelledError):
                        raise result
                    if isinstance(result, BaseException):
                        logger.error("HYBRID %s 检索失败: %s", channel, result)
                        failures.append(channel)
                        continue
                    if channel == SearchMode.EMBEDDING.value:
                        search_vector_result = result or []
                    else:
                        search_fulltext_result = result or []

            if failures:
                logger.warning("检索降级：%s 通道失败，仅使用成功通道的结果", ",".join(failures))
                # 有通道不可用时，两路都没有结果不能当作「知识库没有资料」
                if not search_vector_result and not search_fulltext_result:
                    raise SearchUnavailable(failures)

            logger.info(f"HYBRID search_vector_result: {search_vector_result}")
            logger.info(f"HYBRID search_fulltext_result: {search_fulltext_result}")

            vector_ids = [item["chunk_id"] for item in (search_vector_result or [])]
            fulltext_ids = [item["chunk_id"] for item in (search_fulltext_result or [])]

            if opts and opts.get("rrf_enabled"):
                chunk_ids = self._rrf_fuse(vector_ids, fulltext_ids)
                logger.info("RRF 融合: vector=%d, fulltext=%d, fused=%d",
                            len(vector_ids), len(fulltext_ids), len(chunk_ids))
            else:
                chunk_ids = vector_ids + fulltext_ids
        else:
            raise SearchUnavailable(["config"], f"unknown search_mode={search_mode}")

        # 去重
        unique_chunk_ids = list(dict.fromkeys(chunk_ids))

        # hybrid 会返回最多 2×top_n 条（向量 top_n 条 + 全文 top_n 条），
        # 而 RRF 只改顺序不增删候选。下游只有重排那条路会截到 top_n，
        # 不重排时这些候选会原样全塞进 prompt（top_n=5 却出 7 条引用）。
        if not (opts and opts.get("rerank_enabled")):
            unique_chunk_ids = unique_chunk_ids[:top_n]

        logger.info(f"检索出来的chunk_ids: {unique_chunk_ids}")
        return unique_chunk_ids

    @staticmethod
    def _rrf_fuse(vector_ids, fulltext_ids, k=60):
        """RRF：score = Σ 1/(k + rank)。只改顺序，不增删候选。"""
        scores = {}
        first_seen = {}
        for ids in (vector_ids, fulltext_ids):
            for rank, cid in enumerate(dict.fromkeys(ids), start=1):
                first_seen.setdefault(cid, len(first_seen))
                scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
        return [cid for cid, _ in sorted(
            scores.items(), key=lambda kv: (-kv[1], first_seen[kv[0]]))]

    async def _load_retrieval_options(self, dict_service, top_n):
        """读检索后处理开关。任何一项没配都退回「原始行为」，保证关掉即回到 baseline。"""
        async def _get(key, default):
            d = await dict_service.get_by_key(key)
            v = d.value if d else None
            return v if v not in (None, "") else default

        def _flag(v):
            return str(v).strip().lower() in ("1", "true", "yes", "on")

        return {
            "keep_order": _flag(await _get(KEEP_RETRIEVAL_ORDER, "0")),
            "rerank_enabled": _flag(await _get(RERANK_ENABLED, "0")),
            "rerank_candidates": int(await _get(RERANK_CANDIDATES, max(top_n * 4, 20))),
            "rerank_model_path": await _get(RERANK_MODEL_PATH, "D:/HuggingFace/bge-reranker-base"),
            "rrf_enabled": _flag(await _get(RRF_ENABLED, "0")),
        }

    def _rerank_chunks(self, query, chunks, top_n, opts):
        """交叉编码器精排。失败时退回原顺序，不让检索整体挂掉。"""
        from src.handler.rerank import Reranker

        try:
            scores = Reranker.instance().rerank(
                query, [c.context for c in chunks], opts["rerank_model_path"])
        except Exception as e:                                        # noqa: BLE001
            logger.error(f"重排失败，退回向量顺序：{e}")
            return chunks[:top_n]

        ranked = sorted(zip(chunks, scores), key=lambda pair: pair[1], reverse=True)[:top_n]
        logger.info(f"重排后分数: {[round(s, 4) for _, s in ranked]}")
        return [c for c, _ in ranked]

    async def _build_context(self, chunk_ids, db, collection_id, message=None, top_n=None, opts=None):
        """
        根据chunk IDs构建上下文字符串和chunk字典

        collection_id 是必填归属约束（B2-B）：chunk 必须经 chunk.file_id -> file.uuid ->
        file.collection_id 归属到该知识库，跨库 / 不存在 / 归属无效的 chunk 直接丢弃，
        不因个别 chunk 不合法而把整个请求降级为无授权访问。
        message / top_n / opts 只有做「保序」「重排」改造时才用得到，
        默认全为 None 时行为跟改造前完全一致。
        """
        if not chunk_ids:
            return "", {}, []

        opts = opts or {}

        chunk_service = ChunkService(db)
        chunks = await chunk_service.get_chunks_by_ids_in_collection(chunk_ids, collection_id)

        # 只记录被过滤的数量，不记录 chunk 正文
        filtered = len(chunk_ids) - len(chunks)
        if filtered:
            logger.warning(f"_build_context 过滤跨库/无效 chunk: {filtered} 个 (collection_id={collection_id})")

        # 【改造项：保序】get_chunks_by_ids 是 `WHERE uuid IN (...)`，不带 ORDER BY，
        # 检索算出来的相关性顺序会在这一步丢掉 —— 喂给模型的 5 段变成物理存储顺序。
        # 这不只是「位置偏置」：RAGAS 的 context_precision 是按上下文顺序算 MAP 的，
        # 顺序一乱，这个指标测出来的其实是随机顺序下的下界。
        if opts.get("keep_order"):
            rank = {cid: i for i, cid in enumerate(chunk_ids)}
            chunks = sorted(chunks, key=lambda c: rank.get(c.uuid, len(rank)))

        # 【改造项：重排】交叉编码器精排：大候选 → 打分 → 取 top_n
        if opts.get("rerank_enabled") and message and len(chunks) > 1:
            chunks = self._rerank_chunks(message, chunks, top_n or len(chunks), opts)

        context_list = []
        chunk_dict = {}
        for chunk in chunks:
            context_list.append(chunk.context)
            chunk_dict[str(chunk.uuid)] = {
                "file_id": str(chunk.file_id),
                "file_name": chunk.file_name,
                "chunk_id": str(chunk.uuid)
            }
        
        context_str = "\n".join(context_list)
        logger.info(f"_build_context: 传入 {len(chunk_ids)} 个 chunk_id, 命中 {len(chunks)} 个, 过滤 {filtered} 个")

        return context_str, chunk_dict, context_list
    
    async def _process_response(self, response, user_id, chunk_dict,db):
        """
        处理LLM响应，提取内容并处理引用信息
        """
        result = {}
        
        # 提取响应内容和run_id
        if isinstance(response, AIMessage):
            content = response.content
            run_id = response.id
        elif isinstance(response, dict) and "content" in response:
            content = response["content"]
            run_id = response["id"]
        else:
            raise ValueError("Unexpected response type")
        
        result["content"] = content
        
        # 处理引用信息
        if chunk_dict:
            ext_context_str = json.dumps(chunk_dict, default=json_serializer)
            await self.add_ai_ext_message(run_id, ext_context_str,db)
            
            logger.info(f"用户ID: {user_id}, AI回复 ext_context_str: {ext_context_str}")
            logger.info(f"用户ID: {user_id}, AI回复: {chunk_dict}")
            
            # 构建文件信息列表
            file_info_list = [
                {
                    "file_id": value["file_id"],
                    "file_name": value["file_name"],
                    "chunk_id": value["chunk_id"]
                }
                for value in chunk_dict.values()
            ]
            
            logger.info(f"用户ID: {user_id}, AI回复 file_info_list: {file_info_list}")
            result["file_info_list"] = file_info_list
        
        return result
    async def add_ai_ext_message(self, run_id: str, ext_context_str: str,db: AsyncSession):
        # async for db_session in get_db():
        ai_ext_message_service = AiExtMessageService(db)
        await ai_ext_message_service.create_ext(run_id,ext_context_str)
    

    async def clear_chains(self):
        """运行时使缓存失效；不关闭仍有活动请求的 entry。"""
        close_list = []
        with self._state_lock:
            self._epoch += 1
            entries = list(self._chain_entries.values())
            self._chain_entries.clear()
            for entry in entries:
                entry.retired = True
                if entry.active == 0 and self._claim_close_locked(entry):
                    close_list.append(entry)
            self._refresh_idle_locked()
        for entry in close_list:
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
                    errors.append(f"finalize 状态异常: {entry.key}")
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
                "chain CloseReport attempted 分类不一致: attempted=%s closed=%s "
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
                "chain CloseReport pending 不一致: pending_closes=%s pending_entries=%s",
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
            manager="ChatModelHandler",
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

    async def aclose_chains(self) -> CloseReport:
        """应用关闭：退休全部 entry，等待关闭完成，并返回本批次 CloseReport。"""
        async with self._aclose_lock:
            loop = asyncio.get_running_loop()
            started = loop.time()
            batch = set()
            try:
                with self._state_lock:
                    batch.update(self._chain_entries.values())
                    batch.update(self._pending_close_entries)
                    batch.update(self._close_task_entries.values())
                    batch.update(self._unresolved_close_entries)
                    self._active_close_batch = batch
                    self._closing = True
                    self._epoch += 1
                    entries = list(self._chain_entries.values())
                    self._chain_entries.clear()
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
