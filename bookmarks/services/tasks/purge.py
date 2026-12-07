"""彻底删除的执行：延迟硬删 + 兜底清扫。

撤销窗口落在服务端：``remove`` 只写 ``purge_after`` 并入队，撤销就是清空这个
字段。Huey 没有「按 id 取消已入队任务」的 API，所以任务不靠被取消——到点后
用一条带条件的写操作自己发现意图已失效。

判定必须与删除串行化。Django 的 ``QuerySet.delete()`` 是先 SELECT 出对象、再
按主键 DELETE，撤销的 UPDATE 可以挤在这两步之间；所以这里先用一条条件 UPDATE
拿住行锁（SQLite 是库级写锁，其他库是行锁），命中才真删：

- 撤销先到：条件 UPDATE 命中 0 行，不删；
- 删除先到：撤销的 UPDATE 命中 0 行，接口按「已被别处删除」回 404。

两种顺序都不会出现「撤销成功但书签还是没了」。
"""

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import Bookmark
from bookmarks.services import task_dispatch

from .runtime import PRIORITY_CORE, logger, task


def schedule_hard_delete(bookmark_id: int):
    """按 ``LD_HARD_DELETE_DELAY_SEC`` 排一个硬删任务。"""
    delay = float(getattr(settings, "LD_HARD_DELETE_DELAY_SEC", 10))
    task_dispatch.enqueue_with_delay(
        _hard_delete_task, bookmark_id, delay=delay, priority=PRIORITY_CORE
    )


def _purge_bookmark(bookmark_id: int) -> bool:
    """单条条件删除：``purge_after`` 为空或未到期时什么都不做。"""
    with transaction.atomic():
        matched = Bookmark.objects.filter(
            id=bookmark_id, purge_after__lte=timezone.now()
        ).update(date_modified=F("date_modified"))
        if not matched:
            return False
        Bookmark.objects.filter(id=bookmark_id).delete()
        return True


def purge_expired(bookmarks) -> int:
    """删除一批 queryset 里已到期的书签，返回实际删除条数。

    只扫 id，真正的判定交给 ``_purge_bookmark`` 的行锁条件写——扫描与删除之间
    被撤销的行会自然落空。单轮封顶 200 条，剩下的下一分钟接着扫。
    """
    ids = list(
        bookmarks.filter(purge_after__lte=timezone.now())
        .values_list("id", flat=True)[:200]
    )
    return sum(1 for bookmark_id in ids if _purge_bookmark(bookmark_id))


@task(
    retries=3,
    retry_delay=30,
    priority=PRIORITY_CORE,
    track_key=lambda bookmark_id: f"purge:{bookmark_id}",
    track_bookmark=lambda bookmark_id: bookmark_id,
)
def _hard_delete_task(bookmark_id: int):
    if settings.LD_DISABLE_BACKGROUND_TASKS:
        return
    if _purge_bookmark(bookmark_id):
        logger.info("Hard-deleted bookmark %s", bookmark_id)


@huey.periodic_task(crontab(minute="*"))
def purge_expired_bookmarks_task():
    """分钟级兜底：延迟任务丢了（deploy 换库、队列被清、消费者停机）时补刀。

    这类行停在 ``is_deleted=True`` + 已过期的 ``purge_after``，在所有列表里都
    不可见，用户也删不掉它，所以这条清扫是必要的。
    """
    if settings.LD_DISABLE_BACKGROUND_TASKS:
        return
    deleted = purge_expired(Bookmark.objects.all())
    if deleted:
        logger.info("Purged %d expired bookmarks", deleted)
