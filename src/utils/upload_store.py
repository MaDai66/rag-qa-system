"""uploads 目录的唯一入口：落盘名怎么起、删库之后怎么把实体也删掉。

落盘名是「{file_id}_{原始文件名}」。加前缀有两个原因：
同名文件传两次不会互相覆盖；删的时候按 file_id 前缀就能找回自己那一份。

早期记录是裸文件名（没有前缀），所以查找时先按前缀，找不到再按原名兜底。
"""
import glob
import os

from src.config.conf import PROJECT_DIR
from src.utils.logger import get_logger

logger = get_logger(__name__)


def upload_dir() -> str:
    d = os.path.join(PROJECT_DIR, "uploads")
    os.makedirs(d, exist_ok=True)
    return d


def build_save_path(file_id, filename: str) -> str:
    """上传时的落盘路径。basename 挡掉 ../ 之类的路径穿越。"""
    return os.path.join(upload_dir(), f"{file_id}_{os.path.basename(filename)}")


def remove_upload(file_id, filename: str) -> list[str]:
    """删掉这个文件在磁盘上的实体，返回删掉的路径列表。

    只删自己那一份：先按 file_id 前缀找，找不到才按原始文件名兜底
    （兜底只对早期没有前缀的记录有意义）。
    """
    d = upload_dir()
    targets = glob.glob(os.path.join(d, f"{file_id}_*"))

    if not targets and filename:
        legacy = os.path.join(d, os.path.basename(filename))
        if os.path.exists(legacy):
            targets = [legacy]

    removed = []
    for path in targets:
        try:
            os.remove(path)
            removed.append(path)
        except OSError as e:
            logger.warning(f"删除磁盘文件失败 {path}: {e}")
    if removed:
        logger.info(f"已删除磁盘文件 {removed}")
    return removed
