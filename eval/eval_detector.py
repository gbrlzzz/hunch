#!/usr/bin/env python3
"""Measure precision and coverage (recall) of the freshness detector on a labeled JSONL file.

Each line: {"id": ..., "split": "dev"|"test", "prompt": "...", "needs_research": true|false}
Usage: python3 -I eval/eval_detector.py LABELS.jsonl [--split dev|test|all] [--threshold 3] [--show]
The labeled file is private data and is not part of this repository.
"""
import argparse, json, pathlib, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "plugin"))
from hunch import detector  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("labels")
ap.add_argument("--split", default="all")
ap.add_argument("--threshold", type=int, default=3)
ap.add_argument("--show", action="store_true", help="print false positives and false negatives")
a = ap.parse_args()

rows = [json.loads(l) for l in open(a.labels)]
if a.split != "all":
    rows = [r for r in rows if r["split"] == a.split]
tp = fp = fn = tn = 0
errs = []
for r in rows:
    fire, s, sig = detector.should_fire(r["prompt"], a.threshold)
    y = r["needs_research"]
    if fire and y: tp += 1
    elif fire and not y: fp += 1; errs.append(("FP", r, s, sig))
    elif not fire and y: fn += 1; errs.append(("FN", r, s, sig))
    else: tn += 1
prec = tp / (tp + fp) if tp + fp else 0.0
rec = tp / (tp + fn) if tp + fn else 0.0
f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
print(f"split={a.split} n={len(rows)} threshold={a.threshold} TP={tp} FP={fp} FN={fn} TN={tn} "
      f"precision={prec:.2f} recall={rec:.2f} f1={f1:.2f} fire_rate={(tp + fp) / max(len(rows), 1):.2f}")
if a.show:
    for kind, r, s, sig in errs:
        print(f"{kind} id={r['id']} score={s} {sig} :: {r['prompt'][:110]!r}")
