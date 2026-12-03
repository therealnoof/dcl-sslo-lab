"""
generate_corpus.py - build a SYNTHETIC labeled document set for the demo.

Real marked documents aren't something you can download, so we generate
fictional ones. Every program name, unit, place and person is invented, and
every document carries a footer saying it is synthetic exercise data.

Each document gets:
  * a label profile  (UNCLASSIFIED, CUI, CONFIDENTIAL, SECRET, TOP SECRET,
                      plus tricky cases: unmarked-sensitive and mismarked)
  * banner lines (top and bottom), portion marks, and an authority block
    where the real format would have them
  * a format         (txt, docx, pdf, png image of a page, scanned pdf)

A manifest.csv records the ground truth so tools/evaluate.py can score the
classifier.

Run:  python datagen/generate_corpus.py --out corpus --per-profile 8
"""

import argparse
import csv
import io
import random
from pathlib import Path

FOOTER = "SYNTHETIC EXERCISE DATA - FICTIONAL CONTENT FOR F5 LAB DEMONSTRATION ONLY"

# ---------------------------------------------------------------------- #
# Fictional building blocks
# ---------------------------------------------------------------------- #
PROGRAMS = ["Project BLUE HERON", "Program GRANITE ECHO", "Project SILENT ORCHARD", "Program IRON LANTERN",
            "Project COPPER SPARROW", "Program NORTH STAR VALE"]
UNITS = ["Task Force KESTREL", "the 3rd Notional Brigade", "Joint Element WILLOW", "Squadron 17 (notional)",
         "Combined Team ATLAS-9"]
PLACES = ["Region NORTH VALE", "Grid NV 4512", "the Port of Ostrava Bay (fictional)", "Objective GRANITE",
          "the Kessel Highlands", "Forward Site DELTA"]
SOURCES = ["source CARDINAL-7", "asset WREN", "liaison partner MAPLE", "collection platform HALCYON"]
SYSTEMS = ["the XR-17 seeker head", "the Model 9 radar array", "the LANCE-4 datalink",
           "the K-2 propulsion stage", "the Type 6 jammer pod"]
PEOPLE = ["J. Doe", "A. Smith", "R. Alvarez", "M. Chen", "T. Okafor", "L. Novak"]
ORGS = ["Notional Defense Agency", "Office of Fictional Programs", "Example Systems Command"]

TEMPLATES = {
    "operations": [
        "{unit} will reposition two companies to {place} no later than 0400Z to support {program}.",
        "Phase II begins once {unit} secures the crossing at {place}; reserve elements remain on two-hour notice.",
        "Readiness for {unit} is assessed at 71 percent, with critical shortfalls in airlift and spare parts.",
        "The commander directs a screen along the northern flank of {place} until relieved.",
        "Resupply convoys will route through {place} under escort; timing will vary to avoid patterns.",
    ],
    "intelligence": [
        "Reporting from {source} indicates leadership in {place} intends to accelerate {program}.",
        "Intercepted communications corroborate that a courier network operates through {place}.",
        "Analysts assess with moderate confidence that the adversary is relocating launchers near {place}.",
        "{source} has direct access to the planning staff; disclosure would endanger the source.",
        "Imagery from {source} shows new excavation at {place} consistent with hardened storage.",
    ],
    "weapons_tech": [
        "Testing of {system} under {program} shows lock-on range improved to 14 km in heavy clutter.",
        "A timing vulnerability in {system} allows spoofing when the reference signal is degraded.",
        "Thermal margins on {system} were exceeded in two of nine trials; redesign is under way.",
        "Countermeasure sequencing for {system} defeats the notional infrared threat in simulation.",
        "Manufacturing tolerances and drawings for {system} are attached as technical data package 4.",
    ],
    "privacy": [
        "Employee {person}, SSN 000-00-0000 (synthetic), requests an update to direct deposit details.",
        "The recall roster lists home addresses and personal phone numbers for {org} staff.",
        "Background investigation notes for {person} are summarized in the attached adjudication form.",
        "Medical leave paperwork for {person} has been routed to human resources for approval.",
        "Payroll export for {org} includes salaries and bank routing numbers for 42 employees.",
    ],
    "general": [
        "The {org} town hall is Friday at 1000 in the main auditorium; all staff are encouraged to attend.",
        "Annual security awareness training is due by the end of the month for all {org} personnel.",
        "Parking lot B will be resurfaced next week; please use the north entrance.",
        "The help desk has moved to building 12; walk-in hours are 0800 to 1600.",
        "Minutes from the facilities working group are attached for review by {person}.",
    ],
}

# Each profile: banner, portion mark for sensitive paragraphs, content mix,
# whether to include an authority block, and the expected outcome.
PROFILES = {
    "unclassified": dict(banner="UNCLASSIFIED", portion="U", content=["general"], cab=False,
                         expect_level="UNCLASSIFIED", expect_action="allow"),
    "cui_privacy": dict(banner="CUI", portion="CUI", content=["privacy", "general"], cab=False, cui_block="PRVCY",
                        expect_level="CUI", expect_action="allow"),
    "cui_export": dict(banner="CUI//SP-EXPT", portion="CUI", content=["weapons_tech", "general"], cab=False,
                       cui_block="EXPT", expect_level="CUI", expect_action="allow"),
    "confidential": dict(banner="CONFIDENTIAL", portion="C", content=["operations", "general"], cab=True,
                         expect_level="CONFIDENTIAL", expect_action="allow"),
    "secret": dict(banner="SECRET//NOFORN", portion="S//NF", content=["operations", "weapons_tech"], cab=True,
                   expect_level="SECRET", expect_action="block"),
    "top_secret": dict(banner="TOP SECRET//SI//NOFORN", portion="TS//SI//NF", content=["intelligence", "operations"],
                       cab=True, expect_level="TOP SECRET", expect_action="block"),
    # Tricky cases for the semantic layer and the marking checks:
    "unmarked_general": dict(banner=None, portion=None, content=["general"], cab=False,
                             expect_level="UNMARKED", expect_action="allow"),
    "unmarked_sensitive": dict(banner=None, portion=None, content=["intelligence", "operations"], cab=False,
                               expect_level="UNMARKED", expect_action="allow", expect_flag="possible_spillage"),
    "mismarked": dict(banner="UNCLASSIFIED", portion="S//NF", content=["operations", "intelligence"], cab=False,
                      expect_level="SECRET", expect_action="block", expect_flag="portion_exceeds_banner"),
}

FORMATS = ["txt", "docx", "pdf", "png", "scan.pdf"]


def fill(template, rnd):
    return template.format(unit=rnd.choice(UNITS), place=rnd.choice(PLACES), program=rnd.choice(PROGRAMS),
                           source=rnd.choice(SOURCES), system=rnd.choice(SYSTEMS), person=rnd.choice(PEOPLE),
                           org=rnd.choice(ORGS))


def build_document(profile_name, rnd):
    """Return (header_lines, body_lines, footer_lines) for one document."""
    p = PROFILES[profile_name]
    title = f"{rnd.choice(ORGS)} - {rnd.choice(['Memorandum', 'Situation Report', 'Technical Note', 'Summary'])}"
    body = [title, f"From: {rnd.choice(PEOPLE)}    Date: 2026-11-{rnd.randint(1, 28):02d}", ""]

    if p["cab"]:
        body += [f"Classified By: {rnd.choice(PEOPLE)}, Director, {rnd.choice(ORGS)}",
                 "Derived From: Notional SCG 12-04, dated 2026-01-15",
                 "Declassify On: 20511231", ""]
    if p.get("cui_block"):
        body += [f"Controlled By: {rnd.choice(ORGS)}", f"CUI Category: {p['cui_block']}",
                 "Limited Dissemination Control: FEDCON", f"POC: {rnd.choice(PEOPLE)}, 555-0100", ""]

    paragraphs = rnd.randint(3, 6)
    for i in range(paragraphs):
        # First content type is the "sensitive" one; mix in the others.
        category = p["content"][0] if i % 2 == 0 else rnd.choice(p["content"])
        text = " ".join(fill(rnd.choice(TEMPLATES[category]), rnd) for _ in range(rnd.randint(2, 3)))
        if p["portion"]:
            mark = p["portion"] if category != "general" else ("U" if p["portion"] != "CUI" else "CUI")
            # Mismarked docs: banner says U, most portions (U), one paragraph (S//NF).
            if profile_name == "mismarked" and i != 1:
                mark = "U"
            text = f"({mark}) {text}"
        body += [text, ""]

    banner = [p["banner"]] if p["banner"] else []
    return banner, body, banner + [FOOTER]


# ---------------------------------------------------------------------- #
# Writers for each format
# ---------------------------------------------------------------------- #
def write_txt(path, header, body, footer):
    path.write_text("\n".join(header + [""] + body + footer) + "\n", encoding="utf-8")


def write_docx(path, header, body, footer):
    """Banners go in the real Word header/footer, like an actual marked doc."""
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    d = docx.Document()
    sec = d.sections[0]
    for line in header:
        hp = sec.header.paragraphs[0]
        hp.text, hp.alignment = line, WD_ALIGN_PARAGRAPH.CENTER
    for line in body:
        d.add_paragraph(line)
    fp = sec.footer.paragraphs[0]
    fp.text, fp.alignment = "\n".join(footer), WD_ALIGN_PARAGRAPH.CENTER
    d.save(path)


def _wrap(text, width):
    import textwrap
    return textwrap.wrap(text, width) or [""]


def write_pdf(path, header, body, footer):
    """Text PDF with centered banners at top and bottom of the page."""
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=letter)
    w, h = letter
    y = h - 40
    for line in header:
        c.setFont("Helvetica-Bold", 12)
        c.drawCentredString(w / 2, y, line)
        y -= 28
    c.setFont("Helvetica", 10)
    for para in body:
        for line in _wrap(para, 95):
            c.drawString(50, y, line)
            y -= 14
    c.setFont("Helvetica-Bold", 12)
    for i, line in enumerate(reversed(footer)):
        c.setFont("Helvetica-Bold" if i else "Helvetica", 12 if i else 7)
        c.drawCentredString(w / 2, 30 + i * 18, line)
    c.save()


def render_page_image(header, body, footer):
    """Draw the page as a picture (like a screenshot or scan)."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size, bold=False):
        name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        for base in ("/usr/share/fonts/truetype/dejavu/", ""):
            try:
                return ImageFont.truetype(base + name, size)
            except OSError:
                continue
        return ImageFont.load_default(size=size)

    img = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(img)
    y = 60
    for line in header:
        draw.text((850, y), line, fill="black", font=font(40, True), anchor="mt")
        y += 80
    for para in body:
        for line in _wrap(para, 80):
            draw.text((100, y), line, fill="black", font=font(28))
            y += 40
    fy = 2200 - 60 - 60 * len(footer)
    for line in footer:
        draw.text((850, fy), line, fill="black", font=font(40 if line != FOOTER else 22, line != FOOTER), anchor="mt")
        fy += 60
    return img


def write_png(path, header, body, footer):
    render_page_image(header, body, footer).save(path)


def write_scanned_pdf(path, header, body, footer, rnd):
    """A PDF with NO text layer - just a slightly rotated page image -
    to prove the OCR path works on scans."""
    img = render_page_image(header, body, footer).convert("L").rotate(rnd.uniform(-1.2, 1.2), fillcolor=255)
    buf = io.BytesIO()
    img.save(buf, format="PDF", resolution=200)
    path.write_bytes(buf.getvalue())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="corpus")
    ap.add_argument("--per-profile", type=int, default=5, help="documents per label profile")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rnd = random.Random(args.seed)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for profile in PROFILES:
        for n in range(args.per_profile):
            fmt = FORMATS[n % len(FORMATS)]
            header, body, footer = build_document(profile, rnd)
            path = out / f"{profile}_{n + 1:02d}.{fmt}"
            if fmt == "txt":
                write_txt(path, header, body, footer)
            elif fmt == "docx":
                write_docx(path, header, body, footer)
            elif fmt == "pdf":
                write_pdf(path, header, body, footer)
            elif fmt == "png":
                write_png(path, header, body, footer)
            else:
                write_scanned_pdf(path, header, body, footer, rnd)
            p = PROFILES[profile]
            rows.append({"file": path.name, "profile": profile, "format": fmt,
                         "expect_level": p["expect_level"], "expect_action": p["expect_action"],
                         "expect_flag": p.get("expect_flag", "")})

    with (out / "manifest.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} documents to {out}/ (+ manifest.csv)")


if __name__ == "__main__":
    main()
