"""按 TaskRun 出表：等待 / 反弹 / 占用 / 长尾 / 让位率。

用法：
  task_report.py [--minutes 10] [--task 子串] [--workers 4]

指标口径与方案十三节一致：
  wait_ms   = started_at - enqueued_at
  bounce    = skipped(no bulk slot) / (success + failure)
  occupancy = sum(duration_ms) / (窗口秒数 × workers)
"""

import argparse
import os
import sys
from datetime import UTC

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "bookmarks.settings.dev")


def _setup():
    import django

    django.setup()


def _pct(values, p):
    if not values:
        return "-"
    values = sorted(values)
    index = min(len(values) - 1, max(0, int(round((p / 100) * (len(values) - 1)))))
    return f"{values[index]}"


def _ms(value):
    return "-" if value is None else f"{value}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=int, default=10)
    parser.add_argument("--task", default=None, help="只统计任务名包含该子串的行")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--after-id",
        type=int,
        default=0,
        help="只统计 id 大于该值的 TaskRun（分批测用）",
    )
    args = parser.parse_args()

    _setup()

    from datetime import datetime, timedelta

    from django.utils import timezone

    from bookmarks.models import TaskRun

    window_start = timezone.now() - timedelta(minutes=args.minutes)
    query = TaskRun.objects.filter(started_at__gte=window_start, id__gt=args.after_id)
    if args.enqueued_after:
        # 按入队时间过滤：把上一轮遗留的重试任务（enqueued_at 更早）挡在指标外
        epoch = datetime.fromtimestamp(args.enqueued_after, tz=UTC)
        query = query.filter(enqueued_at__gte=epoch)
    if args.task:
        query = query.filter(task_name__contains=args.task)

    rows = {}
    for run in query.order_by("started_at"):
        row = rows.setdefault(
            run.task_name,
            {
                "runs": 0,
                "success": 0,
                "failure": 0,
                "skipped": 0,
                "no_slot": 0,
                "lease_busy": 0,
                "wait": [],
                "dur": [],
            },
        )
        row["runs"] += 1
        if run.duration_ms is not None:
            row["dur"].append(run.duration_ms)
        if run.enqueued_at and run.started_at:
            wait_ms = int((run.started_at - run.enqueued_at).total_seconds() * 1000)
            row["wait"].append(max(wait_ms, 0))
        if run.status == TaskRun.STATUS_SUCCESS:
            row["success"] += 1
        elif run.status == TaskRun.STATUS_FAILURE:
            row["failure"] += 1
        elif run.status == TaskRun.STATUS_SKIPPED:
            row["skipped"] += 1
            if run.error == "no bulk slot":
                row["no_slot"] += 1
            elif run.error and "already running" in run.error:
                row["lease_busy"] += 1

    if not rows:
        print(f"最近 {args.minutes} 分钟没有 TaskRun 记录")
        return

    print(f"窗口 {args.minutes} 分钟，workers={args.workers}，任务 {len(rows)} 个\n")
    header = (
        f"{'task':34s} {'runs':>5s} {'ok':>5s} {'fail':>5s} {'skip':>5s} "
        f"{'bounce':>7s} {'wait p50':>9s} {'wait p90':>9s} {'wait max':>9s} "
        f"{'dur p50':>8s} {'dur p90':>8s} {'dur max':>8s}"
    )
    print(header)
    print("-" * len(header))
    total_dur = 0
    for name, row in sorted(rows.items(), key=lambda kv: -kv[1]["runs"]):
        executed = row["success"] + row["failure"]
        bounce = f"{row['no_slot'] / executed:.2f}" if executed else "-"
        total_dur += sum(row["dur"])
        print(
            f"{name:34s} {row['runs']:5d} {row['success']:5d} {row['failure']:5d} "
            f"{row['skipped']:5d} {bounce:>7s} "
            f"{_ms(_pct(row['wait'], 50)):>9s} {_ms(_pct(row['wait'], 90)):>9s} "
            f"{_ms(_pct(row['wait'], 100)):>9s} "
            f"{_ms(_pct(row['dur'], 50)):>8s} {_ms(_pct(row['dur'], 90)):>8s} "
            f"{_ms(_pct(row['dur'], 100)):>8s}"
        )

    occupancy = total_dur / (args.minutes * 60 * args.workers * 1000)
    print(f"\n占用率 ≈ {occupancy * 100:.1f}%（sum(duration_ms) / 窗口 × workers）")
    lease_busy = sum(row["lease_busy"] for row in rows.values())
    print(f"让位（lease busy / tick already running）合计：{lease_busy}")


if __name__ == "__main__":
    main()
