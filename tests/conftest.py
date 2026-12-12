import os
import tempfile

os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="clipvault-test-"))
