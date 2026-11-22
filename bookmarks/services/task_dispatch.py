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


def _args_match(actual, expected) -> bool:
    """按「前缀 + 通配」比对任务参数。

    ``expected`` 里的 ``None`` 是通配位：favicon 任务的入参是
    ``(user_id, domain)``，而 reaper 只关心域名，传 ``(None, domain)`` 即可——
    原来按 ``(0, domain)`` 精确比对，会漏掉用户触发的那些任务。
    """
    actual = tuple(actual or ())
    if len(actual) < len(expected):
        return False
    for actual_value, expected_value in zip(actual, expected, strict=False):
        if expected_value is None:
            continue
        if actual_value != expected_value:
            return False
    return True


def queued_index() -> dict[str, list[tuple]] | None:
    """一次遍历队列，给出 ``{函数名尾段: [args, ...]}``。

    逐条调用 :func:`is_task_queued` 时，每次都要把整个队列反序列化一遍；reaper
    对 200 个候选逐个判断就是 200 次全量扫描。这里让调用方先建一次索引。
    读取失败返回 ``None``（调用方按「可能还在排队」保守处理）。
    """
    from huey.contrib.djhuey import HUEY as huey

    index: dict[str, list[tuple]] = {}
    read_ok = False
    for getter in ("enqueued_items", "scheduled_items"):
        fn = getattr(huey.storage, getter, None)
        if fn is None:
            continue
        try:
            for raw in fn():
                try:
                    task = (
                        huey.deserialize_task(raw)
                        if isinstance(raw, (bytes, str))
                        else raw
                    )
                except Exception:
                    # 反序列化失败（任务已下线）不代表队列里没有，保守跳过
                    continue
                name = getattr(task, "name", None)
                if not name:
                    continue
                index.setdefault(str(name).split(".")[-1], []).append(
                    tuple(getattr(task, "args", ()) or ())
                )
            read_ok = True
        except Exception:
            continue
    return index if read_ok else None


def is_task_queued(
    task_name: str, *args, index: dict[str, list[tuple]] | None = None
) -> bool:
    """该任务是否还躺在 Huey 队列里（含延迟任务）。

    reaper 用它回答「pending 很久但任务真的丢了没有」——只看 DB 标记会把
    「还在排队」误判成卡死。读队列失败时保守返回 True：宁可晚重排，也不重复入队。

    ``index`` 传入 :func:`queued_index` 的结果可避免重复扫描；不传则就地建一次。
    """
    if index is None:
        index = queued_index()
        if index is None:
            return True
    for task_args in index.get(task_name.split(".")[-1], ()):
        if _args_match(task_args, args):
            return True
    return False
