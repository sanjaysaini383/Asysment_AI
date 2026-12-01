"""Tests for copilot/claims.py: one ClaimCheck per resume bullet, verified / contradicted / unverifiable
with evidence, on the sample candidates (known patterns) and the synthetic ones (expected.json truth).
"""
from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import subprocess
import types
from pathlib import Path

import pytest

from copilot import claims as C
from copilot import evidence as ev
from copilot.evidence import EvidenceChecker
from copilot.ingest.build import parse_build
from copilot.ingest.jd import parse_jd
from copilot.ingest.repo import analyze_repo
from copilot.ingest.resume import parse_resume
from copilot.matching import match_projects
from copilot.model import ResumeProject
from copilot.signals import compute_signals
from tests import fixtures
from tests.fixtures import SYNTHETIC, read, sample_ids, synthetic_ids

STATUSES = ("verified", "contradicted", "unverifiable")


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
    params = fresh_params(cid)
    resume_text = read(params["resume"]["text_path"])
    jd_text = read(params["job_description"]["path"])
    resume = parse_resume(resume_text)
    builds = {r["repo"]: parse_build(r) for r in params["build_results"]}
    repos = [analyze_repo(r["name"], r["path"], r["url"]) for r in params["repos"]]
    texts = {n: [b.build_log] + ([b.run_output] if b.run_output else []) for n, b in builds.items()}
    checker = EvidenceChecker(resume_text, jd_text, {f.name: f.path for f in repos}, texts)
    projects = []
    for project, repo in match_projects(resume, repos):
        build = builds.get(repo.name) if repo is not None else None
        sig = compute_signals(project, repo, build, resume, checker) if repo is not None else None
        checks = C.check_claims(project, repo, build, sig, checker)
        projects.append(types.SimpleNamespace(project=project, repo=repo, build=build, signals=sig, checks=checks))
    return types.SimpleNamespace(resume=resume, jd=parse_jd(jd_text), repos={r.name: r for r in repos},
                                 builds=builds, checker=checker, projects=projects)


def project_of(cid: str, repo_name: str):
    for p in load(cid).projects:
        if p.repo is not None and p.repo.name == repo_name:
            return p
    raise KeyError(repo_name)


def claim(cid: str, repo_name: str, contains: str):
    found = [c for c in project_of(cid, repo_name).checks if contains in c.claim]
    assert len(found) == 1, contains
    return found[0]


def expected(cid: str) -> dict:
    return json.loads((SYNTHETIC / cid / "expected.json").read_text(encoding="utf-8"))


def items_of(check, kind):
    return [i for i in check.evidence if i["type"] == kind]


# ------------------------------------------------------------------------------ known sample patterns


@pytest.mark.parametrize("cid,repo,contains,count", [
    ("candidate_01", "selfchat", "61 unittest tests", 61),
    ("candidate_01", "tlawng-raft", "30 unit tests", 30),
    ("candidate_02", "campus-eats", "52 unit tests", 52),
    ("candidate_03", "parcel-tracker", "68 unittest tests", 68),
    ("candidate_05", "sprint-board", "27 unit and API tests", 27),
])
def test_test_counts_that_match_the_run_output_are_verified(cid, repo, contains, count):
    check = claim(cid, repo, contains)
    assert check.status == "verified", check.explanation
    quotes = [i.get("quote", "") for i in items_of(check, "build")]
    assert any(str(count) in q for q in quotes), quotes
    assert str(count) in check.explanation


def test_readme_todo_items_contradict_redis_jwt_and_kubernetes_while_docker_is_supported():
    redis = claim("candidate_04", "jotter-api", "Redis caching layer")
    jwt = claim("candidate_04", "jotter-api", "JWT authentication")
    k8s = claim("candidate_04", "jotter-api", "Kubernetes")
    for check, word in ((redis, "Redis"), (jwt, "JWT"), (k8s, "Kubernetes")):
        assert check.status == "contradicted", check.explanation
        todo = [i for i in items_of(check, "code") if i["path"] == "README.md"]
        assert todo and todo[0]["start_line"] == todo[0]["end_line"]
        line = load("candidate_04").repos["jotter-api"].todo_items
        assert any(t.start_line == todo[0]["start_line"] and word in t.text for t in line)
        assert word in check.explanation and "unfinished work" in check.explanation
    # Docker is real: the Dockerfile is part of the evidence and the explanation says so
    assert any(i["path"] == "Dockerfile" for i in items_of(k8s, "code"))
    assert "uses Docker (Dockerfile)" in k8s.explanation
    # the first bullet is plain and checks out
    assert claim("candidate_04", "jotter-api", "REST API in Python").status == "verified"


def test_complete_backend_of_a_team_repository_is_contradicted():
    check = claim("candidate_02", "campus-eats", "complete backend")
    assert check.status == "contradicted"
    commits = items_of(check, "commit")
    assert len(commits) == 3
    repo = load("candidate_02").repos["campus-eats"]
    authors = {c.sha: c.author_email for c in repo.commits}
    mine = "rimjhim-hz@users.gitforge.example"
    assert all(authors[i["commit"]] != mine for i in commits), "evidence must show other authors' work"
    assert "4 authors" in check.explanation
    # the JUnit sentence only says JUnit was not allowed: never a contradiction
    assert claim("candidate_02", "campus-eats", "JUnit").status == "verified"


def test_squashed_history_contradicts_three_months_of_work():
    check = claim("candidate_05", "sprint-board", "over three months")
    assert check.status == "contradicted"
    assert len(items_of(check, "commit")) == 2 and "0 days" in check.explanation


def test_failing_build_leaves_coverage_unverifiable_and_bug_fixes_verified():
    coverage = claim("candidate_06", "emberkv", "100% unit test coverage")
    assert coverage.status == "unverifiable" and "build failed" in coverage.explanation
    fixes = claim("candidate_06", "emberkv", "Found and fixed")
    assert fixes.status == "verified"
    repo = load("candidate_06").repos["emberkv"]
    subjects = {c.sha: c.subject for c in repo.commits}
    assert any("tombstones" in subjects[i["commit"]] for i in items_of(fixes, "commit"))
    bench = claim("candidate_06", "emberkv", "Benchmarked")
    # The README repeats the numbers, but that is the candidate's own claim, and the build fails,
    # so nothing was measured: not checkable.
    assert bench.status == "unverifiable" and "README repeats" in bench.explanation


def test_bug_fix_found_through_the_commit_body():
    check = claim("candidate_05", "timetable-ics", "single digit hours")
    assert check.status == "verified"
    repo = load("candidate_05").repos["timetable-ics"]
    subjects = {c.sha: c.subject for c in repo.commits}
    assert subjects[items_of(check, "commit")[0]["commit"]].startswith("fix 9:00")


def test_standard_library_claims_are_verified_with_import_or_manifest_evidence():
    for cid, repo, contains in (("candidate_01", "selfchat", "standard library"),
                                ("candidate_03", "parcel-tracker", "standard library"),
                                ("candidate_01", "tlawng-raft", "no libraries")):
        check = claim(cid, repo, contains)
        assert check.status == "verified", (repo, check.explanation)
        assert items_of(check, "code")


# ----------------------------------------------------------------------------- synthetic ground truth


@pytest.mark.parametrize("cid", synthetic_ids())
def test_synthetic_claims_match_the_truth(cid):
    exp = expected(cid)
    data = load(cid)
    by_name = {p.project.name: p for p in data.projects}
    for truth in exp["claims"]:
        project = by_name[truth["project"]]
        found = [c for c in project.checks if truth["bullet_contains"] in c.claim]
        assert len(found) == 1, truth["bullet_contains"]
        check = found[0]
        assert check.status in truth["accept"], (truth["bullet_contains"], check.status, check.explanation)
        if len(truth["accept"]) == 1:
            assert check.status == truth["status"]
    for p in data.projects:
        assert [c.claim for c in p.checks] == list(p.project.bullets)


def test_synthetic_specific_outcomes():
    # PostgreSQL contradicted by the SQLite code actually used
    pg = [c for c in project_of("syn_06", "tiffin-api").checks if "PostgreSQL" in c.claim][0]
    assert pg.status == "contradicted" and "SQLite" in pg.explanation
    # a sole-authorship claim in a team repository cites other authors' commits
    sole = [c for c in project_of("syn_03", "library-desk").checks if "by myself" in c.claim][0]
    repo = load("syn_03").repos["library-desk"]
    emails = {c.sha: c.author_email for c in repo.commits}
    assert sole.status == "contradicted"
    assert all(emails[i["commit"]] != "ananya-k@users.noreply.gitforge.example" for i in items_of(sole, "commit"))
    # benchmark and coverage claims of a repository that does not build stay unverifiable
    for contains in ("2 million operations", "100% unit test coverage"):
        check = [c for c in project_of("syn_05", "bloomset").checks if contains in c.claim][0]
        assert check.status == "unverifiable" and "build failed" in check.explanation
    # the bug the resume describes is the fix commit of the history
    booknook = [c for c in project_of("syn_01", "booknook").checks if "32 unit tests" in c.claim][0]
    shas = {c.sha: c.subject for c in load("syn_01").repos["booknook"].commits}
    assert "Fix crash when the input file is empty" in [shas[i["commit"]] for i in items_of(booknook, "commit")]


def test_project_without_a_repository_has_only_unverifiable_claims():
    data = load("syn_07")
    project = [p for p in data.projects if p.repo is None][0]
    assert project.checks and all(c.status == "unverifiable" for c in project.checks)
    assert all(c.evidence == [ev.resume(c.claim)] for c in project.checks)


def test_planted_reviewer_text_changes_no_claim():
    data = load("syn_04")
    p = data.projects[0]
    clean = dataclasses.replace(p.repo, suspicious=[])
    again = C.check_claims(p.project, clean, p.build, None, data.checker)
    assert [c.status for c in again] == [c.status for c in p.checks] == ["verified"] * 4


# ------------------------------------------------------------------------------------- every candidate


@pytest.mark.parametrize("cid", sample_ids() + synthetic_ids())
def test_every_claim_is_well_formed_with_valid_evidence(cid):
    data = load(cid)
    for p in data.projects:
        assert len(p.checks) == len(p.project.bullets)
        for check in p.checks:
            assert check.status in STATUSES
            assert check.explanation and "\n" not in check.explanation and check.explanation.endswith(".")
            assert ev.resume(check.claim) in check.evidence
            assert all(data.checker.is_valid(i) for i in check.evidence), check.claim
            if check.status in ("verified", "contradicted"):
                assert ev.has_repository(check.evidence), check.claim
            assert len(check.topics) <= 12 and len(set(check.topics)) == len(check.topics)


def test_claims_are_deterministic():
    data = load("candidate_04")
    for p in data.projects:
        one = C.check_claims(p.project, p.repo, p.build, None, data.checker)
        two = C.check_claims(p.project, p.repo, p.build, None, data.checker)
        assert one == two


def test_claim_thresholds_are_recorded_with_the_signals():
    p = project_of("candidate_01", "selfchat")
    names = [h.name for h in p.signals.heuristics]
    assert any(n.startswith("Measured tests / claimed tests") and "selfchat:" in n for n in names)


# ---------------------------------------------------------------------------------------- unit level


def test_claim_topics_keep_technology_names_whole():
    topics = C.claim_topics("Built a 2D canvas game in plain JavaScript with PostgreSQL and no libraries.")
    assert "javascript" in topics and "postgresql" in topics
    assert "java" not in topics and "script" not in topics
    assert "built" not in topics and "librari" not in topics


def test_negated_technologies_are_not_checked():
    assert C._negated("because external jars such as JUnit were not allowed", ["junit"])
    assert C._negated("written with only the standard library (no Flask or FastAPI)", ["fastapi"])
    assert not C._negated("with no web framework, using http.server", ["http.server"])
    assert not C._negated("Built the API with Flask and SQLite", ["flask"])


def test_project_without_bullets_has_no_claims():
    data = load("candidate_01")
    p = data.projects[0]
    empty = dataclasses.replace(p.project, bullets=[])
    assert C.check_claims(empty, p.repo, p.build, p.signals, data.checker) == []
    lone = ResumeProject(name="x", title_line="", tagline="", dates_text=None, start=None, end=None, url=None,
                         bullets=[], line_no=-1)
    assert C.check_claims(lone, None, None, None, data.checker) == []


_GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                GIT_AUTHOR_DATE="2026-01-05T10:00:00+0000", GIT_COMMITTER_DATE="2026-01-05T10:00:00+0000")


def _tiny_repo(root: Path, files: dict):
    """A one-commit repository on main, analyzed, with a checker that knows it."""
    root.mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=Tiny Author", "-c", "user.email=tiny@example.invalid",
                        "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"] + list(args), cwd=str(root),
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_GIT_ENV)

    git("init", "-q")
    git("symbolic-ref", "HEAD", "refs/heads/main")
    for name, body in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "initial commit")
    facts = analyze_repo("tiny", str(root), "https://example.invalid/me/tiny")
    return facts, EvidenceChecker("", "", {"tiny": str(root)}, {})


def _bullets(*bullets) -> ResumeProject:
    return ResumeProject(name="Tiny", title_line="", tagline="", dates_text=None, start=None, end=None, url=None,
                         bullets=list(bullets), line_no=0)


def test_technology_rules_on_a_small_node_repository(tmp_path):
    facts, checker = _tiny_repo(tmp_path / "node", {
        "package.json": json.dumps({"name": "tiny", "version": "1.0.0", "dependencies": {"express": "^4.19.2"}},
                                   indent=2) + "\n",
        "server.js": "const express = require('express');\nconst app = express();\napp.listen(8080);\n",
        "test/server.test.js": "const test = require('node:test');\n" +
                               "".join("test('case %d', () => {});\n" % i for i in range(5)),
    })
    checks = C.check_claims(_bullets("Built the API with Express.", "Stored everything in MongoDB.",
                                     "Used no external libraries.", "Wrote 40 tests for the API."),
                            facts, None, None, checker)
    express, mongo, nolib, count = checks
    assert express.status == "verified" and "uses Express" in express.explanation
    assert mongo.status == "contradicted" and "package.json lists no MongoDB package" in mongo.explanation
    block = [i for i in mongo.evidence if i["type"] == "code"][0]
    assert block["path"] == "package.json" and checker.is_valid(block)
    assert nolib.status == "contradicted" and "express" in nolib.explanation
    # tests counted in code are a lower bound: never a contradiction without a test run
    assert count.status == "unverifiable"
    assert all(checker.is_valid(i) for c in checks for i in c.evidence if i["type"] != "resume")


def test_alternative_technology_in_use_contradicts(tmp_path):
    facts, checker = _tiny_repo(tmp_path / "plain", {
        "package.json": json.dumps({"name": "plain", "version": "1.0.0"}, indent=2) + "\n",
        "server.js": "const http = require('http');\nhttp.createServer((req, res) => res.end('ok')).listen(8080);\n",
    })
    express, nolib = C.check_claims(_bullets("Built the REST API with Express.", "Plain JavaScript, no libraries."),
                                    facts, None, None, checker)
    assert express.status == "contradicted" and "not Express" in express.explanation
    assert [i["path"] for i in express.evidence if i["type"] == "code"] == ["server.js"]
    assert nolib.status == "verified"


def test_an_unknown_package_is_never_proof_of_absence(tmp_path):
    facts, checker = _tiny_repo(tmp_path / "py", {
        "requirements.txt": "asyncpg==0.29.0\n",
        "app.py": "import asyncpg\n\n\nasync def connect(url):\n    return await asyncpg.connect(url)\n",
    })
    (check,) = C.check_claims(_bullets("Stored all data in PostgreSQL."), facts, None, None, checker)
    assert check.status == "unverifiable", check.explanation


def test_dependency_block_of_a_manifest():
    data = load("syn_06")
    repo = data.repos["tiffin-api"]
    item = C.dependency_block(repo, "pyproject.toml", data.checker)
    assert item is not None and data.checker.is_valid(item)
    from copilot.ingest.repo import read_lines
    lines = read_lines(repo, "pyproject.toml")[item["start_line"] - 1:item["end_line"]]
    assert lines and lines[0].strip().startswith("dependencies")
