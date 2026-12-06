import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import activity_log
import app_qt


class ActivityLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "logs" / "Music Library Backup.log"
        for target, name, value in (
            (app_qt, "CONFIG_FILE", self.folder / "settings.json"),
            (app_qt, "OLD_CONFIG_FILE", self.folder / "old.json"),
            (app_qt.ACTIVITY_LOG, "path", str(self.path)),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self):
        app_qt.ACTIVITY_LOG.flush()
        return self.path.read_text(encoding="utf-8")

    def test_log_panel_line_reaches_the_window_and_the_file(self):
        window = app_qt.MainWindow()
        self.addCleanup(window.close)

        window.append_log([("copied", "Song.mp3")])

        self.assertTrue(window.log_text.toPlainText().endswith("✓ Song.mp3"))
        line = self.read().splitlines()[-1]
        self.assertTrue(line.endswith(f" {app_qt.VERSION}: ✓ Song.mp3"), line)
        self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ")

    def test_status_title_is_logged_once(self):
        window = app_qt.MainWindow()
        self.addCleanup(window.close)

        window.set_status("Cancelling…")
        window.set_status("Cancelling…")

        self.assertEqual(window.status_title.text(), "Cancelling…")
        self.assertEqual(self.read().count("Cancelling…"), 1)

    def test_rolls_over_and_survives_an_unwritable_folder(self):
        with mock.patch.object(activity_log, "LIMIT", 10):
            app_qt.ACTIVITY_LOG.write("first line, long enough")
            app_qt.ACTIVITY_LOG.write("second")
            self.assertNotIn("first", self.read())
        self.assertIn("first", (self.path.parent / "Music Library Backup.old.log").read_text())

        blocker = self.folder / "blocker"
        blocker.write_text("")
        app_qt.ACTIVITY_LOG.path = str(blocker / "x.log")
        app_qt.ACTIVITY_LOG.write("dropped")
        app_qt.ACTIVITY_LOG.flush()
        self.assertFalse(app_qt.ACTIVITY_LOG.write_now("dropped"))


if __name__ == "__main__":
    unittest.main()
