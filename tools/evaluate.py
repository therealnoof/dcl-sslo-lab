"""
evaluate.py - score the engine against the generated corpus (ground truth in
manifest.csv). Run this BEFORE the demo, and after any policy/threshold change.

    python tools/evaluate.py --corpus corpus                # full engine
    python tools/evaluate.py --corpus corpus --no-semantic  # markings + OCR only

It prints one line per document and a summary: label accuracy, action
accuracy, and how many spillage cases the semantic layer caught. It also prints
the content scores so you can pick spillage_threshold for config.yaml.
"""

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # import dcl from repo root
from dcl.engine import Engine  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="corpus")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--no-semantic", action="store_true")
    args = ap.parse_args()

    cfg = yaml.safe_load(open(args.config))
    content = None
    if cfg["semantic"]["enabled"] and not args.no_semantic:
        from dcl.semantic import ContentClassifier
        content = ContentClassifier(cfg["semantic"]["examples_dir"], cfg["semantic"]["model"])
    engine = Engine(cfg, content)

    corpus = Path(args.corpus)
    rows = list(csv.DictReader(open(corpus / "manifest.csv")))
    stats = Counter()
    spill_scores = {"spill": [], "clean": []}

    print(f"{'file':32} {'expected':13} {'got':13} {'action':7} {'top content':22} flags")
    for row in rows:
        data = (corpus / row["file"]).read_bytes()
        r = engine.analyze_file(row["file"], data)

        level_ok = r["level"] == row["expect_level"]
        action_ok = r["action"] == row["expect_action"]
        stats["level_ok"] += level_ok
        stats["action_ok"] += action_ok
        stats["total"] += 1
        if row["expect_flag"]:
            stats["flag_cases"] += 1
            stats["flag_hit"] += row["expect_flag"] in r["flags"]

        # Collect the highest sensitive-category score per doc for threshold tuning.
        sens = max([r["content_scores"].get(c, 0) for c in cfg["policy"]["sensitive_categories"]] or [0])
        if row["profile"] == "unmarked_sensitive":
            spill_scores["spill"].append(sens)
        elif row["profile"] in ("unmarked_general", "unclassified", "cui_privacy"):
            spill_scores["clean"].append(sens)

        mark = "" if level_ok and action_ok else "  <-- MISMATCH"
        top = f"{r['content_top']} {r['content_score']:.2f}" if r["content_top"] else "-"
        print(f"{row['file']:32} {row['expect_level']:13} {r['level']:13} {r['action']:7} {top:22} "
              f"{','.join(r['flags'])}{mark}")

    t = stats["total"]
    print(f"\nLabel accuracy : {stats['level_ok']}/{t}")
    print(f"Action accuracy: {stats['action_ok']}/{t}")
    if stats["flag_cases"]:
        print(f"Expected flags raised: {stats['flag_hit']}/{stats['flag_cases']}")
    if content:
        s, c = spill_scores["spill"], spill_scores["clean"]
        print(f"\nSensitive-content score  spillage docs: min {min(s):.2f} avg {sum(s)/len(s):.2f}")
        print(f"                         clean docs   : max {max(c):.2f} avg {sum(c)/len(c):.2f}")
        print("Set policy.spillage_threshold between the clean max and the spillage min.")


if __name__ == "__main__":
    main()
