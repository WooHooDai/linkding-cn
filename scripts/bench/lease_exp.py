"""共享 Chromium profile 租约实验。

模式：
  capture <url> <out.html>                     真实 singlefile 抓取（本机 CLI 有兼容 bug）
  cookies <url> [timeout]                      真实 cookie 刷新（占用 profile 一次）
  conflict-cookies <url> [timeout]             两个并发浏览器作业（验证无租约必冲突）
  hold <seconds>                               只持租约，模拟长任务占用
  policy <wait_sec> <offset_sec> <url> [deadline_sec]
                                               占用者 + 竞争者，按给定等待预算跑一轮

等待预算通过 LD_SNAPSHOT_CAPTURE_LEASE_WAIT_SEC 传入子进程；
wait_sec=0 时模拟「立刻让位 + 指数退避重试」，退避序列 2/4/8/16s。
"""

import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "bookmarks.settings.dev")


def _setup():
    import django

    django.setup()


def _profile_name():
    from bookmarks.services import task_lease

    return task_lease.profile_lease_name()


def _lease_busy() -> bool:
    from bookmarks.services import task_lease

    return task_lease.is_leased(task_lease.profile_lease_name())


def _capture(url: str, out: str) -> dict:
    from bookmarks.services import singlefile

    start = time.monotonic()
    try:
        singlefile.create_snapshot(url, out, config=None)
        return {
            "job": "capture",
            "ok": os.path.exists(out) and os.path.getsize(out) > 0,
            "seconds": round(time.monotonic() - start, 2),
        }
    except Exception as exc:
        return {
            "job": "capture",
            "ok": False,
            "seconds": round(time.monotonic() - start, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }


def _cookies(url: str, timeout: int = 20) -> dict:
    from site_adapters.services.auth import cookies

    domain = url.split("/")[2] if "//" in url else url
    busy = _lease_busy()
    start = time.monotonic()
    try:
        result = cookies.refresh_cookie_declarative(
            {"url": url, "wait_cookie": "", "timeout": timeout}, url, domain
        )
        return {
            "job": "cookies",
            "ok": bool(result),
            "busy_at_start": busy,
            "skipped": result is None,
            "count": len(result) if result else 0,
            "seconds": round(time.monotonic() - start, 2),
        }
    except Exception as exc:
        return {
            "job": "cookies",
            "ok": False,
            "busy_at_start": busy,
            "seconds": round(time.monotonic() - start, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }


def _spawn_cookies(url: str, timeout: int, wait_sec: float):
    env = {
        **os.environ,
        "LD_SNAPSHOT_CAPTURE_LEASE_WAIT_SEC": str(wait_sec),
        "LD_BACKGROUND_LEASE_WAIT_SEC": str(wait_sec),
    }
    return subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "cookies", url, str(timeout)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _policy(wait_sec: float, offset: float, url: str, deadline: float) -> dict:
    started = time.monotonic()
    occupant = _spawn_cookies(url, 20, 45)
    time.sleep(offset)

    attempts = []
    attempt_start = time.monotonic()
    if wait_sec > 0:
        waiter = _spawn_cookies(url, 20, wait_sec)
        out, err = waiter.communicate(timeout=180)
        attempts.append(_tail_json(out, err))
        waiter_seconds = round(time.monotonic() - attempt_start, 2)
    else:
        import os as _os
        seq = [float(x) for x in _os.getenv("BENCH_BACKOFF", "2").split(",")]
        idx = 0
        delay = seq[0]
        while True:
            t = time.monotonic()
            waiter = _spawn_cookies(url, 20, 0)
            out, err = waiter.communicate(timeout=180)
            res = _tail_json(out, err)
            res["attempt_seconds"] = round(time.monotonic() - t, 2)
            attempts.append(res)
            if res.get("ok") or res.get("skipped") is False and res.get("count"):
                break
            if time.monotonic() - attempt_start > deadline:
                break
            time.sleep(delay)
            idx = min(idx + 1, len(seq) - 1)
            delay = seq[idx]
        waiter_seconds = round(time.monotonic() - attempt_start, 2)

    out_o, err_o = occupant.communicate(timeout=180)
    occupant_res = _tail_json(out_o, err_o)
    return {
        "wait_sec": wait_sec,
        "offset": offset,
        "occupant": occupant_res,
        "waiter_seconds": waiter_seconds,
        "waiter_attempts": len(attempts),
        "waiter_ok": any(a.get("ok") for a in attempts),
        "attempts": attempts,
        "total_wall": round(time.monotonic() - started, 2),
    }


def _tail_json(stdout: str, stderr: str):
    for line in reversed((stdout or "").strip().splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:
                continue
    return {"parse_error": (stderr or "")[-400:]}


def _hold(seconds: float) -> dict:
    from bookmarks.services import task_lease

    handle = task_lease.acquire(_profile_name(), ttl=300, timeout=60)
    if handle is None:
        return {"held": False}
    try:
        time.sleep(seconds)
        return {"held": True, "seconds": seconds}
    finally:
        handle.release()


def main():
    _setup()
    mode = sys.argv[1]
    if mode == "capture":
        print(json.dumps(_capture(sys.argv[2], sys.argv[3]), ensure_ascii=False))
    elif mode == "cookies":
        timeout = int(sys.argv[3]) if len(sys.argv) > 3 else 20
        print(json.dumps(_cookies(sys.argv[2], timeout), ensure_ascii=False))
    elif mode == "hold":
        print(json.dumps(_hold(float(sys.argv[2])), ensure_ascii=False))
    elif mode == "conflict-cookies":
        url = sys.argv[2]
        timeout = int(sys.argv[3]) if len(sys.argv) > 3 else 20
        started = time.monotonic()
        procs = []
        for _ in range(2):
            procs.append(_spawn_cookies(url, timeout, 45))
            time.sleep(0.3)
        results = []
        for p in procs:
            o, e = p.communicate(timeout=180)
            results.append(_tail_json(o, e))
        print(
            json.dumps(
                {"wall": round(time.monotonic() - started, 2), "jobs": results},
                ensure_ascii=False,
            )
        )
    elif mode == "policy":
        wait_sec = float(sys.argv[2])
        offset = float(sys.argv[3])
        url = sys.argv[4]
        deadline = float(sys.argv[5]) if len(sys.argv) > 5 else 60
        print(json.dumps(_policy(wait_sec, offset, url, deadline), ensure_ascii=False))
    else:
        raise SystemExit(f"unknown mode: {mode}")


if __name__ == "__main__":
    main()
