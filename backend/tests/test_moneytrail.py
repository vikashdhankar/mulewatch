"""Money trail (identifiers linked across cases, sources and Telegram channels):
cd backend && python -m pytest -q tests/test_moneytrail.py"""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("MW_DATA_DIR", tempfile.mkdtemp())
os.environ["MW_SCREENSHOTS"] = "0"
os.environ["MW_TG_EVIDENCE"] = "0"
os.environ["MW_TIMESTAMPS"] = "0"
SALT = "trail-test-salt-0123456789abcdef"
os.environ["WATCHER_HASH_SALT"] = SALT
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, moneytrail  # noqa: E402
from app.db import AuditLog, Post, SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.pipeline import ingest  # noqa: E402
from watcher import config  # noqa: E402
from watcher.process import Processor  # noqa: E402

from pii.redact import Redactor  # noqa: E402

CFG = config.merge(config.load(), {"llm": {"enabled": False}})
NOW = datetime.now(timezone.utc).replace(microsecond=0)
PHONE = "92000 81234"
UPI = "trailmule7@ybl"


class Model:
    name = "trail-test-model"

    def predict(self, text):
        if "kit" in text.lower():
            return {"account_sale": 0.95, "unrelated": 0.05}, ["kit"]
        return {"unrelated": 0.97}, []


def rec(channel, mid, text, minutes_ago):
    return {"post_id": f"tg:{channel}:{mid}", "message_id": mid, "channel": channel, "text": text, "ocr_text": "",
            "date": (NOW - timedelta(minutes=minutes_ago)).isoformat(), "media_type": "none"}


def setup_module():
    init_db()
    auth.ensure_demo_users()
    moneytrail._hasher = None
    p = Processor(CFG, Redactor(SALT), Model(), sender=lambda t: None)
    assert p.handle(rec("trail_a", 1, f"Current account kit ready, call {PHONE}, Jaipur", 300)).post_id
    assert p.handle(rec("trail_b", 1, f"Savings account kit, call {PHONE}, pay {UPI}", 200)).post_id
    low = p.handle(rec("trail_c", 1, f"hello friends, my number {PHONE}", 100))
    assert low.route == "LOW" and low.post_id is None                 # seen, but no case
    with SessionLocal() as s:
        post = ingest(s, text=f"Rent your account, commission daily, UPI {UPI}", platform="Charcha forum",
                      author="seller9", url="https://forum.example/p/9", source="forum", recompute=False)
        post.risk_level, post.risk_score = "High", 75
        s.commit()


def client(user):
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": user, "password": auth.DEMO_PASSWORD}).status_code == 200
    return c


def find(items, kind, contains):
    return next(r for r in items if r["kind"] == kind and contains in r["value"])


def test_identifier_linked_across_cases_sources_and_channels():
    d = client("io").get("/api/trail").json()
    assert d["telegram_linking"] is True
    phone = find(d["items"], "phone", "9200081234")
    assert phone["case_count"] == 2 and phone["tg_channels"] == ["trail_a", "trail_b", "trail_c"]
    assert phone["tg_posts"] == 3 and phone["places"] == 3            # the Low post counts as a sighting
    upi = find(d["items"], "upi", UPI)
    assert upi["case_count"] == 2 and set(upi["sources"]) == {"Telegram", "Charcha forum"}
    assert upi["bank"] and "@ybl" in upi["detail"]                    # the bank that can act on it
    assert not any(r["kind"] == "telegram" and r["value"] in ("@trail_a", "@trail_b") for r in d["items"])
    linked = client("io").get("/api/trail?linked=true").json()["items"]
    assert all(r["places"] >= 2 for r in linked) and any(r["id"] == upi["id"] for r in linked)


def test_analyst_sees_numbers_masked():
    d = client("analyst").get("/api/trail?kind=phone").json()
    row = next(r for r in d["items"] if r["case_count"] == 2)
    assert row["masked"] and "9200081234" not in row["value"] and "•" in row["value"]
    assert all(r["kind"] == "phone" for r in d["items"])


def test_item_detail_lists_telegram_posts():
    c = client("io")
    pid = find(c.get("/api/trail").json()["items"], "phone", "9200081234")["id"]
    d = c.get("/api/trail/item", params={"id": pid}).json()
    assert {p["channel"] for p in d["telegram_posts"]} == {"trail_a", "trail_b", "trail_c"}
    assert all("9200081234" not in p["text"] for p in d["telegram_posts"])      # watcher text stays masked
    assert c.get("/api/trail/item", params={"id": "phone:+910000000000"}).status_code == 404


def test_export_is_for_officers_and_audited():
    assert client("analyst").get("/api/trail.csv").status_code == 403
    r = client("io").get("/api/trail.csv?linked=true")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    body = r.content.decode("utf-8-sig")
    assert UPI in body and "MW-" in body and "@trail_c" in body
    with SessionLocal() as s:
        assert s.query(AuditLog).filter_by(action="trail.exported").count() == 1
