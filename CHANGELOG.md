Bump `VERSION` in `app_qt.py` and add an entry here with every change.

# Changelog

## 2.6.1 — 2026-12-06

- `make_launcher.py` puts `Music Library Backup.app` on the Desktop instead of in `/Applications`, so there's one launcher and no Desktop link to keep in step.

## 2.6.0 — 2026-12-06

- Everything the log panel shows, the main status changes (checking, saving the library backup, cancelling, the final result) and folder errors are also written, with the time and version, to `~/Library/Logs/Music Library Backup.log` (on Windows, a `Logs` folder next to the settings). The file is kept under 5 MB: the previous one becomes `Music Library Backup.old.log`. It is written off the window's thread and skipped if it can't be written.

## 2.5.3 — 2026-12-03

- Fix: songs and folders with accented names (such as `Sì`) could fail to be deleted from exFAT drives with "No such file or directory". macOS only deletes them by the exact Unicode form they were saved in, which isn't always the form it lists.

## 2.5.2 — 2026-12-03

- Fix: **Sync edits** could take a different song with a similar title and size for an old copy, set it aside, and delete it two syncs later. Old copies are now recognised by their audio, which stays the same when a song's details are edited.

## 2.5.1 — 2026-12-03

Fixes for **Mirror deletions** and the two keep options:

- Only songs are taken out of the backup. Photos, documents and videos on the drive are left alone.
- The app asks first when more than a tenth of the backup would be taken out, in case the wrong music folder is chosen or the library is incomplete.
- With **Keep old versions** off, copies matched only by name and size are set aside instead of deleted, since another artist's song can match.
- Songs the scan skipped, and songs behind a linked folder, no longer count as removed from the library.
- A song that can't be deleted keeps its permissions.
- `Replaced` and `Removed` folders older than the latest two syncs are deleted also when the keep options are off.
- Songs about to be deleted count as free space.
- Preview says what will happen instead of what was done.

## 2.5.0 — 2026-12-03

- New **Keep old versions** option (on by default). Off, the old version of an edited song is deleted once its new version is copied, instead of going to `Library Backups/<date>/Replaced/`. If the new version can't be copied, the old one is kept.
- New **Keep removed songs** option (on by default) for **Mirror deletions**. On, songs removed from your library go to `Library Backups/<date>/Removed/`, kept from the latest two syncs. Off, they are deleted from the drive.
- The sync options have their own row in the window.

## 2.4.1 — 2026-12-03

- Fix: **Mirror deletions** deletes nothing when part of the music folder couldn't be read. Songs in an unreadable folder looked deleted and would have been erased from the backup.
- **Cancel** now also stops deletions, and the scan summary says when songs will be deleted from the backup.

## 2.4.0 — 2026-12-03

- New **Mirror deletions** option (off by default, needs **Sync edits**). Songs you delete from your library are also deleted from the backup, and folders left empty are removed, so the backup matches your library. This can't be undone, so run **Preview** first: it lists the songs. Nothing is deleted if no song in your music folder matches the backup (wrong folder chosen).

## 2.3.6 — 2026-11-29

- **Sync edits** no longer leaves a new `Replaced` folder behind on every run. Old versions from the latest two syncs are kept so a bad edit can still be undone; older `Replaced` folders are deleted. The library database and playlists in those backups are left as they are, and a backup folder left empty is removed. Change `KEEP_REPLACED` in `copy_core.py` to keep more or fewer.

## 2.3.5 — 2026-11-24

- Fix: installing the app no longer leaves a second copy of it behind in the project folder. The installer built the bundle in `build/` and then copied it into Applications, so every install produced an identical twin that duplicate scanners flagged. It now builds in a temporary folder that is discarded after installing. `--no-install` still writes to `build/` as before.
- Fix: a bundle left in `build/` under an older app name is now removed on the next build instead of lingering forever.

## 2.3.4 — 2026-11-14

Windows fixes:

- Fix: a song whose earlier copy was interrupted (crash, power cut, app killed) failed once with "Permission denied". The leftover partial file is hidden, and Windows won't open a hidden file for writing. Leftover partials are now removed before copying.
- Fix: paths over 260 characters failed to copy (as "no longer available") on PCs where Windows long paths are off, which is the default. An import can cross the limit even when every path fit on the stick, since `C:\Users\<name>\Music\Apple Music Library` is much longer than `E:\Music`. Such paths are now copied, and flagged under **Problems** because MusicBee and many other players can't open them.
- Fix: pulling out the stick during an import listed every remaining song as skipped. The import now stops and says the stick is gone.
- Fix: a copy failed when a virus scanner or the search indexer still had the new file open for a moment. The final rename is now retried for a few seconds.
- Fix: songs marked read-only on the stick stayed read-only on the PC, so MusicBee couldn't save tag edits to them.
- Fix: the default import folder and MusicBee's Playlists folder are now found in your real Music folder when Windows keeps it elsewhere (OneDrive folder backup, or moved in its Properties). Before, the music went to an unused `C:\Users\<name>\Music` and the playlists weren't added to MusicBee.
- Fix: looking for the stick no longer checks network drives, which can freeze the window for seconds whenever it comes to the front while a server is away. It only checks drive letters that are in use, and an empty card reader can't pop up "There is no disk in the drive".
- Fix: a source on an unplugged drive now says "Drive "E:" is not connected" instead of "Folder not found".
- Fix: folders chosen or dropped are shown and saved as `E:\Music` instead of `E:/Music`. Earlier saved settings are converted when they're loaded.
- Fix: links in the source are copied as the files they point to on Windows, where only an administrator can make links.
- Fix: in an import, the "copy your music a second time" warning offers **Import Anyway** instead of **Back Up Anyway**.
- Fix: **Windows-safe names** also covers `COM0`, `LPT0`, `COM¹`–`COM³`, `LPT¹`–`LPT³`, `CONIN$` and `CONOUT$`, which Windows reserves as well.
- Fix: the older Tkinter app (`main.py`) kept its settings in `C:\Users\<name>\Library\Application Support` on Windows. It now shares `%APPDATA%\Music Library Backup` with the main app, and uses Windows fonts.
- The Activity log uses Consolas at a size that matches the rest of the window on Windows.
- The tests now run on Windows. Tests that need Mac-only file names, links or the `.app` bundle are skipped there, and new tests cover the fixes above.

## 2.3.3 — 2026-11-14

- Fix: **Import to this computer** no longer copies the old song versions in `Library Backups/<date>/Replaced`. MusicBee's folder scan picked them up as duplicates of the current songs. They stay on the stick.
- Fix: songs whose names are only a number (such as `1999.mp3`, or `03.mp3` with no title) no longer all count as the same title. **Sync edits** could pair two different songs and set the wrong one aside.
- Fix: on Windows, imported files were left hidden. The temporary `.part` file is hidden while it's written, and the mark stayed after the rename. It's now cleared.
- Fix: "Cancelling…" stays in the status while a cancel finishes, instead of being replaced by the next progress update.

## 2.3.2 — 2026-11-14

- Fix: a destination that contains the music folder (such as `~/Music` itself) is now refused. With **Sync edits** on, the app took the library's own files for old copies left on the drive and moved them into `Library Backups/<date>/Replaced`.
- Fix: a moved song is still copied to its new place when its old copy can't be set aside. Before, the song was left out of the backup. An edited song whose old copy can't be moved still waits, so nothing is overwritten.
- Fix: the "old versions set aside" count in the summary now counts only those actually moved, not every planned one.
- Fix: the **Add playlists to MusicBee** box was added to the options row twice.
- Fix: in Import mode, the stick is now looked for again when the window comes back to the front with no source chosen.
- Fix: saving settings in the older Tkinter app (`main.py`) no longer erases the mode, import folders and options saved by the main app.

## 2.3.1 — 2026-11-13

- Fix: in an import, choosing the folder above the backup (for example `MUSIC BACKUP` instead of `MUSIC BACKUP\Music`) said "No Library Backups folder here" even though one sat inside. The music would also have been copied into an extra `Music` folder and the playlists missed. The app now switches to the folder that holds `Library Backups` (up to two levels down, also for automatic detection) and says so in the log.

## 2.3.0 — 2026-11-13

- New **Sync edits** option (on by default). Editing a song in Apple Music rewrites the file and often moves it to a new Artist/Album folder, which left the old copy on the drive and either skipped the edit or copied the song twice. Now:
  - an edited song is copied again and its old version is set aside;
  - a song that moved is copied to its new place and the copy at its old place is set aside;
  - a leftover old copy of a song already on the drive (from earlier backups) is set aside.
  Old versions go to `Library Backups/<date>/Replaced/`, keeping their paths, and are never deleted. Folders left empty are removed. Songs no longer in the library are only listed.
- Old and new copies are matched by file type, nearly the same size, and the same or a shortened title (or the same track number for songs not yet copied); size alone never counts.
- New **Edits & removals** filter in Activity; Preview lists every change before anything happens.
- Sync edits applies to backups only; **Import to this computer** still only adds files, so a computer's own music is never moved.
## 2.2.2 — 2026-11-12

- Removed: the **Eject** button on the Windows side. Windows has no "Eject" action for USB hard drives that it lists as ordinary disks, and the safe-removal call it does offer was refused by Windows for reasons the app couldn't identify. Use the Windows "Safely Remove Hardware" icon in the taskbar after an import. Eject on the Mac is unchanged.
- A hard crash of the app now leaves a trace in `crash.log` in the settings folder.

## 2.2.1 — 2026-11-12

- Fix: automatic stick detection no longer picks a drive just because it has a folder named `Music`. It now needs a `Library Backups` folder; the looser match is only used when you click **Find USB stick**.
- Fix: the Windows launcher is stored with Windows line endings (and `.gitattributes` keeps `.bat` and `.command` files right), so it also works from a downloaded ZIP.
- Fix: playlists the app wrote earlier are managed again if `musicbee_playlists.json` is lost, as long as they still match; and what was written so far is remembered even if a later playlist fails.
- Fix: **Eject** is only offered for removable drives on Windows, so an internal disk no longer gets a button that can't work.

## 2.2.0 — 2026-11-12

- New **Import to this computer** mode for the Windows side. It copies the music from a Music Library Backup stick onto the PC, adding only what's missing and never overwriting. **Library Backups** (the database copy and the `.m3u8` playlists) comes along as it is. On Windows the app opens in this mode; on a Mac, switch with the menu in the header.
- **Find USB stick** looks for a drive that holds a backup and fills in the source. It also runs on its own the first time, when exactly one drive qualifies.
- New **Add playlists to MusicBee** option (on by default): after an import, the newest backup's `.m3u8` playlists are copied into `~\Music\MusicBee\Playlists` with full paths, since the relative paths in the backup stop working once a file is moved. A playlist the app wrote earlier is updated on the next import, so edits made on the Mac come through, but only while it's unchanged in MusicBee. One you've edited there, or made yourself, is never touched (the log says so). Tracks not found on the PC are left out. What the app wrote is remembered in `musicbee_playlists.json` in the settings folder.
- **Eject** now works on Windows too. In an import it ejects the USB stick, which the app only reports as ejected once the drive has actually gone. It's never offered for the system drive.
- The stick is found again if it comes back under another drive letter.
- Files being copied are written under `.cmf-partial-<name>.part`, which is also hidden on Windows, so a player watching the folder (MusicBee's monitoring) doesn't import half-copied files.
- The app now runs on Windows: settings are kept in `%APPDATA%\Music Library Backup`, and `Music Library Backup.bat` sets up `.venv` and starts it.

## 2.1.1 — 2026-11-11

- The GitHub repository is now `bardakanian/music-library-backup` (renamed from `copy-missing-files`; old links redirect). README clone instructions updated.

## 2.1.0 — 2026-11-11

- New safety check: when far more files look missing than are already there, the app checks whether the music folder and destination are one folder level apart (for example `~/Music/Music` instead of `Media.localized/Music`, or `Stick` instead of `Stick/Music`), which would copy the whole library a second time. Preview shows a warning; Back Up stops before copying and offers **Use That Folder**, **Back Up Anyway** or Cancel.
- Long status messages now wrap instead of being cut off.

## 2.0.1 — 2026-11-11

- Fix: on exFAT and FAT drives macOS wrote a hidden `._` file next to every copied file and new folder, which shows up on Windows as broken duplicates (such as `._song.m4a`) that MusicBee may try to import. The app now removes the `._` file of each item it creates, including library backups and playlists. Tested on a real exFAT volume.
- Fix: a failed or cancelled library backup left an empty dated folder in `Library Backups`.
- Fix: when two files would get the same Windows name, which one was copied could change between runs; it's now always the same one.

## 2.0.0 — 2026-11-11

- Renamed to **Music Library Backup**, focused on copying an Apple Music library to a USB stick for Windows and on backups. Saved folders from Copy Missing Files carry over; the launcher is now `Music Library Backup.command` and the bundle `Music Library Backup.app`.
- New **Windows-safe names** option (on by default): replaces characters Windows and exFAT reject, fixes trailing dots/spaces and reserved names, stores names as NFC, copies links as real files, flags paths over 259 characters, and skips files whose Windows names would clash. Copies made under the original names still count as already there.
- Mac-only clutter (`.DS_Store`, `._*`, `.localized`, `Icon\r`) is no longer copied.
- New **Back up library database** option: each run saves `Music Library.musiclibrary` in a new dated folder under `Library Backups/`, so earlier backups are never replaced.
- New **Export playlists (.m3u8)** option: reads playlists from Apple Music and writes them with relative Windows paths for MusicBee, leaving out tracks that aren't files in the music folder.
- New **Use Apple Music Library** button and an **Eject** button for the destination drive.
- Preview shows each file's new Windows-safe name; path-length warnings appear under Problems.

## 1.4.0 — 2026-11-08

- Copy up to 4 files at the same time (PySide6 app). Progress shows the files in flight, and Cancel, a full drive or an unplugged drive stop all of them and remove their partial copies.
- Names that differ only by case or Unicode form are copied one after the other, so neither can replace the other on drives that ignore case.

## 1.3.1 — 2026-11-02

- Fix: the summary said "1 item need attention" instead of "1 item needs attention".
- Add README with screenshots, MIT license, and sanitized demo screenshots in `assets/screenshots/`.

## 1.3.0 — 2026-11-02

- Redesigned window: app icon and version badge, Source → Destination folder cards with drop targets, free space and "drive not connected" warnings, and a progress card with size, speed, time left and the current file.
- New Preview button that lists what's missing (and its total size) without copying anything.
- Activity log can be filtered (Copied / To copy / Problems), copied to the clipboard, and the destination opened in Finder.
- New `make_launcher.py` builds `Copy Missing Files.app` with the app icon and version and installs it in Applications.
- Copy logic moved to `copy_core.py`, shared by the PySide6 and Tkinter apps.
- Fix: an interrupted copy left a half-written file that later runs treated as already copied; files are now written under a temporary name and renamed when complete.
- Fix: with the external drive unplugged, the destination path was recreated under `/Volumes` on the internal disk and filled there; a missing drive is now reported, also if it disconnects mid-copy.
- Fix: folders that couldn't be read were silently skipped; they're now reported as failures.
- Fix: the destination folder was created before checking it wasn't inside the source.
- Fix: a full destination drive failed every remaining file; free space is now checked first and the copy stops if the drive fills up.
- Fix: Cancel only took effect between files; it now stops within a large file and removes the partial copy.
- Fix: per-file UI updates slowed large copies; updates are now batched.
- Fix: a settings file that wasn't a JSON object crashed the app at startup.
- Fix: the Tkinter app quit mid-copy without asking.
- Tests no longer read the real settings file.

## 1.2.0 — 2026-11-01

- Show the version number in the window title.
- Add `VERSION` constant in `app_qt.py` as the single source of truth, also set as the Qt application version.
- Add tests that the title shows `VERSION` and that this changelog has a matching entry.

## 1.1.0 — 2026-10-30

- New PySide6 interface (`app_qt.py`) with folder cards, progress bar and live Copied / Skipped / Failed counts.
- Add a Cancel button, and ask before quitting while a copy is running.
- Accept folders dragged from Finder onto the folder fields.
- Add `Copy Missing Files.command` launcher that sets up `.venv` and PySide6 on first run.

## 1.0.0 — 2026-08-14

- First release: Tkinter app (`main.py`) that copies files present in the source folder but missing from the destination, without overwriting or deleting anything.
- Recreates symlinks, skips special files and files that disappear mid-copy, and falls back to a plain copy when macOS metadata can't be copied.
- Remembers the source and destination folders between runs.
