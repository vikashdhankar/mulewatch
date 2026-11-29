"""Honest evaluation of the watcher on real labelled posts:  python -m watcher evaluate

Leave-one-channel-out: for each watched channel, a model is trained on the labelled posts of all the OTHER
channels and scores this channel's posts, so no channel is ever scored by a model that saw its posts (a model
that has seen a channel learns its style, not fraud). Every post then goes through the watcher's own pipeline in
time order (identifier novelty, Rajasthan places, bursts, cross-channel reuse and the channel's record), and the
route it would get (HIGH / MEDIUM / LOW) is compared with its label.

Reported for each variant:
  classifier   fraud vs not (p >= 0.5) against the post labels: precision, recall, F1
  routing      a case (MEDIUM or HIGH) counts as "flagged": precision, recall, F1, false-positive rate;
               HIGH alone: how many and how many of them are fraud
  channels     a channel counts as flagged when at least `min_cases` of its posts became cases; compared with
               the reviewers' channel verdict (likely_fraud / likely_legit) in the channel list

Inputs (research/store, never committed): redacted/posts.jsonl, annotations/gold.jsonl. Output: a summary in
research/results/watcher_realposts_eval.md (numbers only) and per-channel detail in research/store/eval/."""
import json
import pickle
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .classifier import SklearnModel, bootstrap_examples, fit_pipe, path, text_key, training_set
from .config import CATEGORIES, FRAUD_CATEGORIES, merge
from .pipeline import LINK_TYPES, ChannelStats, channel_risk, classify, compute_signals, risk_score, route

MIN_CASES = 3


@dataclass
class MemHistory:
    """pipeline.History in memory, filled as the replay goes."""
    idents: dict = field(default_factory=lambda: defaultdict(set))       # key -> channels
    times: dict = field(default_factory=lambda: defaultdict(list))       # channel -> [(posted_at, p)]

    def known(self, keys):
        return {k for k in keys if k in self.idents}

    def channels_of(self, keys):
        return {k: set(self.idents[k]) for k in keys if k in self.idents}

    def channel_times(self, channel, since, until):
        return [t for t, _ in self.times[channel] if since <= t <= until]

    def channel_first_seen(self, channel):
        return self.times[channel][0][0] if self.times[channel] else None

    def channel_stats(self, channel, since, until):
        ps = [p for t, p in self.times[channel] if since <= t <= until]
        return ChannelStats(posts=len(ps), fraud_posts=sum(1 for p in ps if p >= 0.5))

    def add(self, channel, posted_at, p, keys):
        self.times[channel].append((posted_at, p))
        for k in keys:
            self.idents[k].add(channel)


def _utc(iso: str) -> datetime:
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def load_data(research_dir: Path):
    from common.io import read_jsonl
    from common.text import model_input
    gold = {g["post_id"]: g["label"] for g in read_jsonl(research_dir / "store/annotations/gold.jsonl")}
    posts = [p for p in read_jsonl(research_dir / "store/redacted/posts.jsonl") if p["post_id"] in gold]
    for p in posts:
        p["_text"], p["_label"], p["_at"] = model_input(p), gold[p["post_id"]], _utc(p["date"])
    posts.sort(key=lambda p: p["_at"])
    chans = yaml.safe_load((research_dir / "config/channels.discovered.yaml").read_text(encoding="utf-8"))
    verdict = {c["username"].lower(): c.get("label") for c in chans["channels"] if c.get("approved")}
    return posts, verdict


def prf(tp, fp, fn, tn=None) -> dict:
    pr = tp / (tp + fp) if tp + fp else 0.0
    rc = tp / (tp + fn) if tp + fn else 0.0
    out = {"precision": round(pr, 3), "recall": round(rc, 3),
           "f1": round(2 * pr * rc / (pr + rc), 3) if pr + rc else 0.0, "tp": tp, "fp": fp, "fn": fn}
    if tn is not None:
        out["fp_rate"] = round(fp / (fp + tn), 3) if fp + tn else 0.0
        out["tn"] = tn
    return out


def loco_models(posts, research_dir, redactor, cmap, mode: str, max_cues: int) -> dict:
    boot_cache = []

    def boot():
        if not boot_cache:
            boot_cache.extend(bootstrap_examples(redactor, cmap))
        return boot_cache
    models = {}
    for ch in sorted({p["channel"] for p in posts}):
        real = [(p["_text"], p["_label"]) for p in posts if p["channel"] != ch]
        data, source = training_set(real, boot, mode)
        models[ch] = SklearnModel(fit_pipe(data, research_dir), {}, f"loco-{ch} ({source})", max_cues)
    return models


def replay(posts, models, redactor, cfg, places_fn) -> list[dict]:
    """Every post through redaction keys -> classify -> signals -> risk -> route, in time order."""
    hist, out = MemHistory(), []
    for p in posts:
        model = models if isinstance(models, SklearnModel) else models[p["channel"]]
        cls = classify(p["_text"], model, {"enabled": False, "gray_low": 1, "gray_high": 0})
        own = redactor.hash("HANDLE", p["channel"])
        keys = tuple(sorted({f"{e['type']}:{e['hash']}" for e in p.get("entities", [])
                             if e["type"] in LINK_TYPES and not (e.get("meta") or {}).get("partial")
                             and not (e["type"] == "HANDLE" and e["hash"] == own)}))
        places = list(dict.fromkeys(places_fn((p.get("text") or "") + "\n" + (p.get("ocr_text") or ""))))
        sig = compute_signals(keys, p["channel"], p["_at"], places, hist, cfg["risk"])
        score, parts = risk_score(cls, sig, cfg["risk"])
        out.append({"post_id": p["post_id"], "channel": p["channel"], "label": p["_label"], "p": cls.p,
                    "category": cls.category, "score": score, "route": route(score, cfg["risk"]["thresholds"]),
                    "channel_risk": sig.channel_risk, "at": p["_at"], "key": text_key(p["_text"])})
        hist.add(p["channel"], p["_at"], cls.p, keys)
    return out


def metrics(rows, verdict, since: datetime | None = None) -> dict:
    rows = [r for r in rows if since is None or r["at"] >= since]
    fraud = [r["label"] in FRAUD_CATEGORIES for r in rows]
    clf = [r["p"] >= 0.5 for r in rows]
    case = [r["route"] in ("HIGH", "MEDIUM") for r in rows]
    high = [r["route"] == "HIGH" for r in rows]

    def count(pred):
        tp = sum(1 for f, x in zip(fraud, pred) if f and x)
        fp = sum(1 for f, x in zip(fraud, pred) if not f and x)
        fn = sum(1 for f, x in zip(fraud, pred) if f and not x)
        return prf(tp, fp, fn, len(rows) - tp - fp - fn)
    per = defaultdict(lambda: Counter())
    for r in rows:
        c = per[r["channel"]]
        c["posts"] += 1
        c["fraud_label"] += r["label"] in FRAUD_CATEGORIES
        c["cases"] += r["route"] in ("HIGH", "MEDIUM")
        c["high"] += r["route"] == "HIGH"
        c["last_channel_risk"] = r["channel_risk"]
    chan_rows, tp = [], Counter()
    for ch, c in sorted(per.items()):
        flagged = c["cases"] >= MIN_CASES
        bad = verdict.get(ch) == "likely_fraud"
        tp["tp" if flagged and bad else "fp" if flagged else "fn" if bad else "tn"] += 1
        chan_rows.append({"channel": ch, "verdict": verdict.get(ch), "flagged": flagged, **c})
    seen, d_fraud, d_clf = set(), [], []
    for r in rows:                                     # each distinct text once per channel: repeats don't count
        k = (r["channel"], r["key"])
        if k not in seen:
            seen.add(k)
            d_fraud.append(r["label"] in FRAUD_CATEGORIES)
            d_clf.append(r["p"] >= 0.5)
    d_tp = sum(1 for f, x in zip(d_fraud, d_clf) if f and x)
    d_fp = sum(1 for f, x in zip(d_fraud, d_clf) if not f and x)
    d_fn = sum(1 for f, x in zip(d_fraud, d_clf) if f and not x)
    distinct = prf(d_tp, d_fp, d_fn, len(d_fraud) - d_tp - d_fp - d_fn)
    return {"posts": len(rows), "fraud_posts": sum(fraud), "classifier": count(clf), "distinct": distinct,
            "distinct_texts": len(d_fraud), "cases": count(case),
            "high": {"count": sum(high), "fraud": sum(1 for f, h in zip(fraud, high) if f and h)},
            "channels": prf(tp["tp"], tp["fp"], tp["fn"], tp["tn"]), "per_channel": chan_rows}


def evaluate(cfg: dict, redactor, old_model=None, out_dir: Path | None = None) -> dict:
    from app.jurisdiction import place_mentions
    research_dir = path(cfg["research_dir"])
    posts, verdict = load_data(research_dir)
    cmap, cues = cfg["classifier"]["class_map"], cfg["classifier"]["max_cues"]
    no_channel = merge(cfg, {"risk": {"weights": {"channel": 0}}})
    newest = max(p["_at"] for p in posts)
    variants = {}
    mode = cfg["classifier"].get("bootstrap", "all")
    models = loco_models(posts, research_dir, redactor, cmap, mode, cues)
    name = "new model: real posts" + {"all": " + all template posts", "rare": " + templates for rare classes",
                                      "none": ""}.get(mode, "")
    variants[name + ", channel score off"] = replay(posts, models, redactor, no_channel, place_mentions)
    variants[name + f", channel score on (weight {cfg['risk']['weights'].get('channel', 0)})"] = \
        replay(posts, models, redactor, cfg, place_mentions)
    if old_model is not None:
        variants["previous model, channel score off"] = \
            replay(posts, old_model, redactor, no_channel, place_mentions)
    report = {"generated": datetime.utcnow().isoformat(timespec="seconds"), "posts": len(posts),
              "channels": len({p["channel"] for p in posts}),
              "labels": dict(Counter(p["_label"] for p in posts)), "min_cases_per_flagged_channel": MIN_CASES,
              "variants": {}}
    for name, rows in variants.items():
        report["variants"][name] = {"all": metrics(rows, verdict),
                                    "last_7_days": metrics(rows, verdict, newest - timedelta(days=7))}
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "watcher_realposts_eval.json").write_text(json.dumps(report, indent=1, default=str))
    return report


def summary_md(report: dict) -> str:
    """The report without channel names: safe to keep in the repository."""
    lines = ["# Telegram watcher on real posts: leave-one-channel-out evaluation", "",
             f"Generated {report['generated']} UTC. {report['posts']} labelled public posts from "
             f"{report['channels']} watched channels; every channel is scored by a model trained without it.",
             f"Labels: " + ", ".join(f"{k} {v}" for k, v in sorted(report["labels"].items(), key=lambda x: -x[1])),
             "", "A post is 'fraud' when its label is one of the fraud categories. 'Case' = routed MEDIUM or HIGH. "
             f"A channel is flagged when at least {report['min_cases_per_flagged_channel']} of its posts became cases; "
             "channels are compared with the reviewers' verdict.", "",
             "Classifier on distinct texts counts each different text once per channel (a rate card reposted 500 "
             "times counts once): this is the honest figure. 'All posts' counts every repost.", "",
             "| Variant | Classifier, distinct texts P / R / F1 | Classifier, all posts P / R / F1 | Cases P / R / F1 "
             "| Case false-positive rate | HIGH (fraud / all) | HIGH in the last 7 days | Channels P / R |",
             "|---|---|---|---|---|---|---|---|"]
    for name, v in report["variants"].items():
        a = v["all"]
        c, k, ch = a["classifier"], a["cases"], a["channels"]
        dd, w = a["distinct"], v["last_7_days"]
        lines.append(f"| {name} | {dd['precision']:.2f} / {dd['recall']:.2f} / {dd['f1']:.2f} "
                     f"| {c['precision']:.2f} / {c['recall']:.2f} / {c['f1']:.2f} | {k['precision']:.2f} / "
                     f"{k['recall']:.2f} / {k['f1']:.2f} | {k['fp_rate']:.2f} | {a['high']['fraud']} / "
                     f"{a['high']['count']} | {w['high']['count']} of {w['posts']} posts | "
                     f"{ch['precision']:.2f} / {ch['recall']:.2f} "
                     f"({ch['tp']} of {ch['tp'] + ch['fn']} fraud channels, {ch['fp']} legit flagged) |")
    return "\n".join(lines) + "\n"


def main(cfg: dict, redactor, previous: str | None = None) -> dict:
    """previous: a saved model file to compare with (default: the model the watcher uses now)."""
    research_dir = path(cfg["research_dir"])
    old = None
    cache = path(previous) if previous else path(cfg["classifier"]["fallback_cache"])
    if cache.exists():
        with open(cache, "rb") as fh:                 # written by classifier.train_fallback on this machine
            d = pickle.load(fh)
        old = SklearnModel(d["pipe"], {}, d["name"], cfg["classifier"]["max_cues"])
    report = evaluate(cfg, redactor, old, research_dir / "store" / "eval")
    md = summary_md(report)
    (research_dir / "results").mkdir(exist_ok=True)
    (research_dir / "results" / "watcher_realposts_eval.md").write_text(md, encoding="utf-8")
    print(md)
    return report


__all__ = ["evaluate", "main", "MemHistory", "metrics", "channel_risk", "CATEGORIES", "text_key"]
