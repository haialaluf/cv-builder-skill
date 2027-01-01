#!/usr/bin/env python3
"""
html_to_pdf.py — Convert a rendered CV HTML to a PDF.

Strategy:
  - Use Playwright + Chromium (only headless engine that handles CSS Grid + @page reliably).
  - Try scale=1.0 first. If the result is >1 page, retry at progressively smaller
    scales (0.95, 0.90, 0.85, 0.80) until it fits or we hit the floor.
  - Floor at 0.80: below that, text is too small for a real CV. If 0.80 still
    doesn't fit, the content is genuinely a 2-page CV — output it as 2 pages.
  - Then rewrite the text layer in standard Helvetica (needs PyMuPDF) - see
    standardize_fonts() for why.

Usage:
  python3 html_to_pdf.py <input.html> <output.pdf>
  python3 html_to_pdf.py <input.html> <output.pdf> --pages 2   # force 2-page mode
  python3 html_to_pdf.py <input.html> <output.pdf> --scale 0.9 # force a scale

Exit codes:
  0  success
  2  missing dependency (Playwright not installed)
  3  input file not found
  4  conversion failed (Chromium error)
"""
import argparse
import os
import re
import shutil
import sys
from pathlib import Path

# Auto-scale ladder (high → low). 0.80 is the readability floor.
SCALE_LADDER = [1.0, 0.975, 0.95, 0.925, 0.90, 0.875, 0.85, 0.825, 0.80]


def import_playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except ImportError:
        print("ERROR: playwright is not installed.", file=sys.stderr)
        print("  Install:  pip install playwright && python3 -m playwright install chromium",
              file=sys.stderr)
        print("  Or use browser fallback: open the HTML and Cmd/Ctrl+P → Save as PDF",
              file=sys.stderr)
        sys.exit(2)


def count_pages(pdf_bytes: bytes) -> int:
    """Count pages in a PDF byte string. Uses /Count in the page tree, fallback to /Type /Page."""
    # Robust enough for our use; pypdf would also work but we want no extra deps.
    # /Count in the root /Pages object is the canonical answer.
    # Look for /Type /Pages ... /Count N
    m = re.search(rb"/Type\s*/Pages[^/]*/Count\s+(\d+)", pdf_bytes)
    if m:
        return int(m.group(1))
    # Fallback: count "/Type /Page" occurrences (the leaf page objects)
    return len(re.findall(rb"/Type\s*/Page[^s]", pdf_bytes))


def installed_browsers() -> list[str]:
    """Chromium-family browsers already on this machine, best candidate first."""
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
             Path.home() / "Library/Caches/ms-playwright",
             Path.home() / ".cache/ms-playwright",
             Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ms-playwright"]
    names = {"chrome", "chrome.exe", "headless_shell", "headless_shell.exe",
             "chrome-headless-shell", "chrome-headless-shell.exe",
             "Chromium", "Google Chrome for Testing"}
    found = []
    for root in roots:
        if not root or not Path(root).is_dir():
            continue
        builds = [(int(m.group(1)), d) for d in Path(root).iterdir()
                  if (m := re.fullmatch(r"chromium(?:_headless_shell)?-(\d+)", d.name))]
        for _, build in sorted(builds, key=lambda b: b[0], reverse=True):
            for pattern in ("*/*", "*/*.app/Contents/MacOS/*"):
                found += [f for f in sorted(build.glob(pattern)) if f.name in names]
    found += [shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome",
                                        "google-chrome-stable", "chrome", "msedge")]
    found += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if os.environ.get(base):
            found += [Path(os.environ[base]) / "Google/Chrome/Application/chrome.exe",
                      Path(os.environ[base]) / "Microsoft/Edge/Application/msedge.exe"]
    return list(dict.fromkeys(
        str(f) for f in found if f and Path(f).is_file() and os.access(f, os.X_OK)))


def launch_browser(p):
    """Launch Playwright's own Chromium, or any installed one if it is missing.

    Each Playwright release looks for one exact Chromium build. Where that build
    can't be downloaded (e.g. cloud sandboxes that block the download host but
    ship another build), a nearby version prints the same PDF.
    """
    try:
        return p.chromium.launch()
    except Exception as e:
        if "Executable doesn't exist" not in str(e):
            raise
        for path in installed_browsers():
            try:
                return p.chromium.launch(executable_path=path)
            except Exception:
                continue
        raise


def render_pdf(html_path: Path, scale: float, sync_playwright) -> bytes:
    """Render the HTML to PDF bytes at the given scale."""
    url = html_path.resolve().as_uri()
    with sync_playwright() as p:
        browser = launch_browser(p)
        page = browser.new_page()
        page.goto(url, wait_until="networkidle")
        # Print media to honor any @media print rules in the template.
        page.emulate_media(media="print")
        pdf_opts = dict(
            format="A4",
            print_background=True,
            margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
            prefer_css_page_size=True,
            scale=scale,
        )
        try:
            # Tagged PDF: adds a structure tree (headings, lists, reading order)
            # that structure-aware ATS parsers and screen readers use.
            # Needs Playwright >= 1.42; older versions don't accept the kwarg.
            pdf_bytes = page.pdf(tagged=True, **pdf_opts)
        except TypeError:
            pdf_bytes = page.pdf(**pdf_opts)
        browser.close()
    return pdf_bytes


def standardize_fonts(pdf_bytes: bytes) -> bytes | None:
    """Rewrite the text layer in the standard PDF Helvetica fonts.

    Chromium embeds every font - even Arial - as a Type0 / CIDFontType2 font
    with Identity-H encoding. Many ATS parsers read that fine, but some
    reject the file outright ("non-standard font", e.g. ResumeGo). The fix:
    keep Chromium's layout and graphics, remove its text, and write every text
    run back at the same position in base-14 Helvetica (WinAnsi, the most
    widely supported font a PDF can carry). The template lays out in Arial,
    which is metric-compatible with Helvetica, so the swap moves nothing.

    Runs are re-inserted in content-stream order, so reading order is kept.
    Returns None (caller keeps the Chromium PDF) if PyMuPDF is missing or a
    character falls outside WinAnsi.
    """
    try:
        import pymupdf
    except ImportError:
        return None
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    for page in doc:
        spans = [s for b in page.get_text("rawdict", sort=False)["blocks"]
                 for line in b.get("lines", []) for s in line["spans"] if s["chars"]]
        for s in spans:
            try:
                "".join(ch["c"] for ch in s["chars"]).encode("cp1252")
            except UnicodeEncodeError:
                return None
        links = page.get_links()
        page.add_redact_annot(page.rect)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        for s in spans:
            bold = bool(s["flags"] & 16) or "Bold" in s["font"]
            italic = bool(s["flags"] & 2) or "Italic" in s["font"] or "Oblique" in s["font"]
            font = {(False, False): "helv", (True, False): "hebo",
                    (False, True): "heit", (True, True): "hebi"}[(bold, italic)]
            c = s["color"]
            color = ((c >> 16 & 255) / 255, (c >> 8 & 255) / 255, (c & 255) / 255)
            # One word (with its trailing space) at a time, each at Chromium's
            # own origin: Chromium's hinted advances are slightly narrower than
            # Helvetica's, and over a whole run the drift eats the next gap.
            word = []
            for ch in s["chars"] + [None]:
                if word and (ch is None or (ch["c"] != " " and word[-1]["c"] == " ")):
                    page.insert_text(word[0]["origin"], "".join(w["c"] for w in word),
                                     fontname=font, fontsize=s["size"], color=color)
                    word = []
                if ch is not None:
                    word.append(ch)
        if len(page.get_links()) < len(links):
            for link in links:
                page.insert_link(link)
    return doc.tobytes(garbage=3, deflate=True)


def convert(html_path: Path, output_path: Path, target_pages: int = 1,
            forced_scale: float | None = None) -> tuple[int, float]:
    """Convert HTML → PDF. Returns (pages_produced, scale_used)."""
    sync_playwright = import_playwright()

    if forced_scale is not None:
        pdf_bytes = render_pdf(html_path, forced_scale, sync_playwright)
        output_path.write_bytes(pdf_bytes)
        return count_pages(pdf_bytes), forced_scale

    # Auto-scale: try each scale until we hit target_pages or run out.
    last_pdf = None
    last_pages = None
    last_scale = None
    for scale in SCALE_LADDER:
        pdf_bytes = render_pdf(html_path, scale, sync_playwright)
        pages = count_pages(pdf_bytes)
        last_pdf, last_pages, last_scale = pdf_bytes, pages, scale
        if pages <= target_pages:
            output_path.write_bytes(pdf_bytes)
            return pages, scale

    # We hit the floor. Save the last (smallest) attempt anyway.
    output_path.write_bytes(last_pdf)
    return last_pages, last_scale


def main():
    parser = argparse.ArgumentParser(description="Convert rendered CV HTML to PDF.")
    parser.add_argument("input", type=Path, help="Path to the rendered .html file")
    parser.add_argument("output", type=Path, help="Path to write the .pdf file")
    parser.add_argument("--pages", type=int, default=1,
                        help="Target page count (default: 1). Set to 2 for longer CVs.")
    parser.add_argument("--scale", type=float, default=None,
                        help="Force a specific scale (0.5–1.0). Disables auto-scaling.")
    args = parser.parse_args()

    if not args.input.exists():
        print(f"ERROR: input file not found: {args.input}", file=sys.stderr)
        sys.exit(3)

    args.output.parent.mkdir(parents=True, exist_ok=True)

    try:
        pages, scale = convert(args.input, args.output,
                               target_pages=args.pages,
                               forced_scale=args.scale)
    except Exception as e:
        print(f"ERROR: PDF conversion failed: {type(e).__name__}: {e}",
              file=sys.stderr)
        sys.exit(4)

    std = standardize_fonts(args.output.read_bytes())
    if std is not None:
        args.output.write_bytes(std)
        font_note = "standard Helvetica text"
    else:
        font_note = "Chromium-embedded fonts"
        print("  WARNING: text left in Chromium's embedded (Type0) fonts, which some ATS "
              "parsers reject. Install PyMuPDF (pip install pymupdf) and re-run; if it is "
              "installed, a character outside Windows-1252 is blocking the rewrite.",
              file=sys.stderr)

    size_kb = args.output.stat().st_size / 1024
    print(f"Wrote {args.output} — {pages} page{'s' if pages != 1 else ''} "
          f"at scale {scale:.2f}, {font_note} ({size_kb:.1f} KB)")

    # Only warn about overflow when auto-scaling was active. When the user
    # forced a scale, they accepted whatever page count it produces.
    if args.scale is None and pages > args.pages:
        print(f"  NOTE: could not fit content into {args.pages} page(s) "
              f"even at minimum scale. Output is {pages} pages.",
              file=sys.stderr)


if __name__ == "__main__":
    main()
