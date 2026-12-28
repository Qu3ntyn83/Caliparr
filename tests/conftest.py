"""Läuft vor allen Testdateien: Die Datenbank liegt immer in einem Wegwerfordner, nie in /data."""
import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="caliparr-test-")
