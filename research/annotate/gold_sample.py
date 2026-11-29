"""Human gold study: a stratified sample of real posts, labelled independently by two annotators.

    python -m annotate.gold_sample draw --n 1000 --out store/annotations/human_gold/v1
    python -m annotate.gold_sample config > annotate/gold_label_config.xml
    python -m annotate.gold_sample create-projects --dir store/annotations/human_gold/v1   # needs Label Studio
    python -m annotate.agreement --gold-sample store/annotations/human_gold/v1 --a A.json --b B.json
    python -m annotate.gold_sample finalize --dir store/annotations/human_gold/v1

The unit is a group of identical posts (realposts/groups.json: same text after lower-casing, collapsing
whitespace and replacing digit runs), so annotators never label the same text twice. Groups are stratified by
primary channel x silver label x silver `sure`, using the model-made (silver) labels only to choose the sample.
Within each stratum the groups are sorted by month and drawn systematically, so the sample is spread over time
(implicit stratification by month). `sure=false` strata get `--unsure-boost` times their share, every non-empty
stratum gets at least `--floor` items, and labels with at most `--take-all` groups are taken whole. Every item
keeps its inclusion probability, so estimates can be weighted back to the full population.

Annotators see only the redacted text and OCR text: no channel, date, post id, silver label or `sure` flag. Each
annotator gets their own Label Studio project with the same items in a different order.
"""
import argparse
import html
import json
import math
import random
import re
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import quoteattr

from common.io import iter_jsonl, read_jsonl, write_jsonl
from common.labels import GUIDELINE_CLASSES

ROOT = Path(__file__).resolve().parent.parent
GUIDELINE = ROOT / "annotate/GUIDELINE.md"     # committed copy of store/annotations/realposts/GUIDELINE.md
REALPOSTS = ROOT / "store/annotations/realposts"
ANNOTATORS = ("A", "B")


# ---------------------------------------------------------------- sampling

def build_items(groups: list[dict], silver: dict[int, dict], posts: dict[str, dict]) -> list[dict]:
    """One candidate item per non-empty group, with its stratum keys and the full redacted text."""
    items = []
    for g in groups:
        ps = [posts[p] for p in g["post_ids"] if p in posts]
        if not ps:
            continue
        rep = ps[0]
        text, ocr = rep.get("text") or "", rep.get("ocr_text") or ""
        if not (text.strip() or ocr.strip()):
            continue
        chans = Counter(p["channel"] for p in ps)
        primary = sorted(chans.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        s = silver[g["gid"]]
        items.append({"gid": g["gid"], "post_ids": g["post_ids"], "rep_post_id": rep["post_id"],
                      "primary_channel": primary, "channels": sorted(chans),
                      "month": min(p["date"][:7] for p in ps), "silver_label": s["label"],
                      "silver_sure": bool(s["sure"]), "text": text, "ocr_text": ocr})
    return items


def stratum(it: dict) -> tuple:
    return (it["primary_channel"], it["silver_label"], it["silver_sure"])


def allocate(sizes: dict, n: int, boost: dict, floor: int, take_all: set) -> dict:
    """Sample size per stratum: take-all strata whole, at least `floor` everywhere, and otherwise
    proportional to size x boost, capped at the stratum size (one scale factor found by bisection),
    then rounded by largest remainder."""
    if n >= sum(sizes.values()):
        return dict(sizes)
    lo = {h: (N if h in take_all else min(N, floor)) for h, N in sizes.items()}
    if sum(lo.values()) > n:
        raise ValueError(f"floors and take-all strata need {sum(lo.values())} items, more than n={n}")
    w = {h: sizes[h] * boost[h] for h in sizes}

    def fill(c):
        return {h: min(sizes[h], max(lo[h], c * w[h])) for h in sizes}

    a, b = 0.0, 1.0
    while sum(fill(b).values()) < n:
        b *= 2
    for _ in range(200):
        m = (a + b) / 2
        a, b = (m, b) if sum(fill(m).values()) < n else (a, m)
    x = fill(b)
    alloc = {h: math.floor(x[h] + 1e-9) for h in sizes}
    spare = n - sum(alloc.values())
    for h in sorted(sizes, key=lambda h: (-(x[h] - alloc[h]), str(h))):
        if spare <= 0:
            break
        if alloc[h] < sizes[h]:
            alloc[h] += 1
            spare -= 1
    return alloc


def systematic(items: list[dict], k: int, rng: random.Random) -> list[dict]:
    """k items spread evenly over the list (sorted by month), random start."""
    if k >= len(items):
        return list(items)
    step = len(items) / k
    start = rng.uniform(0, step)
    return [items[int(start + i * step)] for i in range(k)]


def draw(items: list[dict], n: int, seed: int = 2026, unsure_boost: float = 1.5, floor: int = 2,
         take_all_max: int = 150) -> list[dict]:
    rng = random.Random(seed)
    by_h = defaultdict(list)
    for it in items:
        by_h[stratum(it)].append(it)
    label_n = Counter(it["silver_label"] for it in items)
    take_all = {h for h in by_h if label_n[h[1]] <= take_all_max}
    sizes = {h: len(v) for h, v in by_h.items()}
    boost = {h: (1.0 if h[2] else unsure_boost) for h in by_h}
    alloc = allocate(sizes, n, boost, floor, take_all)
    chosen = []
    for h in sorted(by_h, key=str):
        pool = sorted(by_h[h], key=lambda it: (it["month"], it["gid"]))
        for it in systematic(pool, alloc[h], rng):
            p = alloc[h] / sizes[h]
            chosen.append(dict(it, stratum="|".join(map(str, h)), stratum_size=sizes[h], stratum_n=alloc[h],
                               inclusion_prob=p, weight=1 / p))
    rng.shuffle(chosen)                          # item ids say nothing about the stratum
    for i, it in enumerate(chosen, 1):
        it["item_id"] = f"hg1-{i:04d}"
    return chosen


def to_task(it: dict) -> dict:
    """What an annotator sees. Nothing model-made, nothing that names the channel."""
    return {"data": {"item_id": it["item_id"], "text": it["text"], "ocr_text": it["ocr_text"]}}


def annotator_tasks(sample: list[dict], seed: int) -> dict[str, list[dict]]:
    out = {}
    for k, a in enumerate(ANNOTATORS):
        order = sorted(sample, key=lambda it: it["item_id"])
        random.Random(seed * 100 + k).shuffle(order)
        out[a] = [to_task(it) for it in order]
    return out


def summary_tables(items: list[dict], sample: list[dict]) -> dict:
    def share(rows, key):
        c = Counter(key(r) for r in rows)
        return {k: c[k] for k in sorted(c)}
    return {
        "population_items": len(items), "sample_items": len(sample),
        "sample_posts": sum(len(s["post_ids"]) for s in sample),
        "by_silver_label": {"population": share(items, lambda r: r["silver_label"]),
                            "sample": share(sample, lambda r: r["silver_label"])},
        "by_silver_sure": {"population": share(items, lambda r: str(r["silver_sure"])),
                           "sample": share(sample, lambda r: str(r["silver_sure"]))},
        "by_month": {"population": share(items, lambda r: r["month"]),
                     "sample": share(sample, lambda r: r["month"])},
        "by_channel": {"population": share(items, lambda r: r["primary_channel"]),
                       "sample": share(sample, lambda r: r["primary_channel"])},
        "weights_sum": round(sum(s["weight"] for s in sample), 3),
    }


# ---------------------------------------------------------------- Label Studio

def guideline_parts(path: Path = GUIDELINE) -> tuple[list[tuple[str, str]], list[str]]:
    """(label, definition) rows and the numbered rules, verbatim from GUIDELINE.md."""
    rows, rules = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*`([a-z0-9_]+)`\s*\|\s*(.+?)\s*\|\s*$", line)
        if m:
            rows.append((m.group(1), m.group(2)))
        elif re.match(r"^\d+\.\s", line):
            rules.append(re.sub(r"^\d+\.\s+", "", line).strip())
        elif rules and line.startswith("   ") and line.strip():
            rules[-1] += " " + line.strip()
    if sorted(r[0] for r in rows) != sorted(GUIDELINE_CLASSES):
        raise ValueError("GUIDELINE.md labels do not match common.labels.GUIDELINE_CLASSES")
    return rows, rules


def _md_inline(s: str) -> str:
    s = html.escape(s, quote=False)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", s)


def instructions_html(path: Path = GUIDELINE) -> str:
    rows, rules = guideline_parts(path)
    out = ["<h3>Labelling public Telegram posts</h3>",
           "<p>Each task is one post from a public Telegram channel (India, Rajasthan focus). Phone numbers, UPI IDs, "
           "accounts, cards, links and @usernames are already replaced by placeholders such as [PHONE], [UPI], "
           "[ACCOUNT], [URL], [HANDLE]. Judge the post from the text and the text read from its image (OCR, may be "
           "noisy) together.</p>",
           "<p>Give each post exactly one label, and say whether you are <b>sure</b> or it is a "
           "<b>borderline</b> call. Use the notes box when a post was hard to decide.</p>",
           "<table border='1' cellpadding='4'><tr><th>label</th><th>use it when the post ...</th></tr>"]
    out += [f"<tr><td><code>{lab}</code></td><td>{_md_inline(d)}</td></tr>" for lab, d in rows]
    out += ["</table>", "<p><b>Rules</b></p><ol>"] + [f"<li>{_md_inline(r)}</li>" for r in rules] + ["</ol>",
            "<p><b>How we work</b></p><ul>"
            "<li>Label on your own. Do not discuss posts with the other annotator until both of you have finished.</li>"
            "<li>Do not search for a post, phone number or channel on Telegram or elsewhere; judge only what is shown.</li>"
            "<li>The posts are fraud advertising. You may skip any post you do not want to label.</li></ul>"]
    return "\n".join(out)


def label_config(path: Path = GUIDELINE) -> str:
    rows, _ = guideline_parts(path)
    lines = ['<View>',
             '  <Header value="Post (phone numbers, UPI IDs, accounts, links and @usernames are masked)"/>',
             '  <Text name="text" value="$text"/>',
             '  <Header value="Text read from the image (OCR, may be noisy; empty if none)" size="5"/>',
             '  <Text name="ocr_text" value="$ocr_text"/>',
             '  <Header value="Label"/>',
             '  <Choices name="label" toName="text" choice="single-radio" required="true" showInline="false">']
    for c, hint in rows:                         # the guideline's own order
        hint = hint.replace("`", "")
        lines.append(f'    <Choice value="{c}" hint={quoteattr(hint)}/>')
    lines += ['  </Choices>',
              '  <Header value="How sure are you?" size="5"/>',
              '  <Choices name="sure" toName="text" choice="single-radio" required="true" showInline="true">',
              '    <Choice value="sure"/>',
              '    <Choice value="borderline"/>',
              '  </Choices>',
              '  <TextArea name="notes" toName="text" maxSubmissions="1" rows="2"'
              ' placeholder="Optional: why this was hard to label"/>',
              '</View>']
    return "\n".join(lines) + "\n"


def project_spec(annotator: str, version: str = "v1") -> dict:
    return {"title": f"MuleWatch human gold {version} - annotator {annotator}",
            "description": f"Independent labelling, annotator {annotator}. Do not open the other annotator's project.",
            "label_config": label_config(), "expert_instruction": instructions_html(),
            "show_instruction": True, "show_skip_button": True, "maximum_annotations": 1,
            "enable_empty_annotation": False, "show_annotation_history": False,
            "show_collab_predictions": False, "evaluate_predictions_automatically": False,
            "sampling": "Sequential sampling"}


# ---------------------------------------------------------------- finalise (after adjudication)

def finalize(manifest: list[dict], annotations: list[dict], adjudicated: dict[str, str]) -> tuple[list, list, list]:
    """Human gold per item and per post. Agreed items, plus disagreements settled in the adjudication sheet."""
    by_item = defaultdict(dict)
    for r in annotations:
        by_item[r["post_id"]][r["annotator"]] = r
    items, open_ = [], []
    for m in manifest:
        anns = by_item.get(m["item_id"], {})
        labels = {a: r["label"] for a, r in anns.items()}
        if m["item_id"] in adjudicated:
            lab, src = adjudicated[m["item_id"]], "adjudicated"
        elif len(labels) == 2 and len(set(labels.values())) == 1:
            lab, src = next(iter(labels.values())), "agreed"
        else:
            open_.append(m["item_id"])
            continue
        items.append({"item_id": m["item_id"], "gid": m["gid"], "label": lab, "source": src,
                      "labels": labels, "weight": m["weight"], "post_ids": m["post_ids"]})
    posts = [{"post_id": p, "label": it["label"], "item_id": it["item_id"], "source": f"human:{it['source']}",
              "weight": it["weight"]} for it in items for p in it["post_ids"]]
    return items, posts, open_


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="Human gold sample and Label Studio projects")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw")
    d.add_argument("--groups", default=str(REALPOSTS / "groups.json"))
    d.add_argument("--silver", default=str(REALPOSTS / "labels.merged.jsonl"))
    d.add_argument("--posts", default="store/redacted/posts.jsonl")
    d.add_argument("--out", default="store/annotations/human_gold/v1")
    d.add_argument("--n", type=int, default=1000)
    d.add_argument("--seed", type=int, default=2026)
    d.add_argument("--unsure-boost", type=float, default=1.5)
    d.add_argument("--floor", type=int, default=2)
    d.add_argument("--take-all", type=int, default=150, help="take every item of a label with at most this many")
    sub.add_parser("config")
    sub.add_parser("instructions")
    c = sub.add_parser("create-projects")
    c.add_argument("--dir", default="store/annotations/human_gold/v1")
    c.add_argument("--only", default="A,B", help="annotators to create a project for (one LS instance each: --only A)")
    f = sub.add_parser("finalize")
    f.add_argument("--dir", default="store/annotations/human_gold/v1")
    f.add_argument("--allow-open", action="store_true", help="write gold even if disagreements are unresolved")
    args = ap.parse_args(argv)

    if args.cmd == "config":
        print(label_config(), end="")
    elif args.cmd == "instructions":
        print(instructions_html())
    elif args.cmd == "draw":
        out = Path(args.out)
        if (out / "manifest.jsonl").exists():
            raise SystemExit(f"{out}/manifest.jsonl exists; a drawn sample is never redrawn in place (use a new --out)")
        groups = json.load(open(args.groups, encoding="utf-8"))
        silver = {r["gid"]: r for r in iter_jsonl(args.silver)}
        posts = {p["post_id"]: p for p in iter_jsonl(args.posts)}
        items = build_items(groups, silver, posts)
        sample = draw(items, args.n, args.seed, args.unsure_boost, args.floor, args.take_all)
        manifest = [{k: v for k, v in s.items() if k not in ("text", "ocr_text")} for s in sample]
        write_jsonl(out / "manifest.jsonl", sorted(manifest, key=lambda m: m["item_id"]), private=True)
        for a, tasks in annotator_tasks(sample, args.seed).items():
            p = out / f"tasks_{a}.json"
            p.write_text(json.dumps(tasks, ensure_ascii=False, indent=1), encoding="utf-8")
            p.chmod(0o600)
        params = {k: getattr(args, k) for k in ("n", "seed", "unsure_boost", "floor", "take_all")}
        summ = dict(params=params, **summary_tables(items, sample))
        (out / "sample_summary.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")
        (out / "label_config.xml").write_text(label_config(), encoding="utf-8")
        (out / "instructions.html").write_text(instructions_html(), encoding="utf-8")
        print(f"{len(sample)} items ({summ['sample_posts']} posts) from {len(items)} -> {out}")
    elif args.cmd == "create-projects":
        from annotate.ls_api import create_project, push_tasks
        out = Path(args.dir)
        ids = {}
        for a in [x.strip() for x in args.only.split(",") if x.strip()]:
            pid = create_project(project_spec(a))
            push_tasks(pid, json.loads((out / f"tasks_{a}.json").read_text(encoding="utf-8")))
            ids[a] = pid
            print(f"annotator {a}: project {pid}")
        with open(out / "projects.json", "a") as fh:
            fh.write(json.dumps(ids) + "\n")
    elif args.cmd == "finalize":
        out = Path(args.dir)
        import csv
        adj = {}
        sheet = out / "adjudication.csv"
        if sheet.exists():
            with open(sheet, encoding="utf-8-sig") as fh:
                for r in csv.DictReader(fh):
                    lab = (r.get("adjudicated_label") or "").strip()
                    if lab:
                        if lab not in GUIDELINE_CLASSES:
                            raise SystemExit(f"unknown label {lab!r} for {r['item_id']}")
                        adj[r["item_id"]] = lab
        items, posts, open_ = finalize(read_jsonl(out / "manifest.jsonl"), read_jsonl(out / "annotations.jsonl"),
                                       adj)
        if open_ and not args.allow_open:
            raise SystemExit(f"{len(open_)} items are not agreed or adjudicated yet (see adjudication.csv)")
        write_jsonl(out / "gold_items.jsonl", items, private=True)
        write_jsonl(out / "gold_posts.jsonl", posts, private=True)
        print(f"{len(items)} gold items ({len(posts)} posts), {len(open_)} still open -> {out}")


if __name__ == "__main__":
    main()
