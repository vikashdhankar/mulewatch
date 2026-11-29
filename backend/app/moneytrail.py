"""Money trail: the payment and contact identifiers in cases, linked across cases, sources and Telegram channels.

An identifier (phone, UPI ID, bank account, IFSC, crypto wallet, Telegram/@ account) is listed when it appears in a
case at Medium or above (not marked a false positive). For each one it shows the cases, the sources they came
from, the bank that can act on it (IFSC / UPI handle) and, through the Telegram watcher's keyed hashes, in how
many watched channels and posts it was seen, including Low posts that never became a case. The watcher stores
only keyed hashes, so an identifier seen only in Low posts is counted but its value is not known here.

Values are shown in full to Investigating Officers and supervisors and partly hidden for analysts (masking.py),
as everywhere else. Exporting the list is audited."""
import csv
import io
import logging
import os
import re
from collections import defaultdict
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import func

from . import audit, banks
from .auth import can, current_user, ip_of, require
from .db import Post, SessionLocal, WatchIdent, WatchPost
from .masking import mask_value

log = logging.getLogger("mulewatch.trail")

LEVELS = ("Medium", "High", "Critical")
# case entity kind -> label, Telegram watcher hash type
KINDS = {
    "phone": ("Phone", "PHONE"),
    "upi": ("UPI ID", "UPI"),
    "bank_account": ("Bank account", "ACCOUNT"),
    "ifsc": ("IFSC", None),
    "crypto_wallet": ("Crypto wallet", "WALLET"),
    "telegram": ("Telegram account", "HANDLE"),
}
MASKED = ("phone", "bank_account")


def normalise(kind: str, value: str) -> str:
    """One spelling per identifier: '@Seller', 't.me/seller' -> '@seller' (kind telegram)."""
    v = (value or "").strip()
    if kind == "telegram":
        v = re.sub(r"^(?:https?://)?(?:t|telegram)\.me/(?:s/)?", "", v, flags=re.I).lstrip("@").lower()
        return "@" + v if v and not v.startswith("+") and not v.startswith("joinchat") else ""
    if kind == "upi":
        return v.lower()
    if kind == "ifsc":
        return v.upper()
    if kind == "crypto_wallet":
        return v.lower() if v.lower().startswith("0x") else v
    if kind == "bank_account":
        return re.sub(r"\D", "", v)
    return v


def case_identifiers(post) -> list[tuple[str, str]]:
    ents = post.entities or {}
    own = (post.author or "").lstrip("@").lower()
    out = set()
    for kind in KINDS:
        src = list(ents.get(kind, []))
        if kind == "telegram":
            src += ents.get("handle", [])
        for v in src:
            n = normalise(kind, v)
            if n and not (kind == "telegram" and n == "@" + own):     # a channel's own name links nothing
                out.add((kind, n))
    return sorted(out)


class WatchHasher:
    """The Telegram watcher's keyed hash of an identifier (research/pii/redact.py, same salt and normalisation),
    so a case identifier can be found among the watcher's hashes. None when the salt isn't configured."""

    def __init__(self):
        self.red = None
        try:
            from watcher import research  # noqa: F401  (research/ on sys.path, research/.env loaded)
            from pii.redact import Redactor, _norm_phone
            salt = os.environ.get("WATCHER_HASH_SALT") or os.environ.get("RESEARCH_HASH_SALT", "")
            if len(salt) >= 16:
                self.red, self.norm_phone = Redactor(salt), _norm_phone
        except Exception as e:                        # noqa: BLE001  (no research deps: no Telegram linking)
            log.info("Telegram linking off: %s", type(e).__name__)

    def key(self, kind: str, value: str) -> str | None:
        t = KINDS[kind][1]
        if not (self.red and t):
            return None
        v = value
        if kind == "phone":
            v = self.norm_phone(value)
        elif kind == "telegram":
            v = value.lstrip("@")
        return f"{t}:{self.red.hash(t, v)}"


_hasher = None


def hasher() -> WatchHasher:
    global _hasher
    if _hasher is None:
        _hasher = WatchHasher()
    return _hasher


def _bank(kind: str, value: str) -> dict:
    if kind == "ifsc":
        i = banks.ifsc_info(value)
        where = ", ".join(x for x in (i["branch"], i["district"], i["state"]) if x)
        return {"bank": i["bank"], "bank_code": i["bank_code"], "detail": where}
    if kind == "upi":
        u = banks.upi_info(value)
        return {"bank": u["bank"], "bank_code": u["bank_code"],
                "detail": f"{u['app']} UPI handle @{u['handle']}" if u["app"] else f"UPI handle @{u['handle']}"}
    return {"bank": "", "bank_code": "", "detail": ""}


def _iso(d):
    return d.isoformat() if d else None


def build(s, can_see_full: bool) -> dict:
    """Every identifier of a Medium+ case, with its cases, sources and Telegram sightings."""
    posts = s.query(Post).filter(Post.risk_level.in_(LEVELS)).filter(
        (Post.label.is_(None)) | (Post.label != "false_positive")).all()
    items: dict[tuple, dict] = {}
    for p in posts:
        for kind, value in case_identifiers(p):
            it = items.setdefault((kind, value), {"kind": kind, "value": value, "cases": [], "sources": set(),
                                                  "first_seen": None, "last_seen": None, "max_score": 0.0})
            it["cases"].append({"id": p.id, "level": p.risk_level, "score": round(p.risk_score or 0),
                                "platform": p.platform, "source": p.source, "status": p.status,
                                "author": p.author, "category": p.category})
            it["sources"].add((p.platform or p.source or "").split(" · ")[0])     # "Charcha forum · c/X" -> forum
            when = p.posted_at or p.ingested_at
            it["first_seen"] = min(filter(None, (it["first_seen"], when)), default=None)
            it["last_seen"] = max(filter(None, (it["last_seen"], when)), default=None)
            it["max_score"] = max(it["max_score"], p.risk_score or 0)
    h = hasher()
    keys = {k: h.key(*k) for k in items}
    wanted = [k for k in keys.values() if k]
    seen = defaultdict(lambda: {"channels": set(), "posts": 0})
    if wanted:
        for hsh, ch, n in s.query(WatchIdent.hash, WatchIdent.channel, func.count(WatchIdent.id)).filter(
                WatchIdent.hash.in_(wanted)).group_by(WatchIdent.hash, WatchIdent.channel):
            seen[hsh]["channels"].add(ch)
            seen[hsh]["posts"] += n
    rows = []
    for (kind, value), it in items.items():
        tg = seen.get(keys[(kind, value)]) if keys[(kind, value)] else None
        channels = sorted(tg["channels"]) if tg else []
        places = len({c["author"] for c in it["cases"]} | {"@" + c for c in channels})
        rows.append({
            "id": f"{kind}:{value}", "kind": kind, "label": KINDS[kind][0],
            "value": value if can_see_full or kind not in MASKED else mask_value(value),
            "masked": not can_see_full and kind in MASKED, **_bank(kind, value),
            "cases": sorted(it["cases"], key=lambda c: -c["score"]), "case_count": len(it["cases"]),
            "sources": sorted(it["sources"]), "tg_channels": channels, "tg_posts": tg["posts"] if tg else 0,
            "places": places, "max_score": round(it["max_score"]),
            "first_seen": _iso(it["first_seen"]), "last_seen": _iso(it["last_seen"]),
        })
    rows.sort(key=lambda r: (-r["places"], -r["case_count"], -r["max_score"], r["id"]))
    linked = {k for k in keys.values() if k}
    q = s.query(func.count(func.distinct(WatchIdent.hash)))
    tg_only = (q.filter(~WatchIdent.hash.in_(linked)) if linked else q).scalar() or 0
    return {"items": rows, "telegram_linking": h.red is not None, "telegram_only_identifiers": tg_only,
            "generated": datetime.utcnow().isoformat(timespec="seconds")}


def detail(s, ident: str, can_see_full: bool) -> dict | None:
    kind, _, value = ident.partition(":")
    if kind not in KINDS:
        return None
    data = build(s, True)
    row = next((r for r in data["items"] if r["id"] == f"{kind}:{normalise(kind, value)}"), None)
    if row is None:
        return None
    key = hasher().key(kind, row["value"])
    posts = []
    if key:
        ids = [i for (i,) in s.query(WatchIdent.watch_post_id).filter(WatchIdent.hash == key)]
        for w in s.query(WatchPost).filter(WatchPost.id.in_(ids)).order_by(WatchPost.posted_at.desc()).limit(50):
            posts.append({"channel": w.channel, "link": w.link, "posted_at": _iso(w.posted_at), "route": w.route,
                          "score": w.score, "category": w.category, "case_id": w.post_id,
                          "text": (w.masked_text or w.masked_ocr or "")[:240]})
    if not can_see_full and kind in MASKED:
        row = dict(row, value=mask_value(row["value"]), masked=True)
    return {**row, "telegram_posts": posts}


def to_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Type", "Identifier", "Bank / app", "Bank code", "Branch / detail", "Cases", "Case IDs",
                "Sources", "Telegram channels", "Telegram posts", "Highest risk score", "First seen (UTC)",
                "Last seen (UTC)"])
    for r in rows:
        w.writerow([r["label"], r["value"], r["bank"], r["bank_code"], r["detail"], r["case_count"],
                    " ".join(f"MW-{c['id']:05d}" for c in r["cases"]), "; ".join(r["sources"]),
                    " ".join("@" + c for c in r["tg_channels"]), r["tg_posts"], r["max_score"],
                    r["first_seen"] or "", r["last_seen"] or ""])
    return ("﻿" + buf.getvalue()).encode("utf-8")           # BOM: Excel opens Hindi text correctly


# ----------------------------------------------------------------------------- API

router = APIRouter(prefix="/api")


def _filter(rows, kind: str, linked: bool, q: str):
    q = (q or "").strip().lower()
    return [r for r in rows if (not kind or r["kind"] == kind) and (not linked or r["places"] >= 2)
            and (not q or q in r["value"].lower() or q in r["bank"].lower()
                 or any(q in ("mw-%05d" % c["id"]) for c in r["cases"]))]


@router.get("/trail")
def trail(kind: str = "", linked: bool = False, q: str = "", limit: int = Query(300, le=2000),
          u=Depends(current_user)):
    with SessionLocal() as s:
        data = build(s, can(u, "IO"))
    rows = _filter(data["items"], kind, linked, q)
    counts = {k: sum(1 for r in data["items"] if r["kind"] == k) for k in KINDS}
    return {**data, "items": rows[:limit], "total": len(rows), "counts": counts,
            "linked_total": sum(1 for r in data["items"] if r["places"] >= 2)}


@router.get("/trail/item")
def trail_item(id: str, u=Depends(current_user)):                  # noqa: A002
    with SessionLocal() as s:
        d = detail(s, id, can(u, "IO"))
    if d is None:
        raise HTTPException(404, "This identifier is not in any case")
    return d


@router.get("/trail.csv")
def trail_csv(request: Request, kind: str = "", linked: bool = False, q: str = "", u=Depends(require("IO"))):
    """The list as a spreadsheet for bank / I4C / NPCI requests. Investigating Officers and supervisors only."""
    with SessionLocal() as s:
        rows = _filter(build(s, True)["items"], kind, linked, q)
        audit.log(u, "trail.exported", detail={"rows": len(rows), "kind": kind, "linked": linked, "q": q[:60]},
                  ip=ip_of(request), session=s)
        s.commit()
    name = f"mulewatch-money-trail-{datetime.utcnow():%Y%m%d-%H%M}.csv"
    return Response(to_csv(rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
