#!/usr/bin/env python3
"""
ats_check.py - Check that a rendered CV PDF reads correctly for an ATS parser.

Most applicant tracking systems read a PDF's text in content-stream order
(the order the text was written into the file), not in visual order. A CV
can look perfect and still parse as garbage: bullets detached from their
jobs, empty section headings, unreadable fonts. This script extracts the text
the way those parsers do and checks it against the source cv.json.

Usage:
  python3 ats_check.py cv-{slug}.pdf --cv cv-{slug}.json
  python3 ats_check.py cv-{slug}.pdf              # font/text-layer checks only

Checks:
  FAIL  type3-fonts     Type 3 fonts (glyphs drawn as procedures; some ATS can't read them)
  FAIL  cid-fonts       Type0/CID fonts (some ATS reject them as 'non-standard font')
  FAIL  text-layer      little or no extractable text (image-only / outlined text)
  FAIL  role-order      a role's bullets don't sit between its header and the next role's
  FAIL  section-order   a section heading isn't followed by its own content
  FAIL  text-fidelity   a cv.json string (date, "+972", "(B.Sc.)") doesn't extract
                        character for character - glyph alternates with no Unicode
  FAIL  columns         text laid out in side-by-side columns (layout-reading
                        parsers splice the sidebar into the job entries)
  WARN  date-format     a role date isn't 'Mon YYYY' / 'MM/YYYY' / 'YYYY' / 'Present'
  WARN  contact         a contact entry (email, phone, profile URL) isn't in the text
  WARN  split-hyphen    a hyphenated word breaks across lines ("sub- agents")
  INFO  tagged          whether the PDF carries a structure tree

Text extraction uses pypdf if installed, else poppler's `pdftotext -raw`.
Both read in content-stream order, like the parsers we care about.

Exit codes:
  0  no failures (warnings allowed)
  1  at least one FAIL
  2  no text extractor available (install pypdf: pip install pypdf)
  3  input file not found
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


# ---------------------------------------------------------------- extraction

def extract_text(pdf_path: Path):
    """Return (text, engine) in content-stream order, or (None, None)."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        return "\n".join(p.extract_text() or "" for p in reader.pages), "pypdf"
    except ImportError:
        pass
    if shutil.which("pdftotext"):
        out = subprocess.run(["pdftotext", "-raw", str(pdf_path), "-"],
                             capture_output=True, text=True, check=True)
        return out.stdout, "pdftotext -raw"
    return None, None


def font_subtypes(pdf_bytes: bytes, pdf_path: Path):
    """Set of font subtypes used. pypdf walks page resources; regex is the fallback."""
    subtypes = set()
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))

        def walk(resources, seen):
            if not resources or id(resources) in seen:
                return
            seen.add(id(resources))
            fonts = resources.get("/Font")
            if fonts:
                for ref in fonts.get_object().values():
                    subtypes.add(str(ref.get_object().get("/Subtype")))
            xobjs = resources.get("/XObject")
            if xobjs:
                for ref in xobjs.get_object().values():
                    xo = ref.get_object()
                    if xo.get("/Subtype") == "/Form":
                        walk(xo.get("/Resources"), seen)

        for page in reader.pages:
            res = page.get("/Resources")
            walk(res.get_object() if res else None, set())
    except ImportError:
        pass
    # Regex catches uncompressed font dicts even without pypdf.
    for m in re.finditer(rb"/Subtype\s*/(Type3|Type1|TrueType|Type0|CIDFontType[02])", pdf_bytes):
        subtypes.add("/" + m.group(1).decode())
    return subtypes


# ------------------------------------------------------------- normalization

def norm(s: str) -> str:
    """Lowercase, strip HTML tags, fold every non-alphanumeric run to one space.

    Makes cv.json strings comparable with extracted text: render.js rewrites
    dashes/quotes, line wraps insert newlines, and "sub-\\nagents" -> "sub agents".
    """
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = s.replace("&amp;", "&")
    return re.sub(r"[^0-9a-z]+", " ", s.lower()).strip()


def snippet(s: str, words: int = 6) -> str:
    return " ".join(norm(s).split()[:words])


# Mirror of render.js TYPO_REPLACEMENTS, so cv.json strings compare with what
# was actually rendered.
TYPO = [
    (r"[—–―‒]", " - "),
    (r"[−‒]", "-"),
    (r"[“”„‟″]", '"'),
    (r"[‘’‚‛′]", "'"),
    (r"…", "..."),
    (r"×", "x"),
    (r"[​‌‍⁠﻿]", ""),
]


def compact(s: str) -> str:
    """Strip tags and ALL whitespace but keep every other character.

    Unlike norm(), digits and punctuation survive, so a date, "+972" or
    "(B.Sc.)" that the PDF lost is caught. Line wraps don't matter.
    """
    import html
    s = re.sub(r"<[^>]+>", "", s or "")
    s = html.unescape(s)
    for pat, rep in TYPO:
        s = re.sub(pat, rep, s)
    return re.sub(r"\s+", "", s)


# -------------------------------------------------------------------- checks

class Report:
    def __init__(self):
        self.rows = []

    def add(self, level, check, detail):
        self.rows.append((level, check, detail))

    @property
    def fails(self):
        return sum(1 for r in self.rows if r[0] == "FAIL")

    @property
    def warns(self):
        return sum(1 for r in self.rows if r[0] == "WARN")

    def print(self):
        for level, check, detail in self.rows:
            print(f"{level:<5} {check:<14} {detail}")
        print(f"ATS check: {self.fails} fail, {self.warns} warn")


def check_roles(text_n: str, cv: dict, rep: Report):
    roles = cv.get("experience") or []
    if not roles:
        return
    # Headers in order. A sequential find copes with repeated titles
    # ("Full-Stack Developer" at two companies).
    heads, cursor = [], 0
    for r in roles:
        key = norm(r.get("title", ""))
        pos = text_n.find(key, cursor) if key else -1
        heads.append(pos)
        if pos >= 0:
            cursor = pos + len(key)
    for i, r in enumerate(roles):
        label = f'{r.get("title", "?")} @ {r.get("company", "?")}'
        if heads[i] < 0:
            rep.add("FAIL", "role-order", f"header not found in text: {label}")
            continue
        nxt = next((h for h in heads[i + 1:] if h >= 0), len(text_n))
        for b in (r.get("bullets") or [])[:1] + (r.get("bullets") or [])[-1:]:
            key = snippet(b)
            pos = text_n.find(key, heads[i])
            if pos < 0 or pos > nxt:
                where = "missing" if text_n.find(key) < 0 else "detached from its role"
                rep.add("FAIL", "role-order",
                        f'{label}: bullet "{key}..." is {where} '
                        "(text stream puts it outside this role)")
                break
    if not any(r[0] == "FAIL" and r[1] == "role-order" for r in rep.rows):
        rep.add("PASS", "role-order", f"{len(roles)} roles, bullets stay with their headers")


def check_sections(text_raw: str, text_n: str, cv: dict, rep: Report):
    # (heading as rendered, first item that must follow it closely)
    probes = []
    if cv.get("experience"):
        probes.append(("experience", cv["experience"][0].get("title", "")))
    if cv.get("education"):
        probes.append(("education", cv["education"][0].get("school", "")))
    if cv.get("skills"):
        probes.append(("skills", cv["skills"][0]))
    if cv.get("languages"):
        probes.append(("languages", cv["languages"][0].get("name", "")))
    if cv.get("certifications"):
        probes.append(("certifications", cv["certifications"][0].get("name", "")))
    bad = []
    for heading, item in probes:
        # Headings render on their own line; find that line, not the word inside a bullet.
        m = re.search(rf"(?im)^\s*[\w &]*\b{heading}\b[\w &]*\s*$", text_raw)
        key = snippet(item, 4)
        if not m or not key:
            continue
        h = text_n.find(norm(m.group(0)))
        pos = text_n.find(key, h)
        # The first item should be within a short run after its heading.
        if h < 0 or pos < 0 or pos - h > 250:
            bad.append(f'"{heading}" heading is not followed by its content ("{key}...")')
    for b in bad:
        rep.add("FAIL", "section-order", b)
    if probes and not bad:
        rep.add("PASS", "section-order", f"{len(probes)} section headings followed by their content")


def check_contact(text_n: str, cv: dict, rep: Report):
    missing = [c.get("name", "") for c in cv.get("contact") or []
               if norm(c.get("name", "")) and norm(c.get("name", "")) not in text_n]
    if missing:
        rep.add("WARN", "contact", "not in the text layer: " + ", ".join(missing))
    elif cv.get("contact"):
        rep.add("PASS", "contact", f'{len(cv["contact"])} entries present as text')


def expected_strings(cv: dict):
    """(label, text) pairs for every string the template renders, as it renders them."""
    out = []

    def add(label, s):
        if isinstance(s, str) and s.strip():
            out.append((label, s))

    for k in ("name", "headline", "summary"):
        add(k, cv.get(k))
    for c in cv.get("contact") or []:
        add("contact", c.get("name"))
    for r in cv.get("experience") or []:
        who = r.get("company", "?")
        add(f"{who} title", r.get("title"))
        if r.get("employmentType"):
            add(f"{who} type", f'({r["employmentType"]})')
        add(f"{who} company", r.get("company"))
        add(f"{who} location", r.get("location"))
        add(f"{who} dates", f'{r.get("startDate", "")} - {r.get("endDate", "")}')
        add(f"{who} tagline", r.get("tagline"))
        for b in r.get("bullets") or []:
            add(f"{who} bullet", b)
        for t in r.get("tech") or []:
            add(f"{who} tech", t)
    for p in cv.get("projects") or []:
        add("project", p.get("title"))
        add("project", p.get("description"))
        if p.get("startDate"):
            add("project date", p["startDate"] + (f' - {p["endDate"]}' if p.get("endDate") else ""))
    for e in cv.get("education") or []:
        for k in ("school", "location", "degree", "note"):
            add(f"education {k}", e.get(k))
        if e.get("endDate"):
            add("education date", (f'{e["startDate"]} - ' if e.get("startDate") else "") + e["endDate"])
    for s in cv.get("skills") or []:
        add("skill", s)
    for lang in cv.get("languages") or []:
        add("language", f'{lang.get("name", "")} ({lang["level"]})' if lang.get("level") else lang.get("name"))
    for c in cv.get("certifications") or []:
        for k in ("name", "issuer", "date"):
            add(f"certification {k}", c.get(k))
    for a in cv.get("awards") or []:
        for k in ("name", "issuer", "date"):
            add(f"award {k}", a.get(k))
    return out


def check_fidelity(text: str, cv: dict, rep: Report):
    """Every rendered string must come back out of the PDF character for character.

    Catches glyphs that render fine but extract as nothing: OpenType alternates
    (tabular figures, Inter's contextual punctuation), ligatures, icon fonts.
    """
    text_c, text_n = compact(text), norm(text)
    lost = []
    for label, s in expected_strings(cv):
        if compact(s) in text_c:
            continue
        if norm(s) and norm(s) in text_n:
            why = "punctuation lost"
        elif re.sub(r"\d", "", norm(s)).split() and \
                " ".join(re.sub(r"\d+", " ", norm(s)).split()) in " ".join(re.sub(r"\d+", " ", text_n).split()):
            why = "digits lost"
        else:
            why = "missing"
        lost.append(f'{label}: "{s[:60]}" ({why})')
    if lost:
        rep.add("FAIL", "text-fidelity",
                f"{len(lost)} string(s) don't extract as written. Usually OpenType glyph "
                "alternates (font-variant-numeric, contextual alternates) with no Unicode "
                "mapping - keep font-feature-settings off in the template.")
        for line in lost[:15]:
            rep.add("", "", "  " + line)
        if len(lost) > 15:
            rep.add("", "", f"  ... and {len(lost) - 15} more")
    else:
        rep.add("PASS", "text-fidelity", "every cv.json string extracts character for character")


def check_columns(pdf_path: Path, rep: Report):
    """Flag side-by-side text columns.

    Layout-aware parsers (and most online ATS checkers) read a page line by
    line across its full width, so a sidebar gets spliced into the job
    entries next to it ("Ben-Gurion University  Senior Full-Stack Developer").
    pypdf's layout mode reproduces that reading; a row whose text has a wide
    interior gap with real content on both sides is a two-column row.
    A right-aligned date after a title is short and doesn't count.
    """
    try:
        from pypdf import PdfReader
        pages = [p.extract_text(extraction_mode="layout") for p in PdfReader(str(pdf_path)).pages]
    except Exception:
        return
    rows = two_col = 0
    examples = []
    for page in pages:
        for line in page.splitlines():
            body = line.strip()
            if not body:
                continue
            rows += 1
            parts = [p for p in re.split(r" {6,}", body) if p.strip()]
            if len(parts) >= 2 and len(parts[0]) >= 12 and len(parts[1]) >= 24:
                two_col += 1
                if len(examples) < 3:
                    examples.append(f'"{parts[0][:30]} | {parts[1][:30]}"')
    if rows and two_col / rows > 0.15:
        rep.add("FAIL", "columns",
                f"{two_col}/{rows} text rows sit side by side with other content - a "
                "multi-column layout. Layout-reading parsers splice the columns together: "
                + "; ".join(examples))
    elif rows:
        rep.add("PASS", "columns", f"single-column reading ({two_col}/{rows} split rows)")


MONTH = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
DATE_RE = re.compile(rf"^({MONTH} \d{{4}}|\d{{2}}/\d{{4}}|\d{{4}})$")


def check_dates(cv: dict, rep: Report):
    """ATS date parsers want 'Mon YYYY', 'MM/YYYY' or 'YYYY', and 'Present' for current roles."""
    bad = []
    for r in cv.get("experience") or []:
        s, e = r.get("startDate", ""), r.get("endDate", "")
        if not DATE_RE.match(s):
            bad.append(f'{r.get("company", "?")} start "{s}"')
        if not (DATE_RE.match(e) or e == "Present"):
            bad.append(f'{r.get("company", "?")} end "{e}"')
    if bad:
        rep.add("WARN", "date-format", "use 'Mon YYYY' / 'Present': " + ", ".join(bad))
    elif cv.get("experience"):
        rep.add("PASS", "date-format", "all role dates parse as Mon YYYY / Present")


def main():
    ap = argparse.ArgumentParser(description="Check a CV PDF for ATS readability.")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--cv", type=Path, help="cv-{slug}.json the PDF was rendered from")
    ap.add_argument("--dump", action="store_true", help="print the extracted text and exit")
    args = ap.parse_args()

    if not args.pdf.exists():
        print(f"ERROR: not found: {args.pdf}", file=sys.stderr)
        sys.exit(3)
    pdf_bytes = args.pdf.read_bytes()
    text, engine = extract_text(args.pdf)
    if text is None:
        print("ERROR: no text extractor. Install one:  pip install pypdf", file=sys.stderr)
        sys.exit(2)
    if args.dump:
        print(text)
        return

    rep = Report()
    print(f"Extractor: {engine}")

    subtypes = font_subtypes(pdf_bytes, args.pdf)
    if "/Type3" in subtypes:
        rep.add("FAIL", "type3-fonts",
                "Type 3 fonts present - usually a variable web font. Use the static "
                "fonts bundled in fonts/ (render.js inlines them).")
    else:
        rep.add("PASS", "type3-fonts", "fonts: " + (", ".join(sorted(subtypes)) or "none found"))
    if "/Type0" in subtypes or "/CIDFontType2" in subtypes or "/CIDFontType0" in subtypes:
        rep.add("FAIL", "cid-fonts",
                "Type0/CID fonts (Chromium's embedding) - some ATS parsers reject the file as "
                "'non-standard font'. html_to_pdf.py rewrites the text in standard Helvetica "
                "when PyMuPDF is installed: pip install pymupdf, then re-render.")
    else:
        rep.add("PASS", "cid-fonts", "simple standard fonts only")

    check_columns(args.pdf, rep)

    text_n = norm(text)
    if len(text_n) < 200:
        rep.add("FAIL", "text-layer", f"only {len(text_n)} chars of text extracted")
    else:
        rep.add("PASS", "text-layer", f"{len(text_n)} chars extracted")

    if args.cv:
        cv = json.loads(args.cv.read_text(encoding="utf-8"))
        check_roles(text_n, cv, rep)
        check_sections(text, text_n, cv, rep)
        check_contact(text_n, cv, rep)
        check_fidelity(text, cv, rep)
        check_dates(cv, rep)

    splits = sorted(set(f"{a}-{b}" for a, b in re.findall(r"([A-Za-z]{2,})-[ \t]*\n[ \t]*([a-z]{2,})", text)))
    if splits:
        rep.add("WARN", "split-hyphen",
                "line breaks inside hyphenated words (may parse as two tokens): "
                + ", ".join(splits))

    tagged = b"/StructTreeRoot" in pdf_bytes
    rep.add("INFO", "tagged", "structure tree present" if tagged else "untagged PDF")

    rep.print()
    sys.exit(1 if rep.fails else 0)


if __name__ == "__main__":
    main()
