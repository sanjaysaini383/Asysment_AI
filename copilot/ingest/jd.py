"""Job description (Markdown) -> JobDescription: title, requirements (must / nice) and vagueness.

Requirements are the bullets under a requirements-like heading ("Requirements", "Qualifications",
"What you need", "What we are looking for", "Skills", "Must have", ...), in Markdown, ALL CAPS,
bold or "Label:" form. Sub-labels set the kind: "Must have:", "Required:", "Minimum
qualifications" give must; "Nice to have:", "Preferred:", "Bonus:", "Good to have:" give nice;
without a split everything is must. "### Must have" sub-headings and numbered lists work the same
way, and wrapped bullet lines are joined with one space. A section ends at the next heading of the
same or a higher level, or at a heading such as "Responsibilities" or "What we offer".

Without such a section, bullets anywhere that look like requirements (they mention experience,
knowledge, being able to, or a technology) are used; without bullets, sentences that do.

A job description is vague when it has fewer than two requirements or when none of them names a
concrete skill or technology (only "passionate", "rockstar", "team player", ...).
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .. import lexicon
from ..model import JobDescription, Requirement
from ..textutil import GENERIC_TERMS, STOPWORDS, sentences, terms, unique

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE = re.compile(u"^\\s*(?:[-=_~*#\u2500\u2501\u2550\u2014\u2013\u00b7\u2022.]\\s*){3,}$")
_BULLET = re.compile(
    r"^(?P<indent>\s*)"
    u"(?P<marker>[-*+](?=\\s)|[\u2022\u00b7\u25e6\u25aa\u25ab\u25a0\u25a1\u25cf\u25cb\u2666\u25c6\u25ba\u25b6"
    u"\u27a2\u27a4\u2192\u2713\u2714\u2043\u2219\u2023\uf0b7\uf0a7]|[\u2013\u2014](?=\\s)"
    r"|\d{1,2}[.)](?=\s)|\(\d{1,2}\)(?=\s)|[a-z][.)](?=\s))"
    r"\s*(?P<text>\S.*?)\s*$"
)
_INLINE = re.compile(r"^(?:\*\*|__)?([^:*_]{2,40}?)(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*(\S.*)$")

_REQ_TITLE = re.compile(
    r"requirement|qualification|what you(?:'ll| will)? need|what we(?:'re| are) looking for|looking for|"
    r"who you are|about you|you have|you should have|you(?:'ll| will)? bring|ideal candidate|we expect|"
    r"expectations|prerequisite|eligibility|\bskills?\b|must[\s-]*haves?|nice[\s-]*to[\s-]*haves?|"
    r"good[\s-]*to[\s-]*haves?|preferred|bonus|desired|\brequired\b|competenc|your profile|"
    r"candidate profile|tech stack|technical background",
    re.IGNORECASE,
)
_NOT_REQ_TITLE = re.compile(
    r"skills? (?:you(?:'ll| will)|we(?:'ll| will)) (?:gain|learn|develop|build)|you(?:'ll| will) (?:learn|gain)",
    re.IGNORECASE,
)
_NICE = re.compile(
    r"nice[\s-]*to[\s-]*haves?|good[\s-]*to[\s-]*haves?|great[\s-]*to[\s-]*haves?|preferred|bonus|"
    r"desir(?:ed|able)|optional|\bplus(?:es)?\b|extra credit|not required|would be (?:a )?(?:plus|nice|great)|"
    r"advantage",
    re.IGNORECASE,
)
_MUST = re.compile(
    r"must[\s-]*haves?|\brequired\b|requirements?|minimum|basic qualifications|essential|mandatory|"
    r"what you(?:'ll| will)? need|you must|need to have|qualifications",
    re.IGNORECASE,
)
_OTHER_TITLE = re.compile(
    r"responsibilit|what you(?:'ll| will) do|what you will be doing|\babout\b|\brole\b|benefit|perk|offer|"
    r"\bapply|application|compensation|salary|stipend|location|duration|company|\bteam\b|\bwhy\b|overview|"
    r"description|summary|duties|day[\s-]to[\s-]day|mission|values|culture|equal|process|interview|"
    r"timeline|logistics|contact|hours|schedule|deadline|who we are|\bour\b",
    re.IGNORECASE,
)
_REQ_CUE = re.compile(
    r"experience|knowledge|familiar|proficien|able to|ability to|understand|you can|you have|comfortable with|"
    r"skilled in|hands-on",
    re.IGNORECASE,
)

# Words that name a quality rather than a skill. A requirement made only of these (plus generic
# words) is not concrete; a job description whose requirements are all like that is vague.
_SOFT_WORDS = """
    passionate passion rockstar rock star ninja guru wizard hero superstar unicorn jedi hacker
    team player players teamwork collaborative collaborate collaboration hardworking hard working
    self starter motivated motivation driven drive fast quick learner learners learning learn eager
    eagerness enthusiastic enthusiasm energetic energy dynamic proactive attitude positive mindset hungry
    hustle ambitious ambition curious curiosity creative creativity innovative smart talented talent
    excellent great good strong solid amazing awesome outstanding exceptional love loves loving thrive
    thrives paced pace environment culture fit startup communication communicator communicate verbal
    written interpersonal people skills skill soft detail details oriented attention ownership responsible
    reliable dependable punctual independent independently initiative leadership leader lead solving solver
    critical thinking thinker think analytical growth willing willingness desire ability able experience
    experienced knowledge familiarity familiar understanding background expertise proficiency proficient
    year years plus bonus nice must required preferred candidate someone person individual people developer
    engineer coder programmer coding product products wear hats hat ethic degree bachelor bachelors master
    masters graduate graduation cgpa gpa student students fresher excited exciting opportunity world class
    impact level top tier team members member join us our we ready technology technologies tech
    technical innovation solution solutions stuff gadgets cutting edge latest trends field fields discipline
    related equivalent relevant similar computer science sciences branch stream university college institute
    school certification certificate laptop
"""
_SOFT_TERMS = frozenset(terms(_SOFT_WORDS) + terms(" ".join(sorted(GENERIC_TERMS)))) | GENERIC_TERMS | STOPWORDS
_SOFT_PHRASES = re.compile(
    r"go[\s-]getter|can[\s-]do|self[\s-]starter|self[\s-]motivated|team[\s-]player|hard[\s-]working|fast[\s-]paced|"
    r"detail[\s-]oriented|quick[\s-]learner|fast[\s-]learner|world[\s-]class|cutting[\s-]edge|problem[\s-]solving",
    re.IGNORECASE,
)
# One- and two-letter language names that terms() cannot keep apart from ordinary words.
_SHORT_LANGUAGES = re.compile(r"(?<![\w#+])(?:C#|F#|C|R|Go)(?![\w#+])")


# ------------------------------------------------------------------------------------- helpers


def _clean(text: str) -> str:
    t = text.strip()
    for _round in range(2):
        t = t.rstrip(":").strip()
        for mark in ("**", "__", "*", "_", "`"):
            if len(t) > 2 * len(mark) and t.startswith(mark) and t.endswith(mark):
                t = t[len(mark):-len(mark)].strip()
    return t


def _plain_quotes(text: str) -> str:
    return text.replace(u"’", "'").replace(u"‘", "'")


def _kind_of(text: str) -> Optional[str]:
    text = _plain_quotes(text)
    if _NICE.search(text):
        return "nice"
    if _MUST.search(text):
        return "must"
    return None


def _is_req_title(text: str) -> bool:
    text = _plain_quotes(text)
    return bool(_REQ_TITLE.search(text)) and not _NOT_REQ_TITLE.search(text)


def _is_other_title(text: str) -> bool:
    return bool(_OTHER_TITLE.search(_plain_quotes(text)))


def _next_nonblank(lines: List[str], start: int, limit: int = 20) -> Optional[str]:
    for j in range(start, min(len(lines), start + limit)):
        if lines[j].strip():
            return lines[j]
    return None


def _heading(lines: List[str], i: int) -> Optional[Tuple[int, str, str]]:
    """(level, text, style) of a heading line: "md" (# Title), "caps" (REQUIREMENTS), or "label"
    (**Requirements**, "Must have:", a short Title Case line over a list). None otherwise."""
    raw = lines[i]
    s = raw.strip()
    if not s or _RULE.match(s):
        return None
    m = _MD_HEADING.match(s)
    if m:
        return len(m.group(1)), _clean(m.group(2)), "md"
    if _BULLET.match(raw):
        return None
    m = re.match(r"^(?:\*\*|__)(.+?)(?:\*\*|__)\s*:?\s*$", s)
    if m and len(m.group(1).split()) <= 8:
        return 9, _clean(m.group(1)), "label"
    if s.endswith(":") and len(s.split()) <= 7 and not re.search(r"[.!?]\s", s):
        return 9, _clean(s), "label"
    if len(s.split()) <= 6 and s[-1] not in ".,;!?" and not re.search(r"\d|https?://|@|:\s", s):
        letters = [c for c in s if c.isalpha()]
        if len(letters) >= 2 and not any(c.islower() for c in letters):
            return 2, _clean(s), "caps"
        nxt = _next_nonblank(lines, i + 1)
        if s[0].isupper() and nxt is not None and _BULLET.match(nxt):
            return 9, _clean(s), "label"
    return None


def _deeper(raw: str, indent: int) -> bool:
    """An indented line (deeper than the bullet above it) that is not a Markdown heading."""
    return len(raw) - len(raw.lstrip()) > indent and not _MD_HEADING.match(raw.strip())


def _continues(pieces: List[str], indent: int, raw: str) -> bool:
    """A plain line right after a bullet: part of that bullet (wrapped) or a new paragraph."""
    s = raw.strip()
    line_indent = len(raw) - len(raw.lstrip())
    last = pieces[-1].rstrip()
    return line_indent > indent or not last.endswith((".", "!", "?", ":")) or s[:1].islower()


def _list_items(text: str) -> List[str]:
    """Items of an inline list ("Python, SQL and Git"), or the whole text when it is a sentence."""
    items, depth, buf = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth:
            depth -= 1
        if depth == 0 and ch in ",;":
            items.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    items.append("".join(buf))
    items = [i.strip().rstrip(".").strip() for i in items]
    items = [re.sub(r"^(?:and|or|&)\s+", "", i) for i in items if i]
    if len(items) >= 2 and all(len(i.split()) <= 6 for i in items):
        return items
    whole = text.strip().rstrip(".").strip()
    return [whole] if whole else []


# ------------------------------------------------------------------------------------ sections

_Found = List[Tuple[str, str]]  # (text, kind)


def _from_sections(lines: List[str]) -> Tuple[_Found, List[str]]:
    """Requirements under requirements-like headings, and the plain lines found in those sections."""
    found: List[list] = []        # [pieces, kind, indent]
    paragraphs: List[str] = []
    in_req, req_level, kind = False, 0, "must"
    current: Optional[list] = None
    for i, raw in enumerate(lines):
        s = raw.strip()
        if not s:
            current = None
            if in_req and paragraphs and paragraphs[-1]:
                paragraphs.append("")
            continue
        bullet = _BULLET.match(raw)
        if not bullet and current is not None and _deeper(raw, current[2]):
            current[0].append(s)  # an indented wrapped line, even when it looks like a short heading
            continue
        heading = None if bullet else _heading(lines, i)
        if heading is not None:
            current = None
            level, title, style = heading
            is_req, k = _is_req_title(title), _kind_of(title)
            if style in ("md", "caps"):
                if is_req or k:
                    if in_req and level > req_level:
                        kind = k or kind
                    else:
                        in_req, req_level, kind = True, level, k or "must"
                elif not (in_req and level > req_level):
                    in_req = False
            elif is_req or k:
                if in_req:
                    kind = k or kind
                else:
                    in_req, req_level, kind = True, 99, k or "must"
            elif _is_other_title(title):
                in_req = False
            continue
        if bullet:
            text = bullet.group("text")
            if text.endswith(":") and len(text.split()) <= 6 and (_kind_of(text) or _is_req_title(text)):
                k = _kind_of(text)
                if in_req:
                    kind = k or kind
                else:
                    in_req, req_level, kind = True, 99, k or "must"
                current = None
                continue
            current = [[text], kind, len(bullet.group("indent"))] if in_req else None
            if current is not None:
                found.append(current)
            continue
        if current is not None and _continues(current[0], current[2], raw):
            current[0].append(s)
            continue
        current = None
        inline = _INLINE.match(s)
        if inline and len(inline.group(1).split()) <= 5 and (_kind_of(inline.group(1))
                                                             or _is_req_title(_clean(inline.group(1)))):
            k = _kind_of(inline.group(1))
            if not in_req:
                in_req, req_level, kind = True, 99, k or "must"
            for item in _list_items(inline.group(2)):
                found.append([[item], k or kind, 0])
            continue
        if in_req:
            paragraphs.append(s)
    return [(" ".join(pieces), k) for pieces, k, _indent in found], paragraphs


def _looks_like_requirement(text: str) -> bool:
    return bool(_REQ_CUE.search(text)) or bool(lexicon.tech_mentions(text))


def _from_bullets(lines: List[str]) -> _Found:
    """Fallback: bullets anywhere in the document that look like requirements."""
    candidates: List[list] = []
    kind = "must"
    current: Optional[list] = None
    for i, raw in enumerate(lines):
        s = raw.strip()
        if not s:
            current = None
            continue
        bullet = _BULLET.match(raw)
        if bullet:
            current = [[bullet.group("text")], kind, len(bullet.group("indent"))]
            candidates.append(current)
            continue
        if current is not None and _deeper(raw, current[2]):
            current[0].append(s)
            continue
        heading = _heading(lines, i)
        if heading is not None:
            current = None
            k = _kind_of(heading[1])
            kind = k or ("must" if heading[2] in ("md", "caps") else kind)
            continue
        if current is not None and _continues(current[0], current[2], raw):
            current[0].append(s)
            continue
        current = None
    out = []
    for pieces, k, _indent in candidates:
        text = " ".join(pieces)
        if _looks_like_requirement(text):
            out.append((text, "nice" if k == "nice" or _NICE.search(text) else "must"))
    return out


def _from_sentences(lines: List[str], paragraphs: List[str]) -> _Found:
    """Last fallback: sentences that look like requirements (requirement sections first)."""
    blocks: List[List[str]] = [[]]
    source = paragraphs
    if not any(p for p in paragraphs):
        source = []
        first_title = True
        for i, raw in enumerate(lines):
            s = raw.strip()
            if not s or _BULLET.match(raw):
                source.append("")
                continue
            if _heading(lines, i) is not None or (first_title and s.startswith("#")):
                first_title = False
                source.append("")
                continue
            source.append(s)
    for line in source:
        if line:
            blocks[-1].append(line)
        elif blocks[-1]:
            blocks.append([])
    out = []
    for block in blocks:
        for sentence in sentences(" ".join(block)):
            text = sentence.strip()
            if len(text.split()) >= 2 and _looks_like_requirement(text):
                out.append((text, "nice" if _NICE.search(text) else "must"))
    return out


# --------------------------------------------------------------------------------- requirements


def requirement_label(text: str) -> str:
    """Short name of a requirement: the text before the first ":" when that part is at most 40
    characters (or before a dash), else the first five words."""
    plain = text.strip()
    m = re.match(r"^(.{1,40}?):(?:\s|$)", plain)
    if m and _clean(m.group(1)):
        return _clean(m.group(1))
    m = re.match(u"^(.{1,40}?)\\s+[\u2013\u2014-]\\s+", plain)
    if m and len(m.group(1).split()) <= 5 and _clean(m.group(1)):
        return _clean(m.group(1))
    words = plain.split()
    label = " ".join(words[:5]).rstrip(",;:.").strip()
    return _clean(label) or label


def _keywords(label: str, text: str) -> List[str]:
    return unique(terms(label) + [t for t in terms(text) if t not in GENERIC_TERMS])


def _concrete(requirement: Requirement) -> bool:
    """True when the requirement names a skill or technology, not only qualities."""
    text = _SOFT_PHRASES.sub(" ", requirement.text)
    if lexicon.tech_mentions(text) or _SHORT_LANGUAGES.search(text):
        return True
    return any(len(t) >= 2 and not t.isdigit() and t not in _SOFT_TERMS for t in terms(text))


def _vagueness(requirements: List[Requirement]) -> Tuple[bool, Optional[str]]:
    if not requirements:
        return True, "The job description lists no concrete requirements, so job fit cannot be judged against it."
    if len(requirements) < 2:
        return True, "The job description lists only one requirement, too few to judge job fit."
    if not any(_concrete(r) for r in requirements):
        return True, ("The job description names no concrete skill or technology, only personal qualities or "
                      "general background, so job fit cannot be judged against it.")
    return False, None


def _title(lines: List[str]) -> Optional[str]:
    for raw in lines:
        m = re.match(r"^#\s+(.+?)\s*#*\s*$", raw.strip())
        if m and _clean(m.group(1)):
            return _clean(m.group(1))
    for raw in lines:
        s = raw.strip()
        if s and not _RULE.match(s):
            m = _MD_HEADING.match(s)
            return _clean(m.group(2) if m else s) or None
    return None


def parse_jd(text: str) -> JobDescription:
    """Title, requirements and vagueness of a Markdown job description."""
    text = text or ""
    lines = [line.rstrip("\r") for line in text.split("\n")]
    found, paragraphs = _from_sections(lines)
    if not found:
        found = _from_bullets(lines)
    if not found:
        found = _from_sentences(lines, paragraphs)

    requirements: List[Requirement] = []
    seen = set()
    for req_text, kind in found:
        req_text = req_text.strip()
        if not req_text or req_text in seen:
            continue
        seen.add(req_text)
        label = requirement_label(req_text)
        requirements.append(Requirement(
            id="R%d" % (len(requirements) + 1),
            text=req_text,
            label=label,
            kind=kind,
            keywords=_keywords(label, req_text),
        ))
    vague, reason = _vagueness(requirements)
    return JobDescription(text=text, title=_title(lines), requirements=requirements, vague=vague,
                          vague_reason=reason)
