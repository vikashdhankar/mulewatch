"""Human gold study: stratified sample, Label Studio files, agreement and adjudication."""
import csv
import json
import math
import xml.dom.minidom
from collections import Counter
from pathlib import Path

import pytest

from annotate import gold_sample as gs
from annotate.agreement import gold_sample_report
from annotate.agreement import main as agreement_main
from common.labels import GUIDELINE_CLASSES


def _items(n_per=(("c1", "unrelated", True, 300), ("c1", "unrelated", False, 200), ("c2", "payout_mule", False, 40),
                  ("c2", "usdt_p2p", True, 60), ("c3", "account_sale", False, 5), ("c3", "unrelated", True, 1))):
    items, gid = [], 0
    for ch, lab, sure, k in n_per:
        for j in range(k):
            items.append({"gid": gid, "post_ids": [f"tg:{ch}:{gid}"], "rep_post_id": f"tg:{ch}:{gid}",
                          "primary_channel": ch, "channels": [ch], "month": f"2026-{1 + j % 12:02d}",
                          "silver_label": lab, "silver_sure": sure, "text": f"post {gid}", "ocr_text": ""})
            gid += 1
    return items


def test_allocate_respects_floor_cap_take_all_and_total():
    sizes = {"a": 300, "b": 200, "c": 40, "d": 5, "e": 1}
    boost = {"a": 1, "b": 1.5, "c": 1.5, "d": 1, "e": 1}
    al = gs.allocate(sizes, 100, boost, floor=2, take_all={"d"})
    assert sum(al.values()) == 100
    assert al["d"] == 5 and al["e"] == 1 and all(al[h] <= sizes[h] for h in sizes)
    assert al["b"] / 200 > al["a"] / 300                        # unsure strata get a larger share
    assert gs.allocate(sizes, 10_000, boost, 2, set()) == sizes


def test_draw_is_deterministic_weighted_and_spread_over_time():
    items = _items()
    s1, s2 = gs.draw(items, 120, seed=7, take_all_max=10), gs.draw(items, 120, seed=7, take_all_max=10)
    assert [x["gid"] for x in s1] == [x["gid"] for x in s2] and len(s1) == 120
    assert len({x["item_id"] for x in s1}) == 120
    assert sum(x["silver_label"] == "account_sale" for x in s1) == 5            # rare label taken whole
    assert math.isclose(sum(x["weight"] for x in s1), len(items))              # weights add up to the population
    big = [x for x in s1 if x["stratum"] == "c1|unrelated|True"]
    assert len({x["month"] for x in big}) >= min(12, len(big))                  # systematic draw over months
    assert [x["gid"] for x in gs.draw(items, 120, seed=8, take_all_max=10)] != [x["gid"] for x in s1]


def test_tasks_show_no_model_label_or_channel():
    sample = gs.draw(_items(), 50, seed=1, take_all_max=10)
    t = gs.annotator_tasks(sample, seed=1)
    for tasks in t.values():
        for task in tasks:
            assert set(task) == {"data"} and set(task["data"]) == {"item_id", "text", "ocr_text"}
    ids = {a: [x["data"]["item_id"] for x in t[a]] for a in t}
    assert set(ids["A"]) == set(ids["B"]) and ids["A"] != ids["B"]


def test_label_config_and_instructions_follow_guideline():
    cfg = gs.label_config()
    doc = xml.dom.minidom.parseString(cfg)
    choices = [c.getAttribute("value") for c in doc.getElementsByTagName("Choice")]
    assert set(choices) == set(GUIDELINE_CLASSES) | {"sure", "borderline"}
    assert (Path(gs.__file__).parent / "gold_label_config.xml").read_text() == cfg
    rows, rules = gs.guideline_parts()
    assert len(rows) == 7 and len(rules) == 6
    html = gs.instructions_html()
    assert all(f"<code>{c}</code>" in html for c in GUIDELINE_CLASSES)


def _export(labels: dict, cancelled=()):
    return [{"id": k, "data": {"item_id": i, "text": "t", "ocr_text": ""},
             "annotations": [{"completed_by": 1, "was_cancelled": i in cancelled, "result": [
                 {"from_name": "label", "to_name": "text", "type": "choices", "value": {"choices": [lab]}},
                 {"from_name": "sure", "to_name": "text", "type": "choices", "value": {"choices": ["sure"]}}]}]}
            for k, (i, lab) in enumerate(labels.items())]


def test_gold_agreement_and_adjudication_sheet(tmp_path):
    sklearn = pytest.importorskip("sklearn.metrics")
    ids = [f"hg1-{i:04d}" for i in range(1, 11)]
    a = dict(zip(ids, ["payout_mule"] * 4 + ["unrelated"] * 4 + ["usdt_p2p"] * 2))
    b = dict(a, **{ids[0]: "account_sale", ids[4]: "task_job_scam"})
    (tmp_path / "tasks_A.json").write_text(json.dumps([{"data": {"item_id": i, "text": f"x{i}", "ocr_text": ""}}
                                                       for i in ids]))
    (tmp_path / "a.json").write_text(json.dumps(_export(a)))
    (tmp_path / "b.json").write_text(json.dumps(_export(b, cancelled={ids[9]})))
    res = tmp_path / "results"
    agreement_main(["--gold-sample", str(tmp_path), "--a", str(tmp_path / "a.json"), "--b", str(tmp_path / "b.json"),
                    "--results-dir", str(res), "--n-boot", "200"])
    s = list(csv.DictReader(open(res / "human_gold_agreement.csv")))[0]
    both = ids[:9]
    assert int(s["n_both"]) == 9 and int(s["n_disagree"]) == 2 and int(s["n_fraud_disagree"]) == 1
    assert math.isclose(float(s["kappa_7class"]), sklearn.cohen_kappa_score([a[i] for i in both], [b[i] for i in both]),
                        abs_tol=1e-6)
    assert float(s["kappa_7class_lo"]) <= float(s["kappa_7class"]) <= float(s["kappa_7class_hi"])
    sheet = list(csv.DictReader(open(tmp_path / "adjudication.csv", encoding="utf-8-sig")))
    assert [r["item_id"] for r in sheet] == [ids[4], ids[0], ids[9]]          # fraud-vs-not split first
    assert sheet[2]["issue"] == "only A labelled" and "silver_label" not in sheet[0]
    conf = list(csv.DictReader(open(res / "human_gold_confusion.csv")))
    assert sum(int(v) for r in conf for k, v in r.items() if k in GUIDELINE_CLASSES) == 9

    # filled-in adjudication is never overwritten; finalize uses it
    sheet[0]["adjudicated_label"] = "unrelated"
    sheet[1]["adjudicated_label"] = "account_sale"
    sheet[2]["adjudicated_label"] = "usdt_p2p"
    with open(tmp_path / "adjudication.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(sheet[0]))
        w.writeheader()
        w.writerows(sheet)
    agreement_main(["--gold-sample", str(tmp_path), "--a", str(tmp_path / "a.json"), "--b", str(tmp_path / "b.json"),
                    "--results-dir", str(res), "--n-boot", "50"])
    assert (tmp_path / "adjudication.new.csv").exists()
    manifest = [{"item_id": i, "gid": k, "post_ids": [f"p{k}a", f"p{k}b"], "weight": 2.0} for k, i in enumerate(ids)]
    rows = [json.loads(line) for line in open(tmp_path / "annotations.jsonl")]
    adj = {r["item_id"]: r["adjudicated_label"] for r in sheet}
    items, posts, open_ = gs.finalize(manifest, rows, adj)
    assert not open_ and len(items) == 10 and len(posts) == 20
    got = {it["item_id"]: (it["label"], it["source"]) for it in items}
    assert got[ids[4]] == ("unrelated", "adjudicated") and got[ids[1]] == ("payout_mule", "agreed")
    _, _, open_ = gs.finalize(manifest, rows, {})
    assert sorted(open_) == sorted([ids[0], ids[4], ids[9]])


def test_report_handles_no_overlap():
    rep = gold_sample_report([], [], {"hg1-0001": {"text": "t", "ocr_text": ""}}, n_boot=10)
    assert rep["summary"]["n_both"] == 0 and rep["sheet"] == []


def test_build_items_skips_empty_and_picks_primary_channel():
    groups = [{"gid": 0, "post_ids": ["tg:a:1", "tg:b:2", "tg:b:3"]}, {"gid": 1, "post_ids": ["tg:a:4"]}]
    posts = {"tg:a:1": {"post_id": "tg:a:1", "channel": "a", "date": "2026-03-02T00:00:00", "text": "hi", "ocr_text": ""},
             "tg:b:2": {"post_id": "tg:b:2", "channel": "b", "date": "2026-01-05T00:00:00", "text": "hi", "ocr_text": ""},
             "tg:b:3": {"post_id": "tg:b:3", "channel": "b", "date": "2026-02-05T00:00:00", "text": "hi", "ocr_text": ""},
             "tg:a:4": {"post_id": "tg:a:4", "channel": "a", "date": "2026-02-05T00:00:00", "text": " ", "ocr_text": ""}}
    silver = {0: {"label": "unrelated", "sure": True}, 1: {"label": "unrelated", "sure": True}}
    items = gs.build_items(groups, silver, posts)
    assert len(items) == 1 and items[0]["primary_channel"] == "b" and items[0]["month"] == "2026-01"
    assert Counter(items[0]["channels"]) == Counter(["a", "b"])
