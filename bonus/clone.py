"""Full-history clone of one public repository into the output folder, read-only afterwards.

``git clone --no-checkout --single-branch --branch <default>`` fetches the complete history of
the branch the analyzers read and writes no working tree: nothing from the repository is ever
executed or materialized on disk, and the analyzers read everything through git. The branch is
renamed to ``main`` because ``copilot.gitrepo`` reads ``main``. The size cap is applied before
cloning from the API's ``size`` field (kilobytes); the clone has a timeout, and a failed or
timed-out clone is removed and reported, never retried. An existing clone is reused, so a re-run
in the same output folder needs no network for this step.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Tuple

SAFE_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
DEFAULT_TIMEOUT = 180


def safe_name(login: Optional[str], repo: Optional[str]) -> Optional[str]:
    """Folder name ``<login>__<repo>`` when both parts are plain names, else None."""
    if not login or not repo or not SAFE_NAME.match(login) or not SAFE_NAME.match(repo):
        return None
    if ".." in login or ".." in repo:
        return None
    return "%s__%s" % (login, repo)


def clone_repo(clone_url: str, default_branch: str, dest: str, timeout: int = DEFAULT_TIMEOUT,
               offline: bool = False) -> Tuple[bool, str]:
    """Clone ``clone_url`` into ``dest`` with its history on a local branch ``main``.

    Returns (ok, note). Tests replace this function with one that clones a local bundle.
    """
    target = Path(dest)
    if (target / ".git").is_dir() or (target / "HEAD").is_file():
        return True, "reused the existing clone"
    if offline:
        return False, "offline mode: cloning is disabled"
    if not clone_url.startswith("https://"):
        return False, "only https clone URLs are used"
    branch = default_branch or "main"
    if branch.startswith("-") or any(ch.isspace() for ch in branch):
        return False, "unexpected default branch name"
    target.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    command = ["git", "-c", "credential.helper=", "-c", "core.askPass=", "clone", "-q", "--no-checkout",
               "--single-branch", "--branch", branch, "--", clone_url, str(target)]
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        shutil.rmtree(str(target), ignore_errors=True)
        return False, "clone timed out after %d s" % timeout
    except OSError as exc:
        return False, "git could not run: %s" % exc
    if done.returncode != 0:
        shutil.rmtree(str(target), ignore_errors=True)
        return False, "git clone failed: %s" % done.stderr.decode("utf-8", "replace").strip()[:200]
    if branch != "main":
        done = subprocess.run(["git", "-C", str(target), "branch", "-M", branch, "main"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, env=env)
        if done.returncode != 0:
            shutil.rmtree(str(target), ignore_errors=True)
            return False, "could not rename the branch to main: %s" % done.stderr.decode("utf-8", "replace")[:200]
    return True, "cloned"
