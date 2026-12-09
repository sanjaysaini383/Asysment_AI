"""Interview flow: what to ask next, which question an answer belongs to, feedback and live notes.

    suggest(prep, state)          the next question with a one-line reason; null at the 10-question
                                  limit, when nothing is left, or in AI-only mode once the evidence is enough
    asked(prep, state, text)      the question really asked: our suggestion or the interviewer's own
    record(prep, state, answer)   judges the answer against that question (copilot.judge): feedback reply
    notes(prep, state)            live notes: verified / contradicted / unclear, each with evidence
    enough_evidence(prep, state)  the AI-only stop rule
    heuristic_records(prep, state) the interview-flow heuristics as applied, for the report

Selection policy (doc/PLAN.md section 6):
1. a follow-up (questions.followup) after a partial, weak or contradicted answer, at most
   `followup_max` per topic, and only while enough turns remain to still reach every area that has
   no turn yet;
2. otherwise the next planned question (questions.schedule) whose area is not already well covered
   (`area_well_covered_turns` strong turns while another area has none);
3. otherwise the best remaining bank question for the area with the least evidence;
4. otherwise a general question about a project, and only then nothing.
No question id is suggested twice. Answers steer this only through the judge's outcome;
instruction-like text in an answer never rewards the candidate (the judge ignores it) and is only
noted for the interviewer here.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import config, heuristics, judge, questions
from . import evidence as ev
from .model import AREAS, SKILL_AREAS, HeuristicRecord, InterviewState, Judgement, Prep, ProjectPrep, Question
from .sanitize import is_instruction_like
from .textutil import (GENERIC_TERMS, clip_quote, find_quote, first_words, fuzzy_member, group_present, nfkc,
                       normalize_space, one_line, sentences, term_set, terms, unique)

_AREA_LABELS = {"ownership": "ownership", "understanding": "understanding",
                "design_reasoning": "design reasoning", "job_fit": "job fit"}
_LEVEL_WORDS = {1: "what the project does", 2: "how it works", 3: "why it was built this way",
                4: "how to extend or adapt it"}
_FOLLOW_UP_OUTCOMES = ("partial", "weak", "contradicted")
_PROBE_KINDS = ("claim_probe", "contradiction_probe")
_QUESTION_CHARS = 500
_NOTE_CHARS = 400
_NOTE_EVIDENCE = 6
_MAX_UNVERIFIABLE = 5

# Last resort when no prepared question is left: (area, level, template).
_GENERIC = (
    ("understanding", 1, "In a few sentences, what does {project} do, and who is it for?"),
    ("ownership", 2, "Which part of {project} did you write yourself, and which change took you the longest?"),
    ("design_reasoning", 3, "Why did you build {project} the way you did, and what would you do differently now?"),
    ("job_fit", 2, "Which part of {project} is closest to the work in this job, and why?"),
    ("understanding", 2, "Walk me through what happens in {project}, step by step, when it runs."),
    ("design_reasoning", 4, "How would you change {project} if it had to handle ten times more data?"),
)


# ============================================================================================ suggest


def suggest(prep: Prep, state: InterviewState) -> Dict[str, Any]:
    """The next suggested question: {"question", "reason", "area", "project", "evidence"}."""
    limit = config.QUESTION_LIMIT
    if state.turn >= limit:
        state.suggested = None
        return {"question": None, "reason": "The %d-question limit is reached." % limit}
    ai_only = _mode(prep, state) == "ai_only"
    pool = _Pool(prep, state)
    if ai_only:
        reason = _stop_reason(prep, state, pool)
        if reason is None and state.ended:
            reason = "The interview has already ended."
        if reason is not None:
            state.ended = True
            state.suggested = None
            return {"question": None, "reason": reason}
    pick = (_pick_follow_up(prep, state, pool) or _pick_reserved(state, pool)
            or (_pick_open_point(prep, state, pool) if ai_only else None) or _pick_scheduled(state, pool)
            or _pick_from_bank(state, pool) or _pick_generic(prep, state, pool))
    if pick is None:
        state.suggested = None
        if ai_only:
            state.ended = True
            return {"question": None, "reason": "Every prepared question has been asked, so the interview ends here."}
        return {"question": None,
                "reason": "Every prepared question has been asked; ask your own question or end the interview."}
    question, reason = pick
    state.suggested = question
    _suggested_ids(state).append(question.id)
    _state_list(state, "suggested_texts").append(_norm(_question_text(question)))
    reply: Dict[str, Any] = {"question": _question_text(question),
                             "reason": one_line(reason) or _default_reason(question)}
    if question.area in AREAS:
        reply["area"] = question.area
    project = one_line(question.project or "")
    if project:
        reply["project"] = project
    reply["evidence"] = _clean(prep, question.evidence)
    return reply


class _Pool(object):
    """Questions that may still be suggested: never asked, never suggested before, no repeated text."""

    def __init__(self, prep: Prep, state: InterviewState):
        self.prep = prep
        self.taken_ids: Set[str] = set(state.used) | set(_suggested_ids(state))
        self.taken_texts: Set[str] = set(_state_list(state, "suggested_texts"))
        for j in state.judgements:
            self.taken_texts.add(_norm(j.asked or ""))
            if j.question is not None:
                self.taken_texts.add(_norm(j.question.text or ""))
        self.taken_texts.discard("")
        self._schedule: Optional[List[Question]] = None
        self._bank: Optional[List[Question]] = None
        self._coverable: Optional[Set[str]] = None

    def fresh(self, question: Optional[Question]) -> bool:
        if question is None or not getattr(question, "id", None):
            return False
        text = _norm(getattr(question, "text", "") or "")
        return bool(text) and question.id not in self.taken_ids and text not in self.taken_texts

    def schedule(self) -> List[Question]:
        if self._schedule is None:
            try:
                planned = questions.schedule(self.prep) or []
            except Exception as exc:  # noqa: BLE001 - degrade to the bank instead of failing the call
                _log("questions.schedule failed: %r" % (exc,))
                planned = []
            self._schedule = [q for q in planned if q is not None]
        return self._schedule

    def bank(self) -> List[Question]:
        """Fresh bank questions in bank order."""
        if self._bank is None:
            self._bank = [q for q in self.prep.bank or [] if self.fresh(q) and q.area in AREAS]
        return self._bank

    def coverable(self) -> Set[str]:
        """Areas that still have a fresh prepared question."""
        if self._coverable is None:
            self._coverable = {q.area for q in self.schedule() + self.bank() if self.fresh(q) and q.area in AREAS}
        return self._coverable

    def project_available(self, project: ProjectPrep) -> bool:
        return any(self.fresh(q) and _same_project(q, project) for q in self.schedule() + self.bank())


def _pick_follow_up(prep: Prep, state: InterviewState, pool: _Pool) -> Optional[Tuple[Question, str]]:
    if not state.judgements:
        return None
    last = state.judgements[-1]
    if last.question is None or last.outcome not in _FOLLOW_UP_OUTCOMES:
        return None
    if last.outcome != "contradicted" and _is_empty(last):
        return None
    root = _root_id(prep, state, last.question)
    done = state.followups.get(root, 0)
    cap = int(heuristics.value("followup_max"))
    if done >= cap:
        return None
    remaining = config.QUESTION_LIMIT - state.turn
    if remaining - 1 < len(_uncovered_areas(state, pool)):
        return None
    try:
        question = questions.followup(prep, state, last)
    except Exception as exc:  # noqa: BLE001
        _log("questions.followup failed: %r" % (exc,))
        return None
    if question is None or not pool.fresh(question) or question.area not in AREAS:
        return None
    word = "contradicted" if last.outcome == "contradicted" else ("vague" if last.vague else last.outcome)
    base = one_line(question.reason or "") or "it goes deeper on the same point."
    reason = "Follow-up after the %s answer in turn %d (%d of at most %d on this topic): %s" % (
        word, last.turn, done + 1, cap, base)
    return question, reason


def _pick_reserved(state: InterviewState, pool: _Pool) -> Optional[Tuple[Question, str]]:
    """When the turns left are only just enough for the areas without a turn, ask one of those areas
    (planned question first, else the best bank question), so every area is covered within the limit."""
    uncovered = _uncovered_areas(state, pool)
    remaining = config.QUESTION_LIMIT - state.turn
    if not uncovered or remaining > len(uncovered):
        return None
    lead = "%d question%s left and no turn yet for %s." % (remaining, "" if remaining == 1 else "s",
                                                          ", ".join(_label(a) for a in uncovered))
    for question in pool.schedule():
        if pool.fresh(question) and question.area in uncovered:
            return question, "%s %s" % (lead, one_line(question.reason or "") or _default_reason(question))
    best: Optional[Tuple[Tuple[int, float, int], Question]] = None
    for index, question in enumerate(pool.bank()):
        if question.area not in uncovered:
            continue
        rank = (uncovered.index(question.area), -float(question.priority or 0.0), index)
        if best is None or rank < best[0]:
            best = (rank, question)
    if best is None:
        return None
    question = best[1]
    return question, "%s %s" % (lead, one_line(question.reason or "") or _default_reason(question))


def _pick_open_point(prep: Prep, state: InterviewState, pool: _Pool) -> Optional[Tuple[Question, str]]:
    """AI-only mode, from the minimum number of questions on: the first planned question (else the best
    bank question) that settles something still keeping the interview open, so it ends once the
    evidence is enough instead of after unrelated planned questions."""
    if state.turn + 1 < int(heuristics.value("ai_only_min_questions")):
        return None
    areas, projects = _open_points(prep, state, pool)
    if not areas and not projects:
        return None
    owned = _ownership_open(prep, state, pool)

    def helps(question: Question) -> bool:
        if question.area in areas:
            return True
        # A project that was already discussed but whose authorship was not tested needs an ownership
        # question; a project not discussed at all takes any question.
        def fits(p: ProjectPrep) -> bool:
            if p not in owned or question.kind in _OWNERSHIP_TEST_KINDS or question.area == "ownership":
                return True
            return not any(j.question is not None and _same_project(j.question, p) for j in state.judgements)

        return any(_same_project(question, p) and fits(p) for p in projects)

    names = [_label(a) for a in areas] + [p.project.name for p in projects]
    lead = "Still open before the interview can end: %s." % ", ".join(names)
    for question in pool.schedule():
        if pool.fresh(question) and question.area in AREAS and helps(question):
            return question, "%s %s" % (lead, one_line(question.reason or "") or _default_reason(question))
    best: Optional[Tuple[Tuple[float, int], Question]] = None
    for index, question in enumerate(pool.bank()):
        if helps(question):
            rank = (-float(question.priority or 0.0), index)
            if best is None or rank < best[0]:
                best = (rank, question)
    if best is None:
        return None
    return best[1], "%s %s" % (lead, one_line(best[1].reason or "") or _default_reason(best[1]))


def _pick_scheduled(state: InterviewState, pool: _Pool) -> Optional[Tuple[Question, str]]:
    turns = _area_turns(state)
    coverable = pool.coverable()
    for question in pool.schedule():
        if not pool.fresh(question) or question.area not in AREAS:
            continue
        if _well_covered(question.area, turns, coverable):
            continue
        return question, one_line(question.reason or "") or _default_reason(question)
    return None


def _pick_from_bank(state: InterviewState, pool: _Pool) -> Optional[Tuple[Question, str]]:
    available = pool.bank()
    if not available:
        return None
    turns = _area_turns(state)
    area = min(sorted({q.area for q in available}),
               key=lambda a: (len(turns[a]), _strong_count(turns[a]), AREAS.index(a)))
    best: Optional[Tuple[Tuple[float, int], Question]] = None
    for index, question in enumerate(available):
        if question.area != area:
            continue
        rank = (-float(question.priority or 0.0), index)
        if best is None or rank < best[0]:
            best = (rank, question)
    if best is None:
        return None
    question = best[1]
    reason = "%s has the least evidence so far. %s" % (
        _label(area).capitalize(), one_line(question.reason or "") or _default_reason(question))
    return question, reason


def _pick_generic(prep: Prep, state: InterviewState, pool: _Pool) -> Optional[Tuple[Question, str]]:
    turns = _area_turns(state)
    order = sorted(AREAS, key=lambda a: (len(turns[a]), AREAS.index(a)))
    projects: List[Optional[ProjectPrep]] = list(prep.projects) or [None]
    for area in order:
        for project in projects:
            name = project.project.name if project is not None else "your main project"
            for index, (template_area, level, template) in enumerate(_GENERIC):
                if template_area != area:
                    continue
                text = template.format(project=name)
                qid = "q:generic:%s:%d" % (_slug(name), index)
                if qid in pool.taken_ids or _norm(text) in pool.taken_texts:
                    continue
                base = _free_question(prep, text)
                reason = "No prepared question is left for %s, so a general question keeps it covered." % _label(area)
                changes: Dict[str, Any] = {"id": qid, "text": text, "area": area, "level": level, "reason": reason,
                                           "parent_id": None}
                if project is not None:
                    changes["project"] = name
                    changes["repo"] = project.repo.name if project.repo is not None else None
                return dataclasses.replace(base, **changes), reason
    return None


def _well_covered(area: str, turns: Dict[str, List[Judgement]], coverable: Set[str]) -> bool:
    """`area_well_covered_turns` strong turns while another area that can still be covered has none."""
    if _strong_count(turns[area]) < int(heuristics.value("area_well_covered_turns")):
        return False
    return any(not turns[other] for other in AREAS if other != area and other in coverable)


def _uncovered_areas(state: InterviewState, pool: _Pool) -> List[str]:
    turns = _area_turns(state)
    coverable = pool.coverable()
    return [a for a in AREAS if not turns[a] and a in coverable]


# ============================================================================================== asked


def asked(prep: Prep, state: InterviewState, question_text: str) -> Dict[str, Any]:
    """Records the question really asked; the next answer is judged against it."""
    state.turn += 1
    text = normalize_space(question_text if isinstance(question_text, str) else "")
    suggestion = state.suggested
    wanted = _norm(text)
    own = suggestion is None or wanted not in (_norm(_question_text(suggestion)), _norm(suggestion.text or ""))
    question = _free_question(prep, text) if own or suggestion is None else suggestion
    state.current = question
    state.current_asked = text
    setattr(state, "own_question", own)
    state.used.append(question.id)
    return {}


# ============================================================================================= record


def record(prep: Prep, state: InterviewState, answer: str) -> Dict[str, Any]:
    """Judges the answer against the question asked: {"assessment", "follow_up", "evidence"}."""
    if not isinstance(answer, str):
        answer = "" if answer is None else str(answer)
    question = state.current
    asked_text = state.current_asked or ""
    own = bool(getattr(state, "own_question", False))
    if question is None:  # protocol violation: record without asked
        question = _free_question(prep, "")
        asked_text = ""
        own = True
    turn = state.turn
    if turn >= 1:
        prep.checker.add_answer(turn, answer)
    result = judge.judge(prep, state, question, asked_text, answer, turn, own)
    state.judgements.append(result)
    if question.parent_id:
        root = _root_id(prep, state, question)
        state.followups[root] = state.followups.get(root, 0) + 1
    state.current = None
    state.current_asked = None
    setattr(state, "own_question", False)
    assessment = one_line(result.assessment or "", 1000) or "Turn %d is recorded." % turn
    follow_up = one_line(result.follow_up or "", _QUESTION_CHARS) or None
    return {"assessment": assessment, "follow_up": follow_up, "evidence": _clean(prep, result.evidence)}


# ============================================================================================== notes


def notes(prep: Prep, state: InterviewState) -> Dict[str, Any]:
    """Live notes derived from the preparation and the judged turns. All three keys are always present."""
    book = _NoteBook(prep, answered=state.turn > 0 or bool(state.judgements))
    several = len(prep.projects) > 1
    for project in prep.projects:
        _static_notes(book, project)
    for judgement in state.judgements:
        if judgement.question is not None:
            _turn_notes(book, judgement, several)
    _claim_notes(book, prep, state)
    _coverage_notes(book, prep, state)
    return book.reply()


class _NoteBook(object):
    """Collects notes in order, enforcing the evidence rules of the harness and dropping duplicates."""

    def __init__(self, prep: Prep, answered: bool):
        self.prep = prep
        self.answered = answered
        self.groups: Dict[str, List[Dict[str, Any]]] = {"verified": [], "contradicted": [], "unclear": []}
        self._seen: Set[str] = set()

    def firm(self, group: str, text: str, items: Sequence[Any], fallback: str) -> None:
        """A verified or contradicted note. Without repository evidence (and, once an answer was recorded,
        conversation evidence) it goes under unclear with the `fallback` wording instead."""
        cleaned = _clean(self.prep, items)
        if ev.has_repository(cleaned) and (not self.answered or ev.has_conversation(cleaned)):
            self._add(group, text, cleaned)
        else:
            self._add("unclear", fallback, cleaned)

    def soft(self, text: str, items: Sequence[Any] = ()) -> None:
        self._add("unclear", text, _clean(self.prep, items))

    def valid(self, item: Any) -> bool:
        return bool(_clean(self.prep, [item]))

    def _add(self, group: str, text: str, items: List[Dict[str, Any]]) -> None:
        flat = one_line(text, _NOTE_CHARS)
        if not flat or flat in self._seen:
            return
        self._seen.add(flat)
        self.groups[group].append({"text": flat, "evidence": _trim(items)})

    def reply(self) -> Dict[str, Any]:
        return {"verified": list(self.groups["verified"]), "contradicted": list(self.groups["contradicted"]),
                "unclear": list(self.groups["unclear"])}


def _static_notes(book: _NoteBook, p: ProjectPrep) -> None:
    """Concerns known before the interview: history signals, a failing build, text aimed at reviewers."""
    name = p.project.name
    repo, sig, build = p.repo, p.signals, p.build
    negatives = list(sig.negatives) if sig is not None else []
    if repo is not None and sig is not None and "bulk_import" in negatives:
        big = _largest_commit(repo)
        share = int(round(100 * float(sig.largest_commit_share or 0.0)))
        book.soft("%s: most of the code arrived in one commit (%d%% of all inserted lines, %d commit%s in total); "
                  "ownership has to be shown in the interview." % (name, share, sig.n_commits,
                                                                    "" if sig.n_commits == 1 else "s"),
                  [ev.commit(repo.name, big.sha)] if big is not None else [])
    if repo is not None and sig is not None and "timeline_mismatch" in negatives:
        detail = one_line(sig.timeline_detail or "", 200).rstrip(".")
        text = "%s: the commit history does not match the resume dates" % name
        text += (": %s." % detail) if detail else " (%s)." % (p.project.dates_text or "no dates given")
        items: List[Any] = [ev.commit(repo.name, c.sha) for c in _ends(repo.commits)]
        if p.project.dates_text:
            items.append(ev.resume(p.project.dates_text))
        book.soft(text, items)
    if repo is not None and sig is not None and "team_overclaim" in negatives:
        book.soft("%s: %d people committed to the repository, but the resume presents it as the candidate's own "
                  "work; ask which part they wrote." % (name, sig.n_authors),
                  [ev.commit(repo.name, c.sha) for c in _other_authors(repo, sig.candidate_author)])
    if build is not None:
        repo_name = repo.name if repo is not None else build.repo
        if build.status == "failure":
            line = build.error_lines[0] if build.error_lines else None
            quoted = ev.build(repo_name, line) if line else None
            claim = ", although a resume claim says it works" if "build_failure_claim" in negatives else ""
            book.soft("%s: the build fails (%s, exit code %s)%s; ask what happened." % (
                name, one_line(build.build_command or "build", 80), build.build_exit_code, claim),
                [quoted] if quoted is not None and book.valid(quoted) else [ev.build(repo_name)])
        elif build.tests_failed:
            summary = build.test_summary_line
            quoted = ev.build(repo_name, summary) if summary else None
            book.soft("%s: %d test%s fail in the run output." % (name, build.tests_failed,
                                                                 "" if build.tests_failed == 1 else "s"),
                      [quoted] if quoted is not None and book.valid(quoted) else [ev.build(repo_name)])
        elif build.run_exit_code not in (None, 0):
            line = build.error_lines[0] if build.error_lines else None
            quoted = ev.build(repo_name, line) if line else None
            book.soft("%s: it builds, but the run command fails (exit code %s); ask what happened." % (
                name, build.run_exit_code),
                [quoted] if quoted is not None and book.valid(quoted) else [ev.build(repo_name)])
    if repo is not None and repo.suspicious:
        book.soft("%s: the repository contains text addressed to automated reviewers; it was ignored and changes "
                  "nothing." % name, [_span_item(book.prep, repo, span) for span in repo.suspicious[:3]])


def _turn_notes(book: _NoteBook, j: Judgement, several: bool) -> None:
    q = j.question
    head = "Turn %d, %s" % (j.turn, _label(q.area))
    if several and q.project:
        head += " (%s)" % one_line(q.project, 60)
    quote = _answer_item(j)
    mine = [quote] if quote is not None else []
    base = list(q.evidence or []) + [item for fact in q.facts or [] for item in fact.evidence or []]
    if j.injection:
        book.soft("Turn %d contains instructions addressed to the system; they were ignored." % j.turn)
    if j.admissions:
        book.soft("%s: the candidate said someone else wrote, copied or generated part of the work." % head,
                  [ev.answer(j.turn, a) for a in j.admissions[:2]] + base)
    if j.contradictions or j.outcome == "contradicted":
        found = list(j.contradictions)[:3] or [("the answer contradicts what the code shows", list(j.evidence))]
        for text, items in found:
            body = one_line(text, 250).rstrip(".")
            book.firm("contradicted", "%s: %s." % (head, body), list(items or []) + list(j.evidence) + mine + base,
                      "%s: possible contradiction that the repository cannot confirm: %s." % (head, body))
        return
    if j.outcome == "strong":
        shown = _shown(j)
        matched = [ev.answer(j.turn, text) for _fid, text in j.matched[:3] if text]
        book.firm("verified", "%s: %s." % (head, shown), matched + list(j.evidence) + mine + base,
                  "%s: %s, but no repository evidence backs it." % (head, shown))
        return
    missing = "; ".join(_fact_texts(q, j.missed)[:2]) or "specific facts from the code"
    if _is_empty(j):
        if (j.answer or "").strip():
            book.soft("%s: the candidate said they did not know; still open: %s." % (head, missing), mine + base)
        else:
            book.soft("%s: no answer was given; still open: %s." % (head, missing), base)
        return
    if j.outcome == "partial":
        shown = "; ".join(_fact_texts(q, [fid for fid, _text in j.matched])[:2])
        word = "partly right" + ((" (" + shown + ")") if shown else "")
    else:
        word = "vague" if j.vague else "missing the expected facts"
    book.soft("%s: the answer was %s; still missing: %s." % (head, word, missing), mine + base)


def _claim_notes(book: _NoteBook, prep: Prep, state: InterviewState) -> None:
    """Resume claims. Before any answer the code is enough; afterwards a firm note also needs the turn
    that discussed the claim, otherwise it waits under unclear."""
    later: List[Tuple[str, List[Any]]] = []
    unverifiable: List[Tuple[str, List[Any]]] = []
    for p in prep.projects:
        for check in p.claims:
            claim = one_line(check.claim, 220)
            if not claim:
                continue
            if check.status in ("verified", "contradicted"):
                verified = check.status == "verified"
                label = "Resume claim verified in the code" if verified else "Resume claim contradicted by the code"
                why = "" if verified else _why(check.explanation)
                fallback = "Resume claim without citable repository evidence: %s%s" % (claim, why)
                if not book.answered:
                    book.firm(check.status, "%s: %s%s" % (label, claim, why), list(check.evidence), fallback)
                    continue
                hit = _claim_turn(state, p, check)
                if hit is None:
                    lead = "Checked in the code" if verified else "Contradicted by the code"
                    later.append(("%s, not yet discussed: %s%s" % (lead, claim, why), list(check.evidence)))
                    continue
                j, quote = hit
                items = list(check.evidence) + [ev.answer(j.turn, quote)]
                if verified and j.outcome not in ("strong", "partial"):
                    later.append(("Checked in the code, but the answer in turn %d did not show it: %s" % (
                        j.turn, claim), items))
                else:
                    book.firm(check.status, "%s and discussed in turn %d: %s%s" % (label, j.turn, claim, why),
                              items, fallback)
            elif len(unverifiable) < _MAX_UNVERIFIABLE:
                lead = "Not checkable in the code" if p.repo is not None else "No repository to check"
                unverifiable.append(("%s: %s" % (lead, claim), [ev.resume(check.claim)] + list(check.evidence)))
    for text, items in later + unverifiable:
        book.soft(text, items)


def _coverage_notes(book: _NoteBook, prep: Prep, state: InterviewState) -> None:
    turns = _area_turns(state)
    missing = []
    for area in AREAS:
        if turns[area]:
            continue
        label = _label(area)
        if area == "job_fit" and not prep.jd.requirements:
            label += " (the job description names no concrete requirement)"
        missing.append(label)
    if missing:
        book.soft("Not covered yet: %s." % ", ".join(missing))
    quiet = [p.project.name for p in prep.projects if p.repo is not None and not _project_has_turn(state, p)]
    if quiet:
        book.soft("No question yet about: %s." % ", ".join(quiet))


def _claim_turn(state: InterviewState, p: ProjectPrep, check) -> Optional[Tuple[Judgement, str]]:
    """(judgement, answer quote) of the answered turn on this project that discussed the claim: a turn
    whose question probed the claim, or whose answer names its key terms. A verified claim prefers a
    strong or partial answer; a contradicted claim prefers the turn that probed it; then the earliest."""
    wanted = _claim_terms(check)
    # A long claim is "discussed" only when the answer names three of its terms: two common words
    # ("drag", "card") are said about the project anyway.
    need = min(3 if len(wanted) >= 6 else 2, len(wanted))
    found: List[Tuple[Tuple[int, int, int], Judgement, str]] = []
    for j in state.judgements:
        answer = j.answer or ""
        if j.question is None or _is_empty(j) or not answer.strip() or not _same_project(j.question, p):
            continue
        pool = term_set(answer)
        hits = [t for t in wanted if fuzzy_member(t, pool) is not None]
        probe = j.question.kind in _PROBE_KINDS and _probes_claim(j.question, check)
        if not (probe or (need and len(hits) >= need)):
            continue
        quote = (find_quote(answer, hits) if hits else None) or first_words(answer, 25)
        if not quote:
            continue
        good = 0 if j.outcome in ("strong", "partial") else 1
        rank = (good, 0 if probe else 1, j.turn) if check.status == "verified" else (0 if probe else 1, good, j.turn)
        found.append((rank, j, clip_quote(quote, 200)))
    if not found:
        return None
    _rank, j, quote = min(found, key=lambda item: item[0])
    return j, quote


def _claim_terms(check) -> List[str]:
    """Specific terms of a claim (its topics when given), used to see whether an answer discussed it."""
    out: List[str] = []
    for source in (" ".join(check.topics or []), check.claim or ""):
        out = [t for t in unique(terms(source)) if t not in GENERIC_TERMS and (len(t) > 2 or t.isdigit())]
        if out:
            break
    return out[:8]


def _probes_claim(question: Question, check) -> bool:
    claim = _norm(check.claim or "")
    if not claim:
        return False
    for item in question.evidence or []:
        if isinstance(item, dict) and item.get("type") == "resume":
            quote = _norm(item.get("quote") or "")
            if quote and (quote in claim or claim in quote):
                return True
    return claim in _norm("%s %s" % (question.text or "", question.reason or ""))


def _shown(j: Judgement) -> str:
    texts = _fact_texts(j.question, [fid for fid, _text in j.matched])
    body = ("showed " + "; ".join(texts[:3])) if texts else "answered with project-specific detail"
    if j.level_shown:
        body += " (level %d)" % j.level_shown
    return body


def _fact_texts(question: Question, ids: Sequence[str]) -> List[str]:
    wanted = set(ids)
    out = []
    for fact in question.facts or []:
        if fact.id in wanted:
            text = one_line(fact.text or "", 120).rstrip(" .;:")
            if text:
                out.append(text)
    return unique(out)


def _answer_item(j: Judgement) -> Optional[Dict[str, Any]]:
    """An answer quote for a turn: its first words, or its first sentence that is not instruction-like."""
    text = j.answer or ""
    if j.turn < 1 or not text.strip():
        return None
    if j.injection:
        quote = next((s for s in sentences(text) if not is_instruction_like(s)), None)
    else:
        quote = first_words(text, 25)
    return ev.answer(j.turn, clip_quote(quote, 200)) if quote else None


def _why(explanation: Optional[str]) -> str:
    text = one_line(explanation or "", 160).rstrip(".")
    return (" (%s)" % text) if text else ""


def _largest_commit(repo):
    best, best_rank = None, None
    for index, c in enumerate(repo.commits):
        rank = (-int(c.insertions or 0), index)
        if best_rank is None or rank < best_rank:
            best, best_rank = c, rank
    return best


def _ends(commits) -> List[Any]:
    if not commits:
        return []
    return [commits[0]] if len(commits) == 1 else [commits[0], commits[-1]]


def _other_authors(repo, candidate: Optional[str], limit: int = 3) -> List[Any]:
    """First commit of each author other than the candidate, oldest first."""
    seen: Set[str] = set()
    out = []
    for c in repo.commits:
        name = c.author_name or c.author_email
        if not name or name in seen or (candidate and candidate in (c.author_name, c.author_email)):
            continue
        seen.add(name)
        out.append(c)
        if len(out) >= limit:
            break
    return out


def _span_item(prep: Prep, repo, span) -> Optional[Dict[str, Any]]:
    path = span.path or ""
    if path.startswith("<commit:") and path.endswith(">"):
        return ev.commit(repo.name, path[len("<commit:"):-1])
    return prep.checker.code_range(repo.name, path, span.start_line, span.end_line)


# ============================================================================================ stop rule


def enough_evidence(prep: Prep, state: InterviewState) -> bool:
    """AI-only stop rule. Enough evidence when, after at least `ai_only_min_questions` questions, every
    skill area, job fit (or every must-have requirement, through answered turns whose questions target or
    name it) and every project with a repository is settled, and ownership has `ai_only_ownership_turns`
    answered turns; or when the last `empty_streak_stop` answers were all empty or "I don't know".
    Settled: an answered (non-empty) turn, or two turns, or no prepared question left for it, so a
    single empty answer never closes an area. Never before the first question."""
    return _stop_reason(prep, state) is not None


def _stop_reason(prep: Prep, state: InterviewState, pool: Optional[_Pool] = None) -> Optional[str]:
    if state.turn < 1 or not state.judgements:
        return None
    streak = int(heuristics.value("empty_streak_stop"))
    recent = state.judgements[-streak:] if streak > 0 else []
    if streak > 0 and state.turn >= 3 and len(recent) >= streak and all(_is_empty(j) for j in recent):
        return ("The last %d answers were empty or \"I don't know\", so more questions would not add evidence."
                % streak)
    if state.turn < int(heuristics.value("ai_only_min_questions")):
        return None
    pool = pool if pool is not None else _Pool(prep, state)
    areas, projects = _open_points(prep, state, pool)
    if areas or projects:
        return None
    turns = _area_turns(state)
    ownership = _answered_count(turns["ownership"])
    parts = ["each skill area has been asked", "ownership has %d answered turn%s" % (
        ownership, "" if ownership == 1 else "s"), _job_status(prep, state, turns, pool.coverable()) or ""]
    if any(p.repo is not None for p in prep.projects):
        parts.append("every project with a repository was discussed")
    return one_line("Enough evidence after %d questions: %s and %s." % (state.turn, ", ".join(parts[:-1]),
                                                                      parts[-1]))


def _open_points(prep: Prep, state: InterviewState, pool: _Pool) -> Tuple[List[str], List[ProjectPrep]]:
    """What still keeps an AI-only interview open: areas (in AREAS order) and projects with a repository."""
    coverable = pool.coverable()
    turns = _area_turns(state)
    wanted = {area for area in SKILL_AREAS if not _settled(turns[area], area in coverable)}
    if _answered_count(turns["ownership"]) < int(heuristics.value("ai_only_ownership_turns")) \
            and "ownership" in coverable:
        wanted.add("ownership")
    if _job_status(prep, state, turns, coverable) is None:
        wanted.add("job_fit")
    projects = []
    owned = _ownership_open(prep, state, pool)
    for p in prep.projects:
        if p.repo is None:
            continue
        on_project = [j for j in state.judgements if j.question is not None and _same_project(j.question, p)]
        # Author needs `author_min_positive` good answers on a project: keep it open until it had that
        # many answered turns (or three turns, or nothing left to ask), so it is not left Inconclusive
        # just because the interview ended early.
        enough = _answered_count(on_project) >= int(heuristics.value("author_min_positive")) \
            or len(on_project) >= 3 or not pool.project_available(p)
        if not enough or p in owned:
            projects.append(p)
    return [a for a in AREAS if a in wanted], projects


# Questions that test whether the candidate wrote the project (not only whether they understand it).
_OWNERSHIP_TEST_KINDS = ("history_fix", "history_change", "history_order", "team_part", "contradiction_probe")


def _ownership_open(prep: Prep, state: InterviewState, pool: _Pool) -> List[ProjectPrep]:
    """Projects with a repository whose authorship was not tested yet although an ownership question is
    ready for them: an AI-only interview does not end before each one got that question (within 10)."""
    out = []
    for p in prep.projects:
        if p.repo is None:
            continue
        tested = any(j.question is not None and _same_project(j.question, p) and
                     (j.question.kind in _OWNERSHIP_TEST_KINDS or j.question.area == "ownership")
                     for j in state.judgements)
        if tested:
            continue
        if any(pool.fresh(q) and _same_project(q, p) and (q.kind in _OWNERSHIP_TEST_KINDS or q.area == "ownership")
               for q in pool.schedule() + pool.bank()):
            out.append(p)
    return out


def _job_status(prep: Prep, state: InterviewState, turns: Dict[str, List[Judgement]],
                coverable: Set[str]) -> Optional[str]:
    """Why job fit no longer keeps the interview open, or None while it does."""
    if _answered_count(turns["job_fit"]):
        return "job fit has an answered turn"
    if "job_fit" not in coverable:
        return "no job-fit question is left"
    if _musts_covered(prep, state):
        return "the must-have requirements are covered by answered turns"
    if len(turns["job_fit"]) >= 2:
        return "job fit was asked twice"
    return None


def _settled(judgements: Sequence[Judgement], more_available: bool) -> bool:
    """An area or project is settled by an answered turn, by two turns, or when nothing is left to ask."""
    return _answered_count(judgements) > 0 or len(judgements) >= 2 or not more_available


def _answered_count(judgements: Sequence[Judgement]) -> int:
    return sum(1 for j in judgements if not _is_empty(j))


def _musts_covered(prep: Prep, state: InterviewState) -> bool:
    musts = [r for r in prep.jd.requirements if r.kind == "must"]
    return all(any(_covers(prep, j, r) for j in state.judgements) for r in musts)


def _covers(prep: Prep, j: Judgement, requirement) -> bool:
    """An answered turn covers a requirement when its question targets it or names its label. Only the
    question counts, never the answer, so naming requirements in an answer cannot end the interview."""
    if j.question is None or _is_empty(j):
        return False
    if j.question.requirement_id == requirement.id:
        return True
    label = unique(terms(requirement.label or "")) or list(requirement.keywords[:1])
    return group_present(label, term_set("%s %s" % (j.question.text or "", j.asked or "")))


def heuristic_records(prep: Prep, state: InterviewState) -> List[HeuristicRecord]:
    """The interview-flow heuristics as applied in this interview (for report.heuristics)."""
    out: List[HeuristicRecord] = []
    cap = int(heuristics.value("followup_max"))
    for root in sorted(state.followups):
        count = state.followups[root]
        out.append(heuristics.record("followup_max", count,
                                     "limit reached on this topic" if count >= cap else "within the limit",
                                     subject="topic %s" % root))
    turns = _area_turns(state)
    well = int(heuristics.value("area_well_covered_turns"))
    for area in AREAS:
        strong = _strong_count(turns[area])
        if strong >= well:
            out.append(heuristics.record("area_well_covered_turns", strong, "area well covered",
                                         subject=_label(area)))
    if _mode(prep, state) == "ai_only":
        minimum = int(heuristics.value("ai_only_min_questions"))
        out.append(heuristics.record("ai_only_min_questions", state.turn,
                                     "minimum reached" if state.turn >= minimum else "below the minimum"))
        need = int(heuristics.value("ai_only_ownership_turns"))
        ownership = _answered_count(turns["ownership"])
        out.append(heuristics.record("ai_only_ownership_turns", ownership,
                                     "enough answered ownership turns" if ownership >= need
                                     else "too few answered ownership turns"))
        stop = int(heuristics.value("empty_streak_stop"))
        streak = 0
        for j in reversed(state.judgements):
            if not _is_empty(j):
                break
            streak += 1
        out.append(heuristics.record("empty_streak_stop", streak,
                                     "the empty answers ended the interview" if streak >= stop
                                     else "no stop from empty answers"))
    return out


# ============================================================================================ helpers


def _mode(prep: Prep, state: InterviewState) -> str:
    return getattr(state, "mode", None) or getattr(prep, "mode", None) or "copilot"


def _suggested_ids(state: InterviewState) -> List[str]:
    """Ids of every question suggested so far."""
    return _state_list(state, "suggested_ids")


def _state_list(state: InterviewState, name: str) -> List[str]:
    """A list kept on the state for this module (`suggested_ids`, `suggested_texts`); these are not
    fields of the shared model yet, so they are created on first use."""
    items = getattr(state, name, None)
    if not isinstance(items, list):
        items = []
        setattr(state, name, items)
    return items


def _free_question(prep: Prep, text: str) -> Question:
    """questions.from_free_text, or a bare question without an answer key if that fails."""
    try:
        question = questions.from_free_text(prep, text)
        if question is not None:
            return question
    except Exception as exc:  # noqa: BLE001 - keep the turn instead of failing the call
        _log("questions.from_free_text failed: %r" % (exc,))
    top = prep.projects[0] if prep.projects else None
    digest = hashlib.sha1(nfkc(text or "").encode("utf-8")).hexdigest()[:10]
    return Question(id="q:free:%s" % digest, text=one_line(text or "") or "(no question text)",
                    reason="The interviewer's own question.", area="understanding", level=2,
                    project=top.project.name if top is not None else "",
                    repo=top.repo.name if top is not None and top.repo is not None else None,
                    kind="free", facts=[], min_facts=1, evidence=[])


def _root_id(prep: Prep, state: InterviewState, question: Question) -> str:
    """Id of the question a chain of follow-ups started from."""
    known: Dict[str, Question] = {}
    for q in prep.bank or []:
        known.setdefault(q.id, q)
    for j in state.judgements:
        if j.question is not None:
            known[j.question.id] = j.question
    current, seen = question, set()
    while current.parent_id and current.id not in seen:
        seen.add(current.id)
        parent = known.get(current.parent_id)
        if parent is None:
            return current.parent_id
        current = parent
    return current.id


def _area_turns(state: InterviewState) -> Dict[str, List[Judgement]]:
    out: Dict[str, List[Judgement]] = {area: [] for area in AREAS}
    for j in state.judgements:
        area = getattr(j.question, "area", None)
        if area in out:
            out[area].append(j)
    return out


def _strong_count(judgements: Sequence[Judgement]) -> int:
    return sum(1 for j in judgements if j.outcome == "strong")


def _is_empty(j: Judgement) -> bool:
    return bool(j.empty or j.dont_know or j.outcome == "empty")


def _same_project(question: Question, p: ProjectPrep) -> bool:
    if question.project and question.project == p.project.name:
        return True
    return p.repo is not None and bool(question.repo) and question.repo == p.repo.name


def _project_has_turn(state: InterviewState, p: ProjectPrep) -> bool:
    return any(j.question is not None and _same_project(j.question, p) for j in state.judgements)


def _clean(prep: Prep, items: Optional[Sequence[Any]]) -> List[Dict[str, Any]]:
    """Valid evidence only (prep.checker), never an answer of turn 0."""
    out = []
    for item in prep.checker.clean([i for i in items or [] if i is not None]):
        if item.get("type") == "answer" and not (isinstance(item.get("turn"), int) and item["turn"] >= 1):
            continue
        out.append(item)
    return out


def _trim(items: List[Dict[str, Any]], limit: int = _NOTE_EVIDENCE) -> List[Dict[str, Any]]:
    """At most `limit` items, always keeping the first answer item and the first repository item."""
    if len(items) <= limit:
        return list(items)
    chosen: Set[int] = set()
    for kinds in (("answer",), ev.REPOSITORY_TYPES):
        for index, item in enumerate(items):
            if item.get("type") in kinds:
                chosen.add(index)
                break
    for index in range(len(items)):
        if len(chosen) >= limit:
            break
        chosen.add(index)
    return [items[i] for i in sorted(chosen)]


def _question_text(question: Question) -> str:
    return one_line(question.text or "", _QUESTION_CHARS)


def _default_reason(question: Question) -> str:
    level = question.level if question.level in _LEVEL_WORDS else 2
    return "Covers %s at level %d: %s." % (_label(question.area), level, _LEVEL_WORDS[level])


def _label(area: str) -> str:
    return _AREA_LABELS.get(area, area or "unknown area")


def _norm(text: str) -> str:
    return normalize_space(nfkc(text or "")).casefold()


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "project"


def _log(message: str) -> None:
    sys.stderr.write("interview: %s\n" % message)
    sys.stderr.flush()
