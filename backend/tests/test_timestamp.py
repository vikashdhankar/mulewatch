"""RFC 3161 time-stamps of case evidence:  cd backend && python -m pytest -q tests/test_timestamp.py"""
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("MW_DATA_DIR", tempfile.mkdtemp())
os.environ["MW_SCREENSHOTS"] = "0"
os.environ["MW_TG_EVIDENCE"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
import requests  # noqa: E402

from app import evidence, timestamp  # noqa: E402
from app.config import DATA_DIR  # noqa: E402
from app.db import AuditLog, EvidenceFile, Post, SessionLocal, init_db  # noqa: E402

needs_openssl = pytest.mark.skipif(not shutil.which("openssl"), reason="openssl command not installed")


def setup_module():
    init_db()


def new_case(level="Medium", age_min=10) -> int:
    with SessionLocal() as s:
        p = Post(platform="Telegram", url="https://t.me/x/1", text="t", source="watcher", risk_level=level, risk_score=50)
        s.add(p)
        s.flush()
        f = evidence.case_dir(p.id) / "capture.txt"
        f.write_text("captured text\n")
        ef = evidence._record(s, p, "text", f, p.url)
        ef.captured_at = datetime.utcnow() - timedelta(minutes=age_min)
        s.commit()
        return p.id


@needs_openssl
def test_query_is_built_by_openssl(tmp_path):
    f = tmp_path / "m.txt"
    f.write_text("x")
    q = timestamp.make_query(f)
    assert q[:1] == b"\x30" and len(q) > 40                  # a DER TimeStampReq


def test_pending_waits_for_settled_medium_cases():
    fresh = new_case(age_min=1)
    low = new_case(level="Low")
    ready = new_case()
    with SessionLocal() as s:
        todo = timestamp.pending(s, 100)
    assert ready in todo and fresh not in todo and low not in todo


def test_stamp_case_records_manifest_and_token(monkeypatch):
    pid = new_case()
    monkeypatch.setattr(timestamp, "make_query", lambda path: b"q")
    monkeypatch.setattr(timestamp, "request_token", lambda q: b"signed-reply")
    monkeypatch.setattr(timestamp, "read_reply", lambda p: {"granted": True, "time": "Nov 29 05:28:23 2026 GMT"})
    monkeypatch.setattr(timestamp, "verify_token", lambda m, t: True)
    out = timestamp.stamp_case(pid)
    assert out == {"tsa_time": "Nov 29 05:28:23 2026 GMT", "verified": True, "files": 1}
    with SessionLocal() as s:
        files = {f.kind: f for f in evidence.files_for(s, pid)}
        man = (DATA_DIR / files["hash manifest"].path).read_text()
        assert files["text"].sha256 in man and "MW-%05d" % pid in man
        assert "signature verified" in files["timestamp token"].note
        assert s.query(AuditLog).filter_by(case_id=pid, action="evidence.timestamped").count() == 1
        assert pid not in timestamp.pending(s, 100)            # covered until a new file arrives
        f = evidence.case_dir(pid) / "later.txt"
        f.write_text("later\n")
        ef = evidence._record(s, s.get(Post, pid), "text", f)
        ef.captured_at = datetime.utcnow() - timedelta(minutes=10)
        s.commit()
        assert pid in timestamp.pending(s, 100)


def test_unreachable_authority_leaves_nothing(monkeypatch):
    pid = new_case()
    monkeypatch.setattr(timestamp, "make_query", lambda path: b"q")

    def down(q):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(timestamp, "request_token", down)
    timestamp.run_round()
    assert "not reachable" in timestamp.status()["error"]
    with SessionLocal() as s:
        assert not s.query(EvidenceFile).filter_by(post_id=pid, kind="hash manifest").count()
        assert pid not in timestamp.pending(s, 100)            # retried later
    assert not list(evidence.case_dir(pid).glob("timestamp_*"))
