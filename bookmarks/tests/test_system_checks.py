from unittest import mock

from django.core.checks import Warning as CheckWarning
from django.core.checks import run_checks
from django.test import TestCase

from bookmarks import checks


class SqliteJournalModeCheckTest(TestCase):
    def test_no_warning_when_wal(self):
        with mock.patch.object(checks, "_journal_mode", return_value="wal"):
            self.assertEqual(checks.check_sqlite_journal_mode(None), [])

    def test_no_warning_for_in_memory(self):
        with mock.patch.object(checks, "_journal_mode", return_value="memory"):
            self.assertEqual(checks.check_sqlite_journal_mode(None), [])

    def test_no_warning_for_non_sqlite(self):
        with mock.patch.object(checks, "_journal_mode", return_value=None):
            self.assertEqual(checks.check_sqlite_journal_mode(None), [])

    def test_warns_when_rollback_journal(self):
        with mock.patch.object(checks, "_journal_mode", return_value="delete"):
            issues = checks.check_sqlite_journal_mode(None)

        self.assertEqual(len(issues), 1)
        self.assertIsInstance(issues[0], CheckWarning)
        self.assertEqual(issues[0].id, "bookmarks.W002")
        self.assertIn("WAL", issues[0].hint)

    def test_check_runs_by_default(self):
        """带 database tag 的检查只有传 --database 才跑，这条守住别加错 tag。"""
        with mock.patch.object(checks, "_journal_mode", return_value="delete"):
            issues = run_checks()
        self.assertIn("bookmarks.W002", [issue.id for issue in issues])
