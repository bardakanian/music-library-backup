"""Backup logic shared by the PySide6 app (app_qt.py) and the Tkinter app (main.py).

Nothing here touches a GUI, so it can run on a worker thread and be tested directly.
"""

import errno
import hashlib
import json
import mmap
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path


# Files are written under this name and renamed into place once complete,
# so an interrupted copy never leaves a half-written file that a later run
# would mistake for one that is already there.
PARTIAL_PREFIX = ".cmf-partial-"

# Added to the end too, so that a player watching the folder (MusicBee on
# Windows doesn't treat a leading dot as hidden) doesn't take it for music.
PARTIAL_SUFFIX = ".part"

CHUNK_SIZE = 4 * 1024 * 1024

MAX_NAME_BYTES = 255

PARALLEL_COPIES = 4

# Mac-only clutter that would litter a Windows drive.
JUNK_NAMES = {".DS_Store", ".localized", "Icon\r"}
JUNK_PREFIXES = ("._", PARTIAL_PREFIX)

WINDOWS_BAD_CHARACTERS = set('<>:"/\\|?*')
# Device names Windows won't let a file have, with or without an extension.
# COM0, LPT0 and the superscript digits are also on Microsoft's list.
WINDOWS_RESERVED_NAMES = (
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {"COM" + digit for digit in "0123456789¹²³"}
    | {"LPT" + digit for digit in "0123456789¹²³"}
)

# Older Windows apps can't open paths longer than this, drive letter included.
WINDOWS_MAX_PATH = 259

BACKUPS_FOLDER = "Library Backups"
PLAYLISTS_FOLDER = "Playlists"
REPLACED_FOLDER = "Replaced"
REMOVED_FOLDER = "Removed"
# Old versions and removed songs are kept from this many of the latest syncs;
# older ones are deleted.
KEEP_REPLACED = 2

# Only these count as songs removed from the library. The drive may also hold
# photos, documents and videos that never came from it.
SONG_TYPES = {
    ".aac", ".aif", ".aifc", ".aiff", ".flac",
    ".m4a", ".m4b", ".m4p", ".mp3", ".wav",
}

DEFAULT_MUSIC_FOLDER = Path.home() / "Music" / "Music"

IS_WINDOWS = os.name == "nt"

# Windows error codes for a file another program (a virus scanner, the
# search indexer, a player) still has open.
WINDOWS_IN_USE_ERRORS = {5, 32, 33}


def settings_base():
    """The folder that holds this user's app settings."""
    if IS_WINDOWS:
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"

    return Path.home() / ".config"


def os_path(path):
    """Return path in a form Windows accepts even past 260 characters.

    Windows refuses longer paths unless long paths were turned on for the
    whole system, which is off by default. An import can cross the limit
    even when every path fit on the stick, because a folder such as
    C:\\Users\\<name>\\Music\\Apple Music Library is much longer than E:\\Music.
    The "\\\\?\\" form lifts the limit. Elsewhere path is returned as it is.
    """
    if not IS_WINDOWS:
        return path

    text = os.path.abspath(path)

    # Folders must stay 12 characters under the limit to leave room for a
    # short 8.3 name inside them.
    if len(text) < WINDOWS_MAX_PATH - 12 or text.startswith("\\\\?\\"):
        return path

    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]

    return "\\\\?\\" + text


class Cancelled(Exception):
    pass


class FolderError(Exception):
    def __init__(self, title, message):
        super().__init__(message)
        self.title = title
        self.message = message


class DestinationGone(Exception):
    pass


@dataclass
class PlanItem:
    source: Path
    relative: Path
    is_symlink: bool
    size: int
    # Where it goes under the destination; differs from relative when the
    # name had to be made Windows-safe.
    target: Path = None
    # With sync: the old version on the destination (relative path) that is
    # set aside before this item is copied.
    replaces: Path = None

    def __post_init__(self):
        if self.target is None:
            self.target = self.relative


@dataclass
class Plan:
    items: list = field(default_factory=list)
    total_bytes: int = 0
    existing: int = 0
    ignored: int = 0
    renamed: int = 0
    skipped: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    # Keys of destination paths that belong to a source file.
    matched: set = field(default_factory=set)
    # Keys of folders that are links in the source, so aren't looked into.
    linked: set = field(default_factory=set)
    # With sync: [PlanItem] whose destination copy differs and is replaced,
    # [PlanItem] new paths matched to an old copy that moved, and
    # [Path] destination files no longer in the source.
    changed: list = field(default_factory=list)
    moved: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    # Songs already on the destination, as PlanItems whose target is the
    # path found there; and [(old copy, PlanItem)] leftover duplicates of
    # them that an earlier backup copied before the song was edited.
    present: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)


def is_junk(name):
    return name in JUNK_NAMES or name.startswith(JUNK_PREFIXES)


def remove_entry(remove, path):
    """Run remove (os.unlink or os.rmdir) on path, in the form it was saved in.

    macOS lists accented names on exFAT drives in one Unicode form, but only
    deletes a file or folder by the form it was saved in. Everything else,
    such as opening and renaming, accepts both.
    """
    path = Path(path)

    try:
        remove(os_path(path))
        return
    except FileNotFoundError:
        if not os.path.lexists(os_path(path)):
            raise

        for form in ("NFC", "NFD"):
            other = path.with_name(unicodedata.normalize(form, path.name))

            if str(other) != str(path):
                try:
                    remove(os_path(other))
                    return
                except FileNotFoundError:
                    pass

        raise


def force_remove(remove, path):
    """remove_entry, also for read-only files, which Windows refuses."""
    try:
        remove_entry(remove, path)
    except PermissionError:
        mode = stat.S_IMODE(os.lstat(os_path(path)).st_mode)
        os.chmod(os_path(path), mode | stat.S_IWRITE)

        try:
            remove_entry(remove, path)
        except OSError:
            os.chmod(os_path(path), mode)
            raise


def remove_tree(folder):
    """Delete a folder and everything in it."""
    for root_dir, dir_names, file_names in os.walk(os_path(folder), topdown=False):
        for name in file_names + dir_names:
            path = os.path.join(root_dir, name)
            is_folder = name in dir_names and not os.path.islink(path)

            try:
                force_remove(os.rmdir if is_folder else os.unlink, path)
            except FileNotFoundError:
                # macOS deletes a "._" file along with the file it belongs to.
                if os.path.lexists(path):
                    raise

    force_remove(os.rmdir, folder)


def drop_appledouble(path):
    """Remove the "._" file macOS just made next to path, if any.

    On exFAT and FAT drives macOS keeps extended attributes in a hidden
    "._<name>" file beside every file and folder it writes. On Windows these
    show up as broken copies (MusicBee may try to import "._song.m4a"), so
    remove the one belonging to an item this app has just created.
    """
    path = Path(path)

    try:
        remove_entry(os.unlink, path.with_name("._" + path.name))
    except OSError:
        pass


def drop_appledoubles_in(folder):
    """Remove the "._" files inside a folder tree this app just created."""
    for root_dir, dir_names, file_names in os.walk(folder):
        for name in file_names:
            if name.startswith("._"):
                try:
                    os.unlink(os.path.join(root_dir, name))
                except OSError:
                    pass


def windows_part(name):
    """Return name as Windows and exFAT will accept it."""
    name = unicodedata.normalize("NFC", name)
    cleaned = "".join(
        "_" if character in WINDOWS_BAD_CHARACTERS or ord(character) < 32
        else character
        for character in name
    )

    # Windows silently drops trailing dots and spaces.
    cleaned = cleaned.rstrip(" .") or "_"

    if cleaned.split(".")[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES:
        cleaned = "_" + cleaned

    return cleaned


def windows_relative(relative):
    return Path(*(windows_part(part) for part in relative.parts))


def windows_path_length(destination, target):
    """Length of the path as Windows would see it, e.g. E:\\Music\\..."""
    if IS_WINDOWS:
        # Already on Windows: count the real path, drive or share included.
        return len(os.path.join(os.path.abspath(destination), *target.parts))

    parts = Path(os.path.abspath(destination)).parts

    if len(parts) >= 3 and parts[1] == "Volumes":
        inside = parts[3:]
    else:
        inside = parts[1:]

    return len("E:\\" + "\\".join((*inside, *target.parts)))


def is_missing_error(error):
    return error.errno == errno.ENOENT


def format_size(size):
    value = float(size)

    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            if unit == "bytes":
                return f"{int(value):,} bytes"
            return f"{value:,.1f} {unit}"
        value /= 1000

    return f"{size:,} bytes"


def volume_label(volume):
    """How to name a drive in a message: "STICK" on a Mac, "E:" on Windows."""
    return volume.name or volume.drive or str(volume)


def unmounted_volume(path):
    """Return the drive of a path on a drive that isn't connected.

    That is /Volumes/<name> on a Mac, or the drive letter's root (E:\\) on
    Windows, where an unplugged stick's letter simply disappears.
    """
    if IS_WINDOWS:
        drive = Path(os.path.abspath(path)).drive

        # Only drive letters: a network share that doesn't answer is
        # reported as a missing folder instead.
        if len(drive) == 2 and drive[1] == ":":
            root = Path(drive + "\\")

            if not os.path.isdir(root):
                return root

        return None

    parts = Path(os.path.abspath(path)).parts

    if len(parts) >= 3 and parts[1] == "Volumes":
        volume = Path(*parts[:3])

        # /Volumes/Macintosh HD is a symlink to /, so resolve it first.
        if not os.path.ismount(os.path.realpath(volume)):
            return volume

    return None


def nearest_existing(path):
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate

    return None


def free_space(path):
    existing = nearest_existing(Path(path))

    if existing is None:
        return None

    try:
        return shutil.disk_usage(existing).free
    except OSError:
        return None


def check_folders(source_text, destination_text):
    """Validate the two folders without changing anything on disk.

    Returns (source, destination) as Paths, or raises FolderError.
    The destination may not exist yet, but its parent must.
    """
    source_text = source_text.strip()
    destination_text = destination_text.strip()

    if not source_text:
        raise FolderError("Missing Source", "Select a source folder.")

    if not destination_text:
        raise FolderError(
            "Missing Destination",
            "Select a destination folder.",
        )

    source = Path(source_text).expanduser()
    destination = Path(destination_text).expanduser()

    for path, role in ((source, "source"), (destination, "destination")):
        volume = unmounted_volume(path)

        if volume is not None:
            raise FolderError(
                "Drive Not Connected",
                "The " + role + " drive \"" + volume_label(volume)
                + "\" is not connected. Connect it and try again.",
            )

    if not source.is_dir():
        raise FolderError(
            "Invalid Source",
            "The source folder does not exist.",
        )

    if destination.exists() and not destination.is_dir():
        raise FolderError(
            "Invalid Destination",
            "The destination is a file, not a folder.",
        )

    if not destination.exists() and not destination.parent.is_dir():
        raise FolderError(
            "Invalid Destination",
            "The folder that should contain the destination does not "
            "exist:\n" + str(destination.parent),
        )

    try:
        source_resolved = source.resolve()
        destination_resolved = destination.resolve()
    except OSError:
        return source, destination

    if source_resolved == destination_resolved:
        raise FolderError(
            "Invalid Folders",
            "Source and destination cannot be the same folder.",
        )

    if source_resolved in destination_resolved.parents:
        raise FolderError(
            "Invalid Destination",
            "The destination cannot be inside the source folder.",
        )

    # Sync edits would take the music folder itself for old copies left in
    # the destination and move them into Library Backups.
    if destination_resolved in source_resolved.parents:
        raise FolderError(
            "Invalid Destination",
            "The destination cannot contain the source folder. Choose a "
            "folder outside it, such as one on your USB stick.",
        )

    return source, destination


def build_plan(
    source,
    destination,
    should_cancel=None,
    on_scanned=None,
    windows_safe=False,
    sync=False,
):
    """Find the items in source that are missing from destination.

    With windows_safe, names are changed so Windows and exFAT accept them,
    links are copied as the files they point to, and paths too long for
    Windows are flagged.
    """
    plan = Plan()
    scanned = 0
    claimed = {}

    def lstat_or_none(path):
        try:
            return os.lstat(path)
        except FileNotFoundError:
            return None

    def walk_error(error):
        plan.errors.append(
            (Path(error.filename or source), error.strerror or str(error))
        )

    def skip(relative, reason):
        # Still in the source, so a copy on the destination isn't an orphan.
        plan.skipped.append((relative, reason))
        plan.matched.add(name_key(relative))

        if windows_safe:
            plan.matched.add(name_key(windows_relative(relative)))

    def consider(source_path):
        nonlocal scanned
        scanned += 1

        if on_scanned is not None:
            on_scanned(scanned)

        relative = source_path.relative_to(source)
        target = windows_relative(relative) if windows_safe else relative

        try:
            source_info = os.lstat(source_path)
        except OSError as error:
            if is_missing_error(error):
                skip(relative, "no longer available")
            else:
                plan.errors.append((relative, error.strerror or str(error)))
            return

        if windows_safe:
            key = name_key(target)

            if key in claimed:
                skip(relative, "same name on Windows as " + str(claimed[key]))
                return

            claimed[key] = relative

        try:
            found = target
            destination_info = lstat_or_none(os_path(destination / target))

            # Copies made before names were made Windows-safe still count.
            # exFAT may reject the old name outright instead of not finding it.
            if destination_info is None and target != relative:
                found = relative
                try:
                    destination_info = lstat_or_none(os_path(destination / relative))
                except OSError:
                    destination_info = None
        except OSError as error:
            plan.errors.append((relative, error.strerror or str(error)))
            return

        if (
            (windows_safe or IS_WINDOWS)
            and destination_info is None
            and stat.S_ISLNK(source_info.st_mode)
        ):
            # exFAT can't store links, and on Windows only an administrator
            # (or Developer Mode) may make one, so copy what the link points to.
            try:
                source_info = os.stat(source_path)
            except OSError:
                skip(relative, "link to a missing file")
                return

            if not stat.S_ISREG(source_info.st_mode):
                skip(relative, "link to a folder (exFAT can't store links)")
                return

        if destination_info is not None:
            plan.matched.add(name_key(found))

            if (
                stat.S_ISREG(source_info.st_mode)
                and stat.S_ISREG(destination_info.st_mode)
                and source_info.st_size != destination_info.st_size
            ):
                if sync:
                    plan.changed.append(PlanItem(
                        source_path, relative, False, source_info.st_size,
                        target, found,
                    ))
                    plan.total_bytes += source_info.st_size
                else:
                    skip(relative, "a different version is already there")
            else:
                plan.existing += 1

                if sync and stat.S_ISREG(source_info.st_mode):
                    plan.present.append(PlanItem(
                        source_path, relative, False, source_info.st_size, found,
                    ))
            return

        if stat.S_ISLNK(source_info.st_mode):
            item = PlanItem(source_path, relative, True, 0, target)
        elif stat.S_ISREG(source_info.st_mode):
            item = PlanItem(
                source_path, relative, False, source_info.st_size, target
            )
            plan.total_bytes += source_info.st_size
        else:
            skip(relative, "special item")
            return

        plan.items.append(item)

        if target != relative:
            plan.renamed += 1

        # On Windows itself the copy still works (see os_path), but MusicBee
        # and many other players can't open a path that long.
        if windows_safe or IS_WINDOWS:
            length = windows_path_length(destination, target)

            if length > WINDOWS_MAX_PATH:
                plan.warnings.append((
                    target,
                    f"path is {length} characters; some Windows apps "
                    f"stop at {WINDOWS_MAX_PATH + 1}",
                ))

    for root_dir, dir_names, file_names in os.walk(
        source,
        topdown=True,
        onerror=walk_error,
        followlinks=False,
    ):
        if should_cancel is not None and should_cancel():
            raise Cancelled()

        root_path = Path(root_dir)
        real_directories = []

        # Old song versions a sync set aside stay on the stick; an import
        # would hand them to MusicBee as duplicates.
        if root_path.parent == source / BACKUPS_FOLDER:
            dir_names[:] = [
                name for name in dir_names
                if name not in (REPLACED_FOLDER, REMOVED_FOLDER)
            ]

        for directory_name in dir_names:
            if is_junk(directory_name):
                plan.ignored += 1
                continue

            directory_path = root_path / directory_name

            # Symlinked folders are copied as links, not followed.
            if os.path.islink(directory_path):
                relative = directory_path.relative_to(source)
                plan.linked.add(name_key(relative))
                plan.linked.add(name_key(windows_relative(relative)))
                consider(directory_path)
            else:
                real_directories.append(directory_name)

        dir_names[:] = real_directories

        for file_name in sorted(file_names):
            if is_junk(file_name):
                plan.ignored += 1
                continue

            consider(root_path / file_name)

    plan.items.sort(key=lambda item: str(item.relative).lower())
    return plan


# A song whose details were edited is rewritten with new tags, so its size
# changes a little. Old and new copies count as the same song within this.
MOVED_SIZE_TOLERANCE = 0.05
MOVED_MIN_BYTES = 256 * 1024
MAX_DUPLICATE_CHECKS = 2000

# Where in an old copy to take samples of its audio, as parts of its size.
# Tags and artwork sit at the start or end of a file.
AUDIO_SAMPLES = (0.4, 0.6)
AUDIO_SAMPLE_BYTES = 4096


def track_number(name):
    """Leading track number of a file name such as "03 Song.m4a"."""
    digits = ""

    for character in name:
        if character.isdigit():
            digits += character
        elif digits and character in " -._":
            break
        else:
            return None

    return int(digits) if digits else None


def title_key(name):
    """File name without track number or extension, for matching."""
    stem = Path(name).stem
    number = track_number(stem)

    if number is not None:
        # A name that is only a number ("1999", "03") is its own title, or
        # every such song would look like every other.
        stem = stem.lstrip("0123456789").lstrip(" -._") or stem

    return name_key(Path(windows_part(stem)))


def same_song(old_path, old_size, item, require_title=False):
    """Score how likely the destination file old_path is item before an edit.

    The size must be close and the names must agree (same or shortened title,
    or same track number); size alone never counts. With require_title, a
    track number alone isn't enough either.
    """
    if old_path.suffix.lower() != item.relative.suffix.lower():
        return 0

    tolerance = max(MOVED_MIN_BYTES, item.size * MOVED_SIZE_TOLERANCE)

    if abs(old_size - item.size) > tolerance:
        return 0

    score = 0
    old_title = title_key(old_path.name)
    new_title = title_key(item.relative.name)

    if old_title == new_title:
        score += 2
    elif min(len(old_title), len(new_title)) >= 4 and (
        old_title in new_title or new_title in old_title
    ):
        # A title cut down or extended, e.g. "Song _ Official Video" → "Song".
        score += 1

    title_score = score
    old_number = track_number(old_path.name)

    if old_number is not None and old_number == track_number(item.relative.name):
        score += 1

    if score == 0 or (require_title and title_score == 0):
        return 0

    if abs(old_size - item.size) <= item.size * 0.01:
        score += 1

    if old_size == item.size:
        score += 1

    return score


def audio_samples(path, size):
    """Short pieces from the middle of a song, or None if they say too little."""
    samples = []

    try:
        with open(os_path(path), "rb") as file:
            for part in AUDIO_SAMPLES:
                file.seek(int(size * part))
                samples.append(file.read(AUDIO_SAMPLE_BYTES))
    except OSError:
        return None

    # Silence repeats a few bytes and would be found in other songs too.
    if any(len(set(sample)) < 16 for sample in samples):
        return None

    return samples


def has_audio(path, samples):
    """Whether a song holds these samples, wherever its tags moved them."""
    try:
        with open(os_path(path), "rb") as file:
            with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
                return all(data.find(sample) >= 0 for sample in samples)
    except (OSError, ValueError):
        return False


def best_match(candidates, destination, relative, size, require_title=False):
    """Index of the candidate PlanItem this old copy is an earlier version of.

    Names and sizes only narrow the candidates down; editing a song's details
    leaves its audio as it was, so the audio decides.
    """
    scores = []

    for index, item in enumerate(candidates):
        score = same_song(relative, size, item, require_title)

        if score >= 2:
            scores.append((-score, index))

    samples = audio_samples(destination / relative, size) if scores else None

    if samples is None:
        return None

    for _score, index in sorted(scores):
        if has_audio(candidates[index].source, samples):
            return index

    return None


def find_moved_and_removed(plan, destination, should_cancel=None):
    """Find destination files that no longer belong to a source file.

    Each one that looks like a song now missing under a new path (same type,
    nearly the same size, the same title or track number, and the same audio)
    is paired with it as a move; the rest are listed as removed from the library.
    """
    orphans = []

    for root_dir, dir_names, file_names in os.walk(destination):
        if should_cancel is not None and should_cancel():
            raise Cancelled()

        root_path = Path(root_dir)

        if root_path == destination:
            dir_names[:] = [n for n in dir_names if n != BACKUPS_FOLDER]

        dir_names[:] = [
            n for n in dir_names
            if not is_junk(n)
            and name_key((root_path / n).relative_to(destination)) not in plan.linked
        ]

        for name in file_names:
            if is_junk(name):
                continue

            path = root_path / name
            relative = path.relative_to(destination)

            if name_key(relative) in plan.matched:
                continue

            try:
                info = os.lstat(path)
            except OSError:
                continue

            if stat.S_ISREG(info.st_mode):
                orphans.append((relative, info.st_size))

    # First pair old copies with songs not copied yet: those moved.
    missing = [item for item in plan.items if not item.is_symlink]
    unused = []

    for relative, size in orphans:
        if should_cancel is not None and should_cancel():
            raise Cancelled()

        match = best_match(missing, destination, relative, size)

        if match is None:
            unused.append((relative, size))
            continue

        item = missing.pop(match)
        item.replaces = relative
        plan.moved.append(item)

    # Then with songs already there: an earlier backup copied the edited
    # version and left the old copy behind as a duplicate.
    left = []

    if len(unused) <= MAX_DUPLICATE_CHECKS:
        by_type = {}

        for item in plan.present:
            by_type.setdefault(item.relative.suffix.lower(), []).append(item)

        for relative, size in unused:
            if should_cancel is not None and should_cancel():
                raise Cancelled()

            candidates = by_type.get(relative.suffix.lower(), [])
            # Many songs share a track number, so a leftover must also share
            # its title before it's treated as a duplicate.
            match = best_match(
                candidates, destination, relative, size, require_title=True
            )

            if match is None:
                left.append(relative)
            else:
                plan.duplicates.append((relative, candidates[match]))
    else:
        left = [relative for relative, _size in unused]

    plan.removed = sorted(
        (path for path in left if path.suffix.lower() in SONG_TYPES),
        key=lambda path: str(path).lower(),
    )


def remove_empty_folder(folder):
    """Remove folder if it holds nothing but Mac clutter like .DS_Store."""
    try:
        names = os.listdir(folder)
    except OSError:
        return False

    for name in names:
        if not is_junk(name) or os.path.isdir(os.path.join(folder, name)):
            return False

    for name in names:
        try:
            remove_entry(os.unlink, os.path.join(folder, name))
        except OSError:
            return False

    try:
        remove_entry(os.rmdir, folder)
    except OSError:
        return False

    return True


def set_aside(destination_root, relative, folder):
    """Move destination_root/relative into folder, keeping its path.

    Folders left empty are removed. Nothing is deleted.
    """
    old = destination_root / relative
    new = folder / relative
    ensure_parent(folder, relative)

    if os.path.lexists(new):
        raise FileExistsError(errno.EEXIST, "Already set aside", str(new))

    os.rename(old, new)
    drop_appledouble(new)
    remove_empty_parents(destination_root, old.parent)


def remove_empty_parents(destination_root, parent):
    """Remove parent and the folders above it, up to the root, while empty."""
    while parent != destination_root and destination_root in parent.parents:
        if not remove_empty_folder(parent):
            break

        drop_appledouble(parent)
        parent = parent.parent


def delete_song(destination_root, relative):
    """Permanently delete destination_root/relative and any emptied folders."""
    path = destination_root / relative
    force_remove(os.unlink, path)
    drop_appledouble(path)
    remove_empty_parents(destination_root, path.parent)


def prune_replaced(destination_root, keep=KEEP_REPLACED, name=REPLACED_FOLDER):
    """Delete the Replaced folders of all but the newest keep backups.

    name picks the other kind of folder, REMOVED_FOLDER.

    Each sync sets old versions aside in its own dated backup; without
    pruning they pile up run after run. The newest ones stay, so a bad edit
    can still be undone. The rest of a backup (library database, playlists)
    is never touched; a backup folder left empty is removed.
    Returns (number of Replaced folders deleted, [(path, error)]).
    """
    backups = Path(destination_root) / BACKUPS_FOLDER

    try:
        folders = sorted(
            (
                entry for entry in backups.iterdir()
                if entry.is_dir() and (entry / name).is_dir()
            ),
            key=lambda path: path.name,
            reverse=True,
        )
    except OSError:
        return 0, []

    removed = 0
    errors = []

    for folder in folders[keep:]:
        replaced = folder / name

        try:
            remove_tree(replaced)
        except OSError as error:
            errors.append((replaced, error))
            continue

        removed += 1
        drop_appledouble(replaced)

        if remove_empty_folder(folder):
            drop_appledouble(folder)

    return removed, errors


def partial_path(destination):
    name = PARTIAL_PREFIX + destination.name + PARTIAL_SUFFIX

    if len(name.encode("utf-8", "surrogateescape")) > MAX_NAME_BYTES:
        digest = hashlib.sha1(
            destination.name.encode("utf-8", "surrogateescape")
        ).hexdigest()
        name = PARTIAL_PREFIX + digest + PARTIAL_SUFFIX

    return destination.with_name(name)


def hide_file(path):
    """Mark a file hidden on Windows, where a leading dot doesn't do it."""
    if os.name != "nt":
        return

    try:
        import ctypes

        FILE_ATTRIBUTE_HIDDEN = 0x2
        ctypes.windll.kernel32.SetFileAttributesW(
            str(os_path(path)), FILE_ATTRIBUTE_HIDDEN
        )
    except (OSError, AttributeError):
        pass


def unhide_file(path):
    """Clear the hidden mark hide_file set; renaming the file keeps it."""
    if os.name != "nt":
        return

    try:
        import ctypes

        FILE_ATTRIBUTE_HIDDEN = 0x2
        path = os_path(path)
        attributes = os.stat(path).st_file_attributes
        ctypes.windll.kernel32.SetFileAttributesW(
            str(path), attributes & ~FILE_ATTRIBUTE_HIDDEN
        )
    except (OSError, AttributeError):
        pass


def make_writable(path):
    """Clear the read-only mark copystat copied from the source (Windows).

    A song marked read-only on the stick would otherwise stay read-only on
    the PC, so MusicBee couldn't save tag edits to it, and a failed copy's
    partial file couldn't be removed.
    """
    if not IS_WINDOWS:
        return

    try:
        mode = os.stat(path).st_mode

        if not mode & stat.S_IWRITE:
            os.chmod(path, mode | stat.S_IWRITE)
    except OSError:
        pass


def remove_partial(path):
    """Remove a partial file an earlier, interrupted copy left behind.

    On Windows it is hidden, and Windows won't open a hidden file for
    writing, so it would block the next copy of that song.
    """
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except PermissionError:
        make_writable(path)

        try:
            os.unlink(path)
        except OSError:
            pass
    except OSError:
        pass


def rename_into_place(temporary, destination, attempts=10):
    """Rename the finished copy. Returns False if destination appeared.

    On Windows a virus scanner or the search indexer often still has a file
    open for a moment after it was written, which makes the rename fail, so
    it is tried again for a few seconds before giving up.
    """
    for attempt in range(1, attempts + 1):
        try:
            os.rename(temporary, destination)
            return True
        except FileExistsError:
            # Windows never replaces an existing file on rename.
            return False
        except PermissionError as error:
            if (
                not IS_WINDOWS
                or getattr(error, "winerror", None) not in WINDOWS_IN_USE_ERRORS
                or attempt == attempts
            ):
                raise

            time.sleep(0.1 * attempt)

    return False


def ensure_parent(destination_root, relative):
    """Create the folders for relative under destination_root.

    Unlike mkdir(parents=True) this never recreates destination_root
    itself, so a drive that was unplugged mid-copy can't turn into a
    folder of the same name on the internal disk.
    """
    if not destination_root.is_dir():
        raise DestinationGone(str(destination_root))

    folder = destination_root

    for part in relative.parent.parts:
        folder = folder / part

        try:
            Path(os_path(folder)).mkdir()
        except FileExistsError:
            pass
        except FileNotFoundError as error:
            raise DestinationGone(str(destination_root)) from error
        else:
            drop_appledouble(folder)

    return folder


def name_key(relative):
    return unicodedata.normalize("NFC", str(relative)).casefold()


def name_clash_locks(items):
    """Return a lock for each destination name shared by several items.

    exFAT and default APFS ignore case, so "Song.mp3" and "song.mp3" from a
    case-sensitive source land on the same file. Copied at the same time,
    both would pass the exists check and one would replace the other.
    """
    counts = Counter(name_key(item.target) for item in items)
    return {key: threading.Lock() for key, count in counts.items() if count > 1}


def copy_item(item, destination_root, on_bytes=None, should_cancel=None):
    """Copy one planned item. Returns False if it appeared in the meantime."""
    ensure_parent(destination_root, item.target)
    destination = destination_root / item.target
    long_destination = os_path(destination)

    if os.path.lexists(long_destination):
        return False

    if item.is_symlink:
        os.symlink(os.readlink(item.source), long_destination)
        drop_appledouble(destination)
        return True

    temporary = partial_path(destination)
    long_temporary = os_path(temporary)
    remove_partial(long_temporary)

    try:
        with open(item.source, "rb") as reader, open(long_temporary, "wb") as writer:
            hide_file(temporary)

            while True:
                if should_cancel is not None and should_cancel():
                    raise Cancelled()

                chunk = reader.read(CHUNK_SIZE)

                if not chunk:
                    break

                writer.write(chunk)

                if on_bytes is not None:
                    on_bytes(len(chunk))

        try:
            shutil.copystat(item.source, long_temporary)
        except OSError:
            # Some drives (e.g. exFAT) can't hold every macOS flag or
            # timestamp; the file contents are what matter.
            pass

        make_writable(long_temporary)

        if os.path.lexists(long_destination) or not rename_into_place(
            long_temporary, long_destination
        ):
            os.unlink(long_temporary)
            drop_appledouble(temporary)
            return False

    except BaseException:
        remove_partial(long_temporary)
        drop_appledouble(temporary)
        raise

    unhide_file(destination)
    drop_appledouble(destination)
    return True


def default_media_folder():
    """Return Apple Music's default media folder, if it exists."""
    media = DEFAULT_MUSIC_FOLDER / "Media.localized"

    if not media.is_dir():
        media = DEFAULT_MUSIC_FOLDER / "Media"

    if (media / "Music").is_dir():
        return media / "Music"

    return media if media.is_dir() else None


def find_music_library(source=None):
    """Find the Apple Music library database (a .musiclibrary bundle).

    It normally sits next to the Media folder, so look above the source
    first, then fall back to the default location.
    """
    candidates = []

    if source:
        candidates.extend(Path(source).expanduser().parents)

    candidates.append(DEFAULT_MUSIC_FOLDER)

    for folder in candidates:
        try:
            bundles = sorted(folder.glob("*.musiclibrary"))
        except OSError:
            continue

        for bundle in bundles:
            if bundle.is_dir():
                return bundle

    return None


def snapshot_stamp(now):
    # No colons: Windows and exFAT don't allow them.
    return now.strftime("%Y-%m-%d %H.%M.%S")


def snapshot_folder(destination_root, stamp):
    """Create a new dated folder under Library Backups.

    It's always a new folder, so an earlier backup is never replaced.
    """
    if not destination_root.is_dir():
        raise DestinationGone(str(destination_root))

    backups = destination_root / BACKUPS_FOLDER

    try:
        backups.mkdir()
        drop_appledouble(backups)
    except FileExistsError:
        pass

    folder = backups / stamp
    number = 2

    while True:
        try:
            folder.mkdir()
            drop_appledouble(folder)
            return folder
        except FileExistsError:
            folder = backups / (stamp + f" ({number})")
            number += 1


def copy_tree(source, destination, should_cancel=None):
    """Copy the folder source to destination, which must not exist yet.

    The copy is written under a temporary name and renamed when complete,
    so a cancelled or failed backup never looks like a finished one.
    Returns the number of bytes copied.
    """
    temporary = partial_path(destination)
    copied = 0

    try:
        for root_dir, dir_names, file_names in os.walk(source):
            if should_cancel is not None and should_cancel():
                raise Cancelled()

            root_path = Path(root_dir)
            target_root = temporary / root_path.relative_to(source)
            target_root.mkdir(exist_ok=True)

            dir_names[:] = [name for name in dir_names if not is_junk(name)]

            for file_name in file_names:
                if is_junk(file_name):
                    continue

                source_file = root_path / file_name

                if os.path.islink(source_file):
                    continue

                shutil.copyfile(source_file, target_root / file_name)
                copied += os.path.getsize(source_file)

        os.rename(temporary, destination)

    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        drop_appledouble(temporary)
        raise

    drop_appledouble(destination)
    drop_appledoubles_in(destination)
    return copied


# Reads every ordinary playlist from Apple Music as JSON:
# [{"name": ..., "tracks": [posix path or null, ...]}, ...]
PLAYLISTS_SCRIPT = """
function run() {
    var music = Application("Music");
    var lists = music.userPlaylists();
    var result = [];

    for (var i = 0; i < lists.length; i++) {
        var list = lists[i];

        if (list.specialKind() !== "none") {
            continue;
        }

        var locations = [];

        try {
            locations = list.fileTracks.location();
        } catch (error) {}

        result.push({
            name: list.name(),
            tracks: locations.map(function (location) {
                return location ? location.toString() : null;
            })
        });
    }

    return JSON.stringify(result);
}
"""


class PlaylistError(Exception):
    pass


def run_cancellable(command, should_cancel=None, timeout=600):
    """Run command, killing it if should_cancel() turns true."""
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    waited = 0.0

    while True:
        try:
            stdout, stderr = process.communicate(timeout=0.25)
            return process.returncode, stdout, stderr
        except subprocess.TimeoutExpired:
            waited += 0.25

            if should_cancel is not None and should_cancel():
                process.kill()
                process.communicate()
                raise Cancelled()

            if waited >= timeout:
                process.kill()
                process.communicate()
                raise


def read_playlists(should_cancel=None, timeout=600):
    """Ask Apple Music for its playlists. Returns [(name, [Path or None])]."""
    try:
        returncode, stdout, stderr = run_cancellable(
            ["osascript", "-l", "JavaScript", "-e", PLAYLISTS_SCRIPT],
            should_cancel,
            timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PlaylistError("Apple Music didn't answer: " + str(error))

    if returncode != 0:
        message = stderr.strip()

        if "-1743" in message:
            raise PlaylistError(
                "Not allowed to read Apple Music playlists. Allow it in "
                "System Settings → Privacy & Security → Automation, "
                "then try again."
            )

        raise PlaylistError("Apple Music couldn't list playlists: " + message)

    try:
        data = json.loads(stdout)
    except ValueError as error:
        raise PlaylistError("Unexpected answer from Apple Music.") from error

    return [
        (
            str(entry.get("name") or "Untitled"),
            [Path(track) if track else None for track in entry.get("tracks", [])],
        )
        for entry in data
    ]


def relative_to_source(track, source):
    for base in (source, source.resolve()):
        for path in (track, track.resolve()):
            try:
                return path.relative_to(base)
            except ValueError:
                pass

    return None


def write_playlists(
    playlists,
    source,
    destination_root,
    folder,
    windows_safe=False,
):
    """Write each playlist as an .m3u8 file inside folder.

    Paths are relative to the playlist file, with Windows backslashes, so
    they keep working whatever drive letter the stick gets. Tracks that
    aren't in the source folder or weren't copied are left out.
    Returns (playlists written, tracks written, tracks left out).
    """
    folder.mkdir()
    drop_appledouble(folder)
    used = set()
    written = tracks_written = left_out = 0

    for name, tracks in playlists:
        lines = ["#EXTM3U"]

        for track in tracks:
            relative = None if track is None else relative_to_source(track, source)

            if relative is None:
                left_out += 1
                continue

            target = windows_relative(relative) if windows_safe else relative
            on_destination = destination_root / target

            if not on_destination.exists() and target != relative:
                on_destination = destination_root / relative

            if not on_destination.exists():
                left_out += 1
                continue

            lines.append(
                os.path.relpath(on_destination, folder).replace(os.sep, "\\")
            )
            tracks_written += 1

        file_name = windows_part(name)
        candidate = file_name
        number = 2

        while candidate.casefold() in used:
            candidate = file_name + f" ({number})"
            number += 1

        used.add(candidate.casefold())

        playlist = folder / (candidate + ".m3u8")

        with open(playlist, "w", encoding="utf-8") as file:
            file.write("\r\n".join(lines) + "\r\n")

        drop_appledouble(playlist)

        written += 1

    return written, tracks_written, left_out


def volume_of(path):
    """Return /Volumes/<name> for a path on an external drive, else None."""
    parts = Path(os.path.abspath(path)).parts

    if len(parts) >= 3 and parts[1] == "Volumes":
        volume = Path(*parts[:3])

        if os.path.ismount(volume) and not os.path.islink(volume):
            return volume

    return None


def music_is_running():
    try:
        return subprocess.run(
            ["pgrep", "-x", "Music"], capture_output=True
        ).returncode == 0
    except OSError:
        return False


# Only look one level further into folders with this few subfolders, so a
# drive full of artist folders isn't scanned twice.
MATCH_MAX_SUBFOLDERS = 20
MATCH_MIN_SHARED = 3


def child_keys(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return set()

    return {
        name_key(Path(windows_part(name)))
        for name in names
        if not is_junk(name) and name != BACKUPS_FOLDER
    }


def nearby_folders(root):
    """Subfolders of root, and theirs, as long as there are only a few."""
    found = []
    level = [root]

    for _depth in range(2):
        next_level = []

        for folder in level:
            try:
                subfolders = [
                    entry.path for entry in os.scandir(folder)
                    if entry.is_dir(follow_symlinks=False)
                    and not is_junk(entry.name)
                    and entry.name != BACKUPS_FOLDER
                ]
            except OSError:
                continue

            if len(subfolders) > MATCH_MAX_SUBFOLDERS:
                continue

            next_level.extend(Path(path) for path in subfolders)

        found.extend(next_level)
        level = next_level

    return found


def better_folder_match(source, destination):
    """Spot a destination that holds this music one level up or down.

    For example the music was backed up to "Stick/Music" but the
    destination is now "Stick", or the music folder is now "~/Music/Music"
    instead of ".../Media.localized/Music". Every path then differs, so the
    whole library would be copied again. Returns None, or a dict with
    "role" ("source" or "destination"), "path" and "message".
    """
    source_keys = child_keys(source)
    destination_keys = child_keys(destination)

    if not source_keys:
        return None

    current = len(source_keys & destination_keys)
    best = None

    for folder in nearby_folders(destination):
        shared = len(source_keys & child_keys(folder))

        if best is None or shared > best[0]:
            best = (shared, "destination", folder)

    for folder in nearby_folders(source):
        folder_keys = child_keys(folder)
        shared = len(folder_keys & destination_keys)

        if best is None or shared > best[0]:
            best = (shared, "source", folder)

    if best is None:
        return None

    shared, role, folder = best

    if shared < MATCH_MIN_SHARED or shared <= current * 2:
        return None

    if role == "destination":
        message = (
            "\"" + str(folder) + "\" already has " + f"{shared:,}"
            + " of the same folders as your music folder. Choose it as the "
            "destination, or this will copy your music a second time."
        )
    else:
        message = (
            "The destination matches \"" + str(folder) + "\" inside your "
            "music folder (" + f"{shared:,}" + " of the same folders). Choose "
            "it as the music folder, or this will copy your music a "
            "second time."
        )

    return {"role": role, "path": str(folder), "message": message}


def list_drive_roots():
    """Return the root folders of the drives that are plugged in.

    On Windows that is every drive letter except the system drive; elsewhere
    it is each volume under /Volumes (macOS) or /media and /mnt (Linux).
    """
    if IS_WINDOWS:
        return windows_drive_roots()

    roots = []

    for base in ("/Volumes", "/media", "/mnt"):
        try:
            roots.extend(
                Path(entry.path) for entry in os.scandir(base)
                if entry.is_dir() and not entry.is_symlink()
            )
        except OSError:
            continue

    return roots


DRIVE_UNKNOWN = 0
DRIVE_NO_ROOT_DIR = 1
DRIVE_REMOTE = 4


def windows_drive_roots():
    """Local drives with a letter, except the system drive.

    This runs every time the window comes to the front, so it must be quick:
    letters in use come from GetLogicalDrives instead of trying all 26, and
    network drives are left out, since one whose server is away can take
    many seconds to answer (and a USB stick is never one). An empty card
    reader or DVD drive must not pop up "There is no disk in the drive".
    """
    import ctypes
    import string

    system = os.environ.get("SystemDrive", "C:").rstrip("\\/").upper()
    roots = []

    try:
        kernel32 = ctypes.windll.kernel32
        mask = kernel32.GetLogicalDrives()
    except (AttributeError, OSError):
        kernel32 = None
        mask = (1 << 26) - 1

    SEM_FAILCRITICALERRORS = 0x0001
    SEM_NOOPENFILEERRORBOX = 0x8000
    old_mode = ctypes.c_uint(0)

    try:
        if kernel32 is not None:
            kernel32.SetThreadErrorMode(
                SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX,
                ctypes.byref(old_mode),
            )
    except (AttributeError, OSError):
        pass

    try:
        for index, letter in enumerate(string.ascii_uppercase):
            if not mask & (1 << index) or letter + ":" == system:
                continue

            root = letter + ":\\"

            if kernel32 is not None and kernel32.GetDriveTypeW(root) in (
                DRIVE_UNKNOWN, DRIVE_NO_ROOT_DIR, DRIVE_REMOTE,
            ):
                continue

            try:
                if os.path.isdir(root):
                    roots.append(Path(root))
            except OSError:
                continue
    finally:
        try:
            if kernel32 is not None:
                kernel32.SetThreadErrorMode(old_mode.value, None)
        except (AttributeError, OSError):
            pass

    return roots


def subfolders(folder, limit=100):
    """Up to limit subfolders of a folder, so a huge folder isn't listed in full."""
    found = []

    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if len(found) >= limit:
                    break

                if entry.is_dir(follow_symlinks=False) and not is_junk(entry.name):
                    found.append(Path(entry.path))
    except OSError:
        pass

    return sorted(found, key=lambda path: path.name.casefold())


def find_backup_folder(root, loose=False):
    """Find the music folder a Music Library Backup left on a drive.

    The backup folder is the one that holds "Library Backups". With loose,
    a folder named "Music" on the drive is used when there is none. That
    guess is only for when the user asks to look, because any drive with a
    Music folder of its own would match. Returns None if nothing fits.
    """
    root = Path(root)

    try:
        if (root / BACKUPS_FOLDER).is_dir():
            return root

        children = sorted(
            (
                Path(entry.path) for entry in os.scandir(root)
                if entry.is_dir(follow_symlinks=False) and not is_junk(entry.name)
            ),
            key=lambda path: path.name.casefold(),
        )
    except OSError:
        return None

    for child in children:
        try:
            if (child / BACKUPS_FOLDER).is_dir():
                return child
        except OSError:
            continue

    # One level deeper, for a drive that holds e.g. "MUSIC BACKUP\Music".
    for child in children:
        for grandchild in subfolders(child):
            try:
                if (grandchild / BACKUPS_FOLDER).is_dir():
                    return grandchild
            except OSError:
                continue

    if loose:
        for child in children:
            if child.name.casefold() == "music":
                return child

    return None


def find_backup_drives(roots=None, loose=False):
    """Return [(drive root, backup folder)] for drives holding a backup."""
    found = []

    for root in (list_drive_roots() if roots is None else roots):
        folder = find_backup_folder(root, loose)

        if folder is not None:
            found.append((Path(root), folder))

    return found


def latest_playlists_folder(root):
    """Return the Playlists folder of the newest library backup, or None."""
    backups = Path(root) / BACKUPS_FOLDER

    try:
        folders = sorted(
            (entry for entry in backups.iterdir() if entry.is_dir()),
            key=lambda path: path.name,
            reverse=True,
        )
    except OSError:
        return None

    for folder in folders:
        playlists = folder / PLAYLISTS_FOLDER

        if playlists.is_dir():
            return playlists

    return None


FOLDERID_MUSIC = "4BD8D571-6D19-48D3-BE97-422220080E43"


def windows_music_folder():
    """The user's Music folder as Windows has it, or None.

    It isn't always ~\\Music: OneDrive's folder backup moves it to
    ~\\OneDrive\\Music, and it can be moved to another drive in its
    Properties. MusicBee keeps its library in the real one.
    """
    if not IS_WINDOWS:
        return None

    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        guid = (ctypes.c_ubyte * 16).from_buffer_copy(
            uuid.UUID(FOLDERID_MUSIC).bytes_le
        )
        pointer = ctypes.c_void_p()
        shell32 = ctypes.windll.shell32
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long

        if shell32.SHGetKnownFolderPath(
            ctypes.byref(guid), 0, None, ctypes.byref(pointer)
        ) != 0:
            return None

        try:
            folder = ctypes.wstring_at(pointer.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(pointer)

        return Path(folder) if folder else None
    except (AttributeError, OSError, ValueError):
        return None


def user_music_folder():
    """This user's Music folder."""
    folder = windows_music_folder()

    if folder is not None and folder.is_dir():
        return folder

    return Path.home() / "Music"


def default_import_folder():
    """Where music is imported to on this computer by default."""
    return user_music_folder() / "Apple Music Library"


def musicbee_playlists_folder():
    """MusicBee's own Playlists folder, if MusicBee has been set up here."""
    for music in dict.fromkeys((user_music_folder(), Path.home() / "Music")):
        folder = music / "MusicBee" / "Playlists"

        if folder.is_dir():
            return folder

    return None


def load_playlist_state(state_file):
    """Read {playlist name: fingerprint of what this app last wrote}."""
    try:
        with open(state_file, encoding="utf-8") as file:
            state = json.load(file)
    except (OSError, ValueError):
        return {}

    return state if isinstance(state, dict) else {}


def save_playlist_state(state_file, state):
    state_file = Path(state_file)
    state_file.parent.mkdir(parents=True, exist_ok=True)

    with open(state_file, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2)


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def add_playlists_to_musicbee(playlists_folder, target_folder, state_file=None):
    """Copy .m3u8 playlists into MusicBee's Playlists folder.

    The backup writes playlists with paths relative to their own folder,
    which stop working once a file is moved, so the copies get full paths.
    Tracks that aren't on this computer are left out.

    A playlist this app wrote earlier is updated, but only while it still
    matches what was written; one you've since edited in MusicBee, or made
    yourself, is never touched. state_file remembers what was written.
    Returns a dict of counts: written, updated, unchanged, kept_edited,
    kept_other, tracks and left_out.
    """
    playlists_folder = Path(playlists_folder)
    target_folder = Path(target_folder)
    state = load_playlist_state(state_file) if state_file else {}
    mine = state.setdefault(str(target_folder).casefold(), {})
    counts = dict(
        written=0, updated=0, unchanged=0, kept_edited=0, kept_other=0,
        tracks=0, left_out=0,
    )

    try:
        _add_playlists(playlists_folder, target_folder, mine, counts)
    finally:
        # Even after a failure, remember what was written so far.
        if state_file:
            save_playlist_state(state_file, state)

    return counts


def _add_playlists(playlists_folder, target_folder, mine, counts):
    for playlist in sorted(playlists_folder.glob("*.m3u8")):
        target = target_folder / playlist.name
        key = playlist.name.casefold()
        lines = ["#EXTM3U"]
        tracks = left_out = 0

        with open(playlist, encoding="utf-8-sig") as file:
            entries = [line.strip() for line in file]

        for entry in entries:
            if not entry or entry.startswith("#"):
                continue

            track = Path(os.path.normpath(
                playlists_folder / entry.replace("\\", os.sep).replace("/", os.sep)
            ))

            if os.path.isfile(os_path(track)):
                lines.append(str(track))
                tracks += 1
            else:
                left_out += 1

        data = ("\r\n".join(lines) + "\r\n").encode("utf-8")
        new_print = fingerprint(data)
        outcome = "written"

        if target.exists():
            current = fingerprint(target.read_bytes())

            if current == new_print:
                # Identical to what this app would write, whoever wrote it
                # (the memory file may have been lost), so manage it again.
                outcome = "unchanged"
            elif key not in mine:
                outcome = "kept_other"
            elif current == mine[key]:
                outcome = "updated"
            else:
                outcome = "kept_edited"

        if outcome in ("written", "updated"):
            target_folder.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            mine[key] = new_print
        elif outcome == "unchanged":
            mine[key] = new_print

        counts[outcome] += 1

        if outcome in ("written", "updated", "unchanged"):
            counts["tracks"] += tracks
            counts["left_out"] += left_out
