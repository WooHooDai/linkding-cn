"""部署自检：SQLite 没开 WAL 时给出提示（P2-5）。

后台任务每次执行都会写一条 ``TaskRun``，SQLite 默认的 rollback journal 在
高并发写入时会互相阻塞；``LD_DB_JOURNAL_MODE=wal`` 是常规做法。代码不去改
journal mode（改库文件属性应该由部署方明确决定），只在这里把「没开」报出来。

"""

from django.core.checks import Warning, register
from django.db import connections


def _journal_mode():
    conn = connections["default"]
    if conn.vendor != "sqlite":
        return None
    with conn.cursor() as cursor:
        cursor.execute("PRAGMA journal_mode;")
        row = cursor.fetchone()
    return (row[0] or "").lower() if row else ""


# 不加 tag：带 database tag 的检查只有传 --database 才会跑，这里要每次 check 都提示
@register()
def check_sqlite_journal_mode(app_configs, **kwargs):
    try:
        mode = _journal_mode()
    except Exception:
        return []
    if mode is None or mode in ("wal", "memory"):
        return []
    return [
        Warning(
            "SQLite 未开启 WAL：后台任务每次执行都会写 TaskRun，"
            "rollback journal 下并发写容易互相阻塞。",
            hint="启动时会自动尝试切到 WAL；这条报出来说明自动切换失败了"
            "（只读挂载、网络文件系统等）。可手动执行 `python manage.py enable_wal`，"
            "或用 `PRAGMA journal_mode` 复核；确认不需要 WAL 时可设 "
            "LD_AUTO_ENABLE_WAL=False 关掉自动切换。",
            id="bookmarks.W002",
        )
    ]
