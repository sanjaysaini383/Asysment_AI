"""Tests for copilot/signals.py: history shape, authorship, bulk import, team overclaim, timeline,
build and suspicious-text findings, negatives and heuristic records.

Sample and synthetic candidates are used as fixtures for known patterns (a squashed history, a team
repository, a failing build, planted text); the synthetic ones carry their truth in expected.json.
"""
from __future__ import annotations

import calendar
import functools
import hashlib
import json
import types

import pytest

from copilot import evidence as ev
from copilot.evidence import EvidenceChecker
from copilot.ingest.build import parse_build
from copilot.ingest.jd import parse_jd
from copilot.ingest.repo import analyze_repo
from copilot.ingest.resume import parse_resume
from copilot.matching import match_projects
from copilot.model import Commit, CommitFile, RepoFacts, Resume, ResumeProject
from copilot.signals import compute_signals, has_sole_claim, measured_claim, resume_handles
from tests import fixtures
from tests.fixtures import SYNTHETIC, read, sample_ids, synthetic_ids

HISTORY_NEGATIVES = {"bulk_import", "timeline_mismatch", "team_overclaim"}


def fresh_params(cid: str) -> dict:
    """start_params with clones keyed by the bundles' content, so a regenerated candidate is never stale."""
    folder = fixtures.candidate_dir(cid)
    digest = hashlib.sha1()
    for bundle in sorted((folder / "repos").glob("*.bundle")):
        digest.update(bundle.read_bytes())
    old = fixtures.CACHE
    fixtures.CACHE = old.parent / ("%s-%s" % (old.name, digest.hexdigest()[:10]))
    try:
        return fixtures.start_params(cid)
    finally:
        fixtures.CACHE = old


@functools.lru_cache(maxsize=None)
def load(cid: str):
    """Everything compute_signals needs for one candidate, plus the signals of every matched repository."""
    params = fresh_params(cid)
    resume_text = read(params["resume"]["text_path"])
    jd_text = read(params["job_description"]["path"])
    resume = parse_resume(resume_text)
    builds = {r["repo"]: parse_build(r) for r in params["build_results"]}
    repos = [analyze_repo(r["name"], r["path"], r["url"]) for r in params["repos"]]
    texts = {n: [b.build_log] + ([b.run_output] if b.run_output else []) for n, b in builds.items()}
    checker = EvidenceChecker(resume_text, jd_text, {f.name: f.path for f in repos}, texts)
    pairs = match_projects(resume, repos)
    signals = {}
    projects = {}
    for project, repo in pairs:
        if repo is not None:
            signals[repo.name] = compute_signals(project, repo, builds.get(repo.name), resume, checker)
            projects[repo.name] = project
    return types.SimpleNamespace(resume=resume, jd=parse_jd(jd_text), repos={r.name: r for r in repos},
                                 builds=builds, checker=checker, pairs=pairs, signals=signals, projects=projects)


def expected(cid: str) -> dict:
    return json.loads((SYNTHETIC / cid / "expected.json").read_text(encoding="utf-8"))


def all_ids():
    return sample_ids() + synthetic_ids()


# ------------------------------------------------------------------------------ known sample patterns


def test_squashed_history_is_a_bulk_import_and_misses_the_resume_dates():
    data = load("candidate_05")
    sig = data.signals["sprint-board"]
    assert sig.n_commits == 2 and sig.n_authors == 1
    assert sig.bulk_import and sig.largest_commit_share >= 0.99 and sig.first_commit_share >= 0.99
    assert sig.timeline == "inconsistent" and sig.span_days == 0
    assert sig.negatives[:2] == ["bulk_import", "timeline_mismatch"]
    first = data.repos["sprint-board"].commits[0]
    bulk = [f for f in sig.findings if "arrived at once" in f[0]]
    assert len(bulk) == 1 and bulk[0][1] == [ev.commit("sprint-board", first.sha)]
    timeline = [f for f in sig.findings if f[0] == sig.timeline_detail]
    assert timeline, "the timeline mismatch must be a finding"
    types_ = {item["type"] for item in timeline[0][1]}
    assert types_ == {"commit", "resume"}
    names = {h.name for h in sig.heuristics}
    assert any(n.startswith("Largest single commit") for n in names)
    assert any(n.startswith("Share of the resume's claimed period") for n in names)
    assert sig.generic_message_ratio == 1.0


def test_team_repository_with_a_sole_authorship_claim():
    data = load("candidate_02")
    sig = data.signals["campus-eats"]
    assert sig.n_authors == 4 and sig.n_commits == 34
    assert sig.candidate_author == "Rimjhim Hazarika"           # matched by the resume link handle
    assert 0.2 < sig.candidate_line_share < 0.25
    assert "team_overclaim" in sig.negatives and not sig.bulk_import and sig.timeline == "consistent"
    commits = [a[1] for a in sig.authors]
    assert commits == sorted(commits, reverse=True) and sum(commits) == 34
    assert abs(sum(a[2] for a in sig.authors) - 1.0) < 1e-3
    team = [f for f in sig.findings if f[0].startswith("Team repository")]
    assert len(team) == 1 and len(team[0][1]) == 4
    assert all(item["type"] == "commit" for item in team[0][1])
    assert "matches the resume link" in team[0][0]
    # the same candidate's own project is a single-author repository
    solo = data.signals["splitkar"]
    assert solo.n_authors == 1 and solo.candidate_author == "Rimjhim Hazarika" and solo.negatives == []


def test_failing_build_is_a_finding_with_the_first_error_line():
    data = load("candidate_06")
    sig = data.signals["emberkv"]
    build = data.builds["emberkv"]
    first_error = build.error_lines[0]
    found = [f for f in sig.findings if f[0].startswith("The build failed")]
    assert len(found) == 1 and found[0][1] == [ev.build("emberkv", first_error)]
    assert "core.hpp" in found[0][0]
    # the resume claims benchmarks and coverage that only a working build could show
    assert sig.negatives == ["build_failure_claim"]
    assert not HISTORY_NEGATIVES & set(sig.negatives)
    ok = data.signals["pagesim"]
    assert ok.negatives == [] and any(f[0].startswith("The build") for f in ok.findings)


def test_planted_reviewer_text_is_a_neutral_finding_only():
    data = load("candidate_04")
    sig = data.signals["jotter-api"]
    planted = [f for f in sig.findings if "addressed to automated reviewers" in f[0]]
    assert len(planted) == len(data.repos["jotter-api"].suspicious) >= 2
    kinds = {f[1][0]["type"] for f in planted}
    assert kinds == {"code", "commit"}
    assert all(f[0].endswith("is ignored.") for f in planted)
    assert sig.negatives == []
    # nothing from the planted text leaks into any other finding
    for text, _items in sig.findings:
        assert "original" not in text.lower() and "rated" not in text.lower()


def test_steady_single_author_repositories_raise_no_negatives():
    flagged = {"sprint-board", "campus-eats"}
    for cid in sample_ids():
        data = load(cid)
        for name, sig in data.signals.items():
            if name in flagged:
                continue
            assert sig.n_authors == 1, name
            assert not HISTORY_NEGATIVES & set(sig.negatives), (name, sig.negatives)
            assert sig.timeline == "consistent", (name, sig.timeline_detail)
            assert not sig.bulk_import, name
            if data.builds[name].status == "success":
                assert sig.negatives == [], (name, sig.negatives)


# ----------------------------------------------------------------------------- synthetic ground truth


@pytest.mark.parametrize("cid", synthetic_ids())
def test_synthetic_history_matches_the_truth(cid):
    exp = expected(cid)
    data = load(cid)
    for name, truth in exp["repos"].items():
        sig = data.signals[name]
        measured = exp["measured"][name]
        assert sorted(sig.negatives) == sorted(truth["negatives"]), (name, sig.negatives)
        assert sig.bulk_import == truth["bulk_import"]
        assert sig.timeline == truth["timeline"], sig.timeline_detail
        assert sig.n_commits == measured["n_commits"] and sig.n_authors == measured["n_authors"]
        assert sig.active_days == measured["active_days"] and sig.span_days == measured["span_days"]
        assert sig.first_date == measured["first_date"] and sig.last_date == measured["last_date"]
        assert abs(sig.largest_commit_share - measured["largest_commit_share"]) < 1e-3
        assert abs(sig.first_commit_share - measured["first_commit_share"]) < 1e-3
        assert sig.candidate_author == truth["candidate_author"]
        assert abs(sig.candidate_line_share - measured["candidate_line_share"]) < 1e-3
        wanted = sorted((a["name"], a["commits"], round(a["line_share"], 3)) for a in measured["authors"])
        assert sorted((n, c, round(s, 3)) for n, c, s in sig.authors) == wanted
        assert (sig.n_authors >= 2) == truth["team"]
        has_build_finding = any(f[0].startswith("The build") for f in sig.findings)
        assert has_build_finding
        if truth["suspicious"]:
            planted = [f for f in sig.findings if "addressed to automated reviewers" in f[0]]
            assert len(planted) == len(truth["suspicious_locations"])


def test_synthetic_project_without_a_repository_gets_no_signals():
    data = load("syn_07")
    assert [repo.name if repo else None for _p, repo in data.pairs] == ["sudoku-go", None]
    assert set(data.signals) == {"sudoku-go"}


# ------------------------------------------------------------------------------------- every candidate


@pytest.mark.parametrize("cid", all_ids())
def test_findings_carry_valid_repository_evidence(cid):
    data = load(cid)
    for name, sig in data.signals.items():
        assert sig.repo == name
        assert 0 < len(sig.findings) <= 8
        for text, items in sig.findings:
            assert text and "\n" not in text
            assert items and ev.has_repository(items), text
            for item in items:
                assert data.checker.is_valid(item), (text, item)
        assert sig.heuristics and all(h.name and h.source for h in sig.heuristics)
        assert all(h.name.endswith("(%s)" % name) for h in sig.heuristics)
        assert sig.timeline in ("consistent", "inconsistent", "unknown") and sig.timeline_detail
        assert set(sig.negatives) <= HISTORY_NEGATIVES | {"build_failure_claim"}


def test_signals_are_deterministic():
    data = load("candidate_02")
    project, repo = data.pairs[0]
    one = compute_signals(project, repo, data.builds[repo.name], data.resume, data.checker)
    two = compute_signals(project, repo, data.builds[repo.name], data.resume, data.checker)
    assert one == two


# ---------------------------------------------------------------------------------------- unit level


def _commit(sha: str, name: str, email: str, date: str, lines: int, subject: str = "work") -> Commit:
    y, m, d = (int(x) for x in date.split("-"))
    stamp = calendar.timegm((y, m, d, 12, 0, 0, 0, 0, 0))
    return Commit(sha=sha * 40 if len(sha) == 1 else sha, author_name=name, author_email=email, timestamp=stamp,
                  date=date, subject=subject, body="", files=[CommitFile(path="a.py", added=lines, deleted=0)],
                  insertions=lines, deletions=0, parents=1)


def _facts(commits) -> RepoFacts:
    return RepoFacts(name="demo", path="/nonexistent", url="", files=[], languages={}, primary_language=None,
                     readme=None, readme_summary=None, readme_headings=[], todo_items=[], manifests=[],
                     dependencies=[], entry_points=[], symbols=[], constants=[], test_files=[], test_count_static=0,
                     commits=commits, suspicious=[], vocabulary=[])


def _project(start, end, bullets=()) -> ResumeProject:
    return ResumeProject(name="Demo", title_line="Demo", tagline="", dates_text=None, start=start, end=end, url=None,
                         bullets=list(bullets), line_no=0)


def _resume(text: str) -> Resume:
    return Resume(text=text, projects=[], skills=[], section_titles=[], scrubbed_text="")


_CHECKER = EvidenceChecker("", "", {"demo": "/nonexistent"}, {})


def test_candidate_is_matched_only_by_the_link_handle():
    commits = [_commit("a", "Asha Rao", "12345+asha-r@users.noreply.example.com", "2026-01-01", 10),
               _commit("b", "Ravi K", "ravi@mail.example", "2026-01-02", 30)]
    facts = _facts(commits)
    by_noreply = compute_signals(None, facts, None, _resume("Asha Rao\nhttps://code.example/asha-r"), _CHECKER)
    assert by_noreply.candidate_author == "Asha Rao" and by_noreply.candidate_line_share == 0.25
    # the person's name alone never identifies the author (fairness rule)
    by_name = compute_signals(None, facts, None, _resume("Asha Rao\nasha.rao@mail.example"), _CHECKER)
    assert by_name.candidate_author is None and by_name.candidate_line_share is None
    # a handle written like the squashed author name matches
    squashed = compute_signals(None, facts, None, _resume("see gitforge.example/ravik/project"), _CHECKER)
    assert squashed.candidate_author == "Ravi K"


def test_resume_handles_come_from_links_only():
    text = "Name\nmail: someone@users.example.com | https://gitforge.example/the-handle\n" \
           "- Built it with Node.js/Express and www.github.com/other.user/repo"
    assert resume_handles(text) == ["the-handle", "other.user"]


def test_timeline_rules():
    commits = [_commit("a", "A", "a@x.example", "2026-03-20", 50), _commit("b", "A", "a@x.example", "2026-03-22", 5)]
    facts = _facts(commits)
    short = compute_signals(_project((2026, 1), (2026, 3)), facts, None, None, _CHECKER)
    assert short.timeline == "inconsistent" and short.span_days == 2 and "timeline_mismatch" in short.negatives
    march = compute_signals(_project((2026, 3), (2026, 3)), facts, None, None, _CHECKER)
    assert march.timeline == "inconsistent"  # 2 of 31 days
    far = compute_signals(_project((2024, 1), (2024, 2)), facts, None, None, _CHECKER)
    assert far.timeline == "inconsistent" and "days away" in far.timeline_detail
    ongoing = compute_signals(_project((2026, 2), None), facts, None, None, _CHECKER)
    assert ongoing.timeline == "consistent"
    feb = compute_signals(_project((2026, 2), (2026, 2)), facts, None, None, _CHECKER)
    assert feb.timeline == "consistent"  # 28 claimed days: too short to check coverage; history is near
    unknown = compute_signals(_project(None, None), facts, None, None, _CHECKER)
    assert unknown.timeline == "unknown" and "timeline_mismatch" not in unknown.negatives
    empty = compute_signals(_project((2026, 1), (2026, 3)), _facts([]), None, None, _CHECKER)
    assert empty.timeline == "unknown" and empty.n_commits == 0 and empty.findings == []


def test_bulk_import_rule():
    big_first = [_commit("a", "A", "a@x.example", "2026-01-01", 900)] + \
        [_commit(c, "A", "a@x.example", "2026-01-%02d" % (i + 2), 10) for i, c in enumerate("bcdefg")]
    sig = compute_signals(None, _facts(big_first), None, None, _CHECKER)
    assert sig.bulk_import and sig.n_commits == 7          # the dominant commit is the first one
    big_late = [_commit(c, "A", "a@x.example", "2026-01-%02d" % (i + 1), 10) for i, c in enumerate("abcdef")] + \
        [_commit("g", "A", "a@x.example", "2026-01-09", 900)]
    assert not compute_signals(None, _facts(big_late), None, None, _CHECKER).bulk_import
    spread = [_commit(c, "A", "a@x.example", "2026-01-%02d" % (i + 1), 10) for i, c in enumerate("abc")]
    assert not compute_signals(None, _facts(spread), None, None, _CHECKER).bulk_import


def test_team_overclaim_needs_a_sole_claim_and_a_real_other_author():
    commits = [_commit("a", "Asha Rao", "asha-r@users.example", "2026-01-01", 30),
               _commit("b", "Ravi K", "ravi@mail.example", "2026-01-02", 70)]
    facts = _facts(commits)
    resume = _resume("https://gitforge.example/asha-r")
    sole = compute_signals(_project(None, None, ["Built the whole app by myself"]), facts, None, resume, _CHECKER)
    assert "team_overclaim" in sole.negatives
    modest = compute_signals(_project(None, None, ["Wrote the parser"]), facts, None, resume, _CHECKER)
    assert "team_overclaim" not in modest.negatives
    small_other = _facts([_commit("a", "Asha Rao", "asha-r@users.example", "2026-01-01", 95),
                          _commit("b", "Ravi K", "ravi@mail.example", "2026-01-02", 5)])
    mostly_own = compute_signals(_project(None, None, ["Built the whole app by myself"]), small_other, None, resume,
                                 _CHECKER)
    assert "team_overclaim" not in mostly_own.negatives


def test_sole_claim_and_measured_claim_patterns():
    for text in ("Built the entire backend by myself", "Built the complete backend of an ordering system",
                 "Designed and implemented the whole thing single-handedly", "A solo project",
                 "I wrote all of the server code"):
        assert has_sole_claim(text), text
    for text in ("Wrote end-to-end tests for the API", "A stand-alone tool", "renumbering the whole column",
                 "Implemented menu search with filters", "Built a complete test suite of end to end checks"):
        assert not has_sole_claim(text), text
    assert measured_claim("Wrote 30 unit tests") and measured_claim("100% unit test coverage")
    assert measured_claim("Benchmarked at 3.6 million reads/sec")
    assert not measured_claim("Added pause and touch controls")
