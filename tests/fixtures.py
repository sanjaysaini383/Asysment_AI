"""Turn a candidate folder into the exact arguments the harness passes to `start`.

Used by the unit tests and by the dev tools. Repositories are cloned once from their
bundles into a cache folder (outside the repo) and reused.

    from tests.fixtures import start_params, sample_ids
    params = start_params("candidate_01")          # a sample candidate of the starter kit
    params = start_params("/path/to/candidate_dir") # any folder in the harness layout
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "starter-kit"
SAMPLES = KIT / "candidates"
SYNTHETIC = ROOT / "test_candidates"
RANKING_JD = KIT / "ranking" / "job_description.md"
CACHE = Path(os.environ.get("ASYS_FIXTURE_CACHE", str(Path(tempfile.gettempdir()) / "asys-fixtures")))


def sample_ids() -> List[str]:
    return sorted(p.name for p in SAMPLES.iterdir() if (p / "candidate.json").is_file())


def synthetic_ids() -> List[str]:
    if not SYNTHETIC.is_dir():
        return []
    return sorted(p.name for p in SYNTHETIC.iterdir() if (p / "candidate.json").is_file())


def candidate_dir(candidate: str) -> Path:
    path = Path(candidate)
    if path.is_dir():
        return path.resolve()
    for base in (SAMPLES, SYNTHETIC):
        if (base / candidate / "candidate.json").is_file():
            return (base / candidate).resolve()
    raise FileNotFoundError("no candidate folder named %r" % candidate)


def _clone(bundle: Path, dest: Path) -> None:
    if (dest / ".git").is_dir():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(bundle), str(dest)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", str(dest), "remote", "remove", "origin"], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_params(candidate: str, mode: str = "copilot", job_description: Optional[str] = None) -> Dict[str, Any]:
    """Arguments of `start` for a candidate folder, with absolute paths, like the harness gives them."""
    folder = candidate_dir(candidate)
    meta = json.loads((folder / "candidate.json").read_text(encoding="utf-8"))
    digest = hashlib.sha1(str(folder).encode("utf-8")).hexdigest()[:10]
    repo_root = CACHE / ("%s-%s" % (meta["id"], digest)) / "repos"
    repos = []
    for repo in meta["repos"]:
        dest = repo_root / repo["name"]
        _clone(folder / repo["bundle"], dest)
        repos.append({"name": repo["name"], "url": repo["url"], "path": str(dest)})
    builds = []
    for result in meta["build_results"]:
        builds.append({
            "repo": result["repo"],
            "status": result["status"],
            "environment": result["environment"],
            "build_command": result["build_command"],
            "build_exit_code": result["build_exit_code"],
            "build_log_path": str(folder / result["build_log"]),
            "run_command": result.get("run_command"),
            "run_exit_code": result.get("run_exit_code"),
            "run_output_path": str(folder / result["run_output"]) if result.get("run_output") else None,
        })
    jd_path = job_description or str(folder / meta["job_description"])
    return {
        "resume": {"pdf_path": str(folder / meta["resume"]["pdf"]), "text_path": str(folder / meta["resume"]["text"])},
        "repos": repos,
        "job_description": {"path": str(Path(jd_path).resolve())},
        "build_results": builds,
        "mode": mode,
    }


def read(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()
