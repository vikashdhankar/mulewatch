"""Loaded by pytest before any test module: every test run uses a throw-away data directory, never the real
backend/data (a test file that forgets to set MW_DATA_DIR would otherwise write test cases into it)."""
import os
import tempfile

os.environ.setdefault("MW_DATA_DIR", tempfile.mkdtemp(prefix="mw-test-"))
os.environ.setdefault("MW_TG_EVIDENCE", "0")
os.environ.setdefault("MW_TIMESTAMPS", "0")
