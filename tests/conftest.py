"""Shared pytest fixtures. Run tests inside WSL from the repo root: `pytest -q`."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for extra in (str(ROOT), str(ROOT / "starter-kit")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from tests.fixtures import sample_ids, start_params  # noqa: E402


@pytest.fixture(scope="session")
def samples():
    """Start arguments of all six sample candidates, keyed by candidate id."""
    return {cid: start_params(cid) for cid in sample_ids()}


@pytest.fixture(scope="session")
def params_for():
    """Factory: params_for("candidate_03", mode="ai_only", job_description=path)."""
    cache = {}

    def make(candidate, mode="copilot", job_description=None):
        key = (candidate, mode, job_description)
        if key not in cache:
            cache[key] = start_params(candidate, mode=mode, job_description=job_description)
        return cache[key]

    return make
