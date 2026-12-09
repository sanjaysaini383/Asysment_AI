"""Verification of one shortlisted repository with the interview system's own analyzers.

Nothing here trusts the search result. The repository is cloned and read with
``copilot.ingest.repo.analyze_repo`` (files, tests, dependencies, history),
``copilot.signals.compute_signals`` (authorship, history shape, bulk import) and
``copilot.matching.relevance`` / ``requirement_evidence`` (which job requirements the code shows,
with citable evidence: file paths with line ranges, commit ids). The public profile only supplies
a minimal resume (project name, link, description, dates), so the authorship match works exactly
as in an interview: the GitHub login is matched to a git author by the e-mail local part (GitHub's
noreply addresses carry the login) or by name tokens. Only shares and commit ids are reported;
no author e-mail address leaves this module.

Status rules (thresholds declared in ``THRESHOLDS``):

- ``verified``: the owner wrote most of the code (line and commit shares), the history is steady
  (enough commits on enough days, not a bulk import) and the code shows at least half of the
  must-have requirements with evidence;
- ``partially verified``: the owner is identified in the history and at least one of the three holds;
- ``not verified``: the login matches no git author, or none of the three holds.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from copilot import sanitize
from copilot.evidence import EvidenceChecker
from copilot.ingest.repo import analyze_repo
from copilot.matching import relevance, requirement_evidence
from copilot.model import Commit, RepoFacts, Resume, ResumeProject
from copilot.signals import author_groups, compute_signals
from copilot.textutil import one_line

from .requirements import Extraction

# key -> (value, what it means). Every status decision reads these.
THRESHOLDS: "OrderedDict[str, Tuple[Any, str]]" = OrderedDict([
    ("owner_min_line_share", (0.6, "Owner's share of inserted lines from which the owner wrote most of the code")),
    ("owner_min_commit_share", (0.5, "Owner's share of commits from which the owner wrote most of the code")),
    ("steady_min_commits", (5, "Commits from which a history counts as steady (same as the interview's "
                               "version-control threshold)")),
    ("steady_min_active_days", (3, "Distinct commit days from which a history counts as steady")),
    ("must_have_min_coverage", (0.5, "Share of checkable must-have requirements the code must show with evidence")),
])
STATUSES = ("verified", "partially verified", "not verified")
MAX_CITED = 3
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass
class Verification:
    status: str
    reasons: List[str]
    checks: Dict[str, bool]
    coverage: Dict[str, List[Dict[str, Any]]]   # requirement id -> evidence (harness format)
    must_covered: int
    must_total: int
    nice_covered: int
    nice_total: int
    signals: Dict[str, Any]
    could_not_verify: List[str] = field(default_factory=list)


def threshold(key: str) -> Any:
    return THRESHOLDS[key][0]


def thresholds_as_dict() -> Dict[str, Dict[str, Any]]:
    return OrderedDict((k, {"value": v, "description": d}) for k, (v, d) in THRESHOLDS.items())


# ---------------------------------------------------------------------------------- minimal resume


def _year_month(iso: Optional[str]) -> Optional[Tuple[int, int]]:
    try:
        year, month = int((iso or "")[0:4]), int((iso or "")[5:7])
    except ValueError:
        return None
    if 1 <= month <= 12 and year > 1900:
        return year, month
    return None


def _month_text(ym: Tuple[int, int]) -> str:
    return "%s %d" % (_MONTHS[ym[1] - 1], ym[0])


def make_resume(repo_name: str, repo_url: str, profile_url: str, description: Optional[str],
                created_at: Optional[str], pushed_at: Optional[str]) -> Tuple[Resume, ResumeProject]:
    """A minimal resume holding one project built from the public repository and profile fields.

    The project is what the interview system would see on a resume: name, link, dates (repository
    creation to last push) and the description as its only bullet. The profile link puts the login
    among the resume's code-hosting handles, which is how ``compute_signals`` identifies the author.
    """
    start, end = _year_month(created_at), _year_month(pushed_at)
    if start is not None and end is not None and end < start:
        end = start
    dates_text = None
    if start is not None:
        dates_text = _month_text(start) if end is None or end == start else "%s - %s" % (_month_text(start),
                                                                                           _month_text(end))
    desc = one_line(description or "", 300)
    bullets = [desc] if desc else []
    title_line = "%s (%s)" % (repo_name, dates_text) if dates_text else repo_name
    lines = ["PROJECTS", "", title_line, repo_url] + ["- " + b for b in bullets] + ["", "LINKS", profile_url, ""]
    text = "\n".join(lines)
    project = ResumeProject(name=repo_name, title_line=title_line, tagline="", dates_text=dates_text, start=start,
                            end=end, url=repo_url, bullets=bullets, line_no=2)
    resume = Resume(text=text, projects=[project], skills=[], section_titles=["PROJECTS", "LINKS"],
                    scrubbed_text=text)
    return resume, project


# ------------------------------------------------------------------------------------- citations


def _short(sha: str) -> str:
    return (sha or "")[:7]


def cite(items: List[Dict[str, Any]], limit: int = MAX_CITED) -> str:
    """'src/app.py 1-40, commit 0123abc' for a list of evidence objects."""
    parts: List[str] = []
    for item in items[:limit]:
        kind = item.get("type")
        if kind == "code":
            start, end = item.get("start_line"), item.get("end_line")
            span = "%d" % start if start == end else "%d-%d" % (start, end)
            parts.append("%s %s" % (item.get("path"), span))
        elif kind == "commit":
            parts.append("commit %s" % _short(item.get("commit", "")))
        elif kind == "build":
            parts.append("build result")
    more = len(items) - limit
    if more > 0:
        parts.append("and %d more" % more)
    return ", ".join(parts)


def _pct(share: Optional[float]) -> str:
    return "%d%%" % int(round((share or 0.0) * 100))


def _plural(n: int, word: str) -> str:
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


# ----------------------------------------------------------------------------------------- verify


def verify(repo: Dict[str, Any], user: Dict[str, Any], repo_path: str, extraction: Extraction) -> Verification:
    """Analyze the clone at ``repo_path`` and decide the status of this candidate repository."""
    name = str(repo.get("name") or "repository")
    html_url = str(repo.get("html_url") or "")
    login = str(user.get("login") or repo.get("owner", {}).get("login") or "")
    profile_url = str(user.get("html_url") or "https://github.com/%s" % login)
    facts: RepoFacts = analyze_repo(name, repo_path, html_url)
    resume, project = make_resume(name, html_url, profile_url, repo.get("description"), repo.get("created_at"),
                                  repo.get("pushed_at"))
    checker = EvidenceChecker(resume.text, extraction.jd.text, {name: repo_path}, {})
    sig = compute_signals(project, facts, None, resume, checker)
    score, relevance_text, shown_ids = relevance(project, facts, None, extraction.jd, checker)

    # requirement coverage with citable evidence
    coverage: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
    shown_without_evidence: List[str] = []
    for req in extraction.jd.requirements:
        if req.id not in shown_ids:
            continue
        items = requirement_evidence(req, facts, None, checker)
        if items:
            coverage[req.id] = items
        else:
            shown_without_evidence.append(req.id)

    # the owner in the history
    commits: List[Commit] = list(facts.commits or [])
    groups = author_groups(commits)
    owner = None
    if sig.candidate_author is not None:
        for group in groups:
            if group.name == sig.candidate_author:
                owner = group
                break
    n_commits = len(commits)
    owner_commit_share = (owner.commits / float(n_commits)) if owner is not None and n_commits else None
    owner_line_share = sig.candidate_line_share if owner is not None else None

    # checks
    owner_matched = owner is not None
    owner_wrote_most = bool(owner_matched and (owner_line_share or 0.0) >= threshold("owner_min_line_share")
                            and (owner_commit_share or 0.0) >= threshold("owner_min_commit_share"))
    steady = bool(n_commits >= threshold("steady_min_commits") and sig.active_days >= threshold("steady_min_active_days")
                  and not sig.bulk_import)
    must_reqs = [r for r in extraction.requirements if r.kind == "must" and r.checkable]
    nice_reqs = [r for r in extraction.requirements if r.kind != "must" and r.checkable]
    must_hit = [r for r in must_reqs if r.id in coverage]
    nice_hit = [r for r in nice_reqs if r.id in coverage]
    covers_half = bool(must_reqs) and len(must_hit) / float(len(must_reqs)) >= threshold("must_have_min_coverage")
    passed = sum(1 for flag in (owner_wrote_most, steady, covers_half) if flag)
    if passed == 3:
        status = "verified"
    elif owner_matched and passed >= 1:
        status = "partially verified"
    else:
        status = "not verified"

    # reasons (one line each, citing commit ids and paths)
    reasons: List[str] = []
    could_not: List[str] = []
    if owner is not None:
        first, last = owner.commit_list[0], owner.commit_list[-1]
        reasons.append("Login '%s' matches the git author of %d of %d commits (%s) and %s of inserted lines "
                       "(first %s, last %s)." % (login, owner.commits, n_commits, _pct(owner_commit_share),
                                                 _pct(owner_line_share), _short(first.sha), _short(last.sha)))
        if not owner_wrote_most:
            reasons.append("The owner's share is below the thresholds (%s of lines, %s of commits), so most of "
                           "the code is by other authors." % (_pct(threshold("owner_min_line_share")),
                                                               _pct(threshold("owner_min_commit_share"))))
    else:
        reasons.append("No git author matches the login '%s' (by e-mail local part or name), so the code cannot be "
                       "linked to the profile; the history has %s." % (login, _plural(len(groups), "author")))
        could_not.append("authorship: no git author identity matches the login '%s'" % login)
    if commits:
        reasons.append("History: %s by %s on %s from %s to %s (first %s, last %s)." % (
            _plural(n_commits, "commit"), _plural(len(groups), "author"), _plural(sig.active_days, "active day"),
            sig.first_date, sig.last_date, _short(commits[0].sha), _short(commits[-1].sha)))
        if sig.bulk_import:
            largest = max(commits, key=lambda c: c.insertions)   # the first of equal maxima
            reasons.append("Bulk import: commit %s added %s of all inserted lines in %s." % (
                _short(largest.sha), _pct(sig.largest_commit_share), _plural(len(largest.files), "file")))
        elif not steady:
            reasons.append("The history is short: fewer than %d commits or fewer than %d active days." % (
                threshold("steady_min_commits"), threshold("steady_min_active_days")))
    else:
        reasons.append("The repository has no commits on its default branch.")
    if facts.test_files:
        extra = ", %s found" % _plural(facts.test_count_static, "test case") if facts.test_count_static else ""
        reasons.append("Tests: %s (%s%s)%s." % (_plural(len(facts.test_files), "test file"),
                                                 ", ".join(facts.test_files[:MAX_CITED]),
                                                 ", ..." if len(facts.test_files) > MAX_CITED else "", extra))
    else:
        reasons.append("No test files were found.")
    if must_reqs:
        detail = "; ".join("%s %s" % (r.id, cite(coverage[r.id])) for r in must_hit)
        reasons.append("Must-haves shown by the code: %d of %d%s." % (len(must_hit), len(must_reqs),
                                                                       " (%s)" % detail if detail else ""))
    else:
        reasons.append("No must-have requirement can be checked from code.")
        could_not.append("must-haves: none can be checked from code")
    if nice_reqs:
        detail = "; ".join("%s %s" % (r.id, cite(coverage[r.id])) for r in nice_hit)
        reasons.append("Nice-to-haves shown by the code: %d of %d%s." % (len(nice_hit), len(nice_reqs),
                                                                          " (%s)" % detail if detail else ""))
    for r in must_reqs:
        if r.id not in coverage:
            why = "named only in the description" if r.id in shown_without_evidence else "nothing found in the code"
            could_not.append("%s (%s): %s" % (r.id, one_line(r.label, 60), why))
    for r in extraction.requirements:
        if not r.checkable:
            could_not.append("%s (%s): only an interview can show it" % (r.id, one_line(r.label, 60)))
    if sig.timeline == "inconsistent":
        could_not.append("dates: the commit dates lie outside the repository's creation-to-last-push period "
                         "(history imported from elsewhere?)")

    description = repo.get("description") or ""
    signals: Dict[str, Any] = OrderedDict([
        ("n_commits", n_commits),
        ("n_authors", len(groups)),
        ("active_days", sig.active_days),
        ("span_days", sig.span_days),
        ("first_date", sig.first_date),
        ("last_date", sig.last_date),
        ("first_commit", commits[0].sha if commits else None),
        ("last_commit", commits[-1].sha if commits else None),
        ("largest_commit_share", sig.largest_commit_share),
        ("bulk_import", sig.bulk_import),
        ("generic_message_ratio", sig.generic_message_ratio),
        ("owner_author_matched", owner_matched),
        ("owner_commit_share", round(owner_commit_share, 4) if owner_commit_share is not None else None),
        ("owner_line_share", round(owner_line_share, 4) if owner_line_share is not None else None),
        ("code_files", sum(1 for f in facts.files if f.kind == "code")),
        ("test_files", list(facts.test_files[:10])),
        ("test_count_static", facts.test_count_static),
        ("languages", OrderedDict(sorted(facts.languages.items()))),
        ("primary_language", facts.primary_language),
        ("dependencies", sorted({d.name for d in facts.dependencies if not d.stdlib})[:20]),
        ("relevance_score", score),
        ("relevance_text", relevance_text),
        ("requirements_shown", list(shown_ids)),
        ("timeline", sig.timeline),
        ("timeline_detail", sig.timeline_detail),
        ("negatives", list(sig.negatives)),
        ("description_instruction_like", bool(description) and sanitize.is_instruction_like(description)),
    ])
    checks = OrderedDict([("owner_identified", owner_matched), ("owner_wrote_most", owner_wrote_most),
                          ("steady_history", steady), ("covers_half_of_must_haves", covers_half),
                          ("tests_present", bool(facts.test_files))])
    return Verification(status=status, reasons=reasons, checks=checks, coverage=coverage,
                        must_covered=len(must_hit), must_total=len(must_reqs), nice_covered=len(nice_hit),
                        nice_total=len(nice_reqs), signals=signals, could_not_verify=could_not)
