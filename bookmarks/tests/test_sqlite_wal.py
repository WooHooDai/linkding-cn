from types import SimpleNamespace
from unittest import mock

from django.test import TestCase, override_settings

from bookmarks import sqlite_wal


class _FakeCursor:
    def __init__(self, modes):
        # 每次 fetchone 依次取出一个 mode，模拟 PRAGMA 的返回值
        self._modes = list(modes)
        self.executed = []

    def execute(self, sql, *args, **kwargs):
        self.executed.append(sql)

    def fetchone(self):
        if self._modes:
            return (self._modes.pop(0),)
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class EnsureWalModeTestCase(TestCase):
    def _fake_connection(self, modes, vendor="sqlite"):
        connection = SimpleNamespace(
            vendor=vendor, in_atomic_block=False, cursor=None
        )
        cursor = _FakeCursor(modes)
        connection.cursor = lambda: cursor
        return connection, cursor

    def _run(self, connection, **settings_kwargs):
        with override_settings(**settings_kwargs):
            return sqlite_wal.ensure_wal_mode(connection)

    def test_should_keep_wal_when_already_enabled(self):
        connection, cursor = self._fake_connection(["wal"])

        self.assertEqual(self._run(connection), "wal")
        self.assertEqual(cursor.executed, ["PRAGMA journal_mode;"])

    def test_should_skip_in_memory_database(self):
        connection, _ = self._fake_connection(["memory"])

        self.assertEqual(self._run(connection), "memory")

    def test_should_switch_rollback_journal_to_wal(self):
        connection, cursor = self._fake_connection(["delete", "wal"])

        self.assertEqual(self._run(connection), "wal")
        self.assertIn("PRAGMA journal_mode=wal;", cursor.executed)

    def test_should_return_actual_mode_when_switch_fails(self):
        connection, cursor = self._fake_connection(["delete", "delete"])

        self.assertEqual(self._run(connection), "delete")
        self.assertIn("PRAGMA journal_mode=wal;", cursor.executed)

    def test_should_ignore_non_sqlite_database(self):
        connection, _ = self._fake_connection(["delete"], vendor="postgresql")

        self.assertEqual(self._run(connection), "")

    @override_settings(LD_AUTO_ENABLE_WAL=False)
    def test_should_respect_opt_out(self):
        connection, cursor = self._fake_connection(["delete"])

        self.assertEqual(self._run(connection), "")
        self.assertEqual(cursor.executed, [])

    def test_should_swallow_connection_errors(self):
        connection = SimpleNamespace(
            vendor="sqlite",
            in_atomic_block=False,
            cursor=mock.Mock(side_effect=RuntimeError("disk I/O error")),
        )

        self.assertEqual(self._run(connection), "")
