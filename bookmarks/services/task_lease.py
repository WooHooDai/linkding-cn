"""跨进程租约：带过期时间的具名互斥原语（L0）。

web 进程、huey consumer、命令行各自是独立进程，``threading`` 锁与进程内信号量
彼此看不见。这里用一张 ``TaskLease`` 表实现互斥：

* 抢占是条件更新 ``UPDATE ... WHERE expires_at <= now``，命中即成功；租约不存在时
  靠唯一约束 + ``IntegrityError`` 新建。不搞「先读、再判超时、再强拆」那一套——
  那三步之间就是竞态窗口。
* TTL 表示「持有者崩溃后别人多久能接管」，**不是业务超时**。长任务用
  ``heartbeat``（每 TTL/3 续租），否则会被正常抢走。
* 同线程按名字可重入（退化为计数），跨线程/跨进程互斥。

失败语义三分（与方案第四节一致）：

====================  ================================  ==========================
场景                  用法                              拿不到的后果
====================  ================================  ==========================
favicon / 预览图      ``single_flight(...)``            返回 ``TaskSkipped``，记一条
                                                        skipped，不消耗重试
共享 profile 作业     ``acquire(..., timeout=wait)``    抛 ``LeaseBusy``，交调用方
                                                       决定让位还是提示
cookie 刷新           ``acquire(...)``                  返回 None，用旧 cookie 降级
====================  ================================  ==========================
"""

import contextvars
import functools
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

DEFAULT_TTL_SEC = 60

_local = threading.local()

# 当前是不是后台任务（由 task 装饰器进入）。用来选等待预算：
# 后台 0 秒让位、前台 10 秒，同一个调用点不需要各写一套。
_background = contextvars.ContextVar("ld_background_task", default=False)


class LeaseBusy(Exception):
    """租约被别人持有；调用方决定是让位重排还是给用户提示。"""

    def __init__(self, name: str):
        super().__init__(f"lease is busy: {name}")
        self.name = name


class TaskSkipped:
    """任务没执行就结束的哨兵。

    不是异常：不需要 retry，也不算失败。返回值是它时，``task`` 装饰器记一条
    ``skipped`` 并说明原因，业务层看到的是一个「假值」。
    """

    def __init__(self, reason: str = ""):
        self.reason = reason

    def __bool__(self):
        return False

    def __repr__(self):
        return f"TaskSkipped({self.reason!r})"


def _held() -> dict:
    if not hasattr(_local, "held"):
        _local.held = {}
    return _local.held


def _new_owner() -> str:
    """持有者令牌：``pid:线程名:随机token``。

    前半段给人看（和 TaskRun.worker 的 ``pid:线程名`` 对得上，排查时能确定是哪个
    进程/线程在占），后 8 位是 fencing token：心跳与释放在条件更新里校验它，
    防止租约过期被抢后又把别人的行改掉。
    """
    token = uuid.uuid4().hex[:8]
    return f"{os.getpid()}:{threading.current_thread().name}:{token}"


def _try_acquire_once(name: str, owner: str, ttl: float) -> bool:
    from bookmarks.models import TaskLease

    now = timezone.now()
    expires_at = now + timedelta(seconds=ttl)
    try:
        updated = TaskLease.objects.filter(name=name, expires_at__lte=now).update(
            owner=owner, expires_at=expires_at
        )
        if updated:
            return True
        try:
            # 必须套 atomic：外层若已在事务里（测试、批量任务），裸 IntegrityError
            # 会把整个事务标成不可用；savepoint 只回滚这一次插入
            with transaction.atomic():
                TaskLease.objects.create(name=name, owner=owner, expires_at=expires_at)
            return True
        except IntegrityError:
            # 别人刚刚建好了，这一轮就是没抢到
            return False
    except Exception:
        logger.exception("Failed to acquire lease %s", name)
        return False


class LeaseHandle:
    def __init__(self, name: str, owner: str, ttl: float):
        self.name = name
        self.owner = owner
        self.ttl = ttl
        self.lost = False
        self._depth = 1
        self._stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None

    def renew(self) -> bool:
        """续租。返回 False 说明租约已被别人接管——此时继续干活就是在并发。"""
        from bookmarks.models import TaskLease

        try:
            updated = TaskLease.objects.filter(name=self.name, owner=self.owner).update(
                expires_at=timezone.now() + timedelta(seconds=self.ttl)
            )
        except Exception:
            # 续租失败按「还持有」处理：DB 抖动不该让任务误以为丢了租约
            logger.debug("Failed to renew lease %s", self.name, exc_info=True)
            return True
        if not updated:
            self.lost = True
            logger.warning("Lease %s was taken over by someone else", self.name)
        return bool(updated)

    def start_heartbeat(self, interval: float | None = None) -> None:
        if self._heartbeat_thread is not None:
            return
        interval = interval or max(self.ttl / 3, 1)

        def beat():
            while not self._stop.wait(interval):
                if not self.renew():
                    return

        self._heartbeat_thread = threading.Thread(
            target=beat, name=f"lease-heartbeat:{self.name}", daemon=True
        )
        self._heartbeat_thread.start()

    def stop_heartbeat(self) -> None:
        self._stop.set()

    def release(self) -> None:
        from bookmarks.models import TaskLease

        self._depth -= 1
        if self._depth > 0:
            return
        self.stop_heartbeat()
        try:
            TaskLease.objects.filter(name=self.name, owner=self.owner).delete()
        except Exception:
            # 删不掉就让它按 TTL 自然过期，别把任务带崩
            logger.debug("Failed to release lease %s", self.name, exc_info=True)
        _held().pop(self.name, None)


def acquire(
    name: str, ttl: float = DEFAULT_TTL_SEC, timeout: float = 0
) -> LeaseHandle | None:
    """尝试拿租约；``timeout=0`` 只试一次，拿不到返回 None。"""
    existing = _held().get(name)
    if existing is not None:
        existing._depth += 1
        return existing

    owner = _new_owner()
    deadline = time.monotonic() + max(timeout, 0)
    while True:
        if _try_acquire_once(name, owner, ttl):
            handle = LeaseHandle(name, owner, ttl)
            _held()[name] = handle
            return handle
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(0.2, remaining))


@contextmanager
def lease(name: str, ttl: float = DEFAULT_TTL_SEC, timeout: float = 0, heartbeat=False):
    handle = acquire(name, ttl=ttl, timeout=timeout)
    if handle is None:
        raise LeaseBusy(name)
    try:
        if heartbeat:
            handle.start_heartbeat()
        yield handle
    finally:
        handle.release()


def single_flight(name_fn, ttl: float = DEFAULT_TTL_SEC, heartbeat: bool = True):
    """同一目标同时只跑一个；抢不到就返回 ``TaskSkipped``，不排队不等待。

    默认开心跳：favicon 抓取可能 180s、订阅刷新可到 600s，不开心跳会被 TTL
    正常抢走，出现两个 worker 同时写同一份缓存。
    """

    def deco(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            name = name_fn(*args, **kwargs)
            handle = acquire(name, ttl=ttl, timeout=0)
            if handle is None:
                return TaskSkipped(f"lease busy: {name}")
            try:
                if heartbeat:
                    handle.start_heartbeat()
                return fn(*args, **kwargs)
            finally:
                handle.release()

        return inner

    return deco


def is_leased(name: str) -> bool:
    from bookmarks.models import TaskLease

    try:
        return TaskLease.objects.filter(
            name=name, expires_at__gt=timezone.now()
        ).exists()
    except Exception:
        logger.debug("Failed to check lease %s", name, exc_info=True)
        return False


@contextmanager
def background_scope():
    """标记当前执行上下文为后台任务。"""
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


def in_background() -> bool:
    return _background.get()


def profile_wait_seconds() -> float:
    """共享 profile 的等待预算：一律 0 秒（不占线程，立刻让位回队列）。

    快照抓取只在任务线程里发生（`background_scope` 内），原来还留了一个「前台等
    10 秒」的分支，但没有任何请求线程会走到它——留着只会让后来的人在 view 里
    直接调 ``create_snapshot`` 时踩到 10 秒阻塞，所以删掉。
    """
    return float(getattr(settings, "LD_BACKGROUND_LEASE_WAIT_SEC", 0))


def profile_lease_name(profile_key: str | None = None) -> str:
    """共享 Chromium profile 的租约名：同一目录只能有一个浏览器作业。"""
    raw = profile_key
    if not raw or raw == "default":
        raw = getattr(settings, "LD_CHROMIUM_PROFILE_DIR", "") or "default"
    return f"snapshot-capture:{os.path.abspath(raw)}"
