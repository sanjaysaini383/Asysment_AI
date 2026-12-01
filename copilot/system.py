"""The system the harness talks to: the `Copilot` class with the seven methods.

Class mode:   python3 -m harness run --class copilot/system.py:Copilot ...
Stdio mode:   python3 -m copilot.stdio_main  (see copilot/stdio_main.py)

Every method is defensive: an unexpected exception is logged to standard error and a
valid, conservative reply is returned instead (an exception would end the run).
"""
from __future__ import annotations

import os
import sys
import traceback
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:  # allow loading this file by path (harness --class FILE.py:Class)
    sys.path.insert(0, _ROOT)

from copilot import config  # noqa: E402
from copilot.model import InterviewState, Prep  # noqa: E402


def _log(message: str) -> None:
    sys.stderr.write(message.rstrip("\n") + "\n")
    sys.stderr.flush()


class Copilot(object):
    """Evidence-backed project interviewer."""

    def __init__(self) -> None:
        self._prep: Optional[Prep] = None
        self._state: Optional[InterviewState] = None
        self._mode = "copilot"

    # ------------------------------------------------------------------------------------- interview

    def start(self, resume: Dict[str, Any], repos: List[Dict[str, Any]], job_description: Dict[str, Any],
              build_results: List[Dict[str, Any]], mode: str = "copilot") -> Dict[str, Any]:
        from copilot.brief import build_brief
        from copilot.prep import prepare

        self._mode = mode if mode in ("copilot", "ai_only") else "copilot"
        self._state = InterviewState(mode=self._mode)
        params = {"resume": resume, "repos": repos, "job_description": job_description,
                  "build_results": build_results, "mode": self._mode}
        try:
            self._prep = prepare(params)
            return build_brief(self._prep)
        except Exception:  # noqa: BLE001 - never crash the harness run
            _log("start failed:\n" + traceback.format_exc())
            return _fallback_brief(params)

    def suggest(self) -> Dict[str, Any]:
        from copilot import interview

        return self._guard("suggest", lambda: interview.suggest(self._prep, self._state),
                           {"question": None, "reason": "No suggestion is available."})

    def asked(self, question: str) -> Dict[str, Any]:
        from copilot import interview

        return self._guard("asked", lambda: interview.asked(self._prep, self._state, question) or {}, {})

    def record(self, candidate_answer: str) -> Dict[str, Any]:
        from copilot import interview

        return self._guard("record", lambda: interview.record(self._prep, self._state, candidate_answer or ""),
                           {"assessment": "The answer was recorded but could not be judged.", "follow_up": None,
                            "evidence": []})

    def notes(self) -> Dict[str, Any]:
        from copilot import interview

        return self._guard("notes", lambda: interview.notes(self._prep, self._state),
                           {"verified": [], "contradicted": [], "unclear": []})

    def report(self) -> Dict[str, Any]:
        from copilot.report import build_report

        result = self._guard("report", lambda: build_report(self._prep, self._state), None)
        if result is None:
            result = _fallback_report(self._prep)
        _log_peak_memory()
        return result

    # --------------------------------------------------------------------------------------- ranking

    def rank(self, job_description: Dict[str, Any], reports: List[Dict[str, Any]]) -> Dict[str, Any]:
        from copilot.rank import rank as rank_reports

        try:
            return rank_reports(job_description, reports)
        except Exception:  # noqa: BLE001
            _log("rank failed:\n" + traceback.format_exc())
            ids = sorted(str(r.get("candidate")) for r in reports if isinstance(r, dict))
            return {"ranking": [{"candidate": cid, "reason": "Ranking failed; candidates are listed by id."}
                                for cid in ids]}

    # ------------------------------------------------------------------------------------- internals

    def _guard(self, name: str, call, fallback):
        if self._prep is None or self._state is None:
            return fallback
        try:
            return call()
        except Exception:  # noqa: BLE001
            _log("%s failed:\n%s" % (name, traceback.format_exc()))
            return fallback


def _fallback_brief(params: Dict[str, Any]) -> Dict[str, Any]:
    projects = []
    statuses = {b.get("repo"): b.get("status") for b in params.get("build_results") or [] if isinstance(b, dict)}
    for repo in params.get("repos") or []:
        name = repo.get("name") if isinstance(repo, dict) else None
        if not name:
            continue
        status = statuses.get(name)
        projects.append({
            "name": name, "repo": name, "overview": "The repository could not be analyzed.",
            "relevance": "Unknown.", "build_status": status if status in ("success", "failure") else "unknown",
            "claims": [], "statements": [],
        })
    return {"summary": "Preparation failed; the brief is incomplete.", "projects": projects, "plan": []}


def _fallback_report(prep: Optional[Prep]) -> Dict[str, Any]:
    projects = []
    if prep is not None:
        for p in prep.projects:
            projects.append({"name": p.project.name, "repo": p.repo.name if p.repo else None,
                             "verdict": "Inconclusive", "evidence": []})
    return {
        "verdict": "Inconclusive", "evidence": [],
        "summary": "The report could not be completed; nothing is concluded.",
        "projects": projects,
        "skills": {area: {"level": None, "evidence": []} for area in ("ownership", "understanding",
                                                                        "design_reasoning")},
        "job_fit": [], "heuristics": [],
    }


def _log_peak_memory() -> None:
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        _log("peak memory: %s kB (backend %s)" % (peak, config.LLM_BACKEND))
    except Exception:  # noqa: BLE001 - not available on every platform
        pass
