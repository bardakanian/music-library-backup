import errno
import json
import os
import random
import shutil
import sys
import tempfile
import unicodedata
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import app_qt
import copy_core


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class WindowsNameTests(unittest.TestCase):
    def test_bad_characters_are_replaced(self):
        self.assertEqual(copy_core.windows_part('What? Is: "It" <a|b>*'), 'What_ Is_ _It_ _a_b__')

    def test_trailing_dots_and_spaces_are_removed(self):
        self.assertEqual(copy_core.windows_part("Vol. 1. "), "Vol. 1")
        self.assertEqual(copy_core.windows_part("..."), "_")

    def test_reserved_names_get_a_prefix(self):
        self.assertEqual(copy_core.windows_part("con.mp3"), "_con.mp3")
        self.assertEqual(copy_core.windows_part("COM1"), "_COM1")
        self.assertEqual(copy_core.windows_part("Console.mp3"), "Console.mp3")

    def test_every_reserved_device_name_gets_a_prefix(self):
        for name in ("COM0.mp3", "lpt0", "COM\u00b9.m4a", "LPT\u00b3", "CONIN$", "conout$.txt"):
            self.assertTrue(copy_core.windows_part(name).startswith("_"), name)

        self.assertEqual(copy_core.windows_part("COM10.mp3"), "COM10.mp3")

    def test_names_are_normalized_to_nfc(self):
        decomposed = "Beyonce\u0301"
        self.assertEqual(copy_core.windows_part(decomposed), "Beyonc\u00e9")

    def test_windows_path_length_counts_from_the_drive(self):
        destination = "E:\\Music" if copy_core.IS_WINDOWS else "/Volumes/STICK/Music"
        length = copy_core.windows_path_length(Path(destination), Path("A/b.mp3"))
        self.assertEqual(length, len("E:\\Music\\A\\b.mp3"))


class FolderTestCase(unittest.TestCase):
    def setUp(self):
        if copy_core.IS_WINDOWS:
            # "AC:DC" and "Bells?" can only exist on a Mac drive, and the
            # backup (the code these tests cover) runs on the Mac.
            self.skipTest("needs file names Windows doesn't allow")

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "Music" / "Media" / "Music"
        self.destination = self.root / "stick" / "Music"
        self.destination.mkdir(parents=True)

        write(self.source / "AC:DC" / "Back in Black" / "01 Hells Bells?.m4a", "hells")
        write(self.source / "Artist" / "Album" / "02 Song.m4a", "song")
        write(self.source / "Artist" / "Album" / ".DS_Store", "junk")
        write(self.source / "Artist" / "Album" / "._02 Song.m4a", "junk")

    def plan(self, windows_safe=True):
        return copy_core.build_plan(
            self.source, self.destination, windows_safe=windows_safe
        )


class WindowsSafePlanTests(FolderTestCase):
    def test_plan_renames_and_ignores_mac_junk(self):
        plan = self.plan()

        self.assertEqual(
            sorted(str(item.target) for item in plan.items),
            ["AC_DC/Back in Black/01 Hells Bells_.m4a", "Artist/Album/02 Song.m4a"],
        )
        self.assertEqual(plan.renamed, 1)
        self.assertEqual(plan.ignored, 2)

    def test_copy_writes_the_windows_name(self):
        for item in self.plan().items:
            self.assertTrue(copy_core.copy_item(item, self.destination))

        self.assertEqual(
            (self.destination / "AC_DC" / "Back in Black" / "01 Hells Bells_.m4a").read_text(),
            "hells",
        )
        self.assertEqual(self.plan().items, [])

    def test_copy_made_before_renaming_counts_as_there(self):
        write(self.destination / "AC:DC" / "Back in Black" / "01 Hells Bells?.m4a", "hells")

        plan = self.plan()

        self.assertEqual([str(i.target) for i in plan.items], ["Artist/Album/02 Song.m4a"])
        self.assertEqual(plan.existing, 1)

    def test_names_that_clash_on_windows_are_skipped(self):
        write(self.source / "Artist" / "Album" / "02 Song?.m4a", "other")
        write(self.source / "Artist" / "Album" / "02 Song_.m4a", "other 2")

        plan = self.plan()
        targets = [str(i.target) for i in plan.items]

        self.assertEqual(targets.count("Artist/Album/02 Song_.m4a"), 1)
        self.assertEqual(len(plan.skipped), 1)
        self.assertIn("same name on Windows", plan.skipped[0][1])

    def test_links_are_copied_as_files(self):
        os.symlink("Album/02 Song.m4a", self.source / "Artist" / "link.m4a")
        os.symlink("Album", self.source / "Artist" / "Folder Link")

        plan = self.plan()
        link = next(i for i in plan.items if i.relative.name == "link.m4a")

        self.assertFalse(link.is_symlink)
        self.assertTrue(copy_core.copy_item(link, self.destination))
        self.assertFalse((self.destination / "Artist" / "link.m4a").is_symlink())
        self.assertEqual((self.destination / "Artist" / "link.m4a").read_text(), "song")
        self.assertIn(
            (Path("Artist/Folder Link"), "link to a folder (exFAT can't store links)"),
            plan.skipped,
        )

    def test_long_paths_are_flagged(self):
        write(self.source / ("x" * 150) / ("y" * 150 + ".m4a"), "long")

        plan = self.plan()

        self.assertEqual(len(plan.warnings), 1)
        self.assertIn("characters", plan.warnings[0][1])

    def test_without_windows_safe_names_are_kept(self):
        plan = self.plan(windows_safe=False)

        self.assertIn(
            "AC:DC/Back in Black/01 Hells Bells?.m4a",
            [str(i.target) for i in plan.items],
        )
        self.assertEqual(plan.ignored, 2)


class LibraryBackupTests(FolderTestCase):
    def setUp(self):
        super().setUp()
        self.library = self.root / "Music" / "Music Library.musiclibrary"
        write(self.library / "Library.musicdb", "database")
        write(self.library / "Preferences" / "prefs.plist", "prefs")

    def test_library_is_found_above_the_source(self):
        self.assertEqual(copy_core.find_music_library(self.source), self.library)

    def test_snapshots_never_reuse_a_folder(self):
        first = copy_core.snapshot_folder(self.destination, "2026-11-11 10.00.00")
        second = copy_core.snapshot_folder(self.destination, "2026-11-11 10.00.00")

        self.assertNotEqual(first, second)
        self.assertEqual(first.parent.name, copy_core.BACKUPS_FOLDER)
        self.assertNotIn(":", copy_core.snapshot_stamp(datetime(2026, 11, 11, 10, 5)))

    def test_copy_tree_copies_the_bundle(self):
        folder = copy_core.snapshot_folder(self.destination, "stamp")
        copy_core.copy_tree(self.library, folder / self.library.name)

        self.assertEqual(
            (folder / self.library.name / "Preferences" / "prefs.plist").read_text(),
            "prefs",
        )
        self.assertFalse(any(
            p.name.startswith(copy_core.PARTIAL_PREFIX) for p in folder.iterdir()
        ))

    def test_cancelled_copy_tree_leaves_nothing(self):
        folder = copy_core.snapshot_folder(self.destination, "stamp")

        with self.assertRaises(copy_core.Cancelled):
            copy_core.copy_tree(self.library, folder / self.library.name, lambda: True)

        self.assertEqual(list(folder.iterdir()), [])

    def test_playlists_use_relative_windows_paths(self):
        for item in self.plan().items:
            copy_core.copy_item(item, self.destination)

        playlists = [
            ("Road: Trip", [
                self.source / "AC:DC" / "Back in Black" / "01 Hells Bells?.m4a",
                self.source / "Artist" / "Album" / "02 Song.m4a",
                Path("/elsewhere/track.m4a"),
                None,
            ]),
            ("Road? Trip", []),
        ]
        folder = copy_core.snapshot_folder(self.destination, "stamp") / "Playlists"

        written, tracks, left_out = copy_core.write_playlists(
            playlists, self.source, self.destination, folder, windows_safe=True
        )

        self.assertEqual((written, tracks, left_out), (2, 2, 2))
        lines = (folder / "Road_ Trip.m3u8").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, [
            "#EXTM3U",
            "..\\..\\..\\AC_DC\\Back in Black\\01 Hells Bells_.m4a",
            "..\\..\\..\\Artist\\Album\\02 Song.m4a",
        ])
        self.assertTrue((folder / "Road_ Trip (2).m3u8").is_file())

    def test_playlist_permission_error_is_explained(self):
        failed = (1, "", "Not authorized (-1743)")

        with mock.patch.object(copy_core, "run_cancellable", return_value=failed):
            with self.assertRaises(copy_core.PlaylistError) as caught:
                copy_core.read_playlists()

        self.assertIn("Automation", str(caught.exception))


class AppleDoubleTests(FolderTestCase):
    """macOS writes "._" files beside new items on exFAT; simulate that."""

    def test_copied_file_and_new_folders_lose_their_dot_underscore_files(self):
        real_mkdir = Path.mkdir

        def mkdir_with_sidecar(path, *args, **kwargs):
            real_mkdir(path, *args, **kwargs)
            path.with_name("._" + path.name).write_text("xattrs")

        real_rename = os.rename

        def rename_with_sidecar(old, new):
            real_rename(old, new)
            Path(new).with_name("._" + Path(new).name).write_text("xattrs")

        with mock.patch.object(Path, "mkdir", mkdir_with_sidecar), \
                mock.patch.object(copy_core.os, "rename", rename_with_sidecar):
            for item in self.plan().items:
                copy_core.copy_item(item, self.destination)

        leftovers = [p for p in self.destination.rglob("._*")]
        self.assertEqual(leftovers, [])

    def test_existing_dot_underscore_files_of_other_items_are_kept(self):
        write(self.destination / "._Someone Elses.m4a", "keep")

        for item in self.plan().items:
            copy_core.copy_item(item, self.destination)

        self.assertTrue((self.destination / "._Someone Elses.m4a").exists())

    def test_copy_tree_removes_dot_underscore_files(self):
        library = self.root / "lib.musiclibrary"
        write(library / "a.db", "a")

        real_copyfile = shutil.copyfile

        def copyfile_with_sidecar(source, target):
            real_copyfile(source, target)
            Path(target).with_name("._" + Path(target).name).write_text("x")

        folder = copy_core.snapshot_folder(self.destination, "stamp")

        with mock.patch.object(copy_core.shutil, "copyfile", copyfile_with_sidecar):
            copy_core.copy_tree(library, folder / library.name)

        self.assertEqual(list((folder / library.name).rglob("._*")), [])
        self.assertTrue((folder / library.name / "a.db").is_file())


class CancellableRunTests(unittest.TestCase):
    # The running Python stands in for sleep and echo, which Windows lacks.
    def test_cancel_kills_the_command(self):
        with self.assertRaises(copy_core.Cancelled):
            copy_core.run_cancellable(
                [sys.executable, "-c", "import time; time.sleep(30)"], lambda: True
            )

    def test_output_is_returned(self):
        self.assertEqual(
            copy_core.run_cancellable([sys.executable, "-c", "print('hi')"]),
            (0, "hi\n", ""),
        )


class WorkerLibraryTests(LibraryBackupTests):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def run_worker(self, preview=False):
        worker = app_qt.CopyWorker(
            self.source,
            self.destination,
            preview,
            windows_safe=True,
            library=self.library,
            export_playlists=True,
        )
        results = []
        worker.finished.connect(results.append)
        playlists = [("Mix", [self.source / "Artist" / "Album" / "02 Song.m4a"])]

        with mock.patch.object(copy_core, "read_playlists", return_value=playlists), \
                mock.patch.object(copy_core, "music_is_running", return_value=False):
            worker.run()

        return results[0]

    def test_backup_saves_files_database_and_playlists(self):
        stats = self.run_worker()

        self.assertEqual(stats["phase"], "done")
        self.assertEqual(stats["copied"], 2)
        self.assertEqual(stats["failed"], 0)

        snapshot = Path(stats["snapshot"])
        self.assertTrue((snapshot / self.library.name / "Library.musicdb").is_file())
        self.assertTrue((snapshot / "Playlists" / "Mix.m3u8").is_file())

        # A second run adds a new snapshot and keeps the first.
        second = self.run_worker()
        self.assertEqual(second["copied"], 0)
        self.assertNotEqual(second["snapshot"], stats["snapshot"])
        self.assertTrue(snapshot.is_dir())

    def test_failed_playlist_export_leaves_no_empty_folder(self):
        worker = app_qt.CopyWorker(
            self.source, self.destination, False,
            windows_safe=True, library=None, export_playlists=True,
        )
        results = []
        worker.finished.connect(results.append)
        error = copy_core.PlaylistError("Not allowed")

        with mock.patch.object(copy_core, "read_playlists", side_effect=error):
            worker.run()

        stats = results[0]
        self.assertEqual(stats["failed"], 1)
        self.assertEqual(stats["snapshot"], "")
        self.assertEqual(list((self.destination / copy_core.BACKUPS_FOLDER).iterdir()), [])

    def test_preview_saves_no_snapshot(self):
        stats = self.run_worker(preview=True)

        self.assertEqual(stats["snapshot"], "")
        self.assertFalse((self.destination / copy_core.BACKUPS_FOLDER).exists())


class SettingsMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_old_settings_are_read_when_new_ones_are_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            old = Path(temp) / "old" / "settings.json"
            write(old, json.dumps({"source": temp, "destination": temp}))

            # This checks the Mac backup mode, which Windows doesn't open in.
            with mock.patch.object(app_qt, "CONFIG_FILE", Path(temp) / "new" / "settings.json"), \
                    mock.patch.object(app_qt, "OLD_CONFIG_FILE", old), \
                    mock.patch.object(app_qt, "IS_WINDOWS", False):
                window = app_qt.MainWindow()

                try:
                    self.assertEqual(window.source_field.text(), temp)
                finally:
                    window.deleteLater()

    def test_musicbee_option_is_in_the_layout_once(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(app_qt, "CONFIG_FILE", Path(temp) / "settings.json"), \
                    mock.patch.object(app_qt, "OLD_CONFIG_FILE", Path(temp) / "old.json"):
                window = app_qt.MainWindow()

                try:
                    def count(layout):
                        found = 0

                        for index in range(layout.count()):
                            entry = layout.itemAt(index)
                            found += entry.widget() is window.musicbee_box

                            if entry.layout() is not None:
                                found += count(entry.layout())

                        return found

                    self.assertEqual(count(window.centralWidget().layout()), 1)
                finally:
                    window.deleteLater()

    def test_tkinter_app_keeps_the_other_settings(self):
        import main

        class Var:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "settings.json"
            write(config, json.dumps({"mode": "import", "sync_edits": False, "source": "old"}))
            app = mock.Mock(source_var=Var("/new/source"), destination_var=Var("/new/dest"))

            with mock.patch.object(main, "CONFIG_DIR", Path(temp)), \
                    mock.patch.object(main, "CONFIG_FILE", config):
                main.CopyMissingFilesApp.save_settings(app)

            settings = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(settings["mode"], "import")
            self.assertIs(settings["sync_edits"], False)
            self.assertEqual(settings["source"], "/new/source")
            self.assertEqual(settings["destination"], "/new/dest")


class FolderMismatchTests(unittest.TestCase):
    """Backups one folder level apart would copy the whole library again."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.library = root / "Music" / "Media.localized" / "Music"
        self.stick = root / "stick"

        for artist in ("Alpha", "Beta", "Gamma", "Delta"):
            write(self.library / artist / "Album" / "01 Song.m4a", artist)
            write(self.stick / "Music" / artist / "Album" / "01 Song.m4a", artist)

    def test_destination_one_level_too_high_is_spotted(self):
        match = copy_core.better_folder_match(self.library, self.stick)

        self.assertEqual(match["role"], "destination")
        self.assertEqual(match["path"], str(self.stick / "Music"))

    def test_music_folder_one_level_too_high_is_spotted(self):
        match = copy_core.better_folder_match(
            self.library.parent.parent, self.stick / "Music"
        )

        self.assertEqual(match["role"], "source")
        self.assertEqual(match["path"], str(self.library))

    def test_matching_folders_and_empty_destination_are_fine(self):
        self.assertIsNone(copy_core.better_folder_match(self.library, self.stick / "Music"))

        empty = self.stick.parent / "empty"
        empty.mkdir()
        self.assertIsNone(copy_core.better_folder_match(self.library, empty))

    def run_worker(self, preview, check_folders=True):
        worker = app_qt.CopyWorker(
            self.library, self.stick, preview,
            windows_safe=True, check_folders=check_folders,
        )
        results = []
        worker.finished.connect(results.append)
        worker.run()
        return results[0]

    def test_backup_stops_before_copying_a_second_time(self):
        stats = self.run_worker(preview=False)

        self.assertEqual(stats["phase"], "mismatch")
        self.assertEqual(stats["copied"], 0)
        self.assertFalse((self.stick / "Alpha").exists())

    def test_preview_warns_and_back_up_anyway_copies(self):
        self.assertIsNotNone(self.run_worker(preview=True)["mismatch"])

        stats = self.run_worker(preview=False, check_folders=False)

        self.assertEqual(stats["phase"], "done")
        self.assertEqual(stats["copied"], 4)


def write_bytes(path, size, fill=b"a", audio=1):
    """Write a pretend song: a byte of tags, then audio that's the same for
    every file with the same audio number."""
    path.parent.mkdir(parents=True, exist_ok=True)
    block = random.Random(audio).randbytes(50_000)
    path.write_bytes((fill + block * (size // len(block) + 1))[:size])


class PruneReplacedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.backups = self.root / "Library Backups"

    def make(self, name, *files):
        for relative in files:
            write(self.backups / name / relative, "x")

    def test_keeps_the_newest_replaced_folders(self):
        self.make("2026-11-01 09.00.00", "Replaced/A/1.mp3")
        self.make("2026-11-02 09.00.00", "Replaced/A/2.mp3")
        self.make("2026-11-02 09.00.00 (2)", "Replaced/A/3.mp3")
        self.make("2026-11-03 09.00.00", "Library.musiclibrary/x")

        removed, errors = copy_core.prune_replaced(self.root, keep=2)

        self.assertEqual((removed, errors), (1, []))
        self.assertFalse((self.backups / "2026-11-01 09.00.00").exists())
        self.assertTrue((self.backups / "2026-11-02 09.00.00" / "Replaced").is_dir())
        self.assertTrue((self.backups / "2026-11-02 09.00.00 (2)" / "Replaced").is_dir())
        self.assertTrue((self.backups / "2026-11-03 09.00.00").is_dir())

    def test_keeps_the_rest_of_a_pruned_backup(self):
        self.make("2026-11-01 09.00.00", "Replaced/1.mp3", "Playlists/Mix.m3u8")
        self.make("2026-11-02 09.00.00", "Replaced/2.mp3")

        copy_core.prune_replaced(self.root, keep=1)

        old = self.backups / "2026-11-01 09.00.00"
        self.assertFalse((old / "Replaced").exists())
        self.assertTrue((old / "Playlists" / "Mix.m3u8").is_file())

    def test_removes_read_only_files(self):
        self.make("2026-11-01 09.00.00", "Replaced/1.mp3")
        self.make("2026-11-02 09.00.00", "Replaced/2.mp3")
        song = self.backups / "2026-11-01 09.00.00" / "Replaced" / "1.mp3"
        os.chmod(song, 0o444)

        removed, errors = copy_core.prune_replaced(self.root, keep=1)

        self.assertEqual((removed, errors), (1, []))
        self.assertFalse(song.exists())

    def test_no_backups_folder(self):
        self.assertEqual(copy_core.prune_replaced(self.root), (0, []))


class SyncEditsTests(unittest.TestCase):
    """Songs edited in Apple Music change size and sometimes move folders."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "Music"
        self.destination = root / "stick" / "Music"

        # Unchanged song.
        write_bytes(self.source / "Band" / "Album" / "01 Same.mp3", 500_000)
        write_bytes(self.destination / "Band" / "Album" / "01 Same.mp3", 500_000)

        # Edited in place: new tags, slightly bigger.
        write_bytes(self.source / "Band" / "Album" / "02 Edited.mp3", 600_400, b"n")
        write_bytes(self.destination / "Band" / "Album" / "02 Edited.mp3", 600_000, b"o")

        # Moved: artist, album and title filled in, so a new folder and name.
        write_bytes(self.source / "Coldplay" / "Parachutes" / "01 Dont Panic.mp3", 1_004_000, b"n")
        write_bytes(self.destination / "Unknown Artist" / "Unknown Album" / "01 Track 1.mp3", 1_000_000, b"o")
        (self.destination / "Unknown Artist" / "Unknown Album" / ".DS_Store").write_bytes(b"x")

        # Deleted from the library: only listed.
        write_bytes(self.destination / "Old" / "Gone" / "07 Bye.mp3", 300_000)

        # A brand new song of a similar size must not steal a match.
        write_bytes(self.source / "New" / "Single" / "05 Fresh.m4a", 1_002_000)

    def run_worker(self, preview=False, sync=True, mirror=False, **keep):
        worker = app_qt.CopyWorker(
            self.source, self.destination, preview,
            windows_safe=True, sync=sync, mirror=mirror, **keep,
        )
        results = []
        worker.finished.connect(results.append)
        worker.run()
        return results[0]

    def replaced(self, stats):
        return Path(stats["snapshot"]) / "Replaced"

    def test_preview_lists_edits_and_changes_nothing(self):
        stats = self.run_worker(preview=True)

        self.assertEqual((stats["updated"], stats["moved"], stats["removed"]), (1, 1, 1))
        self.assertEqual(stats["snapshot"], "")
        self.assertTrue((self.destination / "Unknown Artist").exists())
        self.assertEqual((self.destination / "Band" / "Album" / "02 Edited.mp3").read_bytes()[:1], b"o")

    def test_backup_keeps_new_versions_and_sets_old_ones_aside(self):
        stats = self.run_worker()

        self.assertEqual(stats["phase"], "done")
        self.assertEqual(stats["failed"], 0)
        self.assertEqual(stats["copied"], 3)

        edited = self.destination / "Band" / "Album" / "02 Edited.mp3"
        self.assertEqual(edited.read_bytes()[:1], b"n")
        self.assertTrue((self.destination / "Coldplay" / "Parachutes" / "01 Dont Panic.mp3").is_file())

        replaced = self.replaced(stats)
        self.assertEqual((replaced / "Band" / "Album" / "02 Edited.mp3").read_bytes()[:1], b"o")
        self.assertTrue((replaced / "Unknown Artist" / "Unknown Album" / "01 Track 1.mp3").is_file())

        # The emptied old folders are gone; the deleted song is untouched.
        self.assertFalse((self.destination / "Unknown Artist").exists())
        self.assertTrue((self.destination / "Old" / "Gone" / "07 Bye.mp3").is_file())

        # A second run finds nothing to do.
        again = self.run_worker()
        self.assertEqual((again["copied"], again["updated"], again["moved"]), (0, 0, 0))
        self.assertEqual(again["removed"], 1)

    def test_sync_deletes_replaced_folders_older_than_the_latest_two(self):
        backups = self.destination / "Library Backups"
        write(backups / "2026-01-01 10.00.00" / "Replaced" / "a.mp3", "old")
        write(backups / "2026-01-01 10.00.00" / "Playlists" / "Mix.m3u8", "#EXTM3U")
        write(backups / "2026-02-01 10.00.00" / "Replaced" / "b.mp3", "old")
        write(backups / "2026-03-01 10.00.00" / "Replaced" / "c.mp3", "old")

        stats = self.run_worker()

        self.assertEqual(stats["failed"], 0)
        self.assertTrue(self.replaced(stats).is_dir())
        self.assertTrue((backups / "2026-03-01 10.00.00" / "Replaced" / "c.mp3").is_file())
        self.assertFalse((backups / "2026-02-01 10.00.00").exists())
        self.assertFalse((backups / "2026-01-01 10.00.00" / "Replaced").exists())
        self.assertTrue((backups / "2026-01-01 10.00.00" / "Playlists" / "Mix.m3u8").is_file())

    def test_a_run_with_nothing_to_set_aside_deletes_nothing(self):
        self.run_worker()
        backups = self.destination / "Library Backups"
        write(backups / "2025-01-01 10.00.00" / "Replaced" / "a.mp3", "old")
        write(backups / "2025-02-01 10.00.00" / "Replaced" / "b.mp3", "old")

        self.run_worker()

        self.assertTrue((backups / "2025-01-01 10.00.00" / "Replaced").is_dir())

    def test_mirror_deletions_keeps_the_song_in_removed(self):
        backups = self.destination / "Library Backups"
        write(backups / "2026-01-01 10.00.00" / "Removed" / "a.mp3", "old")
        write(backups / "2026-02-01 10.00.00" / "Removed" / "b.mp3", "old")

        stats = self.run_worker(mirror=True)

        self.assertEqual((stats["failed"], stats["mirrored"]), (0, 1))
        self.assertFalse((self.destination / "Old").exists())
        removed = Path(stats["snapshot"]) / "Removed"
        self.assertTrue((removed / "Old" / "Gone" / "07 Bye.mp3").is_file())
        self.assertTrue((backups / "2026-02-01 10.00.00" / "Removed").is_dir())
        self.assertFalse((backups / "2026-01-01 10.00.00").exists())

        plan = copy_core.build_plan(self.destination, self.destination.parent / "pc")
        self.assertFalse(any("Removed" in i.relative.parts for i in plan.items))

    def test_without_keeping_only_guessed_matches_are_set_aside(self):
        stats = self.run_worker(mirror=True, keep_edited=False, keep_removed=False)

        self.assertEqual((stats["failed"], stats["copied"]), (0, 3))
        self.assertEqual((stats["set_aside"], stats["discarded"]), (1, 1))
        self.assertEqual(stats["mirrored"], 1)
        edited = self.destination / "Band" / "Album" / "02 Edited.mp3"
        self.assertEqual(edited.read_bytes()[:1], b"n")
        kept = [p.name for p in Path(stats["snapshot"]).rglob("*") if p.is_file()]
        self.assertEqual(kept, ["01 Track 1.mp3"])

    def test_no_backup_folder_is_left_when_nothing_is_kept(self):
        shutil.rmtree(self.destination / "Unknown Artist")

        stats = self.run_worker(mirror=True, keep_edited=False, keep_removed=False)

        self.assertEqual((stats["discarded"], stats["snapshot"]), (1, ""))
        self.assertEqual(list((self.destination / "Library Backups").glob("*")), [])

    def test_an_old_version_is_kept_when_its_new_one_fails_to_copy(self):
        copy_item = copy_core.copy_item

        def fail_edited(item, *args):
            if item.target.name == "02 Edited.mp3":
                raise OSError(errno.EIO, "Input/output error")
            return copy_item(item, *args)

        with mock.patch.object(copy_core, "copy_item", fail_edited):
            stats = self.run_worker(keep_edited=False)

        self.assertEqual((stats["set_aside"], stats["discarded"]), (2, 0))
        old = self.replaced(stats) / "Band" / "Album" / "02 Edited.mp3"
        self.assertEqual(old.read_bytes()[:1], b"o")

    def test_mirror_deletions_deletes_the_song(self):
        stats = self.run_worker(mirror=True, keep_removed=False)

        self.assertEqual(stats["failed"], 0)
        self.assertEqual(stats["mirrored"], 1)
        self.assertFalse((self.destination / "Old").exists())
        self.assertFalse(any(Path(stats["snapshot"]).rglob("07 Bye.mp3")))
        self.assertTrue((self.destination / "Band" / "Album" / "01 Same.mp3").is_file())

    def test_mirror_deletions_removes_a_read_only_song(self):
        song = self.destination / "Old" / "Gone" / "07 Bye.mp3"
        os.chmod(song, 0o444)

        stats = self.run_worker(mirror=True, keep_removed=False)

        self.assertEqual(stats["mirrored"], 1)
        self.assertFalse(song.exists())

    def test_mirror_deletions_preview_changes_nothing(self):
        stats = self.run_worker(preview=True, mirror=True)

        self.assertEqual(stats["mirrored"], 0)
        self.assertTrue((self.destination / "Old" / "Gone" / "07 Bye.mp3").is_file())

    def test_mirror_deletions_needs_sync(self):
        stats = self.run_worker(sync=False, mirror=True)

        self.assertEqual(stats["mirrored"], 0)
        self.assertTrue((self.destination / "Old" / "Gone" / "07 Bye.mp3").is_file())

    def test_mirror_deletions_off_leaves_the_song(self):
        stats = self.run_worker()

        self.assertEqual(stats["mirrored"], 0)
        self.assertTrue((self.destination / "Old" / "Gone" / "07 Bye.mp3").is_file())

    def test_mirror_deletions_does_nothing_when_no_song_matches(self):
        for path in self.source.rglob("*"):
            if path.is_file():
                path.unlink()
        write_bytes(self.source / "Other" / "x.mp3", 100)

        stats = self.run_worker(mirror=True)

        self.assertEqual(stats["mirrored"], 0)
        self.assertTrue((self.destination / "Old" / "Gone" / "07 Bye.mp3").is_file())

    def test_mirror_deletions_does_nothing_after_a_scan_error(self):
        build_plan = copy_core.build_plan

        def unreadable(*args):
            plan = build_plan(*args)
            plan.errors.append((self.source / "Old", "Permission denied"))
            return plan

        with mock.patch.object(copy_core, "build_plan", unreadable):
            stats = self.run_worker(mirror=True)

        self.assertEqual(stats["mirrored"], 0)
        self.assertTrue((self.destination / "Old" / "Gone" / "07 Bye.mp3").is_file())

    def mirror_all(self):
        return self.run_worker(mirror=True, keep_edited=False, keep_removed=False)

    def test_mirror_deletions_leaves_other_kinds_of_files(self):
        write(self.destination / "Photos" / "trip.jpg", "x")
        write(self.destination / "taxes.pdf", "x")

        self.mirror_all()

        self.assertTrue((self.destination / "Photos" / "trip.jpg").is_file())
        self.assertTrue((self.destination / "taxes.pdf").is_file())

    def test_asks_before_taking_out_a_large_part_of_the_backup(self):
        songs = [self.destination / "Rock" / f"{n:02} Song.flac" for n in range(1, 30)]

        for song in songs:
            write(song, "x")

        stats = self.mirror_all()

        self.assertEqual((stats["phase"], stats["copied"]), ("confirm", 0))
        self.assertTrue(all(song.is_file() for song in songs))

        stats = self.run_worker(
            mirror=True, keep_removed=False, removals_allowed=stats["removed"]
        )

        self.assertEqual((stats["phase"], stats["mirrored"]), ("done", 30))

    def test_same_title_by_another_artist_is_not_a_duplicate(self):
        write_bytes(self.source / "Adele" / "25" / "02 Hello.mp3", 4_000_000)
        write_bytes(self.destination / "Adele" / "25" / "02 Hello.mp3", 4_000_000)
        other = self.destination / "Lionel" / "Y" / "05 Hello.mp3"
        write_bytes(other, 4_000_000, audio=2)

        stats = self.run_worker(keep_edited=False)

        self.assertEqual((stats["duplicates"], stats["removed"]), (0, 2))
        self.assertTrue(other.is_file())

    def test_new_song_with_the_same_track_number_is_not_a_move(self):
        write_bytes(self.source / "New" / "N" / "09 Fresh.mp3", 4_000_000)
        old = self.destination / "Gone" / "G" / "09 Bye.mp3"
        write_bytes(old, 4_000_000, audio=2)

        stats = self.run_worker()

        self.assertEqual(stats["moved"], 1)  # only the fixture's own move
        self.assertTrue(old.is_file())

    def test_silence_is_not_taken_for_the_same_audio(self):
        song = self.source / "Quiet.mp3"
        song.write_bytes(b"\0" * 100_000)

        self.assertIsNone(copy_core.audio_samples(song, 100_000))

    @unittest.skipIf(os.name == "nt", "Windows can't have these names")
    def test_skipped_songs_are_not_taken_for_removed(self):
        for name in ("01 A?.mp3", "01 A*.mp3"):
            write(self.source / "Q" / name, "x")
            write(self.destination / "Q" / name, "x")

        self.mirror_all()

        self.assertEqual(len(list((self.destination / "Q").iterdir())), 2)

    @unittest.skipIf(os.name == "nt", "Links need an administrator on Windows")
    def test_songs_behind_a_linked_folder_are_not_removed(self):
        write(self.source.parent / "other disk" / "01 L.mp3", "x")
        os.symlink(self.source.parent / "other disk", self.source / "Linked")
        write(self.destination / "Linked" / "01 L.mp3", "x")

        self.mirror_all()

        self.assertTrue((self.destination / "Linked" / "01 L.mp3").is_file())

    def test_a_failed_delete_leaves_the_song_readable(self):
        song = self.destination / "Old" / "Gone" / "07 Bye.mp3"
        before = song.stat().st_mode

        with mock.patch.object(copy_core.os, "unlink", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                copy_core.delete_song(self.destination, Path("Old/Gone/07 Bye.mp3"))

        self.assertEqual(song.stat().st_mode, before)

    def test_accented_names_are_deleted_in_the_form_they_were_saved(self):
        # How macOS treats exFAT drives: names saved as NFC are listed as NFD
        # and found either way, but only deleted as NFC.
        unlink, rmdir, listed = os.unlink, os.rmdir, []

        def only_nfc(remove):
            def call(path, *args, **kwargs):
                if str(path) != unicodedata.normalize("NFC", str(path)):
                    listed.append(path)
                    raise FileNotFoundError(errno.ENOENT, "No such file", str(path))
                return remove(path, *args, **kwargs)
            return call

        folder = self.destination / "S\u00ec"
        write(folder / "libert\u00e0.mp3", "x")

        with mock.patch.object(copy_core.os, "unlink", only_nfc(unlink)), \
                mock.patch.object(copy_core.os, "rmdir", only_nfc(rmdir)), \
                mock.patch.object(copy_core.os.path, "lexists", lambda path: True):
            copy_core.remove_entry(os.unlink, folder / "liberta\u0300.mp3")
            copy_core.remove_entry(os.rmdir, self.destination / "Si\u0300")

        self.assertEqual(len(listed), 2)
        self.assertFalse(folder.exists())

    def test_old_folders_are_pruned_with_the_keep_options_off(self):
        backups = self.destination / "Library Backups"

        for month in range(1, 6):
            for name in ("Replaced", "Removed"):
                write(backups / f"2026-0{month}-01 10.00.00" / name / "a.mp3", "old")

        self.mirror_all()

        self.assertEqual(len(list(backups.glob("*/Replaced"))), 2)
        self.assertEqual(len(list(backups.glob("*/Removed"))), 2)

    def test_deleted_songs_count_as_free_space(self):
        needed = 600_400 + 1_004_000 + 1_002_000

        with mock.patch.object(copy_core, "free_space", return_value=needed - 100):
            self.assertEqual(self.run_worker(mirror=True)["phase"], "stopped")
            self.assertEqual(self.mirror_all()["phase"], "done")

    def test_without_sync_nothing_is_replaced(self):
        stats = self.run_worker(sync=False)

        self.assertEqual(stats["updated"], 0)
        self.assertEqual((self.destination / "Band" / "Album" / "02 Edited.mp3").read_bytes()[:1], b"o")
        self.assertTrue((self.destination / "Unknown Artist" / "Unknown Album" / "01 Track 1.mp3").is_file())

    def test_leftover_old_copy_of_a_song_already_there_is_set_aside(self):
        # An earlier backup copied the edited song; the old copy stayed.
        write_bytes(self.source / "Demo Artist" / "Unknown Album" / "Night Ride.mp3", 4_842_000)
        write_bytes(self.destination / "Demo Artist" / "Unknown Album" / "Night Ride.mp3", 4_842_000)
        write_bytes(
            self.destination / "Old Artist" / "Unknown Album" / "Night Ride _ Official Video.mp3",
            4_842_000,
        )

        stats = self.run_worker()

        self.assertEqual(stats["duplicates"], 1)
        self.assertFalse((self.destination / "Old Artist").exists())
        self.assertTrue((self.destination / "Demo Artist" / "Unknown Album" / "Night Ride.mp3").is_file())
        self.assertTrue(
            (self.replaced(stats) / "Old Artist" / "Unknown Album" / "Night Ride _ Official Video.mp3").is_file()
        )

    def test_different_song_of_the_same_size_is_not_a_duplicate(self):
        write_bytes(self.source / "A" / "B" / "Hello.mp3", 4_000_000)
        write_bytes(self.destination / "A" / "B" / "Hello.mp3", 4_000_000)
        write_bytes(self.destination / "C" / "D" / "Goodbye.mp3", 4_000_000)

        stats = self.run_worker(preview=True)

        self.assertEqual(stats["duplicates"], 0)
        self.assertEqual(stats["removed"], 2)

    def test_track_number_and_title_helpers(self):
        self.assertEqual(copy_core.track_number("03 Song.m4a"), 3)
        self.assertEqual(copy_core.track_number("1-03 Song.m4a"), 1)
        self.assertIsNone(copy_core.track_number("Song.m4a"))
        self.assertEqual(copy_core.title_key("03 Song?.m4a"), copy_core.title_key("Song_.mp3"))

    def test_songs_named_only_by_number_are_not_the_same_song(self):
        self.assertNotEqual(copy_core.title_key("1999.mp3"), copy_core.title_key("1984.mp3"))
        self.assertEqual(copy_core.title_key("1999.mp3"), copy_core.title_key("1999.m4a"))

        write_bytes(self.source / "Other" / "Album" / "1984.mp3", 5_100_000)
        write_bytes(self.destination / "Old" / "Album" / "1987.mp3", 5_050_000)

        stats = self.run_worker(preview=True)

        self.assertEqual(stats["moved"], 1)  # only the fixture's own move
        self.assertEqual(stats["removed"], 2)

    def test_moved_song_is_copied_even_if_its_old_copy_cant_be_set_aside(self):
        def failing(root, relative, folder):
            raise PermissionError(errno.EACCES, "Permission denied", str(root / relative))

        with mock.patch.object(copy_core, "set_aside", failing):
            stats = self.run_worker()

        # The moved song lands at its new place; the edited one would have
        # replaced its old copy, so it waits for the next run.
        self.assertTrue((self.destination / "Coldplay" / "Parachutes" / "01 Dont Panic.mp3").is_file())
        self.assertEqual((self.destination / "Band" / "Album" / "02 Edited.mp3").read_bytes()[:1], b"o")
        self.assertTrue((self.destination / "Unknown Artist" / "Unknown Album" / "01 Track 1.mp3").is_file())
        self.assertEqual(stats["failed"], 2)
        self.assertEqual(stats["set_aside"], 0)
        self.assertEqual(stats["copied"], 2)
        self.assertEqual(stats["to_copy"], 2)

    def test_set_aside_count_is_what_was_moved(self):
        stats = self.run_worker()

        self.assertEqual(stats["set_aside"], 2)


if __name__ == "__main__":
    unittest.main()
