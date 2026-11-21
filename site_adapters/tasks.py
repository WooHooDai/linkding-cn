"""Site adapters 定时任务：订阅源自动更新。"""

import logging

from django.conf import settings
from huey import crontab
from huey.contrib.djhuey import HUEY as huey

from bookmarks.services.tasks import (
    PRIORITY_SUBSCRIPTION,
    acquire_non_urgent_slot,
    release_non_urgent_slot,
)

logger = logging.getLogger(__name__)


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

    from site_adapters.services.subscriptions import fetch_all_subscriptions
    from site_adapters.views.helpers import _get_adapters_list

    if not acquire_non_urgent_slot():
        logger.debug("Subscription auto-update skipped, no non-urgent slot")
        return
    try:
        # 订阅拉取是普通 HTTP，不碰浏览器：不需要全局串行锁，只受并发槽约束
        try:
            adapters = _get_adapters_list()
            paths = fetch_all_subscriptions(adapters)
            if paths:
                logger.info("Subscription auto-update: %d updated", len(paths))
        except Exception:
            logger.exception("Subscription auto-update failed")
    finally:
        release_non_urgent_slot()
