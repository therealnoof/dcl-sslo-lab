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

        # Collect (best sensitive score - general score) for margin tuning.
        # Only documents the spillage check applies to: unmarked / UNCLASSIFIED.
        margin = r.get("sensitive_margin", 0.0)
        if row["profile"] == "unmarked_sensitive":
            spill_scores["spill"].append(margin)
        elif row["profile"] in ("unmarked_general", "unclassified"):
            spill_scores["clean"].append(margin)
        if row["profile"] in ("cui_export", "cui_privacy", "confidential") and "possible_spillage" in r["flags"]:
            stats["false_flags"] += 1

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
        spill_hits = sum(1 for m in s if m >= engine.spill_margin)
        clean_hits = sum(1 for m in c if m >= engine.spill_margin)
        print(f"\nSensitive-minus-general margin  spillage docs: min {min(s):+.3f} avg {sum(s)/len(s):+.3f}")
        print(f"                                clean docs   : max {max(c):+.3f} avg {sum(c)/len(c):+.3f}")
        print(f"At spillage_margin={engine.spill_margin:+.3f}: caught {spill_hits}/{len(s)} spillage docs, "
              f"false alarms on {clean_hits}/{len(c)} clean docs, "
              f"{stats['false_flags']} spillage flags on CUI/CONFIDENTIAL docs (should be 0)")
        if min(s) > max(c):
            print(f"Clean separation. A safe spillage_margin is about {(min(s) + max(c)) / 2:+.3f} "
                  "(halfway between the clean max and the spillage min).")
        else:
            print("Ranges overlap: add seed sentences to examples/ for the categories that are confused, then re-run.")


if __name__ == "__main__":
    main()
