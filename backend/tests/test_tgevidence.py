"""Telegram evidence capture from the public web view:  cd backend && python -m pytest -q tests/test_tgevidence.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("MW_DATA_DIR", tempfile.mkdtemp())
os.environ["MW_SCREENSHOTS"] = "0"
os.environ["MW_TG_EVIDENCE"] = "0"          # no background thread in tests
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
import requests  # noqa: E402

from app import tgevidence  # noqa: E402
from app.config import DATA_DIR  # noqa: E402
from app.db import AuditLog, EvidenceFile, Post, SessionLocal, init_db  # noqa: E402
from app.evidence import sha256_file  # noqa: E402

EMBED = """<html><body><div class="tgme_widget_message text_not_supported_wrap js-widget_message"
 data-post="usdtseller/42" data-view="x" data-peer="c3659661004_-328205" data-peer-hash="aa">
<div class="tgme_widget_message_owner_name"><span dir="auto">USDT Seller Jaipur</span></div>
<a class="tgme_widget_message_photo_wrap 1 2" style="width:800px;background-image:url('https://cdn5.telesco.pe/file/AbC.jpg')"></a>
<a class="tgme_widget_message_photo_wrap" style="background-image:url('https://evil.example/x.jpg')"></a>
<div class="tgme_widget_message_text js-message_text">USDT cash deal Jaipur</div>
<span class="tgme_widget_message_views">1.2K</span>
<time datetime="2026-11-25T10:00:00+00:00" class="datetime">10:00</time></div></body></html>"""
GONE = '<html><div class="tgme_widget_message_error">Post not found</div></html>'
CHANNEL = """<html><head><meta property="og:title" content="USDT Seller &amp; Exchange">
<meta property="og:image" content="https://cdn5.telesco.pe/file/profile.jpg">
<meta property="og:description" content="Cash deal face to face"></head>
<body><div class="tgme_page_title"><span>USDT Seller</span></div><div class="tgme_page_extra">46 subscribers</div></body></html>"""


class Resp:
    def __init__(self, status=200, body=b"", ctype="text/html"):
        self.status_code, self.content, self.headers = status, body, {"Content-Type": ctype}
        self.ok = status < 400

    @property
    def text(self):
        return self.content.decode()

    def iter_content(self, n):
        yield self.content


def fake_get(pages):
    seen = []

    def get(url, stream=False):
        seen.append(url)
        for prefix, resp in pages.items():
            if url.startswith(prefix):
                return resp
        return Resp(404, b"no")
    get.seen = seen
    return get


def setup_module():
    init_db()
    tgevidence.PAUSE_S = 0


def new_case(url: str, level: str = "Medium") -> int:
    with SessionLocal() as s:
        p = Post(platform="Telegram", author="@usdtseller", url=url, text="USDT cash deal", source="watcher",
                 risk_level=level, risk_score=50)
        s.add(p)
        s.commit()
        return p.id


def test_parse_post_and_channel():
    info = tgevidence.parse_post(EMBED)
    assert info["found"] and info["channel_id"] == 3659661004
    assert info["media"] == ["https://cdn5.telesco.pe/file/AbC.jpg"]          # a non-Telegram host is ignored
    assert info["published"].startswith("2026-11-25") and info["views"] == "1.2K"
    assert not tgevidence.parse_post(GONE)["found"]
    ch = tgevidence.parse_channel(CHANNEL)
    assert ch["title"] == "USDT Seller & Exchange" and ch["subscribers"] == "46 subscribers" and ch["exists"]
    assert tgevidence.parse_channel(CHANNEL.replace("https://cdn5.telesco.pe/file/profile.jpg",
                                                    "data:image/svg+xml;base64,AA"))["photo_url"] == ""
    assert tgevidence.parse_post_url("https://t.me/usdtseller/42") == ("usdtseller", 42)
    assert tgevidence.parse_post_url("https://t.me/s/usdtseller/42") == ("usdtseller", 42)
    assert tgevidence.parse_post_url("https://t.me/usdtseller") is None
    assert tgevidence.parse_post_url("https://example.com/usdtseller/42") is None


def test_capture_stores_hashed_files_and_channel_id(monkeypatch):
    pid = new_case("https://t.me/usdtseller/42")
    get = fake_get({"https://t.me/usdtseller/42?embed=1": Resp(body=EMBED.encode()),
                    "https://cdn5.telesco.pe/file/AbC.jpg": Resp(body=b"\xff\xd8photo", ctype="image/jpeg"),
                    "https://cdn5.telesco.pe/file/profile.jpg": Resp(body=b"\xff\xd8prof", ctype="image/jpeg"),
                    "https://t.me/usdtseller": Resp(body=CHANNEL.encode())})
    monkeypatch.setattr(tgevidence, "_get", get)
    out = tgevidence.capture_case(pid)
    assert out["post_found"] and out["channel_id"] == 3659661004
    assert "evil.example" not in " ".join(get.seen)
    with SessionLocal() as s:
        files = s.query(EvidenceFile).filter_by(post_id=pid).all()
        kinds = sorted(f.kind for f in files)
        assert kinds == sorted(["post page", "media", "channel page", "channel photo", "channel record", "capture log"])
        for f in files:
            assert sha256_file(DATA_DIR / f.path) == f.sha256
        rec = next(f for f in files if f.kind == "channel record")
        channel = json.loads((DATA_DIR / rec.path).read_text())
        assert channel["channel_id"] == 3659661004 and channel["bot_api_id"] == -1003659661004
        assert channel["title"] == "USDT Seller & Exchange" and channel["subscribers"] == "46 subscribers"
        assert s.query(AuditLog).filter_by(case_id=pid, action="evidence.telegram_captured").count() == 1
        assert pid not in tgevidence.pending(s, 100)                 # captured once only


def test_deleted_post_is_recorded_as_not_found(monkeypatch):
    pid = new_case("https://t.me/usdtseller/43")
    monkeypatch.setattr(tgevidence, "_get", fake_get({"https://t.me/usdtseller/43?embed=1": Resp(body=GONE.encode()),
                                                       "https://t.me/usdtseller": Resp(body=CHANNEL.encode())}))
    out = tgevidence.capture_case(pid)
    assert out["post_found"] is False
    with SessionLocal() as s:
        log = s.query(EvidenceFile).filter_by(post_id=pid, kind="capture log").one()
        assert "NOT found" in log.note


def test_network_failure_records_nothing_and_retries_later(monkeypatch):
    pid = new_case("https://t.me/usdtseller/44")
    low = new_case("https://t.me/usdtseller/45", level="Low")
    other = new_case("https://example.com/p/1")

    def down(url, stream=False):
        raise requests.ConnectionError("blocked")
    monkeypatch.setattr(tgevidence, "_get", down)
    with SessionLocal() as s:
        todo = tgevidence.pending(s, 100)
    assert pid in todo and low not in todo and other not in todo
    tgevidence.run_round()
    assert "not reachable" in tgevidence.status()["error"]
    with SessionLocal() as s:
        assert s.query(EvidenceFile).filter_by(post_id=pid).count() == 0
        assert pid not in tgevidence.pending(s, 100)                  # waits RETRY_S before trying again
    with pytest.raises(requests.RequestException):
        tgevidence.capture_case(pid)


def _age_capture(pid, hours):
    from datetime import datetime, timedelta
    with SessionLocal() as s:
        for f in s.query(EvidenceFile).filter_by(post_id=pid).all():
            f.captured_at = datetime.utcnow() - timedelta(hours=hours)
        p = s.get(Post, pid)
        if p.online_checked_at:
            p.online_checked_at = datetime.utcnow() - timedelta(hours=hours)
        s.commit()


def test_recheck_online_then_removed(monkeypatch):
    pid = new_case("https://t.me/usdtseller/50")
    pages = {"https://t.me/usdtseller/50?embed=1": Resp(body=EMBED.encode()),
             "https://t.me/usdtseller": Resp(body=CHANNEL.encode())}
    monkeypatch.setattr(tgevidence, "_get", fake_get(pages))
    tgevidence.capture_case(pid)
    with SessionLocal() as s:
        assert s.get(Post, pid).online_checked_at and pid not in tgevidence.recheck_due(s)   # just captured
    _age_capture(pid, 7)
    with SessionLocal() as s:
        assert pid in tgevidence.recheck_due(s)
    assert tgevidence.recheck_case(pid) == "online"
    _age_capture(pid, 7)
    pages["https://t.me/usdtseller/50?embed=1"] = Resp(body=GONE.encode())
    assert tgevidence.recheck_case(pid) == "gone"
    with SessionLocal() as s:
        p = s.get(Post, pid)
        assert p.gone_at and p.status != "CONTENT_REMOVED"          # the workflow is the officer's decision
        rec = s.query(EvidenceFile).filter_by(post_id=pid, kind="removal record").one()
        data = json.loads((DATA_DIR / rec.path).read_text())
        assert data["last_seen_online_utc"] and data["found_missing_at_utc"]
        assert s.query(AuditLog).filter_by(case_id=pid, action="evidence.telegram_post_removed").count() == 1
        assert pid not in tgevidence.recheck_due(s)                 # recorded once
    assert tgevidence.recheck_case(pid) == ""


def test_recheck_needs_two_misses_and_ignores_errors(monkeypatch):
    pid = new_case("https://t.me/usdtseller/51")
    answers = iter([Resp(body=GONE.encode()), Resp(body=EMBED.encode())])   # a blip, then online again
    monkeypatch.setattr(tgevidence, "_get", lambda url, stream=False: next(answers))
    assert tgevidence.recheck_case(pid) == ""
    monkeypatch.setattr(tgevidence, "_get", lambda url, stream=False: Resp(502, b"bad gateway"))
    assert tgevidence.recheck_case(pid) == ""
    with SessionLocal() as s:
        assert s.get(Post, pid).gone_at is None


def test_already_gone_at_capture_sets_gone_at(monkeypatch):
    pid = new_case("https://t.me/usdtseller/52")
    monkeypatch.setattr(tgevidence, "_get", fake_get({"https://t.me/usdtseller/52?embed=1": Resp(body=GONE.encode()),
                                                       "https://t.me/usdtseller": Resp(body=CHANNEL.encode())}))
    tgevidence.capture_case(pid)
    with SessionLocal() as s:
        assert s.get(Post, pid).gone_at is not None


def test_evidence_pack_names_are_unique(monkeypatch):
    import io
    import zipfile
    from app import evidence
    pid = new_case("https://t.me/usdtseller/53")
    pages = {"https://t.me/usdtseller/53?embed=1": Resp(body=EMBED.encode()),
             "https://t.me/usdtseller": Resp(body=CHANNEL.encode())}
    monkeypatch.setattr(tgevidence, "_get", fake_get(pages))
    tgevidence.capture_case(pid)
    _age_capture(pid, 7)
    pages["https://t.me/usdtseller/53?embed=1"] = Resp(body=GONE.encode())
    tgevidence.recheck_case(pid)                                      # a second post.html
    with SessionLocal() as s:
        data = evidence.build_pack(s, s.get(Post, pid), b"%PDF", None)
    z = zipfile.ZipFile(io.BytesIO(data))
    names = [n for n in z.namelist() if n.startswith("evidence/")]
    assert len(names) == len(set(names)) and sum(n.endswith("post.html") for n in names) == 2
    assert not any(" " in n for n in names)
    man = json.loads(z.read("manifest.json"))
    assert man["online_status"]["found_missing_utc"]
    assert "openssl ts -verify" in z.read("README.txt").decode()
