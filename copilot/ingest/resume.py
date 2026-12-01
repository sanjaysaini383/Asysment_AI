"""Resume text -> Resume: projects (name, link, dates, claim bullets), skills, section titles and a
scrubbed text.

The resume arrives as plain text (resume.txt, extracted from the PDF). Sections start at
headings: short ALL CAPS lines, markdown headings, or Title Case lines made only of section words
("Projects", "Personal Projects:", "Work Experience"). Lines before the first heading are the
header (name, contact) and are never read for anything else.

Projects are read from every section whose title contains "project" (or, when there is none,
from sections that hold repository links). A project starts at a title line, may have a link line,
then bullets:

    Tlawng Raft - browser game (Jan 2026 - Mar 2026)       title: name, tagline, dates
    https://gitforge.example/someone/tlawng-raft           link (also "GitHub: <url>", or after "|")
    - Built a 2D canvas game in plain JavaScript ...       bullets ("- ", "* ", "• ", "1. ", ...)

Title forms: "Name - tagline (dates)", "Name - tagline | dates", "Name — tagline",
"Name | tagline | dates", "Name (dates)", "Name: tagline", "NAME". Wrapped bullet lines are joined
to their bullet with one space (quotes are compared after collapsing whitespace, so the joined text
is still found in the resume).

Fairness: `scrubbed_text` keeps only the skills, projects and experience/work sections, without
link lines (their handles often spell the name), contact details, or the employer/college header
lines of experience entries. It is the only resume text a scorer or an LLM may see.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from ..model import Resume, ResumeProject
from ..textutil import unique

YearMonth = Tuple[int, int]

# ----------------------------------------------------------------------------------- line shapes

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE = re.compile(u"^\\s*(?:[-=_~*#\u2500\u2501\u2550\u2014\u2013\u00b7\u2022.]\\s*){3,}$")
_BULLET = re.compile(
    r"^(?P<indent>\s*)"
    u"(?P<marker>[-*+](?=\\s)|[\u2022\u00b7\u25e6\u25aa\u25ab\u25a0\u25a1\u25cf\u25cb\u2666\u25c6\u25ba\u25b6"
    u"\u27a2\u27a4\u2192\u2713\u2714\u2043\u2219\u2023\uf0b7\uf0a7]|[\u2013\u2014](?=\\s)"
    r"|\d{1,2}[.)](?=\s)|\(\d{1,2}\)(?=\s)|o(?=\s+[A-Z]))"
    r"\s*(?P<text>\S.*?)\s*$"
)
_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>\"'()\[\]{}|,]+"
    r"|(?<![\w@.\-/])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+([A-Za-z]{2,})(?=/)[^\s<>\"'()\[\]{}|,]*"
)
# "Node.js/Express" is not a link: a bare domain may not end in a source-file extension.
_CODE_EXTENSIONS = frozenset(
    "js jsx ts tsx mjs cjs py java cpp cc cxx hpp hh h c cs go rs rb php md txt json html htm css scss sh "
    "bash yml yaml xml csv kt swift scala lua pl sql toml ini cfg lock vue".split()
)
_LINK_LABELS = frozenset(
    "github gitlab bitbucket git link links repo repository source code demo live website site url homepage "
    "web app page project view online deployed here at on see".split()
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w.])\+?\d[\d ()-]{8,}\d(?![\w.])")
_CONNECTORS = frozenset(
    "and or but so the a an with without to of in for which that using on at by from as into while then plus "
    "including via than".split()
)
_DETAIL_LINE = re.compile(
    r"^(?:tech(?:nolog(?:y|ies))?(?:\s+stack)?|stack|tools?|built\s+with|made\s+with|languages?|frameworks?|"
    r"librar(?:y|ies)|skills|environment|platforms?|role|team(?:\s+size)?|duration|status|description|summary|"
    r"overview|key\s+features|features?|highlights?|outcomes?|results?|impact|contributions?|"
    u"responsibilit(?:y|ies))(?:\\s+used)?\\s*[:\\-\u2013\u2014]\\s*\\S",
    re.IGNORECASE,
)
_DATE_DETAIL = re.compile(u"^(?:duration|dates?|timeline|period|time\\s*frame|when)\\s*[:\\-\u2013\u2014]\\s*(.+)$",
                          re.IGNORECASE)
_TITLE_PREFIX = re.compile(u"^(?:project(?:\\s+(?:name|title))?|title|name)\\s*[:\\-\u2013\u2014]\\s+", re.IGNORECASE)
_LINK_WORDS = re.compile(
    r"^(?:github|gitlab|bitbucket|link|links|repo|repository|code|source(?:\s+code)?|demo|live(?:\s+demo)?|"
    r"website|url)$",
    re.IGNORECASE,
)

# ------------------------------------------------------------------------------------------ dates

_MONTH_RE = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
             r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_YEAR_RE = r"(?:199\d|20[0-3]\d)"  # a fixed range: "Puzzle game 2048" holds no date
_POINT_RE = (r"(?:{m}\s*,?\s*{y}|{m}\s*['\u2019]\s*\d{{2}}|(?:0?[1-9]|1[0-2])\s*[/.]\s*{y}"
             r"|{y}\s*[/.-]\s*(?:0[1-9]|1[0-2])(?!\d)|{y})").format(m=_MONTH_RE, y=_YEAR_RE)
_OPEN_RE = r"(?:present|current|now|ongoing|today|till\s+date|to\s+date)"
_DASH_RE = u"\\s*(?:-{1,2}|\u2013|\u2014|\\bto\\b|\\buntil\\b|\\btill\\b)\\s*"
_RANGE_RE = r"(?:{m}{d}{m}\s*,?\s*{y}|{p}(?:{d}(?:{p}|{o}))?)".format(
    m=_MONTH_RE, d=_DASH_RE, y=_YEAR_RE, p=_POINT_RE, o=_OPEN_RE)
_DATE_FULL = re.compile(r"^\s*(%s)\s*$" % _RANGE_RE, re.IGNORECASE)
_DATE_END = re.compile(u"(?:^|(?<=[\\s|,;:(\\[\u2013\u2014-]))(%s)\\s*[)\\]]?\\s*$" % _RANGE_RE, re.IGNORECASE)
_DATE_ANY = re.compile(r"(?<![A-Za-z0-9])(%s)(?![A-Za-z0-9])" % _RANGE_RE, re.IGNORECASE)
_PAREN = re.compile(r"[(\[]([^()\[\]]*)[)\]]")
_SPLIT_DASH = re.compile(u"\\s*(?:-{1,2}|\u2013|\u2014|\\bto\\b|\\buntil\\b|\\btill\\b)\\s*", re.IGNORECASE)
_OPEN_FULL = re.compile(r"^\s*%s\s*$" % _OPEN_RE, re.IGNORECASE)

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
           "oct": 10, "nov": 11, "dec": 12}


def _point(text: str) -> Optional[Tuple[Optional[int], Optional[int]]]:
    """(year, month) of one date point; either may be None ("2025" -> (2025, None)). None if not a date."""
    t = text.strip().strip(".,").strip().lower()
    m = re.fullmatch(r"(%s)\s*,?\s*(%s)" % (_MONTH_RE, _YEAR_RE), t)
    if m:
        return int(m.group(2)), _MONTHS[m.group(1)[:3]]
    m = re.fullmatch(u"(%s)\\s*['\u2019]\\s*(\\d{2})" % _MONTH_RE, t)
    if m:
        return 2000 + int(m.group(2)), _MONTHS[m.group(1)[:3]]
    m = re.fullmatch(r"(0?[1-9]|1[0-2])\s*[/.]\s*(%s)" % _YEAR_RE, t)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = re.fullmatch(r"(%s)\s*[/.-]\s*(0[1-9]|1[0-2])" % _YEAR_RE, t)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.fullmatch(_YEAR_RE, t)
    if m:
        return int(t), None
    m = re.fullmatch(_MONTH_RE, t)
    if m:
        return None, _MONTHS[t[:3]]
    return None


def parse_dates(text: Optional[str]) -> Tuple[Optional[YearMonth], Optional[YearMonth]]:
    """(start, end) as (year, month) from a date text such as "Jan 2026 - Mar 2026".

    A year alone means January (start) or December (end); one month means start == end;
    an open end ("present") gives end None. Returns (None, None) when the text holds no date.
    """
    if not text:
        return None, None
    t = text.strip().strip("()[]").strip()
    for m in _SPLIT_DASH.finditer(t):
        left, right = t[:m.start()], t[m.end():]
        first = _point(left)
        if first is None or not left.strip():
            continue
        if _OPEN_FULL.match(right):
            if first[0] is None:
                continue
            return (first[0], first[1] or 1), None
        second = _point(right)
        if second is None or second[0] is None:
            continue
        end_year, end_month = second[0], second[1] or 12
        start_month = first[1] or 1
        start_year = first[0]
        if start_year is None:
            start_year = end_year if start_month <= end_month else end_year - 1
        return (start_year, start_month), (end_year, end_month)
    single = _point(t)
    if single is None or single[0] is None:
        return None, None
    return (single[0], single[1] or 1), (single[0], single[1] or 12)


# -------------------------------------------------------------------------------- small helpers


def _urls(text: str) -> List[Tuple[int, int, str]]:
    """(start, end, url) of every link in the text; bare domains need a path ("host.tld/x")."""
    out = []
    for m in _URL.finditer(text):
        if m.group(1) and m.group(1).lower() in _CODE_EXTENSIONS:
            continue
        url = m.group(0).rstrip(".,;:!?*_")
        if url:
            out.append((m.start(), m.start() + len(url), url))
    return out


def _repo_like(url: Optional[str]) -> bool:
    """True for a link with at least two path segments (host/owner/repo)."""
    if not url:
        return False
    rest = re.sub(r"^(?:https?://)?(?:www\.)?", "", url, flags=re.IGNORECASE)
    parts = [p for p in rest.split("/")[1:] if p]
    return len(parts) >= 2


def _best_url(found: List[Tuple[int, int, str]]) -> Optional[str]:
    """The first repository-like link (host/owner/repo), else the first link."""
    for _start, _end, url in found:
        if _repo_like(url):
            return url
    return found[0][2] if found else None


def _unemphasize(text: str) -> str:
    t = text.strip()
    for mark in ("**", "__", "*", "_", "`"):
        if len(t) > 2 * len(mark) and t.startswith(mark) and t.endswith(mark):
            t = t[len(mark):-len(mark)].strip()
    return t


def _strip_bullet(raw: str) -> str:
    m = _BULLET.match(raw)
    return m.group("text") if m else raw.strip()


def _link_line(text: str) -> Optional[str]:
    """The link of a line that holds only a link (with an optional label such as "GitHub:"), else None."""
    body = _strip_bullet(text)
    found = _urls(body)
    if not found:
        return None
    rest = body
    for start, end, _url in reversed(found):
        rest = rest[:start] + " " + rest[end:]
    rest = re.sub(r"\[([^\]]*)\]\(\s*\)", r" \1 ", rest)
    rest = re.sub(r"[<>()\[\]{}]", " ", rest)
    rest = rest.strip(u" \t|,;\u00b7\u2022-\u2013\u2014/")
    if not re.search(r"[A-Za-z0-9]", rest):
        return _best_url(found)
    words = rest.split()
    if rest.endswith(":") and len(words) <= 4:
        return _best_url(found)
    cleaned = [w.strip(u":*_|,;-\u2013\u2014\u00b7\u2022").lower() for w in words]
    if all(not w or w in _LINK_LABELS for w in cleaned):
        return _best_url(found)
    if len(words) <= 5 and _LINK_WORDS.match(cleaned[0]) and words[0].rstrip("*_").endswith(":"):
        return _best_url(found)  # "Repository: <url> (private)"
    return None


def _next_nonblank(lines: List[str], start: int, end: int) -> Optional[str]:
    for j in range(start, end):
        if lines[j].strip() and not _RULE.match(lines[j]):
            return lines[j].strip()
    return None


# ---------------------------------------------------------------------------------------- headings

_HEADING_FILLER = frozenset("and of the my a an in for to with at".split())
_MAJOR = frozenset("""
    project education skill experience work employment internship achievement award honor honour activity
    certification certificate credential license contact summary objective profile about interest hobby
    publication reference volunteer volunteering leadership responsibility position extracurricular
    accomplishment involvement competition hackathon research contribution declaration strength
    qualification training scholarship patent thesis conference membership affiliation
""".split())
_MINOR = frozenset("""
    tool technology language framework library database platform coursework course detail information info
    link highlight overview history concept topic area expertise competency proficiency stack software subject
""".split())
_MODIFIERS = frozenset("""
    personal academic technical professional key selected major minor notable featured relevant other side
    recent independent core college university school team group programming coding engineering open source
    industry additional soft hard tech computer related web data career community social extra curricular co
    hand on mini capstone final year class freelance public international national spoken human foreign main
    primary important significant previous past current more also me
""".split())


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("sses"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _vocab(text: str) -> Tuple[bool, bool]:
    """(made only of section words with at least one section noun, has a major section noun)."""
    words = [w for w in re.split(r"[^a-z]+", text.lower()) if w]
    sig = [_singular(w) for w in words if w not in _HEADING_FILLER]
    if not sig:
        return False, False
    nouns = [w for w in sig if w in _MAJOR or w in _MINOR]
    ok = bool(nouns) and all(w in _MAJOR or w in _MINOR or w in _MODIFIERS for w in sig)
    return ok, ok and any(w in _MAJOR for w in sig)


@dataclass
class _Candidate:
    title: str
    md_level: int
    caps: bool
    vocab: bool
    major: bool


def _heading_candidate(raw: str) -> Optional[_Candidate]:
    """A line shaped like a heading (whether it is one depends on the context), else None."""
    s = raw.strip()
    if not s or len(s) > 120 or _RULE.match(s):
        return None
    md_level = 0
    m = _MD_HEADING.match(s)
    if m:
        md_level = len(m.group(1))
        s = m.group(2)
    elif _BULLET.match(raw):
        return None
    s = _unemphasize(s.strip().rstrip(":").strip()).rstrip(":").strip()
    if not s:
        return None
    vocab, major = _vocab(s)
    letters = [c for c in s if c.isalpha()]
    caps = len(letters) >= 2 and not any(c.islower() for c in letters)
    if not md_level:
        if len(s.split()) > 6 or re.search(u"\\d|@|\\s[-\u2013\u2014|]\\s|\\|", s) or _urls(s):
            return None
        if s[-1] in ".,;!?" or (not vocab and not caps):
            return None
        if not caps and not s[0].isupper():
            return None
    return _Candidate(title=s, md_level=md_level, caps=caps, vocab=vocab, major=major)


def _section_kind(title: Optional[str]) -> str:
    if title is None:
        return "header"
    t = title.lower()
    if "project" in t:
        return "projects"
    if re.search(r"skill|competenc|expertise|proficienc|technolog|\btools?\b|tech stack", t):
        return "skills"
    if re.search(r"experience|employment|internship|\bwork\b", t):
        return "experience"
    if re.search(r"education|academic|qualification", t):
        return "education"
    return "other"


def _style(c: _Candidate) -> str:
    return "md" if c.md_level else ("caps" if c.caps else "title")


def _accept(c: _Candidate, seen: bool, kind: str, ctx_md: int, ctx_style: str) -> bool:
    """Whether a heading-shaped line starts a section, given the section it appears in.

    Inside a projects or skills section a line can also be a project title or a sub-label, so
    there a Title Case line is a heading only when the section's own heading was Title Case too
    (resumes keep one heading style), and a projects section does not restart inside itself.
    """
    if not seen:
        return c.vocab  # before the first real heading only section words count (a name is not one)
    if c.md_level:
        if kind in ("projects", "skills"):
            if not c.vocab and (not ctx_md or c.md_level >= ctx_md):
                return False  # "### Tlawng Raft" inside "## Projects" is a project title
            if c.vocab and not c.major and ctx_md and c.md_level > ctx_md:
                return False  # "### Tools" inside "## Skills" is a sub-label
        return True
    if c.vocab:
        if kind in ("projects", "skills") and not c.caps:
            if ctx_style != "title" or not c.major:
                return False
            if kind == "projects" and "project" in c.title.lower():
                return False
        return True
    if c.caps:
        return kind not in ("projects", "skills", "experience")
    return False


@dataclass
class _Section:
    title: Optional[str]
    kind: str
    heading: Optional[int]
    start: int
    end: int


def _sections(lines: List[str]) -> List[_Section]:
    headings: List[Tuple[int, _Candidate]] = []
    seen, kind, ctx_md, ctx_style = False, "header", 0, ""
    for i, raw in enumerate(lines):
        c = _heading_candidate(raw)
        if c is None or not _accept(c, seen, kind, ctx_md, ctx_style):
            continue
        headings.append((i, c))
        seen, kind, ctx_md, ctx_style = True, _section_kind(c.title), c.md_level, _style(c)
    first = headings[0][0] if headings else len(lines)
    sections = [_Section(None, "header", None, 0, first)]
    for n, (i, c) in enumerate(headings):
        end = headings[n + 1][0] if n + 1 < len(headings) else len(lines)
        sections.append(_Section(c.title, _section_kind(c.title), i, i + 1, end))
    return sections


# ------------------------------------------------------------------------------------ title lines

_NAME_SEP = re.compile(u"\\s+-{1,2}\\s+|\\s*[\u2013\u2014|]\\s*|:\\s+")
_URL_LABEL = re.compile(
    u"(?:\\b(?:github|gitlab|bitbucket|link|links|repo|repository|code|source(?:\\s+code)?|demo|live(?:\\s+demo)?|"
    u"website|url)\\b\\s*[:\\-\u2013\u2014]?\\s*)$",
    re.IGNORECASE,
)


def _find_dates(work: str, lenient: bool) -> Optional[Tuple[str, str]]:
    """(dates_text, rest of the text) when the title holds dates, else None."""
    last = None
    for m in _PAREN.finditer(work):
        if _DATE_FULL.match(m.group(1)):
            last = m
    if last is not None:
        return last.group(1).strip(), work[:last.start()] + " " + work[last.end():]
    segments = work.split("|")
    if len(segments) > 1:
        for k in range(len(segments) - 1, -1, -1):
            if _DATE_FULL.match(segments[k]):
                return segments[k].strip(), "|".join(segments[:k] + segments[k + 1:])
    m = _DATE_END.search(work)
    if m:
        return m.group(1).strip(), work[:m.start(1)]
    if lenient:
        for m in _PAREN.finditer(work):
            d = _DATE_ANY.search(m.group(1))
            if d:
                inner = (m.group(1)[:d.start()] + m.group(1)[d.end():]).strip(u" ,;-\u2013\u2014")
                replacement = "(%s)" % inner if inner else " "
                return d.group(1).strip(), work[:m.start()] + replacement + work[m.end():]
    return None


def _tidy(text: str) -> str:
    t = re.sub(r"\s+", " ", text)
    t = re.sub(u"(?:\\s*[|\u00b7\u2022]\\s*)+(?=[|\u00b7\u2022]|$)", "", t)
    previous = None
    while previous != t:
        previous = t
        t = t.strip(u" |,;:\u00b7\u2022").strip()
        t = re.sub(u"\\s+[-\u2013\u2014]+$", "", t)
        t = re.sub(u"^[-\u2013\u2014]+\\s+", "", t)
    return t


def _parse_title(text: str) -> Tuple[str, str, Optional[str], Optional[str]]:
    """(name, tagline, dates_text, url) of a project title line (bullet marker already removed)."""
    work = text.strip()
    md = _MD_HEADING.match(work)
    if md:
        work = md.group(2)
    work = _TITLE_PREFIX.sub("", work)
    found = _urls(work)
    url = _best_url(found)
    for start, end, _url in reversed(found):
        work = _URL_LABEL.sub("", work[:start]) + " " + work[end:]
    work = re.sub(r"\[([^\]]*)\]\(\s*\)", r"\1", work)
    work = re.sub(r"[(\[<]\s*[)\]>]", " ", work)
    dates = _find_dates(work, lenient=True)
    dates_text = None
    if dates is not None:
        dates_text, work = dates
    # "| GitHub" or "- Live Demo" left where a hyperlink was: not part of the name or tagline
    segments = [seg for seg in work.split("|") if not _LINK_WORDS.match(_unemphasize(seg.strip()))]
    work = "|".join(segments)
    work = re.sub(u"\\s+[-\u2013\u2014]\\s+(?:github|gitlab|link|repo|code|source code|demo|live demo|website)\\s*$",
                  "", work, flags=re.IGNORECASE)
    work = _tidy(work)
    m = _NAME_SEP.search(work)
    comma = re.search(r",\s+", work)
    if m and m.start() > 0:
        name, tagline = work[:m.start()], work[m.end():]
    elif comma and comma.start() > 0 and len(work[:comma.start()].split()) <= 4:
        name, tagline = work[:comma.start()], work[comma.end():]
    else:
        name, tagline = work, ""
    name = _unemphasize(name.strip()).strip(" *_`")
    tagline = _tidy(_unemphasize(tagline.strip()))
    paren = re.match(r"^(.*?\S)\s*\(([^()]*)\)$", name)
    if paren:  # "Tlawng Raft (JavaScript)": the bracket describes the project, it is not its name
        name = paren.group(1).strip()
        tagline = ("%s (%s)" % (tagline, paren.group(2))).strip() if tagline else "(%s)" % paren.group(2)
    if not name:
        name = tagline or _tidy(text) or text.strip()
    return name, tagline, dates_text, url


def _own_title_score(s: str) -> int:
    """How much a line, on its own, looks like a project title: dates, a link, "Name - ..."."""
    score = 0
    if _find_dates(s, lenient=False) is not None:
        score += 3
    if _urls(s):
        score += 2
    m = _NAME_SEP.search(s)
    if m and 0 < m.start() and len(s[:m.start()].split()) <= 6:
        score += 2
    if s.rstrip().endswith((".", "!", "?")):
        score -= 3
    if len(s.split()) > 16:
        score -= 2
    return score


def _title_score(s: str, nxt: Optional[str]) -> int:
    """How much a line looks like a project title (>= 2 means a title); a link line below counts."""
    return _own_title_score(s) + (3 if nxt is not None and _link_line(nxt) is not None else 0)


def _continues_bullet(previous: str, s: str, nxt: Optional[str]) -> bool:
    """A non-indented line right after a bullet: a wrapped continuation (True) or a new title."""
    score = _title_score(s, nxt)
    score += 2 if previous.rstrip().endswith((".", "!", "?")) else -3
    if s.split()[0].lower() in _CONNECTORS:
        score -= 1
    return score < 2


def _is_description(s: str, nxt: Optional[str]) -> bool:
    """A sentence about the current project rather than the title of a new one."""
    if _DETAIL_LINE.match(s):
        return True
    if _title_score(s, nxt) >= 2:
        return False
    return s.rstrip().endswith((".", "!", "?")) or len(s.split()) > 12


def _date_only(s: str) -> bool:
    return bool(_DATE_FULL.match(s.strip(" ()[]|,")))


def _tagline_line(s: str, nxt: Optional[str]) -> bool:
    """A short plain line right under a bare title, followed by project content: the tagline."""
    if _own_title_score(s) > 0 or len(s.split()) > 10 or s.rstrip().endswith((".", "!", "?")):
        return False
    letters = [c for c in s if c.isalpha()]
    if letters and not any(c.islower() for c in letters):
        return False
    return nxt is not None and (_link_line(nxt) is not None or bool(_BULLET.match(nxt)) or _date_only(nxt))


# -------------------------------------------------------------------------------- project blocks


@dataclass
class _Project:
    line_no: int
    title_line: str
    name: str
    tagline: str
    dates_text: Optional[str]
    url: Optional[str]
    bullets: List[str] = field(default_factory=list)
    bullet_indent: int = 0

    def resume_project(self) -> ResumeProject:
        start, end = parse_dates(self.dates_text)
        return ResumeProject(name=self.name, title_line=self.title_line, tagline=self.tagline,
                             dates_text=self.dates_text, start=start, end=end, url=self.url,
                             bullets=list(self.bullets), line_no=self.line_no)


def _family(marker: str) -> str:
    return "number" if marker[0].isdigit() or marker[0] == "(" else marker


def _title_bullets(lines: List[str], start: int, end: int) -> Set[int]:
    """Bullet lines that are project titles: in a section made only of bullets (and links), the
    outer bullets ("1. Name" over "- claim", or the less indented ones), or every bullet when all
    bullets look alike."""
    bullets: List[Tuple[int, int, str]] = []
    has_text = False
    previous_bullet = False
    for i in range(start, end):
        raw = lines[i]
        s = raw.strip()
        if not s or _RULE.match(s):
            previous_bullet = False if not s else previous_bullet
            continue
        if _link_line(s) is not None:
            previous_bullet = False
            continue
        m = _BULLET.match(raw)
        if m:
            bullets.append((i, len(m.group("indent")), _family(m.group("marker"))))
            previous_bullet = True
            continue
        if not previous_bullet:
            has_text = True
    if has_text or not bullets:
        return set()
    indents = sorted({indent for _, indent, _ in bullets})
    if len(indents) >= 2:
        return {i for i, indent, _ in bullets if indent == indents[0]}
    families = unique(f for _, _, f in bullets)
    if len(families) >= 2:
        return {i for i, _, f in bullets if f == bullets[0][2]}
    return {i for i, _, _ in bullets}


def _parse_block(lines: List[str], start: int, end: int) -> Tuple[List[_Project], Dict[int, str]]:
    """Projects of one section, and the role of each line: title, link, bullet, cont, desc, date,
    tagline or rule."""
    projects: List[_Project] = []
    roles: Dict[int, str] = {}
    titles = _title_bullets(lines, start, end)
    current: Optional[_Project] = None
    previous: Optional[str] = None  # role of the previous non-blank line
    gap = True                      # a blank line since that line
    for i in range(start, end):
        raw = lines[i].rstrip("\r")
        s = raw.strip()
        if not s:
            gap = True
            continue
        if _RULE.match(s):
            roles[i] = "rule"
            continue
        indent = len(raw) - len(raw.lstrip())
        nxt = _next_nonblank(lines, i + 1, end)
        bullet = _BULLET.match(raw)
        link = _link_line(s)
        if link is not None:
            if current is not None and current.url is None:
                current.url = link
            roles[i], previous, gap = "link", "link", False
            continue
        if bullet and i not in titles and current is not None:
            current.bullets.append(bullet.group("text"))
            current.bullet_indent = len(bullet.group("indent"))
            roles[i], previous, gap = "bullet", "bullet", False
            continue
        if not bullet and current is not None and not _MD_HEADING.match(s):
            role = _follow_up(current, s, indent, nxt, previous, gap)
            if role is not None:
                roles[i], gap = role, False
                previous = "desc" if role == "desc" or (role == "cont" and previous == "desc") else (
                    "bullet" if role == "cont" else role)
                continue
        text = bullet.group("text") if bullet else s
        name, tagline, dates_text, url = _parse_title(text)
        current = _Project(line_no=i, title_line=s, name=name, tagline=tagline, dates_text=dates_text, url=url)
        projects.append(current)
        roles[i], previous, gap = "title", "title", False
    # An intro line ("Selected projects from my coursework:") is not a project.
    kept = [p for p in projects if p.url or p.bullets or p.dates_text
            or not (p.title_line.endswith(":") or len(p.title_line.split()) > 10)]
    return kept, roles


def _follow_up(current: _Project, s: str, indent: int, nxt: Optional[str], previous: Optional[str],
               gap: bool) -> Optional[str]:
    """Role of a plain line inside the current project, or None when it starts a new project."""
    if previous in ("bullet", "cont") and not gap and current.bullets:
        if indent > current.bullet_indent or _continues_bullet(current.bullets[-1], s, nxt):
            current.bullets[-1] = current.bullets[-1] + " " + s
            return "cont"
    if previous in ("title", "date", "tagline") and not gap and not current.bullets and current.url is None:
        if current.dates_text is None and _date_only(s):
            current.dates_text = s.strip(" ()[]|,")
            return "date"
        if (not current.tagline and previous == "title" and not current.title_line.endswith(":")
                and _tagline_line(s, nxt)):
            current.tagline = _tidy(_unemphasize(s))
            return "tagline"
    detail = _DATE_DETAIL.match(s)
    if detail and current.dates_text is None and _DATE_FULL.match(detail.group(1)):
        current.dates_text = detail.group(1).strip()
        return "date"
    if (s.endswith(":") and not gap and not current.bullets
            and previous in ("title", "link", "desc", "date", "tagline", "label") and _own_title_score(s) < 3):
        return "label"  # "Key features:" over the bullets of the same project
    if previous == "desc" and not gap and current.bullets and _DETAIL_LINE.match(s) is None:
        if not current.bullets[-1].rstrip().endswith((".", "!", "?", ":")) and _title_score(s, nxt) < 2:
            current.bullets[-1] = current.bullets[-1] + " " + s
            return "cont"
    if _is_description(s, nxt):
        current.bullets.append(s)
        return "desc"
    return None


# -------------------------------------------------------------------------------------- skills

_SKILL_LABEL = re.compile(r"^(?:\*\*|__)?([^:*_]{1,40}?)(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*(.*)$")


def _split_items(text: str) -> List[str]:
    """Comma, semicolon or pipe separated items, never split inside brackets."""
    items, depth, buf = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth:
            depth -= 1
        if depth == 0 and ch in u",;|\u2022\u00b7":
            items.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    items.append("".join(buf))
    out = []
    for item in items:
        item = item.strip().rstrip(".").strip()
        item = re.sub(r"^(?:and|&)\s+", "", item)
        if item and re.search(r"[A-Za-z0-9]", item):
            out.append(item)
    return out


def _parse_skills(lines: List[str], start: int, end: int) -> List[str]:
    items: List[str] = []
    for i in range(start, end):
        raw = lines[i]
        s = raw.strip()
        if not s or _RULE.match(s) or _link_line(s) is not None:
            continue
        body = _strip_bullet(raw)
        label = _SKILL_LABEL.match(body)
        if label and len(label.group(1).split()) <= 5:
            body = label.group(2)
        elif _heading_candidate(raw) is not None and _vocab(body.rstrip(":"))[0]:
            continue  # a sub-label such as "Languages" on its own line
        for start_url, _end, _u in _urls(body)[:1]:
            body = body[:start_url]
        items.extend(_split_items(body))
    return unique(items)


# ------------------------------------------------------------------------------------ scrubbing


def _has_contact(text: str) -> bool:
    if _EMAIL.search(text):
        return True
    for m in _PHONE.finditer(text):
        if len(re.sub(r"\D", "", m.group(0))) >= 10:
            return True
    return False


def _scrub_line(raw: str) -> Optional[str]:
    """The line without contact details or links (cut before the first link), or None to drop it."""
    line = raw.rstrip()
    if not line.strip() or _has_contact(line):
        return None
    found = _urls(line)
    if found:
        line = _URL_LABEL.sub("", line[:found[0][0]]).rstrip(u" \t|,;:(<[\u00b7\u2022-\u2013\u2014")
    return line if re.search(r"[A-Za-z0-9]", line) else None


def _scrubbed_text(lines: List[str], blocks: List[Tuple[_Section, Dict[int, str]]]) -> str:
    parts = []
    for section, roles in blocks:
        out: List[str] = []
        if section.heading is not None:
            heading = _scrub_line(lines[section.heading])
            if heading:
                out.append(heading.strip())
        for i in range(section.start, section.end):
            role = roles.get(i)
            if role in ("rule", "link"):
                continue
            if section.kind == "experience" and role not in ("bullet", "cont", "desc"):
                continue
            kept = _scrub_line(lines[i])
            if kept is None:
                if not lines[i].strip() and out and out[-1] != "":
                    out.append("")
                continue
            out.append(kept)
        while out and out[-1] == "":
            out.pop()
        if len(out) > (1 if section.heading is not None else 0):
            parts.append("\n".join(out))
    return "\n\n".join(parts)


# ------------------------------------------------------------------------------------------ main


def parse_resume(text: str) -> Resume:
    """Projects, skills, section titles and the scrubbed text of a plain-text resume."""
    text = text or ""
    lines = [line.rstrip("\r") for line in text.split("\n")]
    sections = _sections(lines)

    projects: List[_Project] = []
    skills: List[str] = []
    scrub_blocks: List[Tuple[_Section, Dict[int, str]]] = []
    for section in sections:
        if section.kind == "projects":
            found, roles = _parse_block(lines, section.start, section.end)
            projects.extend(found)
            scrub_blocks.append((section, roles))
        elif section.kind == "skills":
            skills.extend(_parse_skills(lines, section.start, section.end))
            scrub_blocks.append((section, {}))
        elif section.kind == "experience":
            scrub_blocks.append((section, _parse_block(lines, section.start, section.end)[1]))

    if not any(section.kind == "projects" for section in sections):
        projects.extend(_fallback_projects(lines, sections, scrub_blocks))

    scrub_blocks.sort(key=lambda block: block[0].start)
    return Resume(
        text=text,
        projects=[p.resume_project() for p in projects],
        skills=unique(skills),
        section_titles=[s.title for s in sections if s.title is not None],
        scrubbed_text=_scrubbed_text(lines, scrub_blocks),
    )


def _fallback_projects(lines: List[str], sections: List[_Section],
                       scrub_blocks: List[Tuple[_Section, Dict[int, str]]]) -> List[_Project]:
    """Without a projects section: projects with a repository link from the other sections."""
    found: List[_Project] = []
    has_headings = len(sections) > 1
    for section in sections:
        if section.kind in ("education", "skills", "projects"):
            continue
        start = section.start
        if section.kind == "header":
            if has_headings:
                continue
            seen = 0  # no headings at all: skip the name and contact lines
            while start < section.end and seen < 2:
                if lines[start].strip():
                    seen += 1
                start += 1
        if not any(_repo_like(u) for i in range(start, section.end) for _a, _b, u in _urls(lines[i])):
            continue
        block, roles = _parse_block(lines, start, section.end)
        kept = [p for p in block if _repo_like(p.url)]
        if kept:
            found.extend(kept)
            if section.kind != "experience":
                scrub_blocks.append((_Section(section.title, "projects", section.heading, start, section.end),
                                     roles))
    return found
