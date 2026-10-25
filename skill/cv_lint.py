#!/usr/bin/env python3
"""
cv_lint.py - Recruiter-side content checks on a cv-{slug}.json, before rendering.

ats_check.py answers "can a machine read the PDF?". This answers "what will a
resume scanner or a recruiter flag in the content?". The checks mirror what
commercial resume scorers (Enhancv, Zety / LiveCareer, Jobscan and similar)
grade, grouped the same way:

  CONTENT     hedge verbs, vague quantifiers, missing numbers, tense mixing,
              first person, bullet length, repeated phrases, banned filler,
              punctuation consistency, taglines that repeat a bullet
  SECTIONS    contact completeness (LinkedIn, clickable email/phone),
              summary length, skills count, basic skills, skills with no evidence
  RED FLAGS   reverse-chronological order, date-format consistency, employment
              gaps, overlapping roles, short tenures, thin roles
  BIAS        graduation dates and GPA long after graduation, age-coded summary,
              personal data (age, DOB, marital status, nationality, photo)
  SENIORITY   leadership/ownership evidence for senior headlines

Every finding is a prompt to fix the content or to consciously accept it.
None of them is a licence to invent facts: if a number or a reason isn't in
experience.txt, ask the user (see SKILL.md, "Recruiter & scanner rules").

Usage:
  python3 cv_lint.py cv-{slug}.json
  python3 cv_lint.py cv-{slug}.json --today 2026-10   # fix "now" for date maths

Exit codes:
  0  no FAIL (WARN / INFO allowed)
  1  at least one FAIL
  3  file not found / invalid JSON
"""
import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path

# ----------------------------------------------------------------- vocabulary

HEDGE_OPENERS = [
    "helped", "help", "assisted", "assist", "worked on", "working on", "responsible for",
    "participated", "involved in", "contributed to", "tasked with", "in charge of",
    "uses", "used", "using", "utilized", "handled", "dealt with", "took part",
]
VAGUE_TERMS = [
    "significantly", "substantially", "dramatically", "greatly", "vastly", "hugely",
    "many", "various", "several", "numerous", "multiple", "a lot", "lots of",
    "countless", "a number of", "a variety of", "some", "massive", "huge",
    "high-quality", "high quality", "best-in-class", "world-class", "cutting-edge",
    "complex", "successfully", "effectively", "efficiently",
]
BANNED = [
    "leverage", "leveraged", "utilize", "utilized", "harness", "delve", "streamline",
    "streamlined", "robust", "pivotal", "multifaceted", "tapestry", "foster",
    "facilitate", "facilitated", "spearheaded", "synergy", "track record of",
    "passionate about", "results-driven", "proven ability", "deep dive",
    "hit the ground running", "go-getter", "team player", "hard worker",
    "detail-oriented", "self-starter", "think outside the box",
]
REPEAT_WATCH = [
    "end-to-end", "end to end", "from scratch", "core", "scale", "at scale",
    "high-quality", "complex", "seamless", "various", "key", "robust",
    "delivered", "built", "owned", "led", "designed", "drove",
]
BASIC_SKILLS = {
    "html", "css", "html & css", "html/css", "git", "github", "jira", "ms office",
    "microsoft office", "word", "excel", "powerpoint", "outlook", "email",
    "internet", "windows", "macos", "typing", "slack",
}
LEADERSHIP = re.compile(
    r"\b(led|lead|leading|mentor(ed|ing)?|coached|managed|manage|owned|own|drove|"
    r"architected|designed|hired|interviewed|onboarded|defined|set|established|"
    r"introduced|championed|ran|headed|decided|chose|proposed|reviewed|trained|"
    r"grew|scaled|coordinated|aligned)\b", re.I)
PERSONAL = re.compile(
    r"\b(\d{2} years old|age[d]? \d{2}|date of birth|born (in|on)|married|single|"
    r"divorced|children|nationality|citizen(ship)?|religion|photo|marital)\b", re.I)
AGE_CODED = re.compile(
    r"\b(\d{1,2}\+? years|a decade|decades|over \d+ years|veteran|seasoned|"
    r"energetic|digital native|young)\b", re.I)
IRREGULAR_PAST = {
    "built", "led", "ran", "wrote", "drove", "made", "set", "cut", "grew", "won",
    "took", "gave", "brought", "taught", "chose", "found", "held", "kept", "met",
    "put", "rebuilt", "rewrote", "began", "became", "spent", "sold", "sent",
    "shipped", "bought", "thought", "oversaw", "undertook", "saw", "split", "spun",
}
NOT_PRESENT_S = {"process", "access", "across", "various", "bonus", "status", "focus",
                 "campus", "this", "analysis", "series", "always", "towards"}
NUMBER_WORDS = r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|hundreds?|thousands?|millions?|billions?)\b"
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


# ---------------------------------------------------------------- helpers

def strip_html(s):
    return re.sub(r"<[^>]+>", "", s or "").replace("&amp;", "&").strip()


def words(s):
    return re.findall(r"[a-z0-9][a-z0-9+#.\-']*", strip_html(s).lower())


def parse_date(s, end=False, today=None):
    """'Jul 2024' / 'July 2024' / '2024' / 'Present' -> (year, month) or None."""
    s = (s or "").strip().lower()
    if s in ("present", "now", "current", "today", "ongoing"):
        return today
    m = re.match(r"([a-z]{3,9})\.?\s+(\d{4})$", s)
    if m and m.group(1)[:3] in MONTHS:
        return int(m.group(2)), MONTHS[m.group(1)[:3]]
    m = re.match(r"(\d{1,2})[/.](\d{4})$", s)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = re.match(r"(\d{4})$", s)
    if m:
        return int(m.group(1)), (12 if end else 1)
    return None


def date_format(s):
    s = (s or "").strip().lower()
    if not s or s in ("present", "now", "current", "today", "ongoing"):
        return None
    if re.match(r"[a-z]{3,9}\.?\s+\d{4}$", s):
        return "Mon YYYY"
    if re.match(r"\d{4}$", s):
        return "YYYY"
    return "other"


def months(a):
    return a[0] * 12 + a[1]


def fmt_ym(a):
    return f"{['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][a[1]-1]} {a[0]}"


class Report:
    ORDER = ["CONTENT", "SECTIONS", "RED FLAGS", "BIAS", "SENIORITY"]

    def __init__(self):
        self.rows = []

    def add(self, cat, level, check, detail):
        self.rows.append((cat, level, check, detail))

    def print(self):
        for cat in self.ORDER:
            rows = [r for r in self.rows if r[0] == cat]
            if not rows:
                continue
            print(f"\n== {cat}")
            for _, level, check, detail in rows:
                print(f"{level:<5} {check:<18} {detail}")
        f = sum(1 for r in self.rows if r[1] == "FAIL")
        w = sum(1 for r in self.rows if r[1] == "WARN")
        print(f"\ncv_lint: {f} fail, {w} warn")
        return f


# ------------------------------------------------------------------ checks

def all_bullets(cv):
    for r in cv.get("experience") or []:
        for b in r.get("bullets") or []:
            yield r, strip_html(b)


def check_content(cv, rep):
    bullets = list(all_bullets(cv))
    if not bullets:
        return
    label = lambda r: f'{r.get("company", "?")}'

    # Hedge openers ("Helped build", "Uses", "Responsible for")
    hedged = []
    for r, b in bullets:
        low = b.lower()
        for h in HEDGE_OPENERS:
            if low.startswith(h + " ") or low.startswith(h + ","):
                hedged.append(f'{label(r)}: "{b[:50]}..."')
                break
    for h in hedged:
        rep.add("CONTENT", "WARN", "hedge-verb", h + " - lead with what YOU did, in a concrete verb")

    # Vague quantifiers / unmeasurable claims
    for r, b in bullets:
        low = b.lower()
        found = [t for t in VAGUE_TERMS if re.search(rf"(?<![a-z\-]){re.escape(t)}(?![a-z\-])", low)]
        if found:
            rep.add("CONTENT", "WARN", "vague-claim",
                    f'{label(r)}: "{", ".join(found)}" in "{b[:45]}..." - use the real number or scope')

    # Numbers: share of bullets with a figure
    with_num = [b for _, b in bullets if re.search(r"\d", b) or re.search(NUMBER_WORDS, b, re.I)]
    ratio = len(with_num) / len(bullets)
    level = "PASS" if ratio >= 0.6 else "WARN"
    rep.add("CONTENT", level, "quantified",
            f"{len(with_num)}/{len(bullets)} bullets carry a number ({ratio:.0%}; target >= 60%)")

    # Tense: every bullet in past tense (achievements are finished)
    present = []
    for r, b in bullets:
        first = (re.findall(r"[A-Za-z]+", b) or [""])[0]
        f = first.lower()
        is_past = f.endswith("ed") or f in IRREGULAR_PAST
        is_present = (not is_past and f.endswith("s") and not f.endswith("ss")
                      and f not in NOT_PRESENT_S and len(f) > 3) or f.endswith("ing")
        if is_present:
            present.append(f'{label(r)}: "{first}"')
    if present:
        rep.add("CONTENT", "WARN", "tense",
                "present/-ing tense bullets (use past tense throughout): " + ", ".join(present))

    # First person
    fp = [b for _, b in bullets if re.search(r"\b(I|my|me|we|our)\b", b)]
    where = ([f"{len(fp)} bullet(s)"] if fp else []) + \
            (["summary"] if re.search(r"\b(I|my|me)\b", cv.get("summary", "")) else [])
    if where:
        rep.add("CONTENT", "WARN", "first-person", " and ".join(where) + " use I / my / we - drop the pronoun")

    # Length: ~1-2 rendered lines
    for r, b in bullets:
        if len(b) > 210:
            rep.add("CONTENT", "WARN", "bullet-length",
                    f'{label(r)}: {len(b)} chars (keep <= 200, ~2 lines): "{b[:40]}..."')
        elif len(b) < 50:
            rep.add("CONTENT", "WARN", "bullet-length",
                    f'{label(r)}: only {len(b)} chars - too thin to show impact: "{b}"')

    # Punctuation consistency
    dots = sum(1 for _, b in bullets if b.endswith("."))
    if 0 < dots < len(bullets):
        rep.add("CONTENT", "WARN", "punctuation",
                f"{dots}/{len(bullets)} bullets end with a period - pick one style")

    # Banned filler
    text = " ".join([cv.get("summary", "")] + [b for _, b in bullets] +
                    [r.get("tagline", "") for r in cv.get("experience") or []]).lower()
    hits = [w for w in BANNED if re.search(rf"\b{re.escape(w)}\b", text)]
    if hits:
        rep.add("CONTENT", "WARN", "filler", "buzzwords: " + ", ".join(hits))

    # Repetition of distinctive words / phrases across the whole CV
    tech = {t.lower() for r in cv.get("experience") or [] for t in r.get("tech") or []}
    tech |= {w for s in cv.get("skills") or [] for w in words(s)}
    reps = []
    for phrase in REPEAT_WATCH:
        n = len(re.findall(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", text))
        if n > (3 if phrase in ("built", "owned", "led", "designed", "delivered", "drove") else 2):
            reps.append(f'"{phrase}" x{n}')
    stop = set("the a an and or of to in on for with from by at as is was were be been this "
               "that its it into through over under per their them they company product "
               "team users daily new".split())
    cnt = Counter(w for w in words(text) if len(w) >= 5 and w not in stop and w not in tech
                  and not w.isdigit())
    reps += [f'"{w}" x{n}' for w, n in cnt.most_common() if n >= 4 and w not in REPEAT_WATCH]
    if reps:
        rep.add("CONTENT", "WARN", "repetition", ", ".join(reps[:10]))

    # Tagline that restates a bullet of the same role
    for r in cv.get("experience") or []:
        tl = words(r.get("tagline", ""))
        grams = {" ".join(tl[i:i + 4]) for i in range(len(tl) - 3)}
        for b in r.get("bullets") or []:
            bw = words(b)
            if any(" ".join(bw[i:i + 4]) in grams for i in range(len(bw) - 3)):
                rep.add("CONTENT", "WARN", "tagline-dup",
                        f"{label(r)}: tagline repeats a bullet - make it add new information or drop it")
                break


def check_sections(cv, rep, senior):
    contact = cv.get("contact") or []
    icons = {c.get("icon") for c in contact}
    for need, why in (("email", "email"), ("phone", "phone"), ("location", "city, country")):
        if need not in icons:
            rep.add("SECTIONS", "WARN", "contact", f"missing {why}")
    if "linkedin" not in icons:
        rep.add("SECTIONS", "WARN", "contact",
                "no LinkedIn URL - scanners and recruiters expect it (name: linkedin.com/in/handle)")
    for c in contact:
        if c.get("icon") == "email" and not str(c.get("link", "")).startswith("mailto:"):
            rep.add("SECTIONS", "WARN", "contact-link", "email has no mailto: link")
        if c.get("icon") == "phone" and not str(c.get("link", "")).startswith("tel:"):
            rep.add("SECTIONS", "WARN", "contact-link", "phone has no tel: link")
        if c.get("icon") in ("linkedin", "github", "x") and not re.search(r"\.(com|io|dev)/", c.get("name", "")):
            rep.add("SECTIONS", "WARN", "contact", f'"{c.get("name")}" - show the URL (e.g. linkedin.com/in/handle)')

    summary = cv.get("summary", "")
    n = len(summary.split())
    if not summary:
        rep.add("SECTIONS", "WARN", "summary", "no summary")
    elif n > 75 or n < 25:
        rep.add("SECTIONS", "WARN", "summary", f"{n} words (target 35-65)")

    skills = cv.get("skills") or []
    if skills and not 8 <= len(skills) <= 15:
        rep.add("SECTIONS", "WARN", "skills", f"{len(skills)} skills (target 8-15)")
    basic = [s for s in skills if s.strip().lower() in BASIC_SKILLS]
    if basic and senior:
        rep.add("SECTIONS", "WARN", "skills", "assumed/basic skills on a senior CV: " + ", ".join(basic))
    # Evidence: each skill's key token should appear in a bullet, tagline or tech tag
    corpus = " ".join(
        [strip_html(b) for _, b in all_bullets(cv)]
        + [r.get("tagline", "") for r in cv.get("experience") or []]
        + [t for r in cv.get("experience") or [] for t in r.get("tech") or []]).lower()
    unproven = []
    for s in skills:
        toks = [t for t in re.split(r"\s*(?:/|&|,|\(|\)|\band\b)\s*", s.lower()) if t.strip()]
        toks = [re.sub(r"\.js$", "", t.strip()) for t in toks]
        if not any(t and t in corpus for t in toks):
            unproven.append(s)
    if unproven:
        rep.add("SECTIONS", "WARN", "skills-evidence",
                "not shown in any role (add evidence or drop): " + ", ".join(unproven))


def check_red_flags(cv, rep, today):
    roles = cv.get("experience") or []
    spans = []
    for r in roles:
        s = parse_date(r.get("startDate"), today=today)
        e = parse_date(r.get("endDate"), end=True, today=today)
        spans.append((r, s, e))
        if not s or not e:
            rep.add("RED FLAGS", "WARN", "dates", f'{r.get("company")}: unparseable dates '
                    f'"{r.get("startDate")}" - "{r.get("endDate")}"')

    # Reverse chronological by end date, then start date
    keyed = [(months(e), months(s)) for _, s, e in spans if s and e]
    if keyed != sorted(keyed, reverse=True):
        rep.add("RED FLAGS", "FAIL", "order", "experience is not reverse-chronological (end date, then start)")

    # Format consistency (roles + education + certifications)
    fmts = Counter()
    for r in roles:
        fmts.update(f for f in (date_format(r.get("startDate")), date_format(r.get("endDate"))) if f)
    for e in cv.get("education") or []:
        fmts.update(f for f in (date_format(e.get("startDate")), date_format(e.get("endDate"))) if f)
    if len(fmts) > 1:
        rep.add("RED FLAGS", "WARN", "date-format",
                "mixed date formats " + dict(fmts).__repr__() + " - use one format (\"Mon YYYY\") everywhere")

    valid = [(r, s, e) for r, s, e in spans if s and e]

    def precise(r):  # year-only dates can't prove a month-level overlap or gap
        return all(date_format(r.get(k)) != "YYYY" for k in ("startDate", "endDate"))

    # Overlaps (concurrent roles)
    for i, (a, sa, ea) in enumerate(valid):
        for b, sb, eb in valid[i + 1:]:
            ov = min(months(ea), months(eb)) - max(months(sa), months(sb))
            if ov > (2 if precise(a) and precise(b) else 12):
                tagged = a.get("employmentType") or b.get("employmentType")
                rep.add("RED FLAGS", "INFO" if tagged else "WARN", "overlap",
                        f'{a.get("company")} and {b.get("company")} overlap {ov} months'
                        + ("" if tagged else " - mark the side role (employmentType: Part-time / "
                           "Freelance) or move it out of the main timeline"))

    # Gaps in the merged timeline
    slack = 0 if all(precise(r) for r, _, _ in valid) else 11
    iv = sorted((months(s), months(e)) for _, s, e in valid)
    merged = []
    for s, e in iv:
        if merged and s <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    for (s1, e1), (s2, e2) in zip(merged, merged[1:]):
        gap = s2 - e1 - 1
        if gap >= 3 + slack:
            ya, ma = divmod(e1 + 1, 12)
            yb, mb = divmod(s2 - 1, 12)
            a = (ya, ma) if ma else (ya - 1, 12)
            b = (yb, mb) if mb else (yb - 1, 12)
            rep.add("RED FLAGS", "WARN", "gap",
                    f"{gap}-month gap {fmt_ym(a)} - {fmt_ym(b)} - ask the user what filled it "
                    "(study, travel, freelance, family); add a line if it's CV-worthy")

    now = months(today)
    for r, s, e in valid:
        tenure = months(e) - months(s) + 1
        current = str(r.get("endDate", "")).lower() in ("present", "now", "current")
        if tenure < 12 and not current and not r.get("employmentType"):
            rep.add("RED FLAGS", "WARN", "short-tenure",
                    f'{r.get("company")}: {tenure} months - if it was a contract or ended for a '
                    "reason outside your control (acquisition, layoff), say so (employmentType / tagline)")
        n = len(r.get("bullets") or [])
        recent = now - months(e) <= 96  # ended in the last 8 years
        if recent and n < 2:
            rep.add("RED FLAGS", "WARN", "thin-role",
                    f'{r.get("company")}: {n} bullet for a role in the last 8 years (target 2+)')
    if roles and len(roles[0].get("bullets") or []) < 3:
        rep.add("RED FLAGS", "WARN", "thin-role", "most recent role has fewer than 3 bullets")


def check_bias(cv, rep, today):
    for e in cv.get("education") or []:
        end = parse_date(e.get("endDate"), end=True, today=today)
        if end and e.get("endDate") and str(e.get("endDate")).lower() != "present":
            years = today[0] - end[0]
            if years >= 10:
                rep.add("BIAS", "WARN", "grad-date",
                        f'{e.get("school")}: graduation {end[0]} ({years} yrs ago) is an age signal - '
                        "omit education dates once experience speaks for itself")
            if re.search(r"\b(gpa|grade average|average)\b", e.get("note", ""), re.I) and years >= 5:
                rep.add("BIAS", "WARN", "gpa",
                        f'{e.get("school")}: GPA {years} yrs after graduation reads junior - drop it')
            if e.get("startDate") and years >= 3:
                rep.add("BIAS", "INFO", "edu-start", "education start year is rarely needed - graduation only")
    summary = cv.get("summary", "")
    m = AGE_CODED.search(summary)
    if m:
        rep.add("BIAS", "INFO", "age-coded",
                f'summary says "{m.group(0)}" - lead with scope/outcomes; keep "N+ years" only when the JD asks for it')
    blob = json.dumps(cv)
    m = PERSONAL.search(blob)
    if m:
        rep.add("BIAS", "WARN", "personal-data", f'"{m.group(0)}" - age, DOB, family, nationality, photo stay off the CV')


def check_seniority(cv, rep, senior):
    roles = cv.get("experience") or []
    if not roles or not senior:
        return
    top = roles[0]
    lead_b = [b for _, b in all_bullets(cv) if LEADERSHIP.search(b.split(" ", 1)[0])]
    if not any(LEADERSHIP.search(strip_html(b).split(" ", 1)[0]) for b in top.get("bullets") or []):
        rep.add("SENIORITY", "WARN", "leadership",
                f'{top.get("company")} (current role) has no bullet opening with ownership/leadership '
                "(led, owned, designed, mentored, drove, decided...)")
    total = sum(len(r.get("bullets") or []) for r in roles)
    if total and len(lead_b) / total < 0.3:
        rep.add("SENIORITY", "WARN", "leadership",
                f"{len(lead_b)}/{total} bullets show ownership/leadership (target >= 30% for a senior headline)")
    mentoring = any(re.search(r"\bmentor", strip_html(b), re.I) and not re.search(r"\d", b)
                    and not re.search(NUMBER_WORDS, b, re.I) for _, b in all_bullets(cv))
    if mentoring:
        rep.add("SENIORITY", "INFO", "leadership", "a mentoring claim has no count - say how many people")
    titles = [r.get("title", "") for r in roles]
    if len(set(titles)) == 1 and len(titles) > 2:
        rep.add("SENIORITY", "INFO", "progression", "same title in every role - show scope growth in taglines")


def main():
    ap = argparse.ArgumentParser(description="Recruiter/scanner content checks for cv.json")
    ap.add_argument("cv", type=Path)
    ap.add_argument("--today", help="YYYY-MM used as 'Present' (default: current month)")
    args = ap.parse_args()
    try:
        cv = json.loads(args.cv.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(3)
    if args.today:
        y, m = args.today.split("-")
        today = (int(y), int(m))
    else:
        d = dt.date.today()
        today = (d.year, d.month)

    senior = bool(re.search(r"\b(senior|sr\.?|lead|staff|principal|head|manager|director|architect)\b",
                            cv.get("headline", "") + " " + " ".join(
                                r.get("title", "") for r in (cv.get("experience") or [])[:1]), re.I))
    rep = Report()
    check_content(cv, rep)
    check_sections(cv, rep, senior)
    check_red_flags(cv, rep, today)
    check_bias(cv, rep, today)
    check_seniority(cv, rep, senior)
    fails = rep.print()
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
