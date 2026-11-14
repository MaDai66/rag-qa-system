
import asyncio
from datetime import datetime, timezone
import uuid
from fastapi import Depends
from langchain_community.document_loaders import PyPDFLoader, TextLoader, Docx2txtLoader
from src.handler.vector.chunk_policy import build_quality, enforce_bounds
from src.handler.vector.table_loader import SUPPORTED_TABLE_EXT, load_table_documents
from src.schemas.chunk_dto import ChunkDTO
from src.db.pg_db import get_db
from src.services.chunk_service import ChunkService
from src.utils.logger import get_logger
logger = get_logger(__name__)

# 白名单只有这一份，files.py 从这里导入，避免两处各写一个然后漂移。
TEXT_EXTENSIONS = {".docx", ".pdf", ".txt"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | SUPPORTED_TABLE_EXT

# 切分参数不在这里，只在 chunk_policy 一处。这里只负责按扩展名取原始单元，
# 之后超长切分、过短合并全部走 chunk_policy.enforce_bounds，所有类型同一套。


class PartitionHandler:    
    def __init__(self):
        pass

    async def file_partition(self, file_id, file_name,file_path,file_extension):
        """解析文件、写 chunk 表，返回质量报告（块数 / 块长 / 丢弃 / 敏感信息命中）。

        解析失败直接抛异常，由 files.py 回滚。原来这里把所有异常吞掉返回 None，
        调用方不看返回值，于是 xlsx 上传报"成功"但一个块都没有。
        """
        try:
            logger.info(f"分割 fileId={file_id},路径={file_path} to chunk")

            # 第一步：取原始单元。表格一行一个，普通文本整篇进来。
            # 这一步是唯一按扩展名分叉的地方，分叉的只是「怎么读」，
            # 后续的切分规格完全一致。
            if file_extension in SUPPORTED_TABLE_EXT:
                raw_docs = load_table_documents(file_path, file_extension)
            elif file_extension == ".docx":
                raw_docs = Docx2txtLoader(file_path).load()
            elif file_extension == ".pdf":
                raw_docs = PyPDFLoader(file_path).load()
            elif file_extension == ".txt":
                raw_docs = TextLoader(file_path, encoding="utf-8").load()
            else:
                raise ValueError(f"不支持的文件类型：{file_extension}")

            # 第二步：统一规格。超长的切、过短的并，参数只在 chunk_policy 里。
            split_docs, stats = enforce_bounds(raw_docs, label=file_name)
            
            chunks_to_insert = []
            for i, doc in enumerate(split_docs):
                chunk_dto = ChunkDTO(
                    uuid=uuid.uuid1(),
                    file_id=file_id,
                    file_name=file_name,
                    context=doc.page_content,
                    index=i,
                    status=0,
                    create_time=datetime.now(timezone.utc)
                )
                chunks_to_insert.append(chunk_dto)
            
             # 分批次批量插入
            batch_size = 1000  # 每批插入的记录数
            total_chunks = len(chunks_to_insert)
            success_count = 0
            
            async for db in get_db():
                chunk_service = ChunkService(db)

                for i in range(0, total_chunks, batch_size):
                    batch = chunks_to_insert[i:i + batch_size]
                    batch_num = i // batch_size + 1
                    total_batches = (total_chunks + batch_size - 1) // batch_size
                    # 某一批插失败不再跳过去接着插：留下半套数据，调用方还以为成功。
                    # 直接抛出去，files.py 会按 file_id 把已写入的部分清掉。
                    await chunk_service.batch_create(batch)
                    success_count += len(batch)
                    logger.info(f"批次 {batch_num}/{total_batches} 插入成功，"
                              f"本批 {len(batch)} 条，累计 {success_count}/{total_chunks} 条")

                    # 添加短暂延迟避免数据库压力过大
                    await asyncio.sleep(0.1)

                logger.info(f"文件 {file_name} 分割完成，总共插入 {success_count}/{total_chunks} 个 chunks")

            # 一个块都没写进去，等同于失败。空文件、扫描版 PDF（无文字层）、
            # 整表合并单元格都会走到这里，必须让调用方知道，不能报成功。
            if success_count == 0:
                raise ValueError("没有解析出任何文本块（文件可能是空的、扫描版或纯图片）")
            return build_quality(split_docs, stats)

        # 以前这里 print 完 return None，调用方又从不看返回值，
        # 结果就是任何一种解析失败对外都表现为「上传成功、0 个块」。
        except Exception as e:
            logger.exception(f"文件 {file_path} 解析或入库失败: {e}")
            raise

    