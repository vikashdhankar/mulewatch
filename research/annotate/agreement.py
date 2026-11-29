"""Inter-annotator agreement on the posts two annotators both labelled.

    python -m annotate.agreement store/annotations/annotations.jsonl
    python -m annotate.agreement --gold-sample store/annotations/human_gold/v1 --a export_A.json --b export_B.json

Gold-sample mode (annotate/gold_sample.py: two independent Label Studio projects over the same items, GUIDELINE.md
labels) reads one Label Studio JSON export per annotator (or --pull-a/--pull-b project ids) and writes
results/human_gold_agreement.csv/.tex (Cohen's kappa over the 7 classes and fraud vs not, each with a bootstrap 95%
CI), human_gold_agreement_per_class, human_gold_confusion (rows A, columns B), and in the sample directory
annotations.jsonl plus adjudication.csv: every item the two disagree on or only one of them labelled, with the text,
both labels, `sure` and notes, and empty adjudicated_label / adjudicator / reason columns. No model label is shown.

Writes to research/results/: agreement.csv/.tex (Cohen's kappa for the 7 classes, for suspicious vs
not suspicious, observed agreement, span F1), agreement_per_class.csv/.tex (one-vs-rest kappa per
class) and agreement_confusion_<a>_<b>.csv. With more than two annotators every pair is reported.
"""
import argparse
import csv
import json
import random
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from common.io import read_jsonl, write_jsonl
from common.labels import CLASSES, GUIDELINE_CLASSES, GUIDELINE_FRAUD, SUSPICIOUS
from common.results import RESULTS_DIR, write_table


def cohen_kappa(a: list, b: list, labels: list | None = None) -> float:
    """Cohen's kappa for two raters over the same items."""
    if len(a) != len(b):
        raise ValueError("raters must label the same items")
    n = len(a)
    if n == 0:
        return float("nan")
    labels = labels or sorted(set(a) | set(b))
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in labels) / (n * n)
    if pe == 1.0:
        return 1.0 if po == 1.0 else 0.0
    return (po - pe) / (1 - pe)


def bootstrap_kappa(a: list, b: list, labels: list, n_boot: int = 2000, seed: int = 13) -> tuple[float, float]:
    """Percentile 95% CI of Cohen's kappa, resampling items."""
    if not a:
        return float("nan"), float("nan")
    rng = random.Random(seed)
    idx = range(len(a))
    ks = []
    for _ in range(n_boot):
        s = [rng.choice(idx) for _ in idx]
        ks.append(cohen_kappa([a[i] for i in s], [b[i] for i in s], labels))
    ks.sort()
    return ks[int(0.025 * n_boot)], ks[min(n_boot - 1, int(0.975 * n_boot))]


def span_f1(spans_a: list[list[dict]], spans_b: list[list[dict]]) -> float:
    """Exact-match span F1 between two annotators (field, start, end, label), micro-averaged."""
    tp = fp = fn = 0
    for sa, sb in zip(spans_a, spans_b):
        A = {(s["field"], s["start"], s["end"], s["label"]) for s in sa}
        B = {(s["field"], s["start"], s["end"], s["label"]) for s in sb}
        tp += len(A & B)
        fp += len(A - B)
        fn += len(B - A)
    if tp + fp + fn == 0:
        return float("nan")
    return 2 * tp / (2 * tp + fp + fn)


def paired(rows: list[dict]) -> dict[tuple[str, str], list[tuple[dict, dict]]]:
    by_post = defaultdict(dict)
    for r in rows:
        by_post[r["post_id"]][r["annotator"]] = r        # last label per annotator wins
    pairs = defaultdict(list)
    for anns in by_post.values():
        for x, y in combinations(sorted(anns), 2):
            pairs[(x, y)].append((anns[x], anns[y]))
    return pairs


def agreement(rows: list[dict], classes: list[str] = CLASSES,
              suspicious: list[str] = SUSPICIOUS) -> tuple[list[dict], list[dict], dict]:
    summary, per_class, confusions = [], [], {}
    for (x, y), items in sorted(paired(rows).items()):
        la = [i[0]["label"] for i in items]
        lb = [i[1]["label"] for i in items]
        sus_a = [lab in suspicious for lab in la]
        sus_b = [lab in suspicious for lab in lb]
        summary.append({"annotator_a": x, "annotator_b": y, "n_items": len(items),
                        "observed_agreement": sum(p == q for p, q in zip(la, lb)) / len(items),
                        "kappa_7class": cohen_kappa(la, lb, classes),
                        "kappa_suspicious": cohen_kappa(sus_a, sus_b, [True, False]),
                        "span_f1": span_f1([i[0].get("spans", []) for i in items],
                                           [i[1].get("spans", []) for i in items])})
        for c in classes:
            per_class.append({"annotator_a": x, "annotator_b": y, "class": c,
                              "n_a": la.count(c), "n_b": lb.count(c),
                              "kappa": cohen_kappa([v == c for v in la], [v == c for v in lb], [True, False])})
        confusions[(x, y)] = Counter(zip(la, lb))
    return summary, per_class, confusions


def gold_sample_report(rows_a: list[dict], rows_b: list[dict], tasks: dict[str, dict],
                       n_boot: int = 2000) -> dict:
    """Agreement between annotators A and B of the human gold study, and the adjudication sheet."""
    A = {r["post_id"]: r for r in rows_a}          # last annotation per item wins
    B = {r["post_id"]: r for r in rows_b}
    both = sorted(set(A) & set(B))
    la, lb = [A[i]["label"] for i in both], [B[i]["label"] for i in both]
    fa, fb = [x in GUIDELINE_FRAUD for x in la], [x in GUIDELINE_FRAUD for x in lb]
    k7, kf = cohen_kappa(la, lb, GUIDELINE_CLASSES), cohen_kappa(fa, fb, [True, False])
    k7_lo, k7_hi = bootstrap_kappa(la, lb, GUIDELINE_CLASSES, n_boot)
    kf_lo, kf_hi = bootstrap_kappa(fa, fb, [True, False], n_boot)
    summary = {"n_items": len(tasks), "n_labelled_A": len(A), "n_labelled_B": len(B), "n_both": len(both),
               "observed_agreement": (sum(p == q for p, q in zip(la, lb)) / len(both)) if both else float("nan"),
               "kappa_7class": k7, "kappa_7class_lo": k7_lo, "kappa_7class_hi": k7_hi,
               "kappa_fraud": kf, "kappa_fraud_lo": kf_lo, "kappa_fraud_hi": kf_hi,
               "n_disagree": sum(p != q for p, q in zip(la, lb)),
               "n_fraud_disagree": sum(p != q for p, q in zip(fa, fb))}
    per_class = [{"class": c, "n_A": la.count(c), "n_B": lb.count(c),
                  "kappa": cohen_kappa([v == c for v in la], [v == c for v in lb], [True, False])}
                 for c in GUIDELINE_CLASSES]
    conf = Counter(zip(la, lb))
    confusion = [{"A \\ B": c, **{d: conf[(c, d)] for d in GUIDELINE_CLASSES}} for c in GUIDELINE_CLASSES]
    sheet = []
    for i in sorted(tasks):
        a, b = A.get(i), B.get(i)
        if (a and b and a["label"] == b["label"]) or not (a or b):     # agreed, or not labelled yet
            continue
        la_, lb_ = (a or {}).get("label", ""), (b or {}).get("label", "")
        sheet.append({"item_id": i,
                      "issue": "disagree" if a and b else ("only B labelled" if b else "only A labelled"),
                      "fraud_vs_not_differs": bool(a and b and (la_ in GUIDELINE_FRAUD) != (lb_ in GUIDELINE_FRAUD)),
                      "label_A": la_, "sure_A": _sure(a), "notes_A": (a or {}).get("notes", ""),
                      "label_B": lb_, "sure_B": _sure(b), "notes_B": (b or {}).get("notes", ""),
                      "text": tasks[i]["text"], "ocr_text": tasks[i]["ocr_text"],
                      "adjudicated_label": "", "adjudicator": "", "reason": ""})
    sheet.sort(key=lambda r: (r["issue"] != "disagree", not r["fraud_vs_not_differs"], r["item_id"]))
    return {"summary": summary, "per_class": per_class, "confusion": confusion, "sheet": sheet}


def _sure(row):
    if not row or "sure" not in row:
        return ""
    return "sure" if row["sure"] else "borderline"


def _gold_sample_main(args):
    from annotate.importer import parse_export
    out = Path(args.gold_sample)
    tasks = {t["data"]["item_id"]: t["data"]
             for t in json.loads((out / "tasks_A.json").read_text(encoding="utf-8"))}
    exports = {}
    for who, path, pull in (("A", args.a, args.pull_a), ("B", args.b, args.pull_b)):
        if pull:
            from annotate.ls_api import pull_export
            exports[who] = pull_export(int(pull))
        elif path:
            exports[who] = json.loads(Path(path).read_text(encoding="utf-8"))
        else:
            raise SystemExit(f"give --{who.lower()} EXPORT.json or --pull-{who.lower()} PROJECT_ID")
    rows = {w: parse_export(t, classes=GUIDELINE_CLASSES, id_key="item_id", annotator=w) for w, t in exports.items()}
    unknown = {r["post_id"] for rs in rows.values() for r in rs} - set(tasks)
    if unknown:
        raise SystemExit(f"{len(unknown)} exported items are not in this sample, e.g. {sorted(unknown)[:3]}")
    rep = gold_sample_report(rows["A"], rows["B"], tasks, args.n_boot)
    write_jsonl(out / "annotations.jsonl", rows["A"] + rows["B"], private=True)
    s = rep["summary"]
    write_table("human_gold_agreement", [s], results_dir=args.results_dir,
                caption="Agreement between two independent annotators on the human gold sample (95% bootstrap CIs)")
    write_table("human_gold_agreement_per_class", rep["per_class"], results_dir=args.results_dir,
                caption="One-vs-rest Cohen's kappa per class, human gold sample")
    write_table("human_gold_confusion", rep["confusion"], results_dir=args.results_dir, digits=0,
                caption="Confusion matrix, annotator A (rows) vs annotator B (columns)")
    sheet = out / "adjudication.csv"
    if sheet.exists() and any((r.get("adjudicated_label") or "").strip()
                              for r in csv.DictReader(open(sheet, encoding="utf-8-sig"))):
        sheet = out / "adjudication.new.csv"           # never overwrite adjudication work
    with open(sheet, "w", newline="", encoding="utf-8-sig") as f:     # BOM: Excel shows Devanagari correctly
        w = csv.DictWriter(f, fieldnames=list(rep["sheet"][0]) if rep["sheet"] else ["item_id"])
        w.writeheader()
        w.writerows(rep["sheet"])
    sheet.chmod(0o600)
    print(f"A {s['n_labelled_A']}, B {s['n_labelled_B']}, both {s['n_both']} of {s['n_items']}: "
          f"kappa 7-class {s['kappa_7class']:.3f} [{s['kappa_7class_lo']:.3f}, {s['kappa_7class_hi']:.3f}], "
          f"fraud-vs-not {s['kappa_fraud']:.3f} [{s['kappa_fraud_lo']:.3f}, {s['kappa_fraud_hi']:.3f}]; "
          f"{len(rep['sheet'])} items to adjudicate -> {sheet}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cohen's kappa between annotators")
    ap.add_argument("annotations", nargs="?", default="store/annotations/annotations.jsonl")
    ap.add_argument("--results-dir", default=str(RESULTS_DIR))
    ap.add_argument("--gold-sample", default="", help="human gold sample directory (annotate.gold_sample)")
    ap.add_argument("--a", default="", help="Label Studio JSON export of annotator A's project")
    ap.add_argument("--b", default="", help="Label Studio JSON export of annotator B's project")
    ap.add_argument("--pull-a", default="", help="or: annotator A's Label Studio project id")
    ap.add_argument("--pull-b", default="", help="or: annotator B's Label Studio project id")
    ap.add_argument("--n-boot", type=int, default=2000)
    args = ap.parse_args(argv)
    if args.gold_sample:
        return _gold_sample_main(args)

    summary, per_class, confusions = agreement(read_jsonl(args.annotations))
    if not summary:
        raise SystemExit("no post was labelled by two annotators")
    write_table("agreement", summary, caption="Inter-annotator agreement on doubly-annotated posts",
                results_dir=args.results_dir)
    write_table("agreement_per_class", per_class, caption="One-vs-rest Cohen's kappa per class",
                results_dir=args.results_dir)
    for (x, y), conf in confusions.items():
        path = Path(args.results_dir) / f"agreement_confusion_{x}_{y}.csv"
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow([f"{x} \\ {y}"] + CLASSES)
            for c in CLASSES:
                w.writerow([c] + [conf[(c, d)] for d in CLASSES])
    for s in summary:
        print(f"{s['annotator_a']} vs {s['annotator_b']}: n={s['n_items']} kappa={s['kappa_7class']:.3f} "
              f"(suspicious-vs-not {s['kappa_suspicious']:.3f})")


if __name__ == "__main__":
    main()
