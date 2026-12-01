"""Tests for copilot/matching.py: resume projects matched to repositories, project relevance to the
job description, and repository evidence per requirement.
"""
from __future__ import annotations

import dataclasses
import functools
import hashlib
import types

import pytest

from copilot import evidence as ev
from copilot import matching as M
from copilot.evidence import EvidenceChecker
from copilot.ingest.build import parse_build
from copilot.ingest.jd import parse_jd
from copilot.ingest.repo import analyze_repo
from copilot.ingest.resume import parse_resume
from copilot.model import JobDescription, Requirement, Resume
from tests import fixtures
from tests.fixtures import read, sample_ids, synthetic_ids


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
    builds = {r["repo"]: parse_build(r) for r in params["build_results"]}
    repos = [analyze_repo(r["name"], r["path"], r["url"]) for r in params["repos"]]
    texts = {n: [b.build_log] + ([b.run_output] if b.run_output else []) for n, b in builds.items()}
    checker = EvidenceChecker(resume_text, jd_text, {f.name: f.path for f in repos}, texts)
    return types.SimpleNamespace(resume=parse_resume(resume_text), jd=parse_jd(jd_text), repos=repos,
                                 builds=builds, checker=checker)


def relevance_of(cid: str):
    data = load(cid)
    out = {}
    for project, repo in M.match_projects(data.resume, data.repos):
        build = data.builds.get(repo.name) if repo is not None else None
        out[project.name] = (repo.name if repo else None,) + M.relevance(project, repo, build, data.jd, data.checker)
    return out


def _resume(projects) -> Resume:
    return Resume(text="", projects=list(projects), skills=[], section_titles=[], scrubbed_text="")


# ------------------------------------------------------------------------------------------ matching


@pytest.mark.parametrize("cid", sample_ids())
def test_every_sample_project_is_matched_to_its_repository_by_link(cid):
    data = load(cid)
    pairs = M.match_projects(data.resume, data.repos)
    assert len(pairs) == len(data.resume.projects) == len(data.repos)
    for (project, repo), original in zip(pairs, data.resume.projects):
        assert project is original
        assert repo is not None and M.normalize_link(project.url) == M.normalize_link(repo.url)
    assert len({repo.name for _p, repo in pairs}) == len(data.repos)


def test_link_normalization():
    assert M.normalize_link("https://www.GitForge.example/Some-One/repo.git/") == "gitforge.example/some-one/repo"
    assert M.normalize_link("gitforge.example/some-one/repo") == "gitforge.example/some-one/repo"
    assert M.normalize_link("git@github.com:someone/repo.git") == "github.com/someone/repo"
    assert M.normalize_link(None) == ""


def test_matching_falls_back_to_the_last_link_segment_and_to_the_name():
    data = load("candidate_01")
    raft, notes = data.resume.projects
    moved = dataclasses.replace(raft, url="https://code.example/elsewhere/TLAWNG-RAFT.git")
    unnamed = dataclasses.replace(notes, url=None)
    pairs = M.match_projects(_resume([moved, unnamed]), list(reversed(data.repos)))
    assert [(p.name, r.name if r else None) for p, r in pairs] == [("Tlawng Raft", "tlawng-raft"),
                                                                   ("selfchat", "selfchat")]


def test_unclaimed_repositories_get_a_synthetic_project_at_the_end():
    data = load("candidate_01")
    raft = data.resume.projects[0]
    pairs = M.match_projects(_resume([raft]), data.repos)
    assert [(p.name, r.name) for p, r in pairs] == [("Tlawng Raft", "tlawng-raft"), ("selfchat", "selfchat")]
    synthetic = pairs[1][0]
    assert synthetic.bullets == [] and synthetic.line_no == -1 and synthetic.start is None
    assert synthetic.url == data.repos[1].url


def test_each_repository_is_used_once_and_project_names_stay_unique():
    data = load("candidate_01")
    raft = data.resume.projects[0]
    twin = dataclasses.replace(raft, line_no=raft.line_no + 20)
    pairs = M.match_projects(_resume([raft, twin]), data.repos)
    names = [p.name for p, _r in pairs]
    assert names == ["Tlawng Raft", "Tlawng Raft (2)", "selfchat"]
    assert [r.name if r else None for _p, r in pairs] == ["tlawng-raft", None, "selfchat"]
    clash = dataclasses.replace(raft, name="selfchat", url=None)
    pairs = M.match_projects(_resume([clash]), data.repos)
    assert len({p.name for p, _r in pairs}) == len(pairs)


def test_project_without_a_link_stays_without_a_repository():
    data = load("syn_07")
    pairs = M.match_projects(data.resume, data.repos)
    assert [(p.name, r.name if r else None) for p, r in pairs] == [("Sudoku Solver", "sudoku-go"),
                                                                   ("Canteen Queue Survey", None)]


def test_name_similarity():
    assert M.name_similarity("Tlawng Raft", "tlawng-raft") == 1.0
    assert M.name_similarity("SprintBoard", "sprint-board") == 1.0
    assert M.name_similarity("The Notes App", "notes-app") == 1.0
    assert M.name_similarity("Raft", "tlawng-raft") == 0.5
    assert M.name_similarity("Sudoku Solver", "sudoku-go") < 0.5
    assert M.name_similarity("Chat App", "chat-server") < 0.5


# ----------------------------------------------------------------------------------------- relevance


@pytest.mark.parametrize("cid,better,worse", [
    ("candidate_01", "selfchat", "Tlawng Raft"),        # data engineering: the Python tool, not the canvas game
    ("candidate_04", "Jotter API", "logtally"),          # backend API with Docker
    ("candidate_05", "SprintBoard", "timetable-ics"),    # full-stack web app
    ("candidate_02", "Campus Eats", "Splitkar"),         # REST API in Java
])
def test_relevance_orders_projects_sensibly(cid, better, worse):
    scores = relevance_of(cid)
    assert scores[better][1] > scores[worse][1], scores


@pytest.mark.parametrize("cid", sample_ids() + synthetic_ids())
def test_relevance_is_well_formed(cid):
    data = load(cid)
    ids = [r.id for r in data.jd.requirements]
    for name, (repo, score, text, req_ids) in relevance_of(cid).items():
        assert 0.0 <= score <= 1.0
        assert text and "\n" not in text and text.endswith(".")
        assert req_ids == [i for i in ids if i in req_ids], "requirement ids keep document order"
        if repo is None:
            assert score == 0.0 and req_ids == []


def test_relevance_names_what_the_code_shows_and_what_only_the_resume_claims():
    _repo, score, text, ids = relevance_of("candidate_04")["Jotter API"]
    assert "Docker" in text and "Redis, which the code does not show" in text and "PostgreSQL" in text
    labels = {r.id: r.label for r in load("candidate_04").jd.requirements}
    assert {labels[i] for i in ids} >= {"Python", "REST APIs", "Docker", "Testing"}
    assert "PostgreSQL" not in {labels[i] for i in ids}


def _jd(requirements, vague=False):
    return JobDescription(text="", title=None, requirements=requirements, vague=vague, vague_reason=None)


def _req(rid, text, label, kind="must"):
    return Requirement(id=rid, text=text, label=label, kind=kind, keywords=[])


def test_design_reasoning_is_left_to_the_interview_and_weights_follow_the_kind():
    data = load("candidate_03")
    project, repo = M.match_projects(data.resume, data.repos)[0]
    build = data.builds[repo.name]
    jd = _jd([_req("R1", "Testing: you write automated tests for your own code.", "Testing"),
              _req("R2", "Design: you can explain the trade-offs of your design.", "Design"),
              _req("R3", "Kafka: you have run a Kafka consumer.", "Kafka", kind="nice")])
    score, text, ids = M.relevance(project, repo, build, jd, data.checker)
    assert ids == ["R1"] and abs(score - 2 / 3.0) < 1e-3
    assert "Kafka" in text and "Design" not in text
    vague = M.relevance(project, repo, build, _jd(jd.requirements, vague=True), data.checker)
    assert vague[0] == 0.0 and vague[2] == [] and "no concrete skill" in vague[1]
    empty = M.relevance(project, repo, build, _jd([]), data.checker)
    assert empty[0] == 0.0 and empty[2] == []
    assert M.relevance(project, None, None, jd, data.checker)[0] == 0.0


def test_relevance_is_deterministic():
    assert relevance_of("candidate_06") == relevance_of("candidate_06")


# ------------------------------------------------------------------------------ requirement evidence


@pytest.mark.parametrize("cid", sample_ids() + synthetic_ids())
def test_requirement_evidence_is_valid_repository_evidence(cid):
    data = load(cid)
    for project, repo in M.match_projects(data.resume, data.repos):
        build = data.builds.get(repo.name) if repo is not None else None
        for req in data.jd.requirements:
            items = M.requirement_evidence(req, repo, build, data.checker)
            assert len(items) <= 3
            assert all(i["type"] in ev.REPOSITORY_TYPES and data.checker.is_valid(i) for i in items), req.label
            if repo is None:
                assert items == []


def test_requirement_evidence_follows_the_requirement():
    data = load("candidate_04")
    jd = {r.label: r for r in data.jd.requirements}
    jotter = [r for r in data.repos if r.name == "jotter-api"][0]
    build = data.builds["jotter-api"]
    docker = M.requirement_evidence(jd["Docker"], jotter, build, data.checker)
    assert docker and docker[0]["path"] == "Dockerfile"
    testing = M.requirement_evidence(jd["Testing"], jotter, build, data.checker)
    assert testing[0] == ev.build("jotter-api", build.test_summary_line)
    assert M.requirement_evidence(jd["Redis"], jotter, build, data.checker) == []
    git = [r for r in load("candidate_05").jd.requirements if r.label == "Git"][0]
    commits = M.requirement_evidence(git, load("candidate_05").repos[1], None, load("candidate_05").checker)
    assert commits and all(i["type"] == "commit" for i in commits)
