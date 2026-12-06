import tempfile
from pathlib import Path

import app_qt

# Tests never write to the real activity log.
_LOG_DIR = tempfile.TemporaryDirectory()
app_qt.ACTIVITY_LOG.path = str(Path(_LOG_DIR.name) / "Music Library Backup.log")
