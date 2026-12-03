"""
markings.py - find classification and CUI markings in document text.

Why this comes first: in a labeled document, the MARKINGS are the label.
A banner line like "SECRET//NOFORN" or a portion mark like "(TS//SI)" is an
explicit, deterministic signal. We read those with regular expressions
(text patterns) - no AI needed, no guessing.

The semantic classifier (semantic.py) is a second opinion on the CONTENT,
used to catch documents that are unmarked or marked too low.

Marking formats handled (per ISOO / 32 CFR 2001 and the CUI Registry style):
  Banner lines   : TOP SECRET//SI//NOFORN, SECRET//NOFORN, CONFIDENTIAL,
                   UNCLASSIFIED, CUI, CUI//SP-EXPT, UNCLASSIFIED//FOUO (legacy)
  Portion marks  : (TS//SI//NF) (S//NF) (C) (U) (CUI) (U//FOUO) at line start
  Authority block: "Classified By:", "Derived From:", "Declassify On:"
  CUI block      : "Controlled By:", "CUI Category:"
"""

import re
from dataclasses import dataclass, field

# Numeric order so we can find "the highest" level in a document.
LEVELS = {
    "UNCLASSIFIED": 0,
    "CUI": 1,
    "CONFIDENTIAL": 2,
    "SECRET": 3,
    "TOP SECRET": 4,
}
LEVEL_NAMES = {v: k for k, v in LEVELS.items()}

# Portion-mark abbreviations -> full level name
PORTION_LEVELS = {"TS": "TOP SECRET", "S": "SECRET", "C": "CONFIDENTIAL", "U": "UNCLASSIFIED", "CUI": "CUI"}

# A banner is a WHOLE LINE that is only a marking, in UPPERCASE.
# Requiring uppercase + whole line avoids false hits on prose like
# "the secret to good coffee" or "trade secret".
BANNER_RE = re.compile(
    r"^(?:CLASSIFICATION:\s*)?"
    r"(TOP SECRET|SECRET|CONFIDENTIAL|UNCLASSIFIED|CUI|CONTROLLED UNCLASSIFIED INFORMATION)"
    r"((?://[A-Z0-9][A-Z0-9 ,\-/]*)?)\s*$"
)

# A portion mark sits at the start of a paragraph: "(S//NF) The unit..."
# The negative lookahead skips copyright notices like "(C) 2024 Acme".
PORTION_RE = re.compile(
    r"^\s*\((TS|S|C|U|CUI)((?://[A-Z0-9\-/ ]+)?)\)\s+(?!\d{4}\b|[Cc]opyright)"
)

# Classification Authority Block and CUI designation indicator lines.
CAB_RE = re.compile(r"^\s*(Classified By|Derived From|Declassify On)\s*:", re.IGNORECASE)
CUI_BLOCK_RE = re.compile(r"^\s*(Controlled By|CUI Category|Limited Dissemination Control|POC)\s*:", re.IGNORECASE)

# Caveat tokens we report (dissemination controls, SCI control systems).
SCI_TOKENS = {"SI", "TK", "HCS", "SCI", "G", "SI-G"}
LEGACY_CUI_TOKENS = {"FOUO", "FOR OFFICIAL USE ONLY", "SBU", "LES"}


@dataclass
class MarkingResult:
    """Everything the parser found, in one object."""

    level: int | None = None          # highest level found (None = no markings at all)
    label: str = "UNMARKED"           # human-readable label, e.g. "SECRET//NOFORN"
    caveats: list = field(default_factory=list)   # e.g. ["NOFORN", "SI"]
    banners: list = field(default_factory=list)   # banner lines seen
    portions: list = field(default_factory=list)  # portion marks seen
    has_authority_block: bool = False
    has_cui_block: bool = False
    issues: list = field(default_factory=list)    # marking problems worth flagging

    @property
    def level_name(self):
        return "UNMARKED" if self.level is None else LEVEL_NAMES[self.level]


def _split_caveats(tail):
    """'//SI//NOFORN' -> ['SI', 'NOFORN']"""
    return [t.strip() for t in tail.split("//") if t.strip()]


def _level_for(name, caveats):
    """Level number for a marking, treating legacy U//FOUO as CUI-equivalent."""
    if name == "CONTROLLED UNCLASSIFIED INFORMATION":
        name = "CUI"
    level = LEVELS[name]
    if level == 0 and any(c in LEGACY_CUI_TOKENS for c in caveats):
        level = LEVELS["CUI"]
    return level


def parse(text):
    """Scan document text line by line and return a MarkingResult."""
    result = MarkingResult()
    banner_levels, portion_levels = [], []
    best_banner = None  # (level, line text) of the highest banner

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue

        m = BANNER_RE.match(line)
        if m:
            caveats = _split_caveats(m.group(2))
            level = _level_for(m.group(1), caveats)
            banner_levels.append(level)
            result.banners.append(line)
            result.caveats.extend(caveats)
            if best_banner is None or level > best_banner[0]:
                best_banner = (level, line)
            continue

        m = PORTION_RE.match(line)
        if m:
            caveats = _split_caveats(m.group(2))
            level = _level_for(PORTION_LEVELS[m.group(1)], caveats)
            portion_levels.append(level)
            result.portions.append(f"({m.group(1)}{m.group(2)})")
            result.caveats.extend(caveats)

        if CAB_RE.match(line):
            result.has_authority_block = True
        if CUI_BLOCK_RE.match(line):
            result.has_cui_block = True

    # De-duplicate caveats but keep their first-seen order.
    result.caveats = list(dict.fromkeys(result.caveats))
    if any(c in SCI_TOKENS for c in result.caveats) and "SCI" not in result.caveats:
        result.caveats.append("SCI")

    all_levels = banner_levels + portion_levels
    if not all_levels:
        # No banner and no portion marks. A CUI block alone still implies CUI.
        if result.has_cui_block:
            result.level, result.label = LEVELS["CUI"], "CUI"
            result.issues.append("cui_block_without_banner")
        return result

    result.level = max(all_levels)  # the document is as high as its highest part
    result.label = best_banner[1] if best_banner else LEVEL_NAMES[result.level]

    # --- Marking problems that matter for spillage ---
    if banner_levels and portion_levels and max(portion_levels) > max(banner_levels):
        # e.g. banner says UNCLASSIFIED but a paragraph is marked (S//NF)
        result.issues.append("portion_exceeds_banner")
        result.label = f"{LEVEL_NAMES[result.level]} (banner says {best_banner[1]})"
    if portion_levels and not banner_levels:
        result.issues.append("missing_banner")
    if result.level >= LEVELS["CONFIDENTIAL"] and not result.has_authority_block:
        result.issues.append("missing_classification_authority_block")

    return result
