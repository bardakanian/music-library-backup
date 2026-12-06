"""The activity log: every status line the app shows, with the time and version.

Lines are written by a background thread, so a slow or missing disk never holds up
the window. If the file can't be written the line is dropped and the app carries on.
Never pass secrets or file contents here: names of files and items are fine.
"""

import atexit
import os
import queue
import re
import threading
import time

LIMIT = 5 * 1024 * 1024
# Email addresses (Google Drive folders carry one in their path) never reach the log.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


class ActivityLog:
    def __init__(self, path, version):
        self.path = path
        self.version = version
        self.lines = queue.Queue()
        self.thread = None
        self.lock = threading.Lock()
        self.file_lock = threading.Lock()

    def format(self, text):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        text = EMAIL.sub("<email>", str(text))
        return "".join(f"{stamp} {self.version}: {line}\n" for line in (text.splitlines() or [""]))

    def write(self, text):
        """Queue text for the log; returns at once."""
        self.lines.put((self.path, self.format(text)))
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="activity log", daemon=True)
                self.thread.start()

    def flush(self, timeout=2.0):
        """Wait (briefly) until the queued lines are written."""
        end = time.monotonic() + timeout
        while self.lines.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.01)

    def write_now(self, text):
        """Write text before returning (for worker threads only). False if it couldn't be written."""
        try:
            self._append(self.path, self.format(text))
            return True
        except Exception:
            return False

    def _run(self):
        while True:
            path, lines = self.lines.get()
            try:
                self._append(path, lines)
            except Exception:
                pass
            finally:
                self.lines.task_done()

    def _append(self, path, text):
        with self.file_lock:
            self._append_unlocked(path, text)

    def _append_unlocked(self, path, text):
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        try:
            if os.path.getsize(path) > LIMIT:
                root, ext = os.path.splitext(path)
                os.replace(path, f"{root}.old{ext}")
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as file:
            file.write(text)


_logs = []


@atexit.register
def _flush_all():
    for log in _logs:
        log.flush(1.0)


def open_log(path, version):
    log = ActivityLog(path, version)
    _logs.append(log)
    return log
