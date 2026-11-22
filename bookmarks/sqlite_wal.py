"""启动时把 SQLite 切到 WAL，而不是只提示。

后台任务每次执行都会写一条 ``TaskRun``，rollback journal 下并发写会互相阻塞。
把这项要求留在部署手册里是「希望」不是「保证」——这里在进程启动时直接检查并
切换；切换失败（只读挂载、网络文件系统、事务中打开等）才退回到 ``bookmarks.W002``
的提示。设置 ``LD_AUTO_ENABLE_WAL=False`` 可以关掉自动切换。
"""

import logging

from django.conf import settings
from django.db.backends.signals import connection_created
from django.dispatch import receiver

logger = logging.getLogger(__name__)


def ensure_wal_mode(connection=None) -> str:
    """尽最大努力把 SQLite 切到 WAL；返回最终 journal mode（不适用时返回空串）。"""
    if not getattr(settings, "USE_SQLITE", False):
        return ""
    if not getattr(settings, "LD_AUTO_ENABLE_WAL", True):
        return ""

    if connection is None:
        from django.db import connections

        connection = connections["default"]
    try:
        if connection.vendor != "sqlite":
            return ""
        # PRAGMA journal_mode 不能在事务里跑
        if connection.in_atomic_block:
            return ""
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode;")
            row = cursor.fetchone()
            mode = (row[0] or "").lower() if row else ""
            if mode in ("wal", "memory"):
                return mode

            cursor.execute("PRAGMA journal_mode=wal;")
            row = cursor.fetchone()
            new_mode = (row[0] or "").lower() if row else ""
            if new_mode == "wal":
                logger.info("SQLite journal mode switched to WAL")
            else:
                logger.warning(
                    "Could not switch SQLite journal mode to WAL (mode=%s)", new_mode
                )
            return new_mode
    except Exception:
        logger.warning("Failed to enable SQLite WAL mode at startup", exc_info=True)
        return ""


@receiver(connection_created)
def _ensure_wal_on_connection(connection=None, **kwargs):
    """连接建立时顺手切换。

    放在 ready() 里会被 Django 判成「应用初始化阶段访问数据库」并告警，而且
    migrate 时数据库可能还不存在；连上之后再处理最稳。
    """
    ensure_wal_mode(connection)
