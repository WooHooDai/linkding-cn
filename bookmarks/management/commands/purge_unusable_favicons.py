"""清理缓存表里指向占位图/损坏文件的 favicon 记录。

用法：
  python manage.py purge_unusable_favicons --dry-run   只报告，不动文件
  python manage.py purge_unusable_favicons             删除文件并把行降级为 MISSING

占位图（provider 给无图标站点返回的「灰圆 + 首字母」SVG）在历史上会被当成
真图标写盘：它们既不是站点图标，又会盖住应用的兜底图标。新代码已在写盘前拦截，
这个命令负责清掉存量，让这些域名重新进入抓取队列。
"""

from django.core.management.base import BaseCommand

from bookmarks.models import FaviconCache
from bookmarks.services import favicon_loader


class Command(BaseCommand):
    help = "Remove cached favicon files that are placeholders or corrupt images"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="只有 --dry-run 时只打印，不删除文件、不改数据库。",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]

        rows = list(
            FaviconCache.objects.exclude(favicon_file="").values_list(
                "id", "domain", "favicon_file"
            )
        )
        self.stdout.write(f"扫描 {len(rows)} 条带文件的缓存记录")

        removed = 0
        for pk, domain, favicon_file in rows:
            path = favicon_loader.get_favicon_path(favicon_file)
            if not path.is_file():
                continue
            if favicon_loader.usable_favicon(favicon_file) is not None:
                continue

            self.stdout.write(f"  不可用: {domain} -> {favicon_file}")
            if dry_run:
                removed += 1
                continue

            if not favicon_loader.discard_unusable_favicon(favicon_file):
                self.stderr.write(f"  删除失败，跳过: {favicon_file}")
                continue
            FaviconCache.objects.filter(pk=pk).update(
                favicon_file="",
                status=FaviconCache.STATUS_MISSING,
                retry_count=0,
                next_retry_at=None,
            )
            removed += 1

        verb = "可清理" if dry_run else "已清理"
        self.stdout.write(self.style.SUCCESS(f"{verb} {removed} 个"))
