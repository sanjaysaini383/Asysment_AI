"""Job description -> refusal (vague) or extracted must-have and nice-to-have requirements.

Uses the interview system's own parser (``copilot.ingest.jd.parse_jd``) and vocabulary
(``copilot.lexicon``), so the sourcing tool and the interviews read a job description the same
way. Each requirement is enriched with the concept it names, the technologies it mentions, the
programming languages it names and a few extra searchable skill names; ``bonus.queries`` turns
those into search queries.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from copilot.ingest.jd import parse_jd
from copilot.lexicon import concept_of, tech_mentions
from copilot.model import JobDescription

# One- and two-letter language names that word-level matching cannot keep apart from ordinary words.
_SHORT_LANGUAGE = re.compile(r"(?<![\w#+])(C\+\+|C#|Go|C|R)(?![\w#+])")
_SHORT_KEYS = {"C++": "c++", "C#": "c#", "Go": "go", "C": "c", "R": "r"}
# Skill names written the way that is never an ordinary word; they are search keywords.
_EXTRA_KEYWORD = re.compile(
    r"(?<![\w#+.])(SQL|NoSQL|HTML5?|CSS3?|REST(?:ful)?|GraphQL|Linux|Unix|Docker|Kubernetes)(?![\w#+])")
_KEYWORD_CANON = {"html5": "html", "css3": "css", "restful": "rest"}


@dataclass
class ExtractedRequirement:
    id: str                              # "R1", "R2", ... in document order
    text: str                            # the requirement exactly as written
    label: str                           # short name
    kind: str                            # "must" | "nice"
    concept: Optional[str]               # copilot.lexicon concept, or None
    technologies: List[Tuple[str, str]]  # (category, canonical name), languages excluded
    languages: List[str]                 # programming languages named, lower-case
    keywords: List[str]                  # extra searchable skill names (sql, html, rest, linux, ...)
    checkable: bool                      # code can show it (design reasoning cannot)


@dataclass
class Extraction:
    jd: JobDescription
    vague: bool
    reason: Optional[str]
    requirements: List[ExtractedRequirement]

    @property
    def must(self) -> List[ExtractedRequirement]:
        return [r for r in self.requirements if r.kind == "must"]

    @property
    def nice(self) -> List[ExtractedRequirement]:
        return [r for r in self.requirements if r.kind != "must"]


def _enrich(req) -> ExtractedRequirement:
    full = req.text if req.label == req.text else "%s %s" % (req.label, req.text)
    techs: List[Tuple[str, str]] = []
    languages: List[str] = []
    for category, name in tech_mentions(full):
        if category == "language":
            if name not in languages:
                languages.append(name)
        elif (category, name) not in techs:
            techs.append((category, name))
    for m in _SHORT_LANGUAGE.finditer(full):
        name = _SHORT_KEYS[m.group(1)]
        if name not in languages:
            languages.append(name)
    keywords: List[str] = []
    for m in _EXTRA_KEYWORD.finditer(full):
        word = m.group(1).lower()
        word = _KEYWORD_CANON.get(word, word)
        if word not in keywords:
            keywords.append(word)
    concept = concept_of(req.text, req.label)
    return ExtractedRequirement(
        id=req.id, text=req.text, label=req.label, kind=req.kind, concept=concept, technologies=techs,
        languages=languages, keywords=keywords, checkable=concept != "design_reasoning")


def extract(text: str) -> Extraction:
    """Parse a job description; a vague one is returned with ``vague`` set and the reason."""
    jd = parse_jd(text or "")
    requirements = [_enrich(r) for r in jd.requirements]
    return Extraction(jd=jd, vague=jd.vague, reason=jd.vague_reason, requirements=requirements)


def as_dict(req: ExtractedRequirement) -> Dict[str, Any]:
    return {
        "id": req.id,
        "text": req.text,
        "label": req.label,
        "kind": req.kind,
        "concept": req.concept,
        "technologies": [{"category": c, "name": n} for c, n in req.technologies],
        "languages": list(req.languages),
        "keywords": list(req.keywords),
        "checkable_from_code": req.checkable,
    }
