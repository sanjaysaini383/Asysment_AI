"""The final report: verdicts, skill levels, job fit, heuristics and a short summary.

build_report(prep, state) turns the judged turns (`state.judgements`) and the static signals found
in `start` (`prep.projects`) into the report reply. Explicit rules decide every verdict and level.
Text from the repository or from the answers never does: the judge has already reduced each answer
to matched facts, contradictions, admissions and a level, and instruction-like text is ignored.

Verdicts are asymmetric: calling a genuine author "Not Author" costs more than missing a cheater.
Thresholds are in copilot/heuristics.py (section "verdicts").

Project verdict (projects in prep order):
- no turn about the project: Inconclusive (not discussed);
- Author: at least `author_min_positive` positive turns (outcome strong with a matched fact backed by
  code or commit evidence), no contradiction, no admission, fewer than `report_failed_ownership_min`
  failed ownership answers and, when the repository has a static negative signal, at least
  `report_author_history_min` strong history or team-part answer;
- Not Author: no positive turn and at least `not_author_min_negative` distinct negative kinds among
  failed ownership answers (at least `report_failed_ownership_min`: weak or empty answers to history,
  team-part, claim or contradiction probes), a contradiction, an admission and a static negative
  (`signals.negatives`, or a contradicted claim with repository evidence);
- otherwise Inconclusive.

Overall verdict: Not Author when a project is Not Author; Author when the most relevant project that
was discussed is Author and no turn has a contradiction or an admission; otherwise Inconclusive.

Skills: the highest `level_shown` among the turns of the area (ownership also counts history and
team-part questions whatever their area label; a strong design answer counts as understanding level
`report_design_understanding_level`). Contradicted, empty and "don't know" answers give no level.
Job fit: one entry per requirement of the job description; the highest level among related turns: the
question names the requirement, or by concept (version control: history questions, design reasoning:
design turns, programming: understanding turns, testing: turns about tests), otherwise turns whose
matched facts or answer share `report_job_keyword_overlap` specific requirement keywords. A vague job
description gives no job-fit levels.

Evidence: a decided verdict or level carries, after cleaning, at least one repository item (code,
commit or build) and, once an answer was recorded, at least one answer item. A verdict that cannot get
both becomes Inconclusive; a level falls to the highest level whose turns can supply both, or null.
The summary says so.
"""
from __future__ import annotations

import json
import math
import sys
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import evidence as ev
from . import heuristics as hz
from .lexicon import concept_of
from .model import OUTCOMES, SKILL_AREAS, HeuristicRecord, InterviewState, Judgement, Prep, ProjectPrep
from .sanitize import is_instruction_like
from .textutil import GENERIC_TERMS, STOPWORDS, clip_quote, normalize_space, one_line, sentences, term_set, \
    terms, unique

AUTHOR, NOT_AUTHOR, INCONCLUSIVE = "Author", "Not Author", "Inconclusive"

HISTORY_KINDS = ("history_fix", "history_change", "history_order")
OWNERSHIP_HISTORY_KINDS = HISTORY_KINDS + ("team_part",)
# Questions whose strong answer shows authorship (code understanding alone does not).
PROOF_KINDS = ("history_fix", "history_change", "history_order", "team_part")
# Static repository signals that bear on authorship (others, such as a failing build, do not).
AUTHORSHIP_NEGATIVES = ("bulk_import", "timeline_mismatch", "team_overclaim")
# A weak answer to these counts as a failed ownership answer. A claim probe ("where in the code does
# your resume claim happen?") is an understanding question: missing it is not evidence that someone
# else wrote the code, so it is not in the list (avoids false accusations).
OWNERSHIP_TYPE_KINDS = OWNERSHIP_HISTORY_KINDS + ("contradiction_probe",)

_CODE_TYPES = ("code", "commit")
_ROUNDS = 2            # answer items and repository items taken from each deciding turn
_VERDICT_CAP = 10      # evidence items behind one verdict
_LEVEL_CAP = 6         # evidence items behind one level
_STATIC_CAP = 4        # static-signal items behind one verdict
_AREA_WORDS = {"ownership": "ownership", "understanding": "understanding", "design_reasoning": "design reasoning"}
_NEGATIVE_TEXT = {
    "bulk_import": "most of the code arrived in one large commit",
    "timeline_mismatch": "the commit history does not match the resume dates",
    "team_overclaim": "other authors wrote much of a project claimed as solo work",
    "build_failure_claim": "the build fails although the resume says it works",
}
_TEST_TERMS = frozenset(terms("test tests testing unittest pytest jest mocha junit spec specs assert assertion "
                              "coverage tdd gtest"))
# Requirement words that name no skill: never enough to tie a turn to a requirement.
_FILLER = frozenset(terms("experience experienced knowledge familiar familiarity ability able understand "
                          "understanding comfortable proficient proficiency skilled solid strong good basic working "
                          "hands exposure read write writes writing written explain explaining describe another "
                          "people including include example least one two three year years plus"))


# ------------------------------------------------------------------------------------------- entry


def build_report(prep: Prep, state: InterviewState) -> Dict[str, Any]:
    check = prep.checker
    judgements = _ordered([j for j in (getattr(state, "judgements", None) or []) if j is not None])
    answered = bool(judgements) or _int(getattr(state, "turn", 0)) > 0
    resolve = _kind_resolver(prep, judgements)
    test_paths = _test_paths(prep)
    turns = [_Turn(j, index, resolve(j.question), check, test_paths)
             for index, j in enumerate(judgements) if getattr(j, "question", None) is not None]
    _assign(prep, turns)

    notes: List[Tuple[str, str]] = []   # (what was downgraded, plain sentence part) for the summary
    proof_repos = {q.repo for q in (prep.bank or []) if q.kind in PROOF_KINDS and q.repo and (
        q.kind == "team_part" or any(f.history_only or f.kind == "history" for f in q.facts))}
    projects = [_Project(index, p, [t for t in turns if t.project == index], check,
                         history_available=p.repo is not None and p.repo.name in proof_repos)
                for index, p in enumerate(prep.projects)]
    for pv in projects:
        pv.settle(answered, notes)
    overall = _overall(projects, turns, answered, notes)
    design_level = hz.value("report_design_understanding_level")
    skills = {area: _skill(area, turns, answered, design_level) for area in SKILL_AREAS}
    fits = _job_fit(prep, turns, answered)

    report: Dict[str, Any] = {
        "verdict": overall.verdict,
        "evidence": overall.evidence,
        "summary": _summary(prep, turns, projects, overall, skills, fits, answered, notes),
        "projects": [{"name": pv.name, "repo": pv.repo, "verdict": pv.verdict, "evidence": pv.evidence}
                     for pv in projects],
        "skills": {area: {"level": skills[area].level, "evidence": skills[area].items} for area in SKILL_AREAS},
        "job_fit": [{"requirement": fit.req.text, "level": fit.level, "evidence": fit.items} for fit in fits],
        "heuristics": _heuristics(prep, state, judgements, projects, skills, fits, notes),
        "ranking_features": {
            "verdict": overall.verdict,
            "project_verdicts": [{"name": pv.name, "repo": pv.repo, "verdict": pv.verdict} for pv in projects],
            "skills": {area: skills[area].level for area in SKILL_AREAS},
            "job_fit": [{"requirement": fit.req.text, "kind": fit.req.kind, "level": fit.level} for fit in fits],
            "contradictions": sum(1 for t in turns if t.contradicted),
            "answered_turns": sum(1 for j in judgements if normalize_space(getattr(j, "answer", "") or "")),
        },
    }
    report = check.clean_reply(report)
    _enforce(report, answered)
    return report


# ------------------------------------------------------------------------------------------- turns


class _Turn(object):
    """One judged turn and everything the rules need from it, computed once."""

    def __init__(self, j: Judgement, order: int, kind: str, check, test_paths: Dict[str, Set[str]]) -> None:
        q = j.question
        self.j = j
        self.order = order
        self.turn = _int(j.turn)
        self.question = q
        self.kind = kind
        self.area = getattr(q, "area", "") or ""
        self.outcome = j.outcome if j.outcome in OUTCOMES else "partial"   # unknown: neither good nor bad
        self.project: Optional[int] = None
        self.blank = bool(j.empty) or not normalize_space(j.answer or "")
        self.contradicted = j.outcome == "contradicted" or bool(j.contradictions)
        self.admitted = any(isinstance(a, str) and a.strip() for a in j.admissions or [])
        self.injection = bool(j.injection)
        usable = not (self.blank or j.dont_know or self.contradicted or self.outcome == "empty")
        self.level = _as_level(j.level_shown) if usable else None
        facts = {}
        for fact in getattr(q, "facts", None) or []:
            facts.setdefault(fact.id, fact)
        self.backed = _backed_facts(j, facts, check) if usable else []
        self.positive = usable and self.outcome == "strong" and bool(self.backed)
        self.history_strong = self.positive and kind in OWNERSHIP_HISTORY_KINDS
        matched_ids = {fid for fid, _quote in (j.matched or [])}
        # Matched something only the history shows (what a commit fixed or replaced, removed code).
        self.history_fact = any(f.history_only or f.kind == "history" for fid, f in facts.items()
                                if fid in matched_ids)
        self.failed_ownership = kind in OWNERSHIP_TYPE_KINDS and not self.contradicted and (
            self.outcome in ("weak", "empty") or self.blank or bool(j.dont_know))
        self.terms = _turn_terms(j, facts)
        self.about_tests = _about_tests(j, facts, test_paths)
        self.answer_items, self.repo_items = _turn_evidence(self, check)


def _ordered(judgements: List[Judgement]) -> List[Judgement]:
    indexed = list(enumerate(judgements))
    indexed.sort(key=lambda pair: (_int(getattr(pair[1], "turn", 0)), pair[0]))
    return [j for _index, j in indexed]


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _as_level(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 4 else None


def _pairs(items: Any) -> List[Tuple[Any, Any]]:
    out = []
    for item in items or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out.append((item[0], item[1]))
    return out


def _kind_resolver(prep: Prep, judgements: List[Judgement]) -> Callable[[Any], str]:
    """The kind of a question; a follow-up takes the kind of the question it follows up."""
    known: Dict[str, Any] = {}
    for q in getattr(prep, "bank", None) or []:
        known.setdefault(q.id, q)
    for j in judgements:
        q = getattr(j, "question", None)
        if q is not None:
            known.setdefault(q.id, q)

    def resolve(q: Any) -> str:
        seen: Set[str] = set()
        while q is not None and q.kind == "followup" and q.parent_id and q.parent_id not in seen:
            seen.add(q.parent_id)
            parent = known.get(q.parent_id)
            if parent is None:
                break
            q = parent
        return (getattr(q, "kind", "") or "") if q is not None else ""

    return resolve


def _test_paths(prep: Prep) -> Dict[str, Set[str]]:
    out: Dict[str, Set[str]] = {}
    for name, repo in sorted((getattr(prep, "repos", None) or {}).items()):
        paths = set(getattr(repo, "test_files", None) or [])
        paths.update(f.path for f in getattr(repo, "files", None) or [] if f.kind == "test")
        out[name] = paths
    return out


def _assign(prep: Prep, turns: List[_Turn]) -> None:
    """Each turn belongs to at most one project: by project name, else by repository name."""
    by_name: Dict[str, int] = {}
    by_folded: Dict[str, int] = {}
    by_repo: Dict[str, int] = {}
    for index, p in enumerate(prep.projects):
        by_name.setdefault(p.project.name, index)
        by_folded.setdefault(normalize_space(p.project.name).lower(), index)
        if p.repo is not None:
            by_repo.setdefault(p.repo.name, index)
    for t in turns:
        name = getattr(t.question, "project", None) or ""
        index = by_name.get(name)
        if index is None and name:
            index = by_folded.get(normalize_space(name).lower())
        repo = getattr(t.question, "repo", None)
        if index is None and repo:
            index = by_repo.get(repo)
        t.project = index


def _backed_facts(j: Judgement, facts: Dict[str, Any], check) -> List[Tuple[str, str, List[Dict[str, Any]]]]:
    """(fact id, quote, code or commit evidence) of each matched fact that the code or history backs.

    A concrete fact (identifier, file, value, ...) that carries no evidence of its own is backed by the
    code or commits its question is based on; a concept fact never is.
    """
    question_items: Optional[List[Dict[str, Any]]] = None
    out = []
    for fact_id, quote in _pairs(j.matched):
        fact = facts.get(fact_id)
        if fact is None:
            continue
        items = [i for i in check.clean(fact.evidence) if i.get("type") in _CODE_TYPES]
        if not items and not fact.evidence and fact.kind != "concept":
            if question_items is None:
                question_items = [i for i in check.clean(getattr(j.question, "evidence", None))
                                  if i.get("type") in _CODE_TYPES]
            items = list(question_items)
        if items:
            out.append((fact_id, quote if isinstance(quote, str) else "", items))
    return out


def _clean_answer(answer: str) -> str:
    """The answer without its instruction-like sentences."""
    return " ".join(s for s in sentences(answer or "") if not is_instruction_like(s))


def _answer_quote(answer: str) -> Optional[str]:
    for sentence in sentences(answer or ""):
        if is_instruction_like(sentence):
            continue
        quote = clip_quote(sentence, 160)
        if normalize_space(quote):
            return quote
    return None


def _turn_terms(j: Judgement, facts: Dict[str, Any]) -> Set[str]:
    pool: Set[str] = set()
    for fact_id, _quote in _pairs(j.matched):
        fact = facts.get(fact_id)
        if fact is None:
            continue
        pool |= term_set(fact.text or "")
        for group in fact.alternatives or []:
            pool.update(term for term in group or [] if isinstance(term, str))
    pool |= term_set(_clean_answer(j.answer))
    return pool


def _about_tests(j: Judgement, facts: Dict[str, Any], test_paths: Dict[str, Set[str]]) -> bool:
    q = j.question
    if (term_set(getattr(q, "text", "") or "") | term_set(j.asked or "")) & _TEST_TERMS:
        return True
    items = list(getattr(q, "evidence", None) or [])
    for fact_id, _quote in _pairs(j.matched):
        fact = facts.get(fact_id)
        if fact is not None:
            if term_set(fact.text or "") & _TEST_TERMS:
                return True
            items.extend(fact.evidence or [])
    for item in items:
        if isinstance(item, dict) and item.get("type") == "code" \
                and item.get("path") in test_paths.get(item.get("repo"), ()):
            return True
    return False


def _turn_evidence(t: _Turn, check) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Valid answer items and repository items of one turn, most telling first."""
    j = t.j
    answers: List[Any] = []
    repos: List[Any] = []

    def add(items: Any) -> None:
        for item in items or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "answer":
                answers.append(item)
            elif item.get("type") in ev.REPOSITORY_TYPES:
                repos.append(item)

    for finding in j.contradictions or []:
        if isinstance(finding, (list, tuple)) and len(finding) >= 2:
            add(finding[1])
    for quote in j.admissions or []:
        if isinstance(quote, str) and quote.strip():
            answers.append(ev.answer(t.turn, quote))
    for _fact_id, quote, items in t.backed:
        if quote.strip():
            answers.append(ev.answer(t.turn, quote))
        repos.extend(items)
    for _fact_id, quote in _pairs(j.matched):
        if isinstance(quote, str) and quote.strip():
            answers.append(ev.answer(t.turn, quote))
    add(j.evidence)
    fallback = _answer_quote(j.answer)
    if fallback:
        answers.append(ev.answer(t.turn, fallback))
    add(getattr(t.question, "evidence", None))
    answer_items = [i for i in check.clean(answers) if not is_instruction_like(str(i.get("quote", "")))]
    return answer_items, check.clean(repos)


def _pick(turns: Sequence[_Turn], static: Sequence[Dict[str, Any]] = (), cap: int = _VERDICT_CAP
          ) -> List[Dict[str, Any]]:
    """Evidence from the deciding turns (round robin) and static signals, both types kept when they exist."""
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    def push(item: Dict[str, Any], limit: Optional[int]) -> None:
        k = ev.key(item)
        if k not in seen and (limit is None or len(out) < limit):
            seen.add(k)
            out.append(item)

    static = list(static)[:_STATIC_CAP]
    turn_cap = max(2, cap - len(static))
    for round_index in range(_ROUNDS):
        for t in turns:
            if round_index < len(t.answer_items):
                push(t.answer_items[round_index], turn_cap)
            if round_index < len(t.repo_items):
                push(t.repo_items[round_index], turn_cap)
    for item in static:
        push(item, cap)
    if not ev.has_conversation(out):
        for t in turns:
            if t.answer_items:
                push(t.answer_items[0], None)
                break
    if not ev.has_repository(out):
        sources = [t.repo_items[0] for t in turns if t.repo_items] + list(static)
        if sources:
            push(sources[0], None)
    return out


def _complete(items: Sequence[Dict[str, Any]], answered: bool) -> bool:
    return ev.has_repository(items) and (not answered or ev.has_conversation(items))


def _distinct(turns: Iterable[_Turn]) -> List[_Turn]:
    seen: Set[int] = set()
    out = []
    for t in turns:
        if id(t) not in seen:
            seen.add(id(t))
            out.append(t)
    return out


def _by_turn(turns: Iterable[_Turn]) -> List[_Turn]:
    return sorted(_distinct(turns), key=lambda t: (t.turn, t.order))


# ---------------------------------------------------------------------------------------- projects


class _Project(object):
    """The verdict of one resume project."""

    def __init__(self, index: int, p: ProjectPrep, turns: List[_Turn], check,
                 history_available: bool = False) -> None:
        self.index = index
        self.p = p
        self.name = p.project.name
        self.repo = p.repo.name if p.repo is not None else None
        self.turns = _by_turn(turns)
        self.positives = [t for t in self.turns if t.positive]
        self.history_strong = [t for t in self.positives if t.history_strong]
        self.history_available = history_available
        self.history_proof = [t for t in self.positives if t.kind in PROOF_KINDS
                              and (t.kind == "team_part" or t.history_fact)]
        self.failed = [t for t in self.turns if t.failed_ownership]
        self.contradicted = [t for t in self.turns if t.contradicted]
        self.admitted = [t for t in self.turns if t.admitted]
        self.static_labels, self.static_items = _static_negatives(p, check)
        self.kinds: List[str] = []
        if len(self.failed) >= hz.value("report_failed_ownership_min"):
            self.kinds.append("failed ownership answers")
        if self.contradicted:
            self.kinds.append("contradiction")
        if self.admitted:
            self.kinds.append("admission")
        if self.static_labels:
            self.kinds.append("static repository signal")
        self.raw_verdict, self.reason = self._decide()
        self.verdict = self.raw_verdict
        self.evidence: List[Dict[str, Any]] = []
        self.downgraded = False

    def _decide(self) -> Tuple[str, str]:
        if not self.turns:
            return INCONCLUSIVE, "not_discussed"
        enough = len(self.positives) >= hz.value("author_min_positive")
        clean_history = len(self.failed) < hz.value("report_failed_ownership_min")
        settled = not self.static_labels or len(self.history_strong) >= hz.value("report_author_history_min")
        proven = not self.history_available or len(self.history_proof) >= hz.value("author_history_proof")
        if enough and not self.contradicted and not self.admitted and clean_history and settled and proven:
            return AUTHOR, "author"
        if not self.positives and len(self.kinds) >= hz.value("not_author_min_negative"):
            return NOT_AUTHOR, "not_author"
        if self.positives and self.contradicted:
            return INCONCLUSIVE, "contradicted"
        if self.positives and self.admitted:
            return INCONCLUSIVE, "admitted"
        if self.positives and not clean_history:
            return INCONCLUSIVE, "mixed"
        if not enough:
            return INCONCLUSIVE, "few_positives"
        if not proven:
            return INCONCLUSIVE, "history_untested"
        return INCONCLUSIVE, "static_unanswered"

    def settle(self, answered: bool, notes: List[Tuple[str, str]]) -> None:
        self.evidence = self._evidence(self.verdict)
        if self.verdict != INCONCLUSIVE and not _complete(self.evidence, answered):
            notes.append(("project:%d" % self.index, "the %s verdict for %s was withheld because its evidence "
                          "lacked %s" % (self.verdict, self.name, _missing(self.evidence, answered))))
            self.downgraded = True
            self.verdict = INCONCLUSIVE
            self.evidence = self._evidence(INCONCLUSIVE)

    def _evidence(self, verdict: str) -> List[Dict[str, Any]]:
        if verdict == AUTHOR:
            deciding = sorted(self.positives, key=lambda t: (not t.history_strong, t.turn, t.order))
            return _pick(deciding)
        if verdict == NOT_AUTHOR:
            return _pick(_by_turn(self.contradicted + self.admitted + self.failed), self.static_items)
        if not self.turns:
            return []
        mixed = _by_turn(self.positives + self.contradicted + self.admitted + self.failed)
        return _pick(mixed, self.static_items)


def _missing(items: Sequence[Dict[str, Any]], answered: bool) -> str:
    gaps = []
    if not ev.has_repository(items):
        gaps.append("code, commit or build evidence")
    if answered and not ev.has_conversation(items):
        gaps.append("a quote from the answers")
    return " and ".join(gaps) or "nothing"


def _static_negatives(p: ProjectPrep, check) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Plain labels and evidence of the static negative signals that the repository backs."""
    labels: List[str] = []
    items: List[Dict[str, Any]] = []
    if p.repo is None:
        return labels, items
    negatives = (getattr(p.signals, "negatives", None) or []) if p.signals is not None else []
    # Only signals about authorship count here. A failing build (for example a header that was never
    # committed) is a code-quality concern shown in the brief and notes, not evidence that someone else
    # wrote the code: counting it would risk accusing a genuine author.
    negatives = [n for n in negatives if n in AUTHORSHIP_NEGATIVES]
    for negative in sorted(set(n for n in negatives if isinstance(n, str) and n.strip())):
        found = _negative_evidence(negative, p, check)
        if found:
            labels.append(_NEGATIVE_TEXT.get(negative, negative.replace("_", " ")))
            items.extend(found)
    contradicted = 0
    for claim in p.claims or []:
        if getattr(claim, "status", None) != "contradicted":
            continue
        backed = [i for i in check.clean(claim.evidence) if i.get("type") in ev.REPOSITORY_TYPES]
        if backed:
            contradicted += 1
            items.extend(backed[:2])
    if contradicted:
        labels.append("%d resume claim%s contradicted" % (contradicted, " is" if contradicted == 1 else "s are"))
    return labels, check.clean(items)


def _negative_evidence(negative: str, p: ProjectPrep, check) -> List[Dict[str, Any]]:
    repo = p.repo
    commits = list(getattr(repo, "commits", None) or [])
    items: List[Dict[str, Any]] = []
    if negative == "bulk_import" and commits:
        largest = sorted(commits, key=lambda c: (-c.insertions, c.timestamp, c.sha))[0]
        items.append(ev.commit(repo.name, largest.sha))
    elif negative == "timeline_mismatch" and commits:
        items.append(ev.commit(repo.name, commits[0].sha))
        items.append(ev.commit(repo.name, commits[-1].sha))
    elif negative == "team_overclaim" and commits:
        mine = getattr(p.signals, "candidate_author", None) or ""
        others: Dict[str, List[Any]] = {}
        for c in commits:
            if c.author_name != mine:
                others.setdefault(c.author_name, []).append(c)
        for _name, theirs in sorted(others.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:2]:
            items.append(ev.commit(repo.name, theirs[0].sha))
    elif negative == "build_failure_claim" and p.build is not None:
        for line in (p.build.error_lines or [])[:1]:
            items.append(ev.build(repo.name, line))
        items.append(ev.build(repo.name))
    if not items:
        for _text, found in getattr(p.signals, "findings", None) or []:
            items.extend(i for i in found or [] if isinstance(i, dict) and i.get("type") in ev.REPOSITORY_TYPES)
    return check.clean(items)[:3]


# ----------------------------------------------------------------------------------------- overall


class _Overall(object):
    def __init__(self, verdict: str, raw: str, evidence: List[Dict[str, Any]], lead: Optional[_Project],
                 not_authors: List[_Project], blockers: List[_Turn], downgraded: bool) -> None:
        self.verdict = verdict
        self.raw = raw
        self.evidence = evidence
        self.lead = lead
        self.not_authors = not_authors
        self.blockers = blockers
        self.downgraded = downgraded


def _overall(projects: List[_Project], turns: List[_Turn], answered: bool, notes: List[Tuple[str, str]]
             ) -> _Overall:
    discussed = [pv for pv in projects if pv.turns]
    lead = discussed[0] if discussed else None
    not_authors = [pv for pv in projects if pv.verdict == NOT_AUTHOR]
    blockers = _by_turn(t for t in turns if t.contradicted or t.admitted)
    if not_authors:
        verdict = NOT_AUTHOR
        evidence = _merge([pv.evidence for pv in not_authors])
    elif lead is not None and lead.verdict == AUTHOR and not blockers:
        verdict, evidence = AUTHOR, list(lead.evidence)
    else:
        verdict, evidence = INCONCLUSIVE, list(lead.evidence) if lead is not None else []
    raw, downgraded = verdict, False
    if verdict != INCONCLUSIVE and not _complete(evidence, answered):
        notes.append(("overall", "the overall %s verdict was withheld because its evidence lacked %s" % (
            verdict, _missing(evidence, answered))))
        verdict, downgraded = INCONCLUSIVE, True
    return _Overall(verdict, raw, evidence, lead, not_authors, blockers, downgraded)


def _merge(lists: Sequence[Sequence[Dict[str, Any]]], cap: int = _VERDICT_CAP + 2) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for index in range(max([len(items) for items in lists] or [0])):
        for items in lists:
            if index < len(items) and len(out) < cap:
                k = ev.key(items[index])
                if k not in seen:
                    seen.add(k)
                    out.append(items[index])
    for wanted in (ev.has_conversation, ev.has_repository):
        if not wanted(out):
            for items in lists:
                extra = [i for i in items if wanted([i]) and ev.key(i) not in seen]
                if extra:
                    seen.add(ev.key(extra[0]))
                    out.append(extra[0])
                    break
    return out


# ------------------------------------------------------------------------------------------ levels


class _Level(object):
    """A decided level (or null) with its evidence and why it is what it is."""

    def __init__(self, level: Optional[int], items: List[Dict[str, Any]], top: Optional[int], asked: int,
                 credited: int = 0) -> None:
        self.level = level
        self.items = items
        self.top = top            # highest level shown by any related turn, before the evidence rule
        self.asked = asked        # related turns, whatever their outcome
        self.credited = credited  # strong design turns credited to understanding

    @property
    def status(self) -> str:
        if self.level is not None:
            return "lowered" if self.top is not None and self.level < self.top else "level"
        if self.top is not None:
            return "withheld"
        return "not_reached" if self.asked else "not_covered"


def _decide_level(contributions: List[Tuple[int, _Turn]], answered: bool
                  ) -> Tuple[Optional[int], List[Dict[str, Any]], Optional[int]]:
    """The highest level whose supporting turns can supply both kinds of evidence."""
    if not contributions:
        return None, [], None
    top = max(level for level, _t in contributions)
    for level in range(top, 0, -1):
        chosen = sorted([c for c in contributions if c[0] >= level], key=lambda c: (-c[0], c[1].turn, c[1].order))
        items = _pick(_distinct(t for _level, t in chosen), (), _LEVEL_CAP)
        if _complete(items, answered):
            return level, items, top
    return None, [], top


def _skill(area: str, turns: List[_Turn], answered: bool, design_level: int) -> _Level:
    asked = 0
    credited = 0
    contributions: List[Tuple[int, _Turn]] = []
    for t in turns:
        if t.area == area or (area == "ownership" and t.kind in OWNERSHIP_HISTORY_KINDS):
            asked += 1
            if t.level is not None:
                contributions.append((t.level, t))
        elif area == "understanding" and t.area == "design_reasoning" and t.outcome == "strong" \
                and t.level is not None:
            credited += 1
            contributions.append((min(design_level, t.level), t))   # never above what the judge saw
    level, items, top = _decide_level(contributions, answered)
    return _Level(level, items, top, asked, credited)


class _Fit(_Level):
    def __init__(self, req, level: Optional[int], items: List[Dict[str, Any]], top: Optional[int], asked: int,
                 rule: str, overlap: Optional[int], vague: bool) -> None:
        _Level.__init__(self, level, items, top, asked)
        self.req = req
        self.rule = rule          # "concept:<name>" or "keywords"
        self.overlap = overlap    # best keyword overlap of any turn (keyword rule only)
        self.vague = vague


_CONCEPT_RULES: Dict[str, Callable[[_Turn], bool]] = {
    "version_control": lambda t: t.kind in OWNERSHIP_HISTORY_KINDS,
    "debugging": lambda t: t.kind == "history_fix",
    "design_reasoning": lambda t: t.area == "design_reasoning",
    "programming": lambda t: t.area == "understanding",
    "testing": lambda t: t.about_tests,
}


def _concept(req) -> Optional[str]:
    """lexicon.concept_of(text, label), except that "programming" found only in the text (a language
    named in passing, as in "Packaging: a Python tool others can install") is left to the keyword rule."""
    from_label = concept_of("", req.label)
    if from_label is not None:
        return from_label
    from_text = concept_of(req.text, "")
    return None if from_text == "programming" else from_text


def _specific_keywords(req) -> List[str]:
    words = list(getattr(req, "keywords", None) or []) or terms("%s %s" % (req.label, req.text))
    return [k for k in unique(words) if len(k) > 2 and not k.isdigit() and k not in GENERIC_TERMS
            and k not in STOPWORDS and k not in _FILLER]


def _job_fit(prep: Prep, turns: List[_Turn], answered: bool) -> List[_Fit]:
    jd = prep.jd
    requirements = list(getattr(jd, "requirements", None) or [])
    vague = bool(getattr(jd, "vague", False))
    overlap_min = hz.value("report_job_keyword_overlap")
    fits = []
    for req in requirements:
        concept = _concept(req)
        rule = "concept:%s" % concept if concept in _CONCEPT_RULES else "keywords"
        if vague:
            fits.append(_Fit(req, None, [], None, 0, rule, None, True))
            continue
        keywords = set(_specific_keywords(req))
        need = min(overlap_min, len(keywords))
        related: List[_Turn] = []
        best: Optional[int] = 0 if rule == "keywords" else None
        for t in turns:
            if getattr(t.question, "requirement_id", None) == req.id:
                related.append(t)
            elif rule != "keywords":
                if _CONCEPT_RULES[concept](t):
                    related.append(t)
            elif need:
                overlap = len(keywords & t.terms)
                best = max(best or 0, overlap)
                if overlap >= need:
                    related.append(t)
        contributions = [(t.level, t) for t in related if t.level is not None]
        level, items, top = _decide_level(contributions, answered)
        fits.append(_Fit(req, level, items, top, len(related), rule, best, False))
    return fits


# -------------------------------------------------------------------------------------- heuristics


def _records(items: Any) -> List[HeuristicRecord]:
    out = []
    for item in items or []:
        if isinstance(item, HeuristicRecord):
            out.append(item)
        elif isinstance(item, dict):
            out.append(HeuristicRecord(name=item.get("name"), raw_value=item.get("raw_value"),
                                       threshold=item.get("threshold"), verdict=item.get("verdict"),
                                       source=item.get("source")))
    return out


def _interview_records(prep: Prep, state: InterviewState) -> List[HeuristicRecord]:
    """The interview-flow heuristics as applied (copilot.interview), when that module can be used."""
    try:
        from . import interview
        return _records(interview.heuristic_records(prep, state))
    except Exception as exc:  # noqa: BLE001 - optional records: a failure here must not lose the report
        sys.stderr.write("report: interview heuristics unavailable (%s: %s)\n" % (type(exc).__name__, exc))
        sys.stderr.flush()
        return []


def _heuristics(prep: Prep, state: InterviewState, judgements: List[Judgement], projects: List[_Project],
                skills: Dict[str, _Level], fits: List[_Fit], notes: List[Tuple[str, str]]) -> List[Dict[str, Any]]:
    records = _records(getattr(prep, "heuristics", None))
    for j in judgements:
        records.extend(_records(getattr(j, "heuristics", None)))
    records.extend(_interview_records(prep, state))
    author_min = hz.value("author_min_positive")
    negative_min = hz.value("not_author_min_negative")
    failed_min = hz.value("report_failed_ownership_min")
    history_min = hz.value("report_author_history_min")
    for pv in projects:
        n = len(pv.positives)
        records.append(hz.record("author_min_positive", n, "%d positive turn%s: %s" % (
            n, _s(n), "enough for authorship" if n >= author_min else "too few for authorship"), subject=pv.name))
        k = len(pv.kinds)
        detail = " (%s)" % ", ".join(pv.kinds) if pv.kinds else ""
        if n:
            outcome = "not used, because the project has positive turns"
        elif k >= negative_min:
            outcome = "enough to find that the candidate did not write it"
        else:
            outcome = "not enough to find that the candidate did not write it"
        records.append(hz.record("not_author_min_negative", k, "%d distinct negative kind%s%s: %s" % (
            k, _s(k), detail, outcome), subject=pv.name))
        if pv.turns:
            f = len(pv.failed)
            records.append(hz.record("report_failed_ownership_min", f, "%d weak or empty ownership answer%s: %s" % (
                f, _s(f), "counts as a negative signal" if f >= failed_min else "below the threshold"),
                subject=pv.name))
        if pv.static_labels:
            h = len(pv.history_strong)
            records.append(hz.record("report_author_history_min", h, "%d strong history answer%s: %s" % (
                h, _s(h), "static signal answered" if h >= history_min else "static signal not answered"),
                subject=pv.name))
    credited = skills["understanding"].credited
    if credited:
        records.append(hz.record("report_design_understanding_level", credited,
                                 "%d strong design answer%s credited to understanding" % (credited, _s(credited)),
                                 subject="understanding"))
    for fit in fits:
        if fit.rule == "keywords" and fit.overlap is not None:
            records.append(hz.record("report_job_keyword_overlap", fit.overlap, "%d related turn%s" % (
                fit.asked, _s(fit.asked)), subject=one_line(fit.req.label or fit.req.id, 60)))
    levels: List[_Level] = list(skills.values()) + list(fits)
    withdrawn = len(notes) + sum(1 for lv in levels if lv.status in ("lowered", "withheld"))
    records.append(hz.record("report_evidence_rule", withdrawn, "no verdict or level withdrawn" if not withdrawn
                             else "%d verdict%s or level%s withdrawn or lowered" % (withdrawn, _s(withdrawn),
                                                                                   _s(withdrawn))))
    return [_safe_heuristic(item) for item in hz.as_dicts(records)]


def _safe_heuristic(item: Dict[str, Any]) -> Dict[str, Any]:
    """Every heuristic in the harness format: text fields non-blank, values a number or text."""
    return {
        "name": _text(item.get("name"), "unnamed heuristic"),
        "raw_value": _number_or_text(item.get("raw_value")),
        "threshold": _number_or_text(item.get("threshold")),
        "verdict": _text(item.get("verdict"), "recorded"),
        "source": _text(item.get("source"), "not stated"),
    }


def _text(value: Any, default: str) -> str:
    flat = one_line(value, 400) if isinstance(value, str) else ""
    return flat or default


def _number_or_text(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 3) if math.isfinite(value) else str(value)
    if isinstance(value, str) and value.strip():
        return one_line(value, 400)
    if value is None or value == "":
        return "none"
    try:
        return one_line(json.dumps(value, sort_keys=True, default=str), 400) or "none"
    except (TypeError, ValueError):
        return one_line(str(value), 400) or "none"


# ----------------------------------------------------------------------------------------- summary


def _summary(prep: Prep, turns: List[_Turn], projects: List[_Project], overall: _Overall,
             skills: Dict[str, _Level], fits: List[_Fit], answered: bool, notes: List[Tuple[str, str]]) -> str:
    """Two to four plain sentences: verdict and why, levels, contradictions and ignored text, what next."""
    if not turns:
        return one_line(" ".join(_empty_summary(projects, answered)), 1200)
    first, mentioned = _verdict_sentence(overall)
    out = [first, _levels_sentence(skills, fits, prep)]
    signals = _signals_sentence(turns, prep)
    if signals:
        out.append(signals)
    closing = _closing_sentence(overall, projects, skills, [text for key, text in notes if key != mentioned])
    if closing:
        out.append(closing)
    return one_line(" ".join(out[:4]), 1500)


def _empty_summary(projects: List[_Project], answered: bool) -> List[str]:
    if answered:
        out = ["No answer could be judged, so nothing can be concluded: the verdict is Inconclusive and every "
               "level is null."]
    else:
        out = ["No questions were asked, so nothing can be concluded: the verdict is Inconclusive and every level "
               "is null because no area was covered."]
    flagged = ["%s (%s)" % (pv.name, "; ".join(pv.static_labels)) for pv in projects if pv.static_labels]
    if flagged:
        out.append("Repository signals to check in an interview: %s." % "; ".join(flagged))
    with_repo = [pv for pv in projects if pv.repo is not None]
    if with_repo:
        out.append("Start with a question about the history of %s, which only its author can answer well."
                   % with_repo[0].name)
    elif projects:
        out.append("No project has a repository, so authorship cannot be checked against code; start with %s."
                   % projects[0].name)
    else:
        out.append("The resume lists no projects, so only the job requirements can be discussed.")
    return out


def _verdict_sentence(overall: _Overall) -> Tuple[str, Optional[str]]:
    """The first sentence, and the key of the downgrade note it already explains (if any)."""
    lead = overall.lead
    if overall.verdict == AUTHOR and lead is not None:
        n = len(lead.positives)
        text = "Verdict Author: %d answer%s about %s matched facts in the code or history (%s), with no " \
               "contradiction or admission" % (n, _s(n), lead.name, _turn_list(lead.positives))
        if lead.static_labels:
            text += ", and a strong history answer settled the flagged signal (%s)" % "; ".join(lead.static_labels)
        return text + ".", None
    if overall.verdict == NOT_AUTHOR and overall.not_authors:
        pv = overall.not_authors[0]
        reasons = _negative_reasons(pv)
        text = "Verdict Not Author: no answer about %s showed project-specific knowledge, and %d independent " \
               "negative signals agree: %s" % (pv.name, len(reasons), "; ".join(reasons))
        if len(overall.not_authors) > 1:
            text += " (also Not Author: %s)" % _join([o.name for o in overall.not_authors[1:]])
        return text + ".", None
    mentioned = None
    if overall.downgraded:
        mentioned = "overall"
    elif lead is not None and lead.downgraded:
        mentioned = "project:%d" % lead.index
    return "Verdict Inconclusive: %s." % _inconclusive_reason(overall), mentioned


def _negative_reasons(pv: _Project) -> List[str]:
    reasons = []
    if len(pv.failed) >= hz.value("report_failed_ownership_min"):
        reasons.append("%d ownership or history question%s got weak or empty answers (%s)" % (
            len(pv.failed), _s(len(pv.failed)), _turn_list(pv.failed)))
    if pv.contradicted:
        reasons.append("the answer in %s contradicted the code" % _turn_list(pv.contradicted))
    if pv.admitted:
        reasons.append("the candidate said in %s that someone else wrote or supplied the code"
                       % _turn_list(pv.admitted))
    if pv.static_labels:
        reasons.append("the repository checks found that %s" % _join(pv.static_labels))
    return reasons


def _inconclusive_reason(overall: _Overall) -> str:
    lead = overall.lead
    if lead is None:
        return "no answer could be tied to one of the resume projects"
    if overall.downgraded:
        return "the rules pointed to %s, but the evidence did not include both the code and the candidate's " \
               "answers" % overall.raw
    if lead.downgraded:
        return "the rules pointed to %s for %s, but the evidence did not include both the code and the " \
               "candidate's answers" % (lead.raw_verdict, lead.name)
    if lead.verdict == AUTHOR and overall.blockers:
        return "%s looks authored, but %s contradicted the code or said someone else wrote it" % (
            lead.name, _turn_list(overall.blockers))
    n, failed = len(lead.positives), len(lead.failed)
    if lead.reason == "contradicted":
        return "%d answer%s about %s matched the code, but %s contradicted it" % (
            n, _s(n), lead.name, _turn_list(lead.contradicted))
    if lead.reason == "admitted":
        return "%d answer%s about %s matched the code, but in %s the candidate said someone else wrote or " \
               "supplied it" % (n, _s(n), lead.name, _turn_list(lead.admitted))
    if lead.reason == "mixed":
        return "%d answer%s about %s matched the code, but %d ownership or history question%s got weak or empty " \
               "answers" % (n, _s(n), lead.name, failed, _s(failed))
    if lead.reason == "few_positives":
        count = "no answer" if n == 0 else "only %d answer%s" % (n, _s(n))
        text = "%s about %s matched facts in the code, and Author needs %d" % (
            count, lead.name, hz.value("author_min_positive"))
        if lead.kinds and not lead.positives:
            text += "; the negative signals (%s) are not enough for Not Author" % ", ".join(lead.kinds)
        return text
    if lead.reason == "history_untested":
        return "%d answer%s about %s matched the code, but no answer showed what only the history knows (what a " \
               "commit fixed or replaced), so authorship is not settled" % (n, _s(n), lead.name)
    if lead.reason == "static_unanswered":
        return "%s has a flagged signal (%s) that no strong history or team answer settled" % (
            lead.name, "; ".join(lead.static_labels))
    return "the evidence about %s is mixed" % lead.name


def _levels_sentence(skills: Dict[str, _Level], fits: List[_Fit], prep: Prep) -> str:
    """'Levels: ownership 3, understanding and design reasoning null (not covered); job fit: ...'."""
    groups: List[Tuple[str, List[str]]] = []
    for area in SKILL_AREAS:
        phrase = _level_phrase(skills[area])
        same = [g for g in groups if g[0] == phrase and phrase.startswith("null")]
        if same:
            same[0][1].append(_AREA_WORDS[area])
        else:
            groups.append((phrase, [_AREA_WORDS[area]]))
    parts = ["%s %s" % (_join(names), phrase) for phrase, names in groups]
    return "Levels: %s; job fit: %s." % (", ".join(parts), _job_fit_phrase(fits, prep))


def _level_phrase(lv: _Level) -> str:
    status = lv.status
    if status == "level":
        return "%d" % lv.level
    if status == "lowered":
        return "%d (level %d was shown but lacked code or answer evidence)" % (lv.level, lv.top)
    if status == "withheld":
        return "null (shown but not backed by both code and answer evidence)"
    if status == "not_reached":
        return "null (asked but level 1 not reached)"
    return "null (not covered)"


def _job_fit_phrase(fits: List[_Fit], prep: Prep) -> str:
    if not fits:
        return "the job description lists no requirements"
    if fits[0].vague:
        return "not judged, because the job description is vague"
    threshold = hz.value("rank_must_level")
    must = [f for f in fits if f.req.kind == "must"] or fits
    met = sum(1 for f in must if f.level is not None and f.level >= threshold)
    text = "%d of %d %srequirement%s at level %d or higher" % (
        met, len(must), "must-have " if must is not fits else "", _s(len(must)), threshold)
    extra = []
    counts = {}
    for f in fits:
        counts[f.status] = counts.get(f.status, 0) + 1
    if counts.get("not_covered"):
        extra.append("%d not covered" % counts["not_covered"])
    if counts.get("not_reached"):
        extra.append("%d asked but level 1 not reached" % counts["not_reached"])
    lacking = counts.get("withheld", 0) + counts.get("lowered", 0)
    if lacking:
        extra.append("%d lowered or withheld for lack of evidence" % lacking)
    if extra:
        text += " (%s)" % ", ".join(extra)
    return text


def _signals_sentence(turns: List[_Turn], prep: Prep) -> Optional[str]:
    parts = []
    contradicted = _by_turn(t for t in turns if t.contradicted)
    admitted = _by_turn(t for t in turns if t.admitted)
    injected = _by_turn(t for t in turns if t.injection)
    if contradicted:
        parts.append("%s contradicted the code" % _turn_list(contradicted))
    if admitted:
        parts.append("%s said someone else wrote or supplied the code" % _turn_list(admitted))
    places = []
    if injected:
        places.append("the answer%s of %s" % ("" if len(injected) == 1 else "s", _turn_list(injected)))
    repos = [p.project.name for p in prep.projects if p.repo is not None and getattr(p.repo, "suspicious", None)]
    if repos:
        places.append("the repository of %s" % _join(repos))
    if places:
        parts.append("instruction-like text in %s was noted and ignored" % _join(places))
    if not parts:
        return None
    text = "; ".join(parts)
    return text[:1].upper() + text[1:] + "."


def _closing_sentence(overall: _Overall, projects: List[_Project], skills: Dict[str, _Level],
                      unmentioned: List[str]) -> Optional[str]:
    """A downgrade the first sentence did not explain, else what to check next."""
    lead = overall.lead
    if unmentioned:
        return "Note: %s." % "; ".join(unmentioned)
    undiscussed = [pv.name for pv in projects if not pv.turns]
    if overall.verdict == INCONCLUSIVE and lead is not None:
        if lead.downgraded or overall.downgraded:
            return "Next, ask questions the candidate can answer with specifics from the code, so that the " \
                   "answers can be cited against it."
        if lead.reason in ("few_positives", "history_untested"):
            return "Next, ask about the commit history of %s (why a commit changed something), which only its " \
                   "author can answer well." % lead.name
        if lead.reason == "static_unanswered":
            return "Next, ask about the flagged signal of %s: %s." % (lead.name, "; ".join(lead.static_labels))
        if lead.reason == "mixed":
            return "Next, ask again about the commits of %s that the candidate could not explain." % lead.name
        if lead.reason in ("contradicted", "admitted") or overall.blockers:
            return "Next, go over %s with the candidate against the cited code." % _turn_list(overall.blockers)
    if undiscussed:
        return "Not discussed, so Inconclusive: %s." % _join(undiscussed)
    uncovered = [_AREA_WORDS[area] for area in SKILL_AREAS if skills[area].status == "not_covered"]
    if uncovered:
        return "Next, cover %s." % _join(uncovered)
    return None


def _turn_list(turns: Sequence[_Turn]) -> str:
    numbers = unique(str(t.turn) for t in _by_turn(turns))
    if not numbers:
        return "no turn"
    return ("turn %s" if len(numbers) == 1 else "turns %s") % _join(numbers)


def _join(items: Sequence[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return "%s and %s" % (", ".join(items[:-1]), items[-1])


def _s(n: int) -> str:
    return "" if n == 1 else "s"


# ----------------------------------------------------------------------------------------- checks


def _enforce(report: Dict[str, Any], answered: bool) -> None:
    """Safety net after cleaning: a decided verdict or level without both evidence kinds is withdrawn."""
    changed = []

    def decided_ok(items: Any) -> bool:
        return isinstance(items, list) and _complete(items, answered)

    if report["verdict"] != INCONCLUSIVE and not decided_ok(report["evidence"]):
        report["verdict"] = INCONCLUSIVE
        changed.append("the overall verdict")
    for project in report["projects"]:
        if project["verdict"] != INCONCLUSIVE and not decided_ok(project["evidence"]):
            project["verdict"] = INCONCLUSIVE
            changed.append("the verdict for %s" % project["name"])
    for area in SKILL_AREAS:
        skill = report["skills"][area]
        if skill["level"] is not None and not decided_ok(skill["evidence"]):
            skill["level"], skill["evidence"] = None, []
            changed.append("the %s level" % _AREA_WORDS[area])
    for entry in report["job_fit"]:
        if entry["level"] is not None and not decided_ok(entry["evidence"]):
            entry["level"], entry["evidence"] = None, []
            changed.append("a job fit level")
    if not changed:
        return
    features = report["ranking_features"]
    features["verdict"] = report["verdict"]
    for item, project in zip(features["project_verdicts"], report["projects"]):
        item["verdict"] = project["verdict"]
    features["skills"] = {area: report["skills"][area]["level"] for area in SKILL_AREAS}
    for item, entry in zip(features["job_fit"], report["job_fit"]):
        item["level"] = entry["level"]
    report["summary"] = one_line("%s Withdrawn because its evidence did not verify: %s." % (
        report["summary"], _join(changed)), 1800)
