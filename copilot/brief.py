"""The interviewer brief returned by `start`.

Every statement is backed by repository evidence (code, commit or build). Projects are
listed most relevant first; every project is still verified. Plain language, short.
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import evidence as ev
from . import questions
from .model import Finding, Prep, ProjectPrep
from .textutil import one_line

_MAX_STATEMENTS = 8


def build_brief(prep: Prep) -> Dict[str, Any]:
    projects = []
    for p in prep.projects:
        p.overview = overview(p)
        p.statements = statements(prep, p)
        projects.append({
            "name": p.project.name,
            "repo": p.repo.name if p.repo is not None else None,
            "overview": p.overview,
            "relevance": one_line(p.relevance_text or "No link to the job requirements was found.", 400),
            "build_status": p.build.status if p.build is not None else "unknown",
            "claims": [_claim(prep, p, c) for c in p.claims],
            "statements": [{"text": one_line(text, 400), "evidence": items} for text, items in p.statements],
        })
    reply = {"summary": summary(prep), "projects": projects, "plan": questions.plan(prep)}
    return prep.checker.clean_reply(reply)


def _claim(prep: Prep, p: ProjectPrep, check) -> Dict[str, Any]:
    items = prep.checker.clean(list(check.evidence))
    status = check.status
    if status in ("verified", "contradicted") and not ev.has_repository(items):
        status = "unverifiable"
    return {"claim": check.claim, "status": status, "evidence": items}


def overview(p: ProjectPrep) -> str:
    repo = p.repo
    if repo is None:
        what = p.project.tagline or "a project"
        return one_line("%s: %s. No repository is linked, so nothing can be checked in code." % (p.project.name, what),
                        500)
    parts: List[str] = []
    if repo.readme_summary is not None and repo.readme_summary.text.strip():
        parts.append(one_line(repo.readme_summary.text, 260).rstrip(".") + ".")
    elif p.project.tagline:
        parts.append("%s (from the resume)." % p.project.tagline.rstrip("."))
    code_files = [f for f in repo.files if f.kind == "code"]
    test_files = [f for f in repo.files if f.kind == "test"]
    lines = sum(f.lines for f in code_files)
    language = repo.primary_language or "unknown language"
    parts.append("Mostly %s: %d code file%s (%d lines) and %d test file%s." % (
        language, len(code_files), "" if len(code_files) == 1 else "s", lines,
        len(test_files), "" if len(test_files) == 1 else "s"))
    external = [d.name for d in repo.dependencies if not d.stdlib]
    if external:
        parts.append("External libraries: %s." % ", ".join(external[:6]))
    elif code_files:
        parts.append("No external libraries.")
    if repo.entry_points:
        parts.append("Starts in %s." % repo.entry_points[0].path)
    return one_line(" ".join(parts), 600)


def statements(prep: Prep, p: ProjectPrep) -> List[Finding]:
    repo = p.repo
    if repo is None:
        return []
    check = prep.checker
    out: List[Finding] = []

    def add(text: str, items: List[Dict[str, Any]]) -> None:
        items = check.clean(items)
        if items and ev.has_repository(items) and len(out) < _MAX_STATEMENTS:
            out.append((text, items))

    if p.signals is not None:
        for text, items in p.signals.findings:
            add(text, list(items))
    if repo.entry_points:
        span = repo.entry_points[0]
        item = check.code_range(repo.name, span.path, span.start_line, span.end_line)
        if item:
            add("The program starts in %s (lines %d-%d)." % (span.path, item["start_line"], item["end_line"]), [item])
    core = _core_symbols(repo)
    if core:
        items = [check.code_range(repo.name, s.path, s.start_line, s.end_line) for s in core]
        add("Main parts: %s." % ", ".join("%s in %s" % (s.name, s.path) for s in core), [i for i in items if i])
    if repo.test_files:
        first = repo.test_files[0]
        count = check.line_count(repo.name, first)
        items = [check.code_range(repo.name, first, 1, min(count or 1, 40))] if count else []
        add("%d test file%s, %d test case%s found in the code (for example %s)." % (
            len(repo.test_files), "" if len(repo.test_files) == 1 else "s", repo.test_count_static,
            "" if repo.test_count_static == 1 else "s", first), [i for i in items if i])
    if repo.todo_items:
        todo = repo.todo_items[:3]
        items = [check.code_range(repo.name, t.path, t.start_line, t.end_line) for t in todo]
        add("Unfinished work listed in the repository: %s." % "; ".join(one_line(t.text, 80) for t in todo),
            [i for i in items if i])
    return out


def _core_symbols(repo, count: int = 3):
    """The most referenced non-test functions and classes (deterministic)."""
    callers: Dict[str, int] = {}
    for s in repo.symbols:
        for name in s.calls:
            callers[name] = callers.get(name, 0) + 1
    candidates = [s for s in repo.symbols if not s.is_test and s.end_line - s.start_line >= 3]
    candidates.sort(key=lambda s: (-callers.get(s.name, 0), -(s.end_line - s.start_line), s.path, s.start_line))
    seen, out = set(), []
    for s in candidates:
        if s.name not in seen:
            seen.add(s.name)
            out.append(s)
        if len(out) == count:
            break
    return out


def summary(prep: Prep) -> str:
    n = len(prep.projects)
    if n == 0:
        return "The resume lists no projects that could be matched to code; the interview can only cover the job."
    parts = ["%d project%s on the resume." % (n, "" if n == 1 else "s")]
    top = prep.projects[0]
    if prep.jd.vague:
        parts.append(prep.jd.vague_reason or "The job description is vague, so job fit cannot be judged.")
        parts.append("Projects keep their resume order; authorship and skill levels are judged as usual.")
    else:
        parts.append("Most relevant to the job: %s." % top.project.name)
    verified = sum(1 for p in prep.projects for c in p.claims if c.status == "verified")
    contradicted = [(p, c) for p in prep.projects for c in p.claims if c.status == "contradicted"]
    total = sum(len(p.claims) for p in prep.projects)
    if total:
        parts.append("Resume claims: %d verified in the code, %d contradicted, %d not checkable." % (
            verified, len(contradicted), total - verified - len(contradicted)))
    flags = []
    for p in prep.projects:
        if p.signals is None:
            continue
        if "bulk_import" in p.signals.negatives:
            flags.append("%s arrived in one large commit" % p.project.name)
        if "timeline_mismatch" in p.signals.negatives:
            flags.append("%s history does not match the resume dates" % p.project.name)
        if "team_overclaim" in p.signals.negatives:
            flags.append("%s is a team project claimed as solo work" % p.project.name)
        if p.build is not None and p.build.status == "failure":
            flags.append("%s does not build" % p.project.name)
    if flags:
        parts.append("Check in the interview: %s." % "; ".join(flags))
    parts.append("History questions come first: they are the hardest to answer for someone who did not write the code.")
    return one_line(" ".join(parts), 900)
