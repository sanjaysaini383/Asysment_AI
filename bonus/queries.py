"""GitHub repository-search queries built from the extracted requirements.

Deterministic: the same requirements give the same queries in the same order. Every query
carries the same filters (not a fork, not archived, public, 1..500 stars, under 20 MB, pushed on
or after a given date) plus

- one search term per technology, concept or skill keyword a requirement names, looked for in
  the repository name, description, topics and README (``in:name,description,topics,readme``),
- a ``language:`` qualifier for each programming language the job names (one query per language).

The first query combines the first two terms (must-haves come first), so the most specific
search runs first; the single-term queries follow, must-haves before nice-to-haves. The list is
capped at ``max_queries`` because every query is one request against the search rate limit.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .requirements import ExtractedRequirement

GITHUB_LANGUAGES = {"python": "Python", "javascript": "JavaScript", "typescript": "TypeScript", "java": "Java",
                    "c++": "C++", "c": "C", "c#": "C#", "go": "Go", "rust": "Rust", "r": "R"}

# Search terms for technologies whose canonical lexicon name is not what people write.
TECH_TERMS = {"http.server": "http.server", "node http": "node http server", "session cookies": "express-session",
              "node test runner": "node:test", "github actions": "github actions", "scikit-learn": "scikit-learn"}

# Search terms for a job-requirement concept when the requirement names no technology.
CONCEPT_TERMS: Dict[str, List[str]] = {
    "testing": ["unit tests"],
    "sql": ["sql"],
    "database": ["sqlite", "postgresql"],
    "storage": ["sqlite", "file storage"],
    "http_api": ["rest api", "http api"],
    "data_structures": ["data structures"],
    "etl": ["etl", "csv"],
    "data_quality": ["data validation"],
    "scheduling": ["scheduler"],
    "linux": ["linux", "shell"],
    "frontend": ["frontend"],
    "concurrency": ["multithreading", "async"],
    "performance": ["benchmark"],
    "debugging": [],
    "design_reasoning": [],
    "programming": [],
    "version_control": [],
}

# Search terms for the extra skill keywords of bonus.requirements (None: not worth a query).
KEYWORD_TERMS: Dict[str, Optional[str]] = {
    "sql": "sql", "nosql": "nosql", "html": "html css", "css": "html css", "rest": "rest api",
    "graphql": "graphql", "linux": "linux", "unix": "unix", "docker": "docker", "kubernetes": "kubernetes",
}

FILTERS = "fork:false archived:false is:public stars:{stars} size:<{size_kb} pushed:>={since}"
FIELDS = "in:name,description,topics,readme"
DEFAULT_STARS = "1..500"
DEFAULT_MAX_SIZE_KB = 20000
DEFAULT_MAX_QUERIES = 8
_PLAIN = re.compile(r"^[A-Za-z0-9._:-]+$")


@dataclass
class Query:
    id: str                      # "Q1", "Q2", ...
    q: str                       # the full search string
    terms: List[str]             # search terms (without the filters)
    language: Optional[str]      # GitHub language name, or None
    requirement_ids: List[str]   # requirements this query serves
    must: bool                   # serves at least one must-have


def _quote(term: str) -> str:
    return term if _PLAIN.match(term) else '"%s"' % term.replace('"', "")


def _unique(items: Sequence[str]) -> List[str]:
    out: List[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def term_specs(requirements: Sequence[ExtractedRequirement]) -> List[Tuple[str, List[str], bool]]:
    """(term, requirement ids, serves a must-have) for every searchable term, must-haves first."""
    ordered = [r for r in requirements if r.kind == "must"] + [r for r in requirements if r.kind != "must"]
    specs: "OrderedDict[str, Tuple[List[str], bool]]" = OrderedDict()
    for req in ordered:
        terms: List[str] = []
        for _category, name in req.technologies:
            terms.append(TECH_TERMS.get(name, name))
        if req.concept:
            terms.extend(CONCEPT_TERMS.get(req.concept, []))
        for keyword in req.keywords:
            term = KEYWORD_TERMS.get(keyword)
            if term:
                terms.append(term)
        for term in _unique(terms):
            ids, must = specs.get(term, ([], False))
            specs[term] = (_unique(ids + [req.id]), must or req.kind == "must")
    return [(term, ids, must) for term, (ids, must) in specs.items()]


def languages_named(requirements: Sequence[ExtractedRequirement]) -> Tuple[List[str], List[str]]:
    """(languages named by must-haves, other languages named by nice-to-haves) as GitHub language names."""
    must = _unique([GITHUB_LANGUAGES.get(lang, lang) for r in requirements if r.kind == "must"
                    for lang in r.languages])
    nice = _unique([GITHUB_LANGUAGES.get(lang, lang) for r in requirements if r.kind != "must"
                    for lang in r.languages if GITHUB_LANGUAGES.get(lang, lang) not in must])
    return must, nice


def build_queries(requirements: Sequence[ExtractedRequirement], since: str,
                  max_queries: int = DEFAULT_MAX_QUERIES, stars: str = DEFAULT_STARS,
                  max_size_kb: int = DEFAULT_MAX_SIZE_KB) -> List[Query]:
    """The search queries for these requirements, most specific first, at most ``max_queries``."""
    filters = FILTERS.format(stars=stars, size_kb=int(max_size_kb), since=since)
    specs = term_specs(requirements)
    must_languages, nice_languages = languages_named(requirements)
    # must-have languages qualify every term query; a language only a nice-to-have names gets its own query
    language_slots: List[Optional[str]] = list(must_languages) or [None]
    out: List[Query] = []
    seen = set()

    def add(terms: List[str], ids: List[str], must: bool, language: Optional[str]) -> None:
        parts: List[str] = []
        if terms:
            parts.append(" ".join(_quote(t) for t in terms))
            parts.append(FIELDS)
        if language:
            parts.append("language:%s" % _quote(language))
        parts.append(filters)
        q = " ".join(parts)
        if q in seen:
            return
        seen.add(q)
        out.append(Query(id="Q%d" % (len(out) + 1), q=q, terms=list(terms), language=language,
                         requirement_ids=list(ids), must=must))

    if len(specs) >= 2:
        first, first_ids, first_must = specs[0]
        # pair it with the first term of another requirement (alternatives of one requirement are not ANDed)
        second, second_ids, second_must = next((s for s in specs[1:] if not set(s[1]) <= set(first_ids)),
                                               specs[1])
        for language in language_slots:
            add([first, second], _unique(first_ids + second_ids), first_must or second_must, language)
    for term, ids, must in specs:
        for language in language_slots:
            add([term], ids, must, language)
    for language in (must_languages if not specs else []) + nice_languages:
        ids = [r.id for r in requirements if language in [GITHUB_LANGUAGES.get(x, x) for x in r.languages]]
        add([], ids, any(r.kind == "must" for r in requirements if r.id in ids), language)
    return out[:max(0, int(max_queries))]
