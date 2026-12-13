"""Tests for pre-compaction session archiving in the session autosaver plugin."""

import importlib.util
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Module name has a dash — load via importlib
_spec = importlib.util.spec_from_file_location(
    "session_autosaver",
    os.path.join(ROOT, "aicoder", "plugins", "session-autosaver.py"),
)
autosaver = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(autosaver)

archive_session_file = autosaver.archive_session_file


class ArchiveSessionFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.session = Path(self.tmp) / "session.jsonl"
        self.archive_dir = Path(self.tmp) / "logs" / "sessions"
        self.env_backup = {
            k: os.environ.get(k)
            for k in ("AICODER_SESSION_ARCHIVE", "AICODER_SESSION_ARCHIVE_DAYS")
        }

    def tearDown(self):
        import shutil

        for key, value in self.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_session(self, text):
        self.session.write_text(text)

    def archives(self):
        if not self.archive_dir.is_dir():
            return []
        return sorted(self.archive_dir.glob("*.jsonl"))

    def test_copies_file_into_archive_dir(self):
        self.write_session('{"role": "user", "content": "hello"}\n')

        dest = archive_session_file(self.session, self.archive_dir)

        self.assertIsNotNone(dest)
        self.assertTrue(Path(dest).is_file())
        self.assertEqual(Path(dest).read_text(), self.session.read_text())
        self.assertEqual(len(self.archives()), 1)

    def test_archive_dir_created_on_demand(self):
        self.assertFalse(self.archive_dir.exists())
        self.write_session("x\n")

        archive_session_file(self.session, self.archive_dir)

        self.assertTrue(self.archive_dir.is_dir())

    def test_archive_is_owner_only(self):
        self.write_session("x\n")

        dest = archive_session_file(self.session, self.archive_dir)

        self.assertEqual(os.stat(dest).st_mode & 0o777, 0o600)

    def test_missing_source_writes_nothing(self):
        dest = archive_session_file(self.session, self.archive_dir)

        self.assertIsNone(dest)
        self.assertEqual(self.archives(), [])

    def test_empty_source_writes_nothing(self):
        self.write_session("")

        dest = archive_session_file(self.session, self.archive_dir)

        self.assertIsNone(dest)
        self.assertEqual(self.archives(), [])

    def test_disabled_by_env_writes_nothing(self):
        os.environ["AICODER_SESSION_ARCHIVE"] = "0"
        self.write_session("x\n")

        dest = archive_session_file(self.session, self.archive_dir)

        self.assertIsNone(dest)
        self.assertEqual(self.archives(), [])

    def test_explicit_disable_argument_wins(self):
        self.write_session("x\n")

        dest = archive_session_file(self.session, self.archive_dir, enabled=False)

        self.assertIsNone(dest)
        self.assertEqual(self.archives(), [])

    def test_identical_content_is_not_archived_twice(self):
        self.write_session("same\n")
        first = archive_session_file(self.session, self.archive_dir)
        second = archive_session_file(self.session, self.archive_dir)

        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(len(self.archives()), 1)

    def test_changed_content_is_archived_again(self):
        self.write_session("one\n")
        archive_session_file(self.session, self.archive_dir)
        self.write_session("two\n")
        dest = archive_session_file(self.session, self.archive_dir)

        self.assertIsNotNone(dest)
        self.assertEqual(len(self.archives()), 2)

    def test_old_archives_pruned(self):
        self.write_session("one\n")
        old = archive_session_file(self.session, self.archive_dir)
        old_time = time.time() - 20 * 86400
        os.utime(old, (old_time, old_time))

        self.write_session("two\n")
        archive_session_file(self.session, self.archive_dir, days=10)

        names = [p.name for p in self.archives()]
        self.assertNotIn(Path(old).name, names)
        self.assertEqual(len(names), 1)

    def test_retention_window_from_env(self):
        self.write_session("one\n")
        old = archive_session_file(self.session, self.archive_dir)
        old_time = time.time() - 5 * 86400
        os.utime(old, (old_time, old_time))

        os.environ["AICODER_SESSION_ARCHIVE_DAYS"] = "3"
        self.write_session("two\n")
        dest = archive_session_file(self.session, self.archive_dir)

        self.assertIsNotNone(dest)
        self.assertEqual([p.name for p in self.archives()], [Path(dest).name])

    def test_invalid_retention_env_falls_back_to_default(self):
        self.write_session("one\n")
        old = archive_session_file(self.session, self.archive_dir)
        old_time = time.time() - 5 * 86400
        os.utime(old, (old_time, old_time))

        os.environ["AICODER_SESSION_ARCHIVE_DAYS"] = "banana"
        self.write_session("two\n")
        archive_session_file(self.session, self.archive_dir)

        # 5 days old survives the 10-day default window
        self.assertEqual(len(self.archives()), 2)

    def test_same_second_archives_do_not_collide(self):
        paths = set()
        for i in range(5):
            self.write_session(f"content {i}\n")
            paths.add(archive_session_file(self.session, self.archive_dir))

        self.assertEqual(len(paths), 5)
        self.assertEqual(len(self.archives()), 5)

    def test_more_than_one_hundred_same_second_archives_do_not_overwrite(self):
        real_datetime = autosaver.datetime

        class FixedDatetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 2, 3, 4, 5)

        paths = set()
        with mock.patch.object(autosaver, "datetime", FixedDatetime):
            for i in range(101):
                self.write_session(f"content {i}\n")
                paths.add(archive_session_file(self.session, self.archive_dir))

        self.assertEqual(len(paths), 101)
        self.assertEqual(len(self.archives()), 101)
        latest = next(path for path in paths if path.endswith("-100.jsonl"))
        self.assertEqual(Path(latest).read_text(), "content 100\n")

    def test_repeated_content_is_deduplicated_after_name_collision(self):
        self.write_session("one\n")
        first = archive_session_file(self.session, self.archive_dir)
        self.write_session("two\n")
        second = archive_session_file(self.session, self.archive_dir)

        repeated = archive_session_file(self.session, self.archive_dir)

        self.assertIsNone(repeated)
        self.assertEqual(len(self.archives()), 2)
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
