"""
engine.py - glue: extract text -> read markings -> score content -> decide.

One call, analyze_request(), handles a whole HTTP request (which may carry
several files) and returns one verdict plus a record per file for the logs.
"""

import hashlib
import time
import uuid

from . import extract, markings
from .markings import LEVELS


class Engine:
    def __init__(self, config, content_classifier=None):
        self.cfg = config
        self.content = content_classifier  # may be None (semantic layer off)
        p = config["policy"]
        self.block_level = LEVELS[p["block_at_or_above"]]
        self.sensitive_categories = set(p.get("sensitive_categories", []))
        # Spillage is only checked on documents marked at or below this level.
        # CUI documents are already controlled, so by default only UNMARKED and
        # UNCLASSIFIED documents are checked.
        self.spill_max_level = LEVELS[p.get("spillage_max_level", "UNCLASSIFIED")]
        # Relative rule: a sensitive category must be the TOP category and beat
        # the "general" category by this margin. Small embedding models give
        # bunched-up absolute scores, but the ranking between categories is
        # reliable, so we compare categories instead of using one fixed cutoff.
        self.spill_margin = float(p.get("spillage_margin", 0.0))
        self.privacy_margin = float(p.get("privacy_margin", 0.0))

    # ------------------------------------------------------------------ #
    def analyze_file(self, filename, data):
        """Classify one file and return a dict describing it."""
        t0 = time.perf_counter()
        ex = extract.extract_text(filename, data, ocr=self.cfg.get("ocr", True))
        t1 = time.perf_counter()
        mk = markings.parse(ex.text)

        content = {"scores": {}, "top": None, "top_score": 0.0}
        if self.content and ex.text.strip():
            content = self.content.score(ex.text)
        t2 = time.perf_counter()

        flags = list(mk.issues)
        if ex.error:
            flags.append("extraction_failed")
        elif not ex.text.strip():
            flags.append("no_text_found")

        # Spillage check: content looks sensitive but the marking is low or absent.
        scores = content["scores"]
        general = scores.get("general", 0.0)
        margin = self.sensitive_margin(scores)
        eligible = mk.level is None or mk.level <= self.spill_max_level
        if eligible and content["top"] in self.sensitive_categories and margin >= self.spill_margin:
            flags.append("possible_spillage")
        if eligible and content["top"] == "privacy" and \
                scores.get("privacy", 0.0) - general >= self.privacy_margin:
            flags.append("suggest_cui_privacy")

        action, reason = self._decide(mk, flags)
        return {
            "filename": filename,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "extraction": ex.method,
            "extraction_error": ex.error,
            "label": mk.label,
            "level": mk.level_name,
            "caveats": mk.caveats,
            "banners": mk.banners[:4],
            "portion_marks": sorted(set(mk.portions)),
            "authority_block": mk.has_authority_block,
            "content_top": content["top"],
            "content_score": content["top_score"],
            "content_scores": content["scores"],
            "sensitive_margin": self.sensitive_margin(content["scores"]),
            "flags": flags,
            "action": action,
            "reason": reason,
            "extract_ms": round((t1 - t0) * 1000, 1),   # text extraction / OCR time
            "content_ms": round((t2 - t1) * 1000, 1),   # markings + content model time
        }

    def sensitive_margin(self, scores):
        """Best sensitive-category score minus the 'general' score.
        Positive = the content looks more sensitive than routine."""
        sens = [s for c, s in scores.items() if c in self.sensitive_categories]
        if not sens:
            return 0.0
        return round(max(sens) - scores.get("general", 0.0), 4)

    def _decide(self, mk, flags):
        """Policy: turn findings into allow / block (see config.yaml)."""
        p = self.cfg["policy"]
        if mk.level is not None and mk.level >= self.block_level:
            return "block", f"marked {mk.level_name} (>= {p['block_at_or_above']})"
        if "possible_spillage" in flags and p.get("spillage_action") == "block":
            return "block", "content looks sensitive but marking is low or missing"
        if "extraction_failed" in flags and p.get("unreadable_action") == "block":
            return "block", "could not read file (fail closed)"
        return "allow", "below block threshold"

    # ------------------------------------------------------------------ #
    def analyze_request(self, body, content_type, url_path="", content_encoding="", meta=None):
        """Classify every file in one HTTP request. Overall verdict = block if
        ANY file is blocked."""
        start = time.perf_counter()
        meta = meta or {}
        files = extract.split_body(body, content_type, url_path, content_encoding)
        results = [self.analyze_file(name, data) for name, data, _ in files]

        blocked = [r for r in results if r["action"] == "block"]
        highest = max((r for r in results), key=lambda r: LEVELS.get(r["level"], -1), default=None)
        return {
            "request_id": uuid.uuid4().hex[:12],
            "verdict": "block" if blocked else "allow",
            "highest_label": highest["label"] if highest else "NO FILES",
            "files": results,
            "latency_ms": round((time.perf_counter() - start) * 1000, 1),
            **meta,
        }
