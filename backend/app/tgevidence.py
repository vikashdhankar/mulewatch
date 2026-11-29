"""Evidence from Telegram's public web view (t.me), for cases whose URL is a public Telegram post.

For each such case at Medium or above, MuleWatch stores once, under evidence/MW-<case>/telegram_<UTC time>/:
  * post.html          the post's public page as Telegram served it (t.me/<channel>/<id>?embed=1)
  * screenshot.png     that page rendered in a browser (needs Playwright)
  * media_N.<ext>      the photos and video of the post, as served by Telegram's CDN
  * channel.html       the channel's public page
  * channel_photo.<ext> its profile photo
  * channel.json       the channel at capture time: title, @username, permanent channel ID, description,
                       subscriber count
  * capture.json       what was fetched, when, Telegram's answers, and whether the post was still online
Afterwards each post is checked again every 6 hours for 90 days. When it is gone, a removal record is stored
(telegram_removed_<UTC time>/: the page now showing it missing, a screenshot, and removal.json with the last
time it was seen online), the case's gone_at is set and the removal is audited.
No login is used: this is what anyone sees without an account. Each file is hashed (EvidenceFile) and the
capture is audited, like every other evidence file. A post deleted before capture is recorded as not found."""
import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

import requests

from . import audit, evidence
from .config import LEVEL_RANK
from .db import EvidenceFile, Post, SessionLocal

log = logging.getLogger("mulewatch.tgevidence")

ENABLED = os.getenv("MW_TG_EVIDENCE", "1") != "0"
LOOP_S = 60                     # look for new Telegram cases this often
RETRY_S = 30 * 60               # a case whose capture failed (network) is tried again after this
PAUSE_S = 2.0                   # between requests to Telegram
BATCH = 15                      # cases per round
MAX_MEDIA = 8                   # files per post
MAX_BYTES = 25 * 2 ** 20        # per file
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) MuleWatch-Evidence/2.0",
      "Accept-Language": "en-IN,en;q=0.8,hi;q=0.6"}
POST_URL = re.compile(r"^https?://(?:www\.)?t(?:elegram)?\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,63})/(\d+)/?(?:\?.*)?$")
CDN_HOSTS = ("telesco.pe", "cdn-telegram.org", "telegram-cdn.org", "telegram.org")
EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif", "video/mp4": "mp4"}

_state = {"running": False, "last_round": None, "captured": 0, "error": ""}
_failed: dict[int, float] = {}


def parse_post_url(url: str):
    m = POST_URL.match((url or "").strip())
    return (m.group(1), int(m.group(2))) if m else None


def _cdn(url: str) -> bool:
    h = (urlparse(url).hostname or "").lower()
    return urlparse(url).scheme == "https" and any(h == d or h.endswith("." + d) for d in CDN_HOSTS)


def _unescape(s: str) -> str:
    import html
    return html.unescape(s or "").strip()


def parse_post(page: str) -> dict:
    """What the public embed page shows about the post."""
    found = "tgme_widget_message_error" not in page and 'data-post="' in page
    media = re.findall(r"tgme_widget_message_photo_wrap[^>]*?background-image:url\('([^']+)'\)", page)
    media += re.findall(r"<video[^>]+src=\"([^\"]+)\"", page)
    media += re.findall(r"tgme_widget_message_video_thumb[^>]*?background-image:url\('([^']+)'\)", page)
    peer = re.search(r'data-peer="c(\d+)_', page)
    when = re.search(r'<time datetime="([^"]+)"', page)
    views = re.search(r'tgme_widget_message_views">([^<]*)<', page)
    author = re.search(r'tgme_widget_message_owner_name[^>]*><span[^>]*>([^<]*)<', page)
    seen, out = set(), []
    for u in media:
        u = _unescape(u)
        if u not in seen and _cdn(u):
            seen.add(u)
            out.append(u)
    return {"found": bool(found), "media": out[:MAX_MEDIA], "channel_id": int(peer.group(1)) if peer else None,
            "published": when.group(1) if when else "", "views": _unescape(views.group(1)) if views else "",
            "author": _unescape(author.group(1)) if author else ""}


def parse_channel(page: str) -> dict:
    def meta(prop):
        m = re.search(r'<meta property="og:%s" content="([^"]*)"' % prop, page)
        return _unescape(m.group(1)) if m else ""
    extra = re.search(r'tgme_page_extra">([^<]*)<', page)
    photo = meta("image")
    return {"title": meta("title"), "description": meta("description"),
            "photo_url": photo if photo.startswith("https://") else "",      # Telegram's placeholder is a data: URL
            "subscribers": _unescape(extra.group(1)) if extra else "",
            "exists": bool(re.search(r'tgme_page_title', page))}


# ----------------------------------------------------------------------------- one case

def _get(url: str, stream=False):
    time.sleep(PAUSE_S)
    return requests.get(url, headers=UA, timeout=25, stream=stream, allow_redirects=True)


def _download(url: str, dest_stem):
    """A CDN file, at most MAX_BYTES. Returns the path written, or None."""
    r = _get(url, stream=True)
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}"
    ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    path = dest_stem.with_suffix("." + EXT.get(ctype, "bin"))
    size = 0
    with open(path, "wb") as fh:
        for chunk in r.iter_content(65536):
            size += len(chunk)
            if size > MAX_BYTES:
                fh.close()
                path.unlink(missing_ok=True)
                return None, f"larger than {MAX_BYTES // 2 ** 20} MB, not kept"
            fh.write(chunk)
    return path, ""


def _screenshot(url: str, path) -> str:
    """Render the public page; '' on success, otherwise why not."""
    if not evidence.screenshots_available():
        return evidence.status().get("error") or "screenshots are off"
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                # a short viewport: the full-page shot is then as tall as the post itself, not a mostly blank page
                page = browser.new_page(viewport={"width": 720, "height": 240}, device_scale_factor=2,
                                        user_agent=UA["User-Agent"])
                page.goto(url, wait_until="networkidle", timeout=30000)
                page.screenshot(path=str(path), full_page=True)
            finally:
                browser.close()
        return ""
    except Exception as e:                      # noqa: BLE001 - a missing browser must not stop the capture
        return f"{type(e).__name__}: {str(e)[:150]}"


def capture_case(pid: int) -> dict:
    """Capture one case now. Raises requests.RequestException when Telegram can't be reached at all."""
    with SessionLocal() as s:
        post = s.get(Post, pid)
        if not post:
            return {}
        url = post.url
    parsed = parse_post_url(url)
    if not parsed:
        return {}
    ch, mid = parsed
    when = datetime.utcnow()
    stamp = when.strftime("%Y%m%dT%H%M%SZ")
    d = evidence.case_dir(pid) / f"telegram_{stamp}"
    d.mkdir(parents=True, exist_ok=True)
    embed = f"https://t.me/{ch}/{mid}?embed=1&mode=tme"
    chan_url = f"https://t.me/{ch}"
    files, notes = [], {}
    log_entry = {"case": f"MW-{pid:05d}", "post_url": f"https://t.me/{ch}/{mid}", "captured_at_utc":
                 when.isoformat(timespec="seconds"), "captured_at_ist": evidence.ist(when),
                 "method": "Telegram public web view (no login)", "requests": []}

    r = _get(embed)                              # network failure raises: nothing is recorded, retried later
    log_entry["requests"].append({"url": embed, "status": r.status_code, "bytes": len(r.content)})
    (d / "post.html").write_bytes(r.content)
    files.append(("post page", d / "post.html", embed, "Public page of the Telegram post as served by t.me"))
    info = parse_post(r.text) if r.ok else {"found": False, "media": [], "channel_id": None}
    log_entry["post_found"] = bool(info.get("found"))

    why = _screenshot(embed, d / "screenshot.png")
    if not why:
        files.append(("screenshot", d / "screenshot.png", embed,
                      f"Screenshot of the public Telegram post page, taken {evidence.ist(when)}"))
    notes["screenshot"] = why or "taken"

    for i, murl in enumerate(info.get("media") or [], 1):
        try:
            path, why = _download(murl, d / f"media_{i}")
        except requests.RequestException as e:
            path, why = None, type(e).__name__
        log_entry["requests"].append({"url": murl.split("?")[0], "status": "saved" if path else why})
        if path:
            files.append(("media", path, murl, f"Photo or video {i} of the post, from Telegram's CDN"))

    channel = {"username": "@" + ch, "link": chan_url, "channel_id": info.get("channel_id"),
               "bot_api_id": int(f"-100{info['channel_id']}") if info.get("channel_id") else None}
    try:
        cr = _get(chan_url)
        log_entry["requests"].append({"url": chan_url, "status": cr.status_code, "bytes": len(cr.content)})
        (d / "channel.html").write_bytes(cr.content)
        files.append(("channel page", d / "channel.html", chan_url, "Public page of the channel"))
        channel |= parse_channel(cr.text) if cr.ok else {"exists": False}
        if channel.get("photo_url") and _cdn(channel["photo_url"]):
            path, why = _download(channel["photo_url"], d / "channel_photo")
            if path:
                files.append(("channel photo", path, channel["photo_url"], "Profile photo of the channel"))
    except requests.RequestException as e:
        log_entry["requests"].append({"url": chan_url, "status": type(e).__name__})
    channel["recorded_at_utc"] = when.isoformat(timespec="seconds")
    (d / "channel.json").write_text(json.dumps(channel, ensure_ascii=False, indent=2), encoding="utf-8")
    files.append(("channel record", d / "channel.json", chan_url,
                  "The channel at capture time: title, @username, permanent channel ID, description, subscribers"))

    log_entry |= {"published": info.get("published", ""), "views_at_capture": info.get("views", ""),
                  "channel_id": channel.get("channel_id"), "screenshot": notes["screenshot"],
                  "files": [p.name for _, p, _, _ in files]}
    (d / "capture.json").write_text(json.dumps(log_entry, ensure_ascii=False, indent=2), encoding="utf-8")
    files.append(("capture log", d / "capture.json", embed,
                  "Capture log: what was fetched, when, and whether the post was still online"
                  if info.get("found") else "Capture log: the post was NOT found online at capture time"))

    with SessionLocal() as s:
        post = s.get(Post, pid)
        recs = [evidence._record(s, post, kind, path, src, note) for kind, path, src, note in files]
        if info.get("found"):
            post.online_checked_at = when
        elif not post.gone_at:
            post.gone_at = when                  # already gone when first captured
        s.flush()
        audit.log(None, "evidence.telegram_captured", pid,
                  {"post_found": log_entry["post_found"], "channel_id": channel.get("channel_id"),
                   "files": [{"kind": f.kind, "path": f.path, "sha256": f.sha256} for f in recs]}, session=s)
        s.commit()
    return log_entry


# ----------------------------------------------------------------------------- still online?

RECHECK_S = 6 * 3600            # each captured post is checked again this often
RECHECK_DAYS = 90               # for this long after it was captured


def recheck_due(session, limit: int = 40) -> list[int]:
    """Captured Telegram cases not yet found missing whose last check is older than RECHECK_S."""
    since = datetime.utcnow().timestamp() - RECHECK_DAYS * 86400
    captured = dict(session.query(EvidenceFile.post_id, EvidenceFile.captured_at)
                    .filter_by(kind="capture log").all())
    rows = (session.query(Post.id, Post.online_checked_at, Post.gone_at)
            .filter(Post.id.in_(list(captured))).all()) if captured else []
    now = datetime.utcnow().timestamp()
    due = []
    for pid, checked, gone in rows:
        at = captured[pid]
        if gone or not at or at.timestamp() < since:
            continue
        last = max(checked.timestamp() if checked else 0, at.timestamp())
        if now - last >= RECHECK_S:
            due.append((last, pid))
    return [pid for _, pid in sorted(due)[:limit]]


def recheck_case(pid: int) -> str:
    """'online', 'gone' (removal recorded now) or '' (no answer). Network failures raise."""
    with SessionLocal() as s:
        post = s.get(Post, pid)
        if not post or post.gone_at:
            return ""
        parsed = parse_post_url(post.url)
        last_online = post.online_checked_at
    if not parsed:
        return ""
    ch, mid = parsed
    embed = f"https://t.me/{ch}/{mid}?embed=1&mode=tme"
    r = _get(embed)
    if r.status_code != 200:
        return ""                                # Telegram busy or down: no conclusion
    if parse_post(r.text)["found"]:
        with SessionLocal() as s:
            s.get(Post, pid).online_checked_at = datetime.utcnow()
            s.commit()
        return "online"
    r2 = _get(embed)                             # make sure: once more before recording a removal
    if r2.status_code != 200 or parse_post(r2.text)["found"]:
        return ""
    when = datetime.utcnow()
    d = evidence.case_dir(pid) / f"telegram_removed_{when.strftime('%Y%m%dT%H%M%SZ')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "post.html").write_bytes(r2.content)
    files = [("post page", d / "post.html", embed, "Telegram's public page for the post, now showing it is gone")]
    why = _screenshot(embed, d / "screenshot.png")
    if not why:
        files.append(("screenshot", d / "screenshot.png", embed,
                      f"Screenshot showing the post is no longer online, taken {evidence.ist(when)}"))
    with SessionLocal() as s:
        post = s.get(Post, pid)
        last_online = post.online_checked_at or last_online
        if not last_online:
            cap = s.query(EvidenceFile).filter_by(post_id=pid, kind="capture log").first()
            last_online = cap.captured_at if cap else None
        record = {"case": f"MW-{pid:05d}", "post_url": f"https://t.me/{ch}/{mid}",
                  "found_missing_at_utc": when.isoformat(timespec="seconds"),
                  "found_missing_at_ist": evidence.ist(when),
                  "last_seen_online_utc": last_online.isoformat(timespec="seconds") if last_online else None,
                  "checks": [{"url": embed, "status": r.status_code}, {"url": embed, "status": r2.status_code}],
                  "meaning": "Telegram no longer shows this post publicly: deleted by the channel, or removed by "
                             "Telegram, between the two times above.",
                  "case_status_then": post.status}
        (d / "removal.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        files.append(("removal record", d / "removal.json", embed,
                      f"Post found missing {evidence.ist(when)}; last seen online "
                      f"{evidence.ist(last_online) if last_online else 'at capture'}"))
        recs = [evidence._record(s, post, kind, path, src, note) for kind, path, src, note in files]
        post.gone_at = when
        s.flush()
        audit.log(None, "evidence.telegram_post_removed", pid,
                  {"found_missing_at": record["found_missing_at_utc"], "last_seen_online": record["last_seen_online_utc"],
                   "files": [{"kind": f.kind, "path": f.path, "sha256": f.sha256} for f in recs]}, session=s)
        s.commit()
    return "gone"


def recheck_round() -> dict:
    with SessionLocal() as s:
        due = recheck_due(s)
    out = {"online": 0, "gone": 0}
    for pid in due:
        try:
            res = recheck_case(pid)
        except requests.RequestException as e:
            _state["error"] = f"Telegram (t.me) not reachable: {type(e).__name__}"
            break
        except Exception:                       # noqa: BLE001
            log.exception("re-check failed for MW-%05d", pid)
            continue
        if res in out:
            out[res] += 1
    _state["rechecked"] = _state.get("rechecked", 0) + out["online"] + out["gone"]
    _state["found_gone"] = _state.get("found_gone", 0) + out["gone"]
    return out


# ----------------------------------------------------------------------------- background

def pending(session, limit: int = BATCH) -> list[int]:
    """Telegram-post cases at Medium or above without a Telegram capture yet."""
    done = {pid for (pid,) in session.query(EvidenceFile.post_id).filter_by(kind="capture log").all()}
    rows = (session.query(Post.id, Post.url, Post.risk_level).filter(Post.url.like("https://t.me/%"))
            .filter(Post.source != "preview").order_by(Post.id.desc()).all())
    now = time.time()
    out = []
    for pid, url, level in rows:
        if (pid in done or LEVEL_RANK.get(level, 0) < LEVEL_RANK["Medium"] or not parse_post_url(url)
                or now - _failed.get(pid, 0) < RETRY_S):
            continue
        out.append(pid)
        if len(out) >= limit:
            break
    return out


def run_round() -> int:
    with SessionLocal() as s:
        todo = pending(s)
    n = 0
    for pid in todo:
        try:
            if capture_case(pid):
                n += 1
            _failed.pop(pid, None)
        except requests.RequestException as e:
            _failed[pid] = time.time()
            _state["error"] = f"Telegram (t.me) not reachable: {type(e).__name__}"
            break                               # the network is down: try the rest next round
        except Exception as e:                  # noqa: BLE001 - one bad case must not stop the others
            _failed[pid] = time.time()
            _state["error"] = f"MW-{pid:05d}: {type(e).__name__}: {str(e)[:120]}"
            log.exception("telegram capture failed for MW-%05d", pid)
    if n:
        _state["error"] = ""
    _state["captured"] += n
    _state["last_round"] = datetime.utcnow().isoformat(timespec="seconds")
    return n


def _loop():
    while True:
        try:
            run_round()
            recheck_round()
        except Exception:                       # noqa: BLE001
            log.exception("telegram capture round failed")
        time.sleep(LOOP_S)


def start():
    if not ENABLED or _state["running"]:
        return
    _state["running"] = True
    threading.Thread(target=_loop, daemon=True, name="tg-evidence").start()


def status() -> dict:
    return {"enabled": ENABLED, "running": _state["running"], "last_round": _state["last_round"],
            "captured": _state["captured"], "rechecked": _state.get("rechecked", 0),
            "found_gone": _state.get("found_gone", 0), "recheck_hours": RECHECK_S // 3600, "error": _state["error"]}
