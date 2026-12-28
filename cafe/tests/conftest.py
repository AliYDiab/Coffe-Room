"""Keep desktop imports, including GUI test subprocesses, away from cafe.db."""
from pathlib import Path
from tempfile import TemporaryDirectory
import backup_manager

_test_dir = TemporaryDirectory(ignore_cleanup_errors=True)
backup_manager.base_dir = lambda: Path(_test_dir.name)

import firebase_sync
firebase_sync.DB_PATH = str(backup_manager.base_dir() / "cafe.db")
