"""Rank the candidates interviewed for one job, from their final reports only.

rank(job_description, reports) -> {"ranking": [{"candidate", "reason"}, ...]}, best fit first.

`rank` runs in a fresh process: nothing but the reports and the job description is available.
The features come from the report's standard fields (`verdict`, `skills`, `job_fit`); the extra
`ranking_features` field only fills in what the standard fields lack (standard fields win):

- verdict class: Author 0, Inconclusive 1, Not Author 2 (missing or unknown: Inconclusive);
- must-have job fit: the sum of the levels (null = 0) and how many reach `rank_must_level`;
- nice-to-have job fit: the sum of the levels;
- skills: the sum of the three skill levels;
- contradictions: contradicted turns (from `ranking_features`; 0 when unknown).

Sort key: (verdict class, -must sum, -must count, -nice sum, -skills sum, contradictions, candidate id).
Fluency, resume length and the number of projects are not features. Job-fit entries are matched to
the requirements of the job description by exact text, else by the best keyword overlap; the job
description gives each requirement its kind (must or nice). A malformed report counts as Inconclusive
with zero levels. The output does not depend on the order of the reports.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import heuristics as hz
from .ingest.jd import parse_jd
from .model import SKILL_AREAS
from .textutil import GENERIC_TERMS, normalize_space, one_line, term_set

VERDICT_CLASS = {"Author": 0, "Inconclusive": 1, "Not Author": 2}
_SKILL_LETTERS = (("ownership", "O"), ("understanding", "U"), ("design_reasoning", "D"))


def rank(job_description: Any, reports: Any) -> Dict[str, Any]:
    requirements = _requirements(job_description)
    rows = _rows(reports, requirements)
    rows.sort(key=lambda row: row.key)
    ranking = []
    for position, row in enumerate(rows, 1):
        ranking.append({"candidate": row.candidate, "reason": _reason(row, position, rows)})
    return {"ranking": ranking}


# ------------------------------------------------------------------------------------------ inputs


class _Req(object):
    def __init__(self, text: str, kind: str, keywords: Sequence[str]) -> None:
        self.text = text
        self.kind = kind if kind in ("must", "nice") else "must"
        self.norm = normalize_space(text)
        self.terms = _specific(set(keywords) | term_set(text))


def _requirements(job_description: Any) -> List[_Req]:
    """The requirements of the job description (empty when it cannot be read)."""
    path = job_description.get("path") if isinstance(job_description, dict) else job_description
    if not isinstance(path, str) or not path.strip():
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except (OSError, ValueError):
        return []
    try:
        jd = parse_jd(text)
    except Exception:  # noqa: BLE001 - a parser failure must not lose the ranking
        return []
    return [_Req(r.text, r.kind, r.keywords) for r in jd.requirements if isinstance(r.text, str) and r.text.strip()]


def _specific(words: Any) -> frozenset:
    return frozenset(w for w in words if isinstance(w, str) and len(w) > 2 and w not in GENERIC_TERMS)


def _level(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 4 else None


def _valid_level(value: Any) -> bool:
    return value is None or _level(value) is not None


# -------------------------------------------------------------------------------------------- rows


class _Row(object):
    """The ranking features of one candidate."""

    def __init__(self, candidate: str, report: Optional[Dict[str, Any]], requirements: List[_Req]) -> None:
        self.candidate = candidate
        report = report if isinstance(report, dict) else None
        extra = report.get("ranking_features") if report is not None else None
        extra = extra if isinstance(extra, dict) else {}
        self.malformed = report is None

        verdict = report.get("verdict") if report is not None else None
        if verdict not in VERDICT_CLASS:
            verdict = extra.get("verdict") if extra.get("verdict") in VERDICT_CLASS else None
            if verdict is None:
                self.malformed = True
                verdict = "Inconclusive"
        self.verdict = verdict
        self.vclass = VERDICT_CLASS[verdict]

        self.skills = self._skills(report, extra)
        self.must, self.nice = self._job_fit(report, extra, requirements)
        contradictions = extra.get("contradictions")
        self.contradictions = contradictions if isinstance(contradictions, int) and not isinstance(
            contradictions, bool) and contradictions >= 0 else 0

        threshold = hz.value("rank_must_level")
        self.must_sum = sum(level or 0 for level in self.must)
        self.must_count = sum(1 for level in self.must if level is not None and level >= threshold)
        self.nice_sum = sum(level or 0 for level in self.nice)
        self.skills_sum = sum(level or 0 for level in self.skills.values())
        self.key = self.key_with(self.vclass)

    def key_with(self, vclass: int) -> Tuple[Any, ...]:
        return (vclass, -self.must_sum, -self.must_count, -self.nice_sum, -self.skills_sum, self.contradictions,
                self.candidate)

    def _skills(self, report: Optional[Dict[str, Any]], extra: Dict[str, Any]) -> Dict[str, Optional[int]]:
        standard = report.get("skills") if report is not None else None
        fallback = extra.get("skills") if isinstance(extra.get("skills"), dict) else {}
        out: Dict[str, Optional[int]] = {}
        for area in SKILL_AREAS:
            entry = standard.get(area) if isinstance(standard, dict) else None
            if isinstance(entry, dict) and "level" in entry and _valid_level(entry.get("level")):
                out[area] = _level(entry.get("level"))
            else:
                self.malformed = True
                out[area] = _level(fallback.get(area))
        return out

    def _job_fit(self, report: Optional[Dict[str, Any]], extra: Dict[str, Any], requirements: List[_Req]
                 ) -> Tuple[List[Optional[int]], List[Optional[int]]]:
        entries = _entries(report.get("job_fit") if report is not None else None)
        if entries is None:
            entries = _entries(extra.get("job_fit")) or []
            if report is not None:
                self.malformed = True
        kinds: Dict[str, str] = {}
        listed = extra.get("job_fit") if isinstance(extra.get("job_fit"), list) else []
        for item in listed:
            if isinstance(item, dict) and isinstance(item.get("requirement"), str) and item.get("kind") in (
                    "must", "nice"):
                kinds.setdefault(normalize_space(item["requirement"]), item["kind"])
        if not requirements:
            # The job description could not be read: each report's own requirements stand in for it.
            must = [level for text, level in entries if kinds.get(normalize_space(text), "must") == "must"]
            nice = [level for text, level in entries if kinds.get(normalize_space(text), "must") == "nice"]
            return must, nice
        levels: List[Optional[int]] = [None] * len(requirements)
        for text, level in entries:
            index = _match(text, requirements)
            if index is not None and level is not None and (levels[index] is None or level > levels[index]):
                levels[index] = level
        must = [levels[i] for i, req in enumerate(requirements) if req.kind == "must"]
        nice = [levels[i] for i, req in enumerate(requirements) if req.kind == "nice"]
        return must, nice


def _entries(value: Any) -> Optional[List[Tuple[str, Optional[int]]]]:
    """(requirement text, level) of a job_fit list, or None when it is not a list."""
    if not isinstance(value, list):
        return None
    out = []
    for item in value:
        if isinstance(item, dict) and isinstance(item.get("requirement"), str) and item["requirement"].strip():
            out.append((item["requirement"], _level(item.get("level"))))
    return out


def _match(text: str, requirements: List[_Req]) -> Optional[int]:
    """Index of the requirement with exactly this text, else the one sharing the most keywords."""
    norm = normalize_space(text)
    for index, req in enumerate(requirements):
        if req.norm == norm:
            return index
    words = _specific(term_set(text))
    best, best_index = 0, None
    for index, req in enumerate(requirements):
        overlap = len(words & req.terms)
        if overlap > best:
            best, best_index = overlap, index
    return best_index


def _rows(reports: Any, requirements: List[_Req]) -> List[_Row]:
    """One row per candidate id; a duplicated id keeps its best report (deterministic, order-free)."""
    grouped: Dict[str, List[Any]] = {}
    for item in reports if isinstance(reports, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        candidate = item.get("candidate")
        if isinstance(candidate, bool) or candidate is None:
            continue
        if not isinstance(candidate, str):
            candidate = str(candidate)
        if not candidate.strip():
            continue
        grouped.setdefault(candidate, []).append(item.get("report"))
    rows = []
    for candidate in sorted(grouped):
        options = [(_Row(candidate, report, requirements), _canonical(report)) for report in grouped[candidate]]
        options.sort(key=lambda pair: (pair[0].key, pair[1]))
        rows.append(options[0][0])
    return rows


def _canonical(report: Any) -> str:
    try:
        return json.dumps(report, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(report)


# ----------------------------------------------------------------------------------------- reasons


def _reason(row: _Row, position: int, rows: List[_Row]) -> str:
    parts = [row.verdict]
    if row.malformed:
        parts.append("report incomplete: a missing verdict counts as Inconclusive and a missing level as 0")
    threshold = hz.value("rank_must_level")
    if row.must:
        parts.append("must-have job fit %s (%d of %d at level %d+)" % (
            _levels(row.must), row.must_count, len(row.must), threshold))
    else:
        parts.append("no must-have job fit levels")
    if row.nice:
        parts.append("nice-to-have %s" % _levels(row.nice))
    parts.append("skills %s" % " ".join("%s%s" % (letter, _show(row.skills.get(area)))
                                         for area, letter in _SKILL_LETTERS))
    parts.append("no contradictions" if not row.contradictions else "%d contradiction%s" % (
        row.contradictions, "" if row.contradictions == 1 else "s"))
    if row.vclass == VERDICT_CLASS["Inconclusive"]:
        parts.append(_uncertainty(row, position, rows))
    return one_line("; ".join(parts), 400)


def _uncertainty(row: _Row, position: int, rows: List[_Row]) -> str:
    """Where the open authorship question matters for this candidate's position."""
    others = [other for other in rows if other is not row]

    def place(vclass: int) -> int:
        key = row.key_with(vclass)
        return 1 + sum(1 for other in others if other.key < key)

    if_author, if_not = place(VERDICT_CLASS["Author"]), place(VERDICT_CLASS["Not Author"])
    if if_author == if_not:
        return "authorship is open, but the position (%s) would not change either way" % _ordinal(position)
    return "would rank %s if confirmed as author, %s if not" % (_ordinal(if_author), _ordinal(if_not))


def _levels(levels: Sequence[Optional[int]]) -> str:
    return "/".join(_show(level) for level in levels)


def _show(level: Optional[int]) -> str:
    return "-" if level is None else str(level)


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "%d%s" % (n, suffix)
