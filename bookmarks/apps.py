from django.apps import AppConfig


class BookmarksConfig(AppConfig):
    name = "bookmarks"

    def ready(self):
        # Register signal handlers
        import bookmarks.signals  # noqa: F401,I001

        # Django 不会自动导入 checks 模块，部署自检要在这里注册
        import bookmarks.checks  # noqa: F401

