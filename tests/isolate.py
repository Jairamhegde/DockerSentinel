"""
Imported first by every test file: tests use a throw-away database, never the
real one in the user's data folder, and never show real pop-ups.
"""

import os
import tempfile

_folder = tempfile.TemporaryDirectory(prefix="sentinel-tests-")
os.environ["SENTINEL_DB"] = os.path.join(_folder.name, "test.db")
os.environ["SENTINEL_DESKTOP"] = "0"
os.environ.pop("WEBHOOK_URL", None)
