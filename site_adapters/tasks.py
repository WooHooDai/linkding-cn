"""Site adapters 定时任务：订阅源自动更新。

拆成两段（L2 闸门口径）：
* ``_scheduled_subscription_refresh`` 是「点火器」，每 10 分钟看一眼，有活就把真正
  的任务入队——定时任务不经过我们的 ``@task`` 装饰器，自己抢槽既不可见也不声明式；
* ``_refresh_subscriptions_task`` 是普通任务，声明 ``gate=BULK`` 受批量并发槽约束，
  执行记录自动进 History，和图标/预览图同一套口径。

去重两层：队列里已经有一条就点火器不再入队；真的两条撞上了，任务体上的
``single_flight("subscription-refresh")`` 让后到的记一条 skipped 直接退出。
"""

import logging

from django.conf import settings
from huey import crontab
from huey.contrib.djhuey import HUEY as huey

from bookmarks.services import task_dispatch
from bookmarks.services.task_lease import single_flight
from bookmarks.services.tasks import (
    GATE_BULK,
    PRIORITY_SUBSCRIPTION,
    task,
)

logger = logging.getLogger(__name__)

SUBSCRIPTION_REFRESH_LEASE = "subscription-refresh"
SUBSCRIPTION_REFRESH_TASK = "_refresh_subscriptions_task"


@task(gate=GATE_BULK, priority=PRIORITY_SUBSCRIPTION)
@single_flight(lambda: SUBSCRIPTION_REFRESH_LEASE, ttl=600)
def _refresh_subscriptions_task():
    """把到达 update_interval 的远程订阅源拉下来。普通 HTTP，不碰浏览器。"""
    from site_adapters.services.subscriptions import fetch_all_subscriptions
    from site_adapters.views.helpers import _get_adapters_list

    try:
        adapters = _get_adapters_list()
        paths = fetch_all_subscriptions(adapters)
        if paths:
            logger.info("Subscription auto-update: %d updated", len(paths))
    except Exception:
        logger.exception("Subscription auto-update failed")


@huey.periodic_task(crontab(minute="*/10"), priority=PRIORITY_SUBSCRIPTION)
def _scheduled_subscription_refresh():
    """每 10 分钟检查并更新到达 interval 的远程订阅源。

    检查粒度必须明显小于最小的 update_interval（1 小时），否则整点节拍
    加上拉取耗时会让「1 小时」实际退化成两小时。

    以 config.jsonc 中的 update_interval 为准：
      - update_interval = 0 → 跳过（禁用自动更新）
      - 距离上次拉取 >= update_interval 秒 → 执行更新
    """
    if settings.LD_DISABLE_BACKGROUND_TASKS:
        return

    # 队列里已经有一条就别再塞：上一轮还没轮到执行时不叠加
    if task_dispatch.is_task_queued(SUBSCRIPTION_REFRESH_TASK):
        logger.debug("Subscription auto-update already queued, skip kick-off")
        return

    task_dispatch.enqueue(_refresh_subscriptions_task)
