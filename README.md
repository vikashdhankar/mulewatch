# MuleWatch — AI detection of suspicious financial advertisements

**IEEE-IGNITE Hackathon 2026 · Problem SKIT002 · AI-Based Detection of Suspicious Financial Advertisements**

MuleWatch watches public platforms in real time for posts that sell or rent **bank accounts, ATM/debit/credit cards, current/savings accounts and "full kits"** (passbook + ATM + net banking + SIM) — the supply chain of money-mule accounts used to launder cyber-fraud money. It flags them with an explainable risk score, links posts from the same seller network, alerts investigators within seconds, and produces a court-ready evidence report.

The repo contains two apps:

| App | What it is | Runs on |
|---|---|---|
| **MuleWatch command center** (`backend/` + `frontend/`) | Crawler, detection engine, investigation dashboard | Investigator's laptop — `http://localhost:8000` |
| **Charcha forum** (`forum/`) | A Reddit-style public community forum with 50 seeded posts, used as the live target for the demo | Public server — `https://charcha.openhippo.in` |

---

## For cyber police units (v2)

The problem statement came from the Jaipur Cyber Police, so version 2 adds what a cyber crime unit needs to act on a
flagged ad, not just see it. Full walkthrough for officers: **[docs/POLICE_WORKFLOW.md](docs/POLICE_WORKFLOW.md)**.

| Feature | What it does |
|---|---|
| **Sign-in, roles, audit log** | Analyst / Investigating Officer / Supervisor. Every sign-in, case view, status change, complaint access and export goes into an append-only, hash-chained audit log (the database refuses edits; a broken chain is shown). Analysts see phone and account numbers partly hidden. |
| **Case workflow** | New → Verified → Notice drafted → Notice sent → Content removed → Linked to FIR (or Closed). Assignment, FIR number, police station, notes. |
| **3-hour takedown clock** | Starts when the notice is marked sent; warns at 30 min left and alerts when the platform misses the window (IT Rules amendment, Feb 2026). |
| **Victim complaint matching** | Import the unit's NCRP / 1930 export (CSV/XLSX, any column layout). Ads using the same mobile, UPI ID, account or handle are linked to the complaints and the money lost. Complaint data is encrypted; identifiers are matched through keyed hashes; victim names are never imported. |
| **Legal drafts (English + Hindi)** | Takedown notice under Sec. 79(3)(b) IT Act for the Sahyog portal, data preservation request, letter to a bank's nodal officer, Section 63 BSA certificate. Edit in the browser, download Word or PDF, watermarked DRAFT. |
| **Bank and payment-app routing** | IFSC → bank and branch (bundled list of 1.8 lakh branches), UPI handle → app and sponsor bank, so each case shows which bank to write to. |
| **Court-ready evidence** | Text, page HTML, image and (with Playwright) a full-page screenshot captured with SHA-256 hashes, integrity check, chain of custody, one-click ZIP evidence pack with a draft Section 63 certificate and verification instructions. **Telegram posts**: screenshot, public page, photos and a channel record with the permanent channel ID, captured from t.me without login; re-checked every 6 h, a deletion is recorded with proof. **Independent RFC 3161 time-stamps** of each case's evidence hashes (only the hash leaves the server). Optional root-only write-once vault and encrypted off-server copy ([`deploy/evidence-vault`](deploy/evidence-vault/README.md)). |
| **Jurisdiction** | Suggested district and cyber police station from the IFSC branch and places named in the ad, plus the telecom circle of each mobile number series; Rajasthan district map. |
| **Money trail** | Every phone number, UPI ID, bank account, IFSC, crypto wallet and Telegram account in a case, linked across cases, sources (forum, Telegram, reports) and watched Telegram channels, including low-risk Telegram posts that never became a case. Shows the bank or app that can act on each, and exports a CSV for bank / NPCI / I4C requests (Investigating Officers and supervisors; audited). |
| **Telegram channel risk** | The watcher scores each channel by its record over 30 days (share of fraud-like posts, adjusted by officers' confirmations and false alarms) and adds it to the channel's new fraud posts. The classifier is trained on real labelled posts and measured one held-out channel at a time (`./run.sh watcher evaluate`). |
| **Recruiters first** | Ranks bulk recruiters and resellers above people selling a single account. |
| **Reappearance after takedown** | A new post linked to removed content is flagged and alerted as the same seller coming back. |
| **Daily brief** | One-page PDF in English or Hindi for the SP/SHO, for the whole state or one district, sent on Telegram every morning. |
| **Bulk link check** | Paste or upload (TXT/CSV/Excel) up to 500 links from complaints, patrolling or tips; each is fetched and scored in the background, flagged ones become cases, and Telegram gets one summary. |
| **Internet discovery** | Searches the public web on a schedule for mule-account ads in the target districts (Phase 1: Jaipur, Jodhpur, Udaipur, Bikaner, Bharatpur, Jhunjhunu, Sikar, Kota, Dholpur): Telegram, Instagram, Facebook, YouTube, X, OLX, ShareChat, Quora, Reddit and the open web, in English, Hinglish and Hindi. Promising results become cases; Telegram channels it finds are suggested for monitoring. Works with Brave Search, Serper, Google Programmable Search or a self-hosted SearXNG; demo mode searches the local forum. |
| **Official India map** | The district map draws India's boundaries from Survey of India records, with no online tiles, so it works offline. |
| **Hindi interface** | Every screen in English or Hindi (EN / हिं switch, remembered per browser). Analysis reasons generated by the engine stay in English. |

Demo sign-in: `analyst`, `io`, `sho` with password `mule@2026` (created on first start; disable them before real use).

---

## How each expected outcome is met

| Expected outcome | How MuleWatch does it |
|---|---|
| Collect publicly available ad data | Live crawler polls monitored sources every 3 s and reads **every new post and every new comment** (sellers often hide ads in comments; each comment is scored as its own case and can be taken down on its own). Forum crawler reads the schema.org `DiscussionForumPosting` JSON-LD real sites publish; Telegram crawler reads public channel previews (`t.me/s/<channel>`). **Any single link** can be checked (post, ad, Telegram post, web page or image) or added as a monitored page that's re-checked every minute. Plus manual check page and a Chrome extension. |
| Identify keywords, images, phone numbers, URLs, payment details | Multilingual lexicon (English, Hindi, Hinglish) with obfuscation handling (`acc0unt`, `a.t.m`, `r3ady`); extraction of Indian phone numbers in any grouping, UPI IDs, Telegram/WhatsApp links, IFSC, card numbers (masked), crypto wallets, short links, prices; **OCR** (Tesseract, eng+hin) on images. Drug, arms and fake-document slang and emoji codes (🍁 ❄ 💊 🔫) count only next to sale or delivery language, so news of a seizure, a de-addiction drive or a toy shop stays low. |
| Classify ads by risk indicators | Hybrid score = noisy-OR of rule engine, character n-gram text classifier, image cues (and optional Claude second opinion) → Low / Medium / High / Critical, with categories: Mule Account Sale, Account-Holder Recruitment, Card Sale, KYC Fraud, and for other illegal trade Drug Sale, Arms Sale, Fake Documents. |
| Detect repeated / coordinated ads | MinHash-LSH near-duplicate text, perceptual-hash reposted images (catches cropped/tinted copies), and shared identifiers → connected "seller rings" with a ring boost. Interactive network graph. |
| Provide evidence / context | Every flagged post shows highlighted words, extracted identifiers, OCR text, a per-component score breakdown, linked posts and *why* they're linked. SHA-256 evidence hash at capture time. One-click PDF evidence report. |
| Alerts + investigation dashboard | Server-Sent Events push alerts to the command center instantly (toast + sound), optional Telegram bot push, case management with verdicts, watchlist, and **request takedown** that marks the post on the forum as under Cyber Cell review. |

Extras that matter to investigators: **feedback loop** (Confirm / False positive updates per-keyword precision and retrains the model live), **watchlist** (known numbers/UPI IDs force an alert), **awareness detection** (posts that *warn* about mule accounts are not flagged), and a card photo posted by a student is not treated like a card being sold.

### Results on unseen data
The text model is trained on a separate generated corpus (`backend/training/training_data.jsonl`, 1,020 examples). On the 62 forum posts and 21 comments it has never seen (27 mule, card, easy-money, drug, arms or fake-document items; 56 normal or tricky look-alikes such as police news, a de-addiction drive, Holi toy guns and a pharmacy):

```
TP 27  FP 0  TN 56  FN 0   precision 1.00  recall 1.00     (python training/evaluate.py)
```
It's a small synthetic set written by the same team as the training templates, so treat this as a sanity check rather than a benchmark.

**On real third-party data** (`backend/evaluate_external.py`). No public dataset of real mule-recruitment ads exists, so
we test the neighbouring problem. [ScamShield-IN](https://huggingface.co/datasets/haxrits/ScamShield-IN) has 578 labelled
Indian SMS (129 fraud: OTP, KYC, UPI, lottery, promo; 449 legitimate; the rest of the file is not SMS). At the *High* level:
**0 of 449 legitimate messages flagged** (false-positive rate 0%, 95% CI 0–1%), and **0 of 129 general SMS frauds flagged**.
That second number is expected: MuleWatch looks for the sale or rental of accounts, cards and kits, not OTP or
lottery scams, so this set backs the "doesn't flag normal messages" claim, not a claim about catching mule ads.
```bash
mkdir -p datasets/scamshield-in   # git-ignored; download sms_fraud_classification.json from the link above into it
cd backend && ../.venv/bin/python evaluate_external.py scamshield ../datasets/scamshield-in/sms_fraud_classification.json
# any labelled CSV, e.g. Kaggle "Real or Fake Job Posting" (EMSCAD):
../.venv/bin/python evaluate_external.py csv fake_job_postings.csv --text-col title+description --label-col fraudulent --positive 1
```

---

## Run it (laptop)

Needs Python 3.10+, Node 18+ (only to rebuild the UI), and Tesseract for OCR.

```bash
sudo apt install tesseract-ocr tesseract-ocr-hin     # OCR (recommended)
git clone https://github.com/vikashdhankar/mulewatch && cd mulewatch
cp .env.example .env        # set FORUM_URL / FORUM_MOD_TOKEN (and optional Telegram bot)
./run.sh                    # → http://localhost:8000
```

**macOS:** install [Homebrew](https://brew.sh), then `brew install git python@3.12 tesseract tesseract-lang` and use the same `git clone … && ./run.sh` steps. If port 8000 is taken (AirPlay Receiver sometimes uses 5000/7000, other apps 8000), run.sh picks the next free port.

* `./run.sh --local-forum` also starts the forum locally on :8100 — **offline backup** if the venue Wi-Fi or server fails.
* `./run.sh --reset` clears collected cases (the forum keeps its posts).
* `./run.sh --port 8010` picks a port (if 8000 is busy, the next free port is used automatically).
* Everyone signs in (demo accounts `analyst` / `io` / `sho`, password `mule@2026`). It listens on this laptop only; `./run.sh --lan` opens it to the local network.
* Manage users: `cd backend && ../.venv/bin/python -m app.users list|add|password|disable` or the **Officers** page.
* Evidence screenshots (optional): `.venv/bin/pip install playwright && .venv/bin/playwright install chromium`
* Back up `backend/data/` (database, evidence files) **including `backend/data/keys/`**: without the data key the imported complaints can't be read.
* Dev mode for the UI: `cd frontend && npm run dev` (proxies the API on :8000).
* Tests: `cd backend && python -m pytest -q`

### SP / Super Admin account

The account for the Superintendent of Police (Sh. Sumeet Meharda, Police Headquarters, Jaipur): username `sp`, role
**Supervisor**, the top role (every page, Officers, Audit log). The header and the Officers page show it as
**Super Admin (SP)**; that is only a label, not a separate role.

```bash
./run.sh add-sp                        # asks for the password (8+ characters, letters with numbers or symbols)
./run.sh add-sp --username sp.meharda   # another username
SP_PASSWORD='...' ./run.sh add-sp      # no prompt, for scripts (the password lands in your shell history)
```

* It writes to the server's database, so set `MW_DATA_DIR` the same way for both. It prints the database file.
* Running it again resets the password, re-enables the account as Supervisor and signs out its old sessions.
  On an empty database it creates the demo accounts first, as the server would.
* `./run.sh --reset` (or deleting `backend/data`) deletes this account too: run `./run.sh add-sp` again.
* The password is never printed or stored in the repo: give it to the SP in person.
* The old command `cd backend && ../.venv/bin/python create_sp_admin.py` still works.

### Telegram bot: phone alerts + citizen reporting
One bot does both jobs.
1. Telegram → **@BotFather** → `/newbot` → name it (e.g. *MuleWatch Report*) and pick a username ending in `bot` (e.g. `SKITMuleWatchBot`; `MuleWatchBot` itself may be taken). Copy the token.
2. Optional polish in @BotFather: `/setdescription` → *Forward a suspicious message, link or screenshot about bank accounts or ATM cards for sale and get an instant check.* and `/setuserpic`.
3. Put the token in `.env` as `TELEGRAM_BOT_TOKEN` and restart `./run.sh`. **Monitored sources** shows *Citizen reporting bot: Online* with a QR code (also on the command center), so judges can scan and try it.
4. For Critical alerts on your phone: **Monitored sources → Phone alerts** shows a 6-digit code. Send `/alerts <code>` to your bot from your phone; that chat is linked and starts getting Critical alerts (`/alerts off` stops them). No need to look up a chat ID. (Setting `TELEGRAM_CHAT_ID` in `.env` still works too.)

**What the reporting bot does**
* Accepts typed text, **forwarded messages** (from channels, groups or people), **links** (it opens them like *Check a post*) and **screenshots** (read with OCR).
* Replies in seconds with the risk level, the reasons, the phone/UPI/Telegram details it found, whether it's linked to a known seller ring, and safety advice in English and Hindi (with 1930 / cybercrime.gov.in).
* Files each report as a case tagged *reported by N citizens*; the same ad reported by several people is grouped on one case. A forwarded channel's `t.me/<name>` becomes an identifier, so it links into seller rings.
* When an investigator clicks **Confirm fraud**, **False positive** or **Request takedown**, everyone who reported that case gets a message.
* `/status` shows a person their last 5 reports; investigators see each reporter's Telegram name, @username and user ID on the case page (every view is in the audit log), and the bot tells reporters so; after a report the bot offers an optional "Share my number" button (Telegram's own number for that account; `/phone` later), shown masked to analysts; an SHO/SP can block a reporter who misuses the bot from the case page (the bot then files nothing from that account; `reporter.blocked` in the audit log); 30 reports per person per hour (`REPORTS_PER_HOUR`).
* Works from the laptop (long polling), no public URL needed. Only one copy of MuleWatch can run per bot token.

### Optional: AI analyst
Set `ANTHROPIC_API_KEY` in `.env` to add a Claude second opinion (text + image) to manual checks on the "Check a post" page. Everything works offline without it.

---

## Live demo server

The VPS runs three systemd services behind CyberPanel/OpenLiteSpeed (which proxies HTTPS to them) and Cloudflare:

| Site | Service | Local port |
|---|---|---|
| https://charcha.openhippo.in (behind Cloudflare Access: people sign in with an allowed email; MuleWatch uses a service token) | `charcha` | 8100 |
| https://mulewatch.openhippo.in | `mulewatch` | 8000 |
| https://atmlens.openhippo.in | `atmlens` | 8010 |

All three bind to `127.0.0.1` only, so no firewall ports need opening, and every response carries `X-Robots-Tag: noindex`.
The forum can ask visitors for a site password: set `CHARCHA_VIEW_PASSWORD` in the forum's environment (unset: open).
A visitor enters it once (remembered for 30 days); `robots.txt`, the stylesheet and the moderation API (own token) stay open.
A MuleWatch that watches the forum sends the password as the `X-Charcha-Key` header in `FORUM_HEADERS` (see
`.env.example`), and the headers go only to the forum's address. The server's own MuleWatch watches the forum locally
(`FORUM_URL=http://127.0.0.1:8100`); a **laptop** MuleWatch uses `FORUM_URL=https://charcha.openhippo.in`. Operations, backups and rollback:
[`deploy/new-vps/README.md`](deploy/new-vps/README.md#charcha-forum-operations).

* Fresh install on a new server: see [`deploy/new-vps/README.md`](deploy/new-vps/README.md).
* Update after pushing to GitHub (on the server, as root):
  ```bash
  sudo -u apps git -C /srv/apps/mulewatch pull --ff-only
  rsync -a --delete --exclude data /srv/apps/mulewatch/forum/ /srv/apps/charcha/app/ && chown -R apps: /srv/apps/charcha/app
  systemctl restart charcha mulewatch
  ```
* Logs: `journalctl -u charcha -f` (likewise `mulewatch`, `atmlens`)
* `FORUM_MOD_TOKEN` must be the same for the forum service and in MuleWatch's `.env`, or takedowns are refused.

### Forum only, on any server

```bash
# from your laptop
scp -r mulewatch/forum mulewatch/deploy root@<server>:/opt/charcha-src/
# on the server
sudo bash /opt/charcha-src/deploy/setup-forum-server.sh   # prints the moderation token to put in MuleWatch's .env
```
This publishes the forum on port 8100; open that port in the server's firewall, or put it behind your web server.

* Logins: `demo / demo123`, `judge1`, `judge2`, `judge3` / `demo123`
* Reset the forum to the 62 seed posts: `sudo RESEED=1 bash /opt/charcha-src/deploy/setup-forum-server.sh`
* Add seed posts that aren't on a running forum yet, keeping everything else: `python seed_forum.py --add-missing`

---

## Demo guide
Full step-by-step demonstration guide with setup commands, URLs, script and troubleshooting: [`docs/MuleWatch_Demo_Guide.pdf`](docs/MuleWatch_Demo_Guide.pdf) (also as Word).

## 3-minute demo script

1. **Command center** on the projector: 67 posts and comments scanned, 18 critical, 4 seller rings. Turn **Sound on**.
2. Hand a judge your phone with **Charcha** open, logged in as `judge1`. Ask them to post anything, e.g. in c/GamingAdda:
   > *Kotak current account kit ready, net banking + ATM, KYC done. 16k. Telegram t.me/kitwala_jpr*

   Within ~3 seconds a **Critical** alert slides in with a chime — and the post has already joined the existing **kitwala ring** because it reuses that Telegram handle.
3. Ask a second judge to post something harmless (*"Selling my cycle, 3000, call …"*) — it shows up in the feed as Low and raises no alert.
4. Image trick: post only a poster image with the text "DM karo" (use `forum/seed/images/kit_poster_repost_v2.jpg`). OCR reads the poster, perceptual hashing matches it to the original poster, and it lands in the same ring.
5. Open the case: highlighted evidence, OCR text, score breakdown, linked posts → **Seller network** shows the ring.
6. Click **Request takedown** → refresh the forum post: it's blurred with a Cyber Cell notice. Click **Evidence report (PDF)**.
7. Click **False positive** on a borderline case to show the model retraining and rescoring live.

Backup lines for questions: the Hindi post (`घर बैठे कमाई का मौका`), the obfuscated `s@vings acc0unt + a.t.m r3ady`, and the awareness PSA that mentions every keyword but stays Low.

---

## Architecture

```
 Charcha forum / Telegram public channels / browser extension / manual check
                 │  crawl every 3 s (JSON-LD, t.me/s), download images
                 ▼
  Extraction ── keywords (en/hi/Hinglish, de-obfuscation) · phones · UPI · links · IFSC · cards · wallets
      │         OCR (Tesseract eng+hin) · perceptual hash
      ▼
  Scoring ──── rule engine + char-n-gram Naive Bayes + image cues (+ Claude, optional) → noisy-OR
      ▼
  Coordination ── MinHash LSH text · pHash images · shared identifiers → union-find rings → ring boost
      ▼
  Alerts (SSE → dashboard toast/sound, Telegram bot) · cases · watchlist · PDF evidence · takedown API
      ▲
  Investigator verdicts → per-term precision + model retrain → rescore everything
```

| Path | Contents |
|---|---|
| `backend/app/extract.py` | Lexicon matching, de-obfuscation, entity regexes |
| `backend/app/lexicon.json` | Indicator vocabulary and weights (edit freely) |
| `backend/app/scoring.py` | Hybrid explainable scoring |
| `backend/app/ml.py` | Character n-gram Naive Bayes |
| `backend/app/coordination.py` | Ring detection |
| `backend/app/crawler.py` | Forum + Telegram crawlers, takedown call |
| `backend/app/report.py` | PDF evidence report |
| `backend/app/auth.py`, `audit.py`, `security.py` | Sign-in, roles, hash-chained audit log, keys and encryption |
| `backend/app/workflow.py` | Case lifecycle and takedown clock |
| `backend/app/complaints.py` | NCRP / 1930 complaint import and matching |
| `backend/app/legal.py`, `templates/legal/` | Legal drafts (Jinja2 templates you can edit) |
| `backend/app/banks.py`, `jurisdiction.py`, `refdata/` | IFSC / UPI routing, district suggestion, reference data |
| `backend/app/evidence.py` | Evidence capture, screenshots, evidence pack |
| `backend/app/tgevidence.py` | Telegram evidence from t.me (screenshot, page, media, channel record), deletion re-checks |
| `backend/app/timestamp.py` | RFC 3161 time-stamps of each case's evidence hashes |
| `backend/app/recruiter.py`, `brief.py` | Recruiter priority, daily brief |
| `frontend/src/` | React command center |
| `forum/` | Charcha forum + seed data + image generator |
| `extension/` | Chrome extension (load unpacked) |
| `deploy/` | Server setup script |

## Checking a single link
**Check a post → Link**: paste any public link — a forum post, a Telegram post (`t.me/channel/123`), an OLX / Facebook / Instagram / X page, any web page, or a direct image link. MuleWatch reads schema.org data, link-preview (Open Graph) data and the page text, downloads up to 3 images and reads them with OCR, then scores it like any other post. Turn on *Save as a case* to keep it (the same link isn't saved twice). Pages behind a login return little; use the Chrome extension's *Check this page* for those, since it reads the page as you see it.

To keep watching one page (an ad, a profile or a listing), add it in **Monitored sources** as *Single web page*. It's re-checked every minute (`PAGE_INTERVAL`) and a new case is created whenever its content changes. Links to local or private network addresses are refused, except the demo forum.

API: `POST /api/analyze/url {"url": "...", "save": true}`

## Chrome extension
`chrome://extensions` → enable Developer mode → **Load unpacked** → select `extension/`. Right-click on any site:
* selected text or an image → *Check … with MuleWatch*
* a link → *Check this link with MuleWatch* (the command center fetches it)
* the page itself → *Check this page with MuleWatch* (reads the page as you see it, so it works on pages that need a login)

The verdict appears as a notification and a badge on the page, and the case is saved in the command center.

The extension submits posts with a shared key instead of a sign-in: set `MW_INGEST_KEY` in `.env`, restart, and paste the same key into the extension popup. The key only allows submitting posts to check.

## Responsible use
MuleWatch is decision support for investigators. Scores and links are leads, not proof; every case needs human verification before action. Only publicly available content is collected. It doesn't identify people beyond what they publicly posted, contact sellers or act on its own: notices and bank letters are drafts for an authorised officer to check and sign, and the legal references in them are a starting point, not legal advice.

**Synthetic data only.** Every user, post, handle and UPI ID in the demo forum, sample files and training data is made up. Phone numbers in them are written `+91 0XXXX XXXXX`: no Indian number starts with 0, so none can belong to a real person (MuleWatch reads them as phone numbers only with the explicit `+91`, and the dashboard marks them "demo number"). Tests that need a real-format mobile use the 9200 series, which is absent from the allotment table.
