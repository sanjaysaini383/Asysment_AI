"""Build a `Prep` for tests, even while some Wave 2 modules are still being written.

make_prep("candidate_01") uses copilot.prep.prepare when every module it imports exists.
Otherwise it falls back to a minimal Prep built from the ingest modules only (projects
matched by link or name, no signals, no claims, relevance 0), so each module can be
developed and tested in parallel. Production code never uses this fallback.
"""
from __future__ import annotations

from typing import Optional

from tests.fixtures import start_params


def make_prep(candidate: str, mode: str = "copilot", job_description: Optional[str] = None,
              build_bank: bool = True, allow_fallback: bool = True):
    params = start_params(candidate, mode=mode, job_description=job_description)
    try:
        from copilot import prep as prep_module
        return prep_module.prepare(params, build_bank=build_bank)
    except (ImportError, AttributeError, NotImplementedError):
        if not allow_fallback:
            raise
    return _fallback(params, build_bank)


def _fallback(params, build_bank):
    from copilot.evidence import EvidenceChecker
    from copilot.ingest.build import parse_build
    from copilot.ingest.jd import parse_jd
    from copilot.ingest.repo import analyze_repo
    from copilot.ingest.resume import parse_resume
    from copilot.model import Prep, ProjectPrep, ResumeProject
    from tests.fixtures import read as read_text

    resume_text = read_text(params["resume"]["text_path"])
    jd_text = read_text(params["job_description"]["path"])
    resume, jd = parse_resume(resume_text), parse_jd(jd_text)
    builds = {r["repo"]: parse_build(r) for r in params["build_results"]}
    repos = {r["name"]: analyze_repo(r["name"], r["path"], r["url"]) for r in params["repos"]}
    texts = {n: [b.build_log] + ([b.run_output] if b.run_output else []) for n, b in builds.items()}
    checker = EvidenceChecker(resume_text, jd_text, {n: f.path for n, f in repos.items()}, texts)

    used, projects = set(), []
    for project in resume.projects:
        match = None
        for name in sorted(repos):
            url = (project.url or "").rstrip("/").lower()
            if name not in used and (url.endswith("/" + name.lower()) or project.name.lower().replace(" ", "")
                                     == name.lower().replace("-", "")):
                match = repos[name]
                break
        if match is not None:
            used.add(match.name)
        projects.append(ProjectPrep(project=project, repo=match, build=builds.get(match.name) if match else None,
                                    signals=None, claims=[], relevance=0.0, relevance_text="", requirement_ids=[],
                                    overview="", statements=[]))
    for name in sorted(set(repos) - used):
        synthetic = ResumeProject(name=name, title_line="", tagline="", dates_text=None, start=None, end=None,
                                  url=repos[name].url, bullets=[], line_no=-1)
        projects.append(ProjectPrep(project=synthetic, repo=repos[name], build=builds.get(name), signals=None,
                                    claims=[], relevance=0.0, relevance_text="", requirement_ids=[], overview="",
                                    statements=[]))
    prep = Prep(mode=params["mode"], resume=resume, jd=jd, projects=projects, repos=repos, builds=builds, bank=[],
                checker=checker, heuristics=[])
    if build_bank:
        try:
            from copilot import questions
            prep.bank = questions.build_bank(prep)
        except (ImportError, AttributeError, NotImplementedError):
            prep.bank = []
    return prep
