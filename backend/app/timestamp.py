"""Independent time-stamps (RFC 3161) for each case's evidence.

For every case at Medium or above, once its evidence files have settled, MuleWatch writes a hash manifest
(one line per evidence file: SHA-256, size, kind, path, capture time) and asks a public time-stamping
authority to sign the manifest's SHA-256. Only that hash leaves the server, never the evidence. The signed
token proves the manifest, and so every file listed in it, existed unchanged at the authority's time.
New files (a later screenshot, a removal record) get a new manifest and token; earlier ones stay.

Stored per stamp under evidence/MW-<case>/timestamp_<UTC time>/:
  manifest.txt   the hash manifest              (kind "hash manifest")
  manifest.tsr   the authority's signed reply   (kind "timestamp token")
Anyone can check a token with OpenSSL:
  openssl ts -verify -data manifest.txt -in manifest.tsr -CAfile <system CA bundle>
Needs the openssl command. Off with MW_TIMESTAMPS=0; the authority is MW_TSA_URL."""
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta

import requests

from . import audit, evidence
from .config import LEVEL_RANK
from .db import EvidenceFile, Post, SessionLocal

log = logging.getLogger("mulewatch.timestamp")

ENABLED = os.getenv("MW_TIMESTAMPS", "1") != "0"
TSA_URL = os.getenv("MW_TSA_URL", "http://timestamp.digicert.com")
CA_FILE = os.getenv("MW_TSA_CAFILE", "/etc/ssl/certs/ca-certificates.crt")
OWN_KINDS = ("hash manifest", "timestamp token")
SETTLE = timedelta(minutes=5)      # wait until a case's newest file is this old, so one stamp covers a capture
LOOP_S = 300
BATCH = 20
RETRY_S = 30 * 60

_state = {"running": False, "last_round": None, "stamped": 0, "error": ""}
_failed: dict[int, float] = {}


def available() -> bool:
    return ENABLED and shutil.which("openssl") is not None


def _openssl(*args, data: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=60)


def make_query(path) -> bytes:
    r = _openssl("ts", "-query", "-data", str(path), "-sha256", "-cert")
    if r.returncode or not r.stdout:
        raise RuntimeError("openssl ts -query failed: " + r.stderr.decode(errors="replace")[:200])
    return r.stdout


def request_token(query: bytes) -> bytes:
    r = requests.post(TSA_URL, data=query, timeout=30,
                      headers={"Content-Type": "application/timestamp-query", "User-Agent": "MuleWatch/2.0"})
    if r.status_code != 200 or "timestamp-reply" not in r.headers.get("Content-Type", ""):
        raise requests.RequestException(f"time-stamping authority answered HTTP {r.status_code}")
    return r.content


def read_reply(tsr_path) -> dict:
    """Status and time from the signed reply."""
    r = _openssl("ts", "-reply", "-in", str(tsr_path), "-text")
    out = r.stdout.decode(errors="replace")
    status = re.search(r"^Status:\s*(.+)$", out, re.M)
    when = re.search(r"^Time stamp:\s*(.+)$", out, re.M)
    return {"granted": bool(status and status.group(1).strip().startswith("Granted")),
            "time": when.group(1).strip() if when else ""}


def verify_token(data_path, tsr_path) -> bool:
    if not os.path.exists(CA_FILE):
        return False
    r = _openssl("ts", "-verify", "-data", str(data_path), "-in", str(tsr_path), "-CAfile", CA_FILE)
    return r.returncode == 0 and b"Verification: OK" in r.stdout + r.stderr


def manifest_text(post, files: list[EvidenceFile], when: datetime) -> str:
    lines = [f"MuleWatch evidence hash manifest - case MW-{post.id:05d}",
             f"Written {when.strftime('%Y-%m-%d %H:%M:%S')} UTC ({evidence.ist(when)})",
             f"Source: {post.url or '-'}",
             "Each line: SHA-256  bytes  kind  path  captured_at_utc", ""]
    for f in files:
        at = f.captured_at.strftime("%Y-%m-%dT%H:%M:%S") if f.captured_at else "-"
        lines.append(f"{f.sha256}  {f.size}  {f.kind.replace(' ', '_')}  {f.path}  {at}")
    return "\n".join(lines) + "\n"


def stamp_case(pid: int) -> dict:
    """Manifest + token for the case's files not yet covered. Raises when the authority can't be reached."""
    when = datetime.utcnow()
    with SessionLocal() as s:
        post = s.get(Post, pid)
        if not post:
            return {}
        files = [f for f in evidence.files_for(s, pid) if f.kind not in OWN_KINDS]
        if not files:
            return {}
        text = manifest_text(post, files, when)
    d = evidence.case_dir(pid) / f"timestamp_{when.strftime('%Y%m%dT%H%M%SZ')}"
    d.mkdir(parents=True, exist_ok=True)
    man, tsr = d / "manifest.txt", d / "manifest.tsr"
    man.write_text(text, encoding="utf-8")
    try:
        tsr.write_bytes(request_token(make_query(man)))
    except Exception:
        shutil.rmtree(d, ignore_errors=True)        # nothing half-done stays behind
        raise
    reply = read_reply(tsr)
    if not reply["granted"]:
        shutil.rmtree(d, ignore_errors=True)
        raise RuntimeError("the time-stamping authority did not grant the request")
    ok = verify_token(man, tsr)
    with SessionLocal() as s:
        post = s.get(Post, pid)
        m = evidence._record(s, post, "hash manifest", man, "",
                             f"SHA-256 of the {len(files)} evidence files of this case at {evidence.ist(when)}")
        t = evidence._record(s, post, "timestamp token", tsr, TSA_URL,
                             f"RFC 3161 time-stamp of manifest.txt by {TSA_URL}: {reply['time']}"
                             + (" (signature verified)" if ok else " (signature not verified on this server)"))
        s.flush()
        audit.log(None, "evidence.timestamped", pid,
                  {"tsa": TSA_URL, "tsa_time": reply["time"], "verified": ok, "files": len(files),
                   "manifest_sha256": m.sha256, "token_sha256": t.sha256}, session=s)
        s.commit()
    return {"tsa_time": reply["time"], "verified": ok, "files": len(files)}


def pending(session, limit: int = BATCH) -> list[int]:
    """Medium+ cases with evidence files newer than their last manifest, once those files have settled."""
    rows = session.query(EvidenceFile.post_id, EvidenceFile.id, EvidenceFile.kind, EvidenceFile.captured_at).all()
    last_stamp, newest = {}, {}
    for pid, fid, kind, at in rows:
        if kind == "hash manifest":
            last_stamp[pid] = max(last_stamp.get(pid, 0), fid)
        elif kind not in OWN_KINDS:
            n = newest.get(pid)
            newest[pid] = (max(n[0], fid), max(n[1], at or datetime.min)) if n else (fid, at or datetime.min)
    cutoff, now = datetime.utcnow() - SETTLE, time.time()
    want = [pid for pid, (fid, at) in newest.items()
            if fid > last_stamp.get(pid, 0) and at <= cutoff and now - _failed.get(pid, 0) >= RETRY_S]
    if not want:
        return []
    levels = dict(session.query(Post.id, Post.risk_level).filter(Post.id.in_(want)).all())
    return sorted((p for p in want if LEVEL_RANK.get(levels.get(p), 0) >= LEVEL_RANK["Medium"]),
                  reverse=True)[:limit]


def run_round() -> int:
    with SessionLocal() as s:
        todo = pending(s)
    n = 0
    for pid in todo:
        try:
            if stamp_case(pid):
                n += 1
            _failed.pop(pid, None)
            time.sleep(1)
        except requests.RequestException as e:
            _failed[pid] = time.time()
            _state["error"] = f"Time-stamping authority not reachable: {str(e)[:120]}"
            break
        except Exception as e:                  # noqa: BLE001
            _failed[pid] = time.time()
            _state["error"] = f"MW-{pid:05d}: {type(e).__name__}: {str(e)[:120]}"
            log.exception("time-stamp failed for MW-%05d", pid)
    if n:
        _state["error"] = ""
    _state["stamped"] += n
    _state["last_round"] = datetime.utcnow().isoformat(timespec="seconds")
    return n


def _loop():
    time.sleep(30)
    while True:
        try:
            run_round()
        except Exception:                       # noqa: BLE001
            log.exception("time-stamp round failed")
        time.sleep(LOOP_S)


def start():
    if not available() or _state["running"]:
        return
    _state["running"] = True
    threading.Thread(target=_loop, daemon=True, name="timestamps").start()


def status() -> dict:
    return {"enabled": available(), "tsa": TSA_URL, "running": _state["running"],
            "last_round": _state["last_round"], "stamped": _state["stamped"], "error": _state["error"]}
