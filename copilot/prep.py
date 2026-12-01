"""Preparation: everything `start` does before the brief is written.

prepare(params) reads the inputs of `start`, analyzes every repository, matches resume
projects to repositories, computes history signals, checks resume claims, scores
relevance to the job description and builds the question bank. It returns a `Prep`,
the read-only knowledge base for the rest of the interview.
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import claims as claims_module
from . import matching, questions, signals as signals_module
from .evidence import EvidenceChecker
from .heuristics import record
from .ingest.build import parse_build
from .ingest.jd import parse_jd
from .ingest.repo import analyze_repo
from .ingest.resume import parse_resume
from .model import BuildFacts, Prep, ProjectPrep, RepoFacts


def read_text(path: Any) -> str:
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def prepare(params: Dict[str, Any], build_bank: bool = True) -> Prep:
    resume_text = read_text((params.get("resume") or {}).get("text_path"))
    jd_text = read_text((params.get("job_description") or {}).get("path"))
    resume = parse_resume(resume_text)
    jd = parse_jd(jd_text)

    builds: Dict[str, BuildFacts] = {}
    for result in params.get("build_results") or []:
        if isinstance(result, dict) and result.get("repo"):
            builds[result["repo"]] = parse_build(result)

    repos: Dict[str, RepoFacts] = {}
    order: List[str] = []
    for repo in params.get("repos") or []:
        if not isinstance(repo, dict) or not repo.get("name") or not repo.get("path"):
            continue
        repos[repo["name"]] = analyze_repo(repo["name"], repo["path"], repo.get("url") or "")
        order.append(repo["name"])

    build_texts = {name: [b.build_log] + ([b.run_output] if b.run_output else []) for name, b in builds.items()}
    checker = EvidenceChecker(resume_text, jd_text, {name: facts.path for name, facts in repos.items()}, build_texts)

    heuristics = []
    projects: List[ProjectPrep] = []
    for project, repo in matching.match_projects(resume, [repos[name] for name in order]):
        build = builds.get(repo.name) if repo is not None else None
        sig = signals_module.compute_signals(project, repo, build, resume, checker) if repo is not None else None
        checks = claims_module.check_claims(project, repo, build, sig, checker)
        score, text, requirement_ids = matching.relevance(project, repo, build, jd, checker)
        projects.append(ProjectPrep(
            project=project, repo=repo, build=build, signals=sig, claims=checks, relevance=score,
            relevance_text=text, requirement_ids=requirement_ids, overview="", statements=[],
        ))
        if sig is not None:
            heuristics.extend(sig.heuristics)

    position = {id(p): i for i, p in enumerate(projects)}
    projects.sort(key=lambda p: (-round(p.relevance, 6), position[id(p)]))
    for p in projects:
        heuristics.append(record("relevance_order", round(p.relevance, 3),
                                 "position %d of %d" % (projects.index(p) + 1, len(projects)),
                                 subject=p.project.name))

    prep = Prep(mode=params.get("mode") or "copilot", resume=resume, jd=jd, projects=projects, repos=repos,
                builds=builds, bank=[], checker=checker, heuristics=heuristics)
    if build_bank:
        prep.bank = questions.build_bank(prep)
    return prep
