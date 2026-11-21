"""任务入队辅助：给每次入队打上时间戳，让「排了多久」可自证。

Huey 的 ``TaskWrapper.s()`` 会把 ``priority`` / ``eta`` / ``delay`` 等参数吃掉
（它们不会进业务函数），因此入队时间用私有 kwarg ``_ld_enqueued_at`` 传递，
由 ``tasks.task`` 装饰器 pop 掉再写进 ``TaskRun``——业务函数签名零改动。
"""

from django.utils import timezone


def enqueue(task_fn, *args, priority=None, **kwargs):
    """入队并记录入队时刻；``priority`` 为 None 时沿用装饰器声明的默认优先级。"""
    kwargs["_ld_enqueued_at"] = timezone.now().isoformat()
    return task_fn(*args, priority=priority, **kwargs)


def enqueue_with_delay(task_fn, *args, delay: float, priority=None, **kwargs):
    """延迟入队（eta 在调度表里，不占 worker 线程），同样带入队时刻。"""
    kwargs["_ld_enqueued_at"] = timezone.now().isoformat()
    return task_fn(*args, priority=priority, delay=delay, **kwargs)


def parse_enqueued_at(raw):
    """把入队时间戳（ISO 字符串或 datetime）还原成 datetime；坏值返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            return timezone.datetime.fromisoformat(raw)
        except ValueError:
            return None
    return raw


def _matches_name(task_name, expected: str) -> bool:
    """Huey 的任务名是「模块路径 + 函数名」，模块搬迁后前缀会变。

    队列里只认函数名这一段：``bookmarks.services.tasks.favicon._fetch_domain_favicon_task``
    与 ``_fetch_domain_favicon_task`` 视为同一条任务。
    """
    if not task_name:
        return False
    return str(task_name).split(".")[-1] == expected.split(".")[-1]


def is_task_queued(task_name: str, *args) -> bool:
    """该任务是否还躺在 Huey 队列里（含延迟任务）。

    reaper 用它回答「pending 很久但任务真的丢了没有」——只看 DB 标记会把
    「还在排队」误判成卡死。读队列失败时保守返回 True：宁可晚重排，也不重复入队。
    """
    from huey.contrib.djhuey import HUEY as huey

    def items():
        for getter in ("enqueued_items", "scheduled_items"):
            fn = getattr(huey.storage, getter, None)
            if fn is None:
                continue
            try:
                yield from fn()
            except Exception:
                continue

    try:
        for raw in items():
            try:
                task = huey.deserialize_task(raw) if isinstance(raw, (bytes, str)) else raw
            except Exception:
                # 反序列化失败（任务已下线）不代表队列里没有，保守跳过
                continue
            if not _matches_name(getattr(task, "name", None), task_name):
                continue
            task_args = getattr(task, "args", ()) or ()
            if tuple(task_args[: len(args)]) == tuple(args):
                return True
        return False
    except Exception:
        return True
