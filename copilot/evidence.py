"""Evidence objects and their validation.

Builders return dicts in exactly the harness format. `EvidenceChecker` applies the
same rules the harness applies, so every reply can be cleaned before it is
returned: invalid evidence is dropped, never sent.

Rules mirrored from the harness (starter-kit/harness/validate.py, reference.py):
- code: `repo` given to start; `path` relative, a regular file (mode 100644/100755) on main;
  1 <= start_line <= end_line <= line count (split on \\n, one trailing "" dropped).
- commit: 7-40 lowercase hex chars, names exactly one commit, reachable from main.
- build: `repo` given to start; optional `quote` found in the build log or the run output.
- answer: `turn` answered, answer not blank, quote found in that answer.
- resume / job_description: quote found in the resume text / job description.
- quotes: compared after collapsing whitespace runs; case-sensitive; must not be blank.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

from . import gitrepo
from .textutil import normalize_space

EVIDENCE_TYPES = ("code", "commit", "build", "answer", "resume", "job_description")
REPOSITORY_TYPES = ("code", "commit", "build")
_COMMIT_ID = re.compile(r"[0-9a-f]{7,40}")


# ------------------------------------------------------------------------------------------ builders


def code(repo: str, path: str, start_line: int, end_line: Optional[int] = None) -> Dict[str, Any]:
    end = start_line if end_line is None else end_line
    return {"type": "code", "repo": repo, "path": path, "start_line": int(start_line), "end_line": int(end)}


def commit(repo: str, sha: str) -> Dict[str, Any]:
    return {"type": "commit", "repo": repo, "commit": sha}


def build(repo: str, quote: Optional[str] = None) -> Dict[str, Any]:
    item: Dict[str, Any] = {"type": "build", "repo": repo}
    if quote:
        item["quote"] = quote
    return item


def answer(turn: int, quote: str) -> Dict[str, Any]:
    return {"type": "answer", "turn": int(turn), "quote": quote}


def resume(quote: str) -> Dict[str, Any]:
    return {"type": "resume", "quote": quote}


def jd(quote: str) -> Dict[str, Any]:
    return {"type": "job_description", "quote": quote}


def key(item: Dict[str, Any]) -> str:
    return json.dumps(item, sort_keys=True, ensure_ascii=False)


def has_repository(items: Iterable[Dict[str, Any]]) -> bool:
    return any(i.get("type") in REPOSITORY_TYPES for i in items)


def has_conversation(items: Iterable[Dict[str, Any]]) -> bool:
    return any(i.get("type") == "answer" for i in items)


# ------------------------------------------------------------------------------------------- checker


class EvidenceChecker(object):
    """Validates evidence against the sources given to `start` and the answers recorded so far."""

    def __init__(self, resume_text: str, jd_text: str, repo_paths: Dict[str, str],
                 build_texts: Dict[str, List[str]]):
        self._resume = normalize_space(resume_text or "")
        self._jd = normalize_space(jd_text or "")
        self._repo_paths = dict(repo_paths)
        self._builds = {name: [normalize_space(t) for t in texts if t] for name, texts in build_texts.items()}
        self._answers: Dict[int, str] = {}
        self._trees: Dict[str, Dict[str, str]] = {}
        self._lines: Dict[tuple, Optional[int]] = {}
        self._commits: Dict[str, List[str]] = {}

    # -- sources ------------------------------------------------------------------------------------

    def add_answer(self, turn: int, text: str) -> None:
        self._answers[int(turn)] = normalize_space(text or "")

    def repos(self) -> List[str]:
        return sorted(self._repo_paths)

    def tree(self, repo: str) -> Dict[str, str]:
        if repo not in self._trees:
            try:
                self._trees[repo] = gitrepo.ls_tree(self._repo_paths[repo])
            except (gitrepo.GitError, KeyError):
                self._trees[repo] = {}
        return self._trees[repo]

    def line_count(self, repo: str, path: str) -> Optional[int]:
        """Line count of a regular file on main, or None when it cannot be cited."""
        cache_key = (repo, path)
        if cache_key not in self._lines:
            count = None
            if repo in self._repo_paths and self.tree(repo).get(path) in gitrepo.FILE_MODES:
                data = gitrepo.blob(self._repo_paths[repo], path)
                if data is not None:
                    count = gitrepo.line_count(data)
            self._lines[cache_key] = count
        return self._lines[cache_key]

    def commit_ids(self, repo: str) -> List[str]:
        if repo not in self._commits:
            try:
                self._commits[repo] = gitrepo.rev_list(self._repo_paths[repo])
            except (gitrepo.GitError, KeyError):
                self._commits[repo] = []
        return self._commits[repo]

    # -- validation ---------------------------------------------------------------------------------

    def is_valid(self, item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        kind = item.get("type")
        if kind not in EVIDENCE_TYPES:
            return False
        try:
            if kind == "code":
                return self._valid_code(item)
            if kind == "commit":
                return self._valid_commit(item)
            if kind == "build":
                return self._valid_build(item)
            if kind == "answer":
                return self._valid_answer(item)
            if kind == "resume":
                return self._quote_in(item.get("quote"), [self._resume])
            return self._quote_in(item.get("quote"), [self._jd])
        except (TypeError, ValueError, KeyError):
            return False

    def clean(self, items: Optional[Iterable[Any]]) -> List[Dict[str, Any]]:
        """Valid items only, de-duplicated, original order kept."""
        out: List[Dict[str, Any]] = []
        seen = set()
        for item in items or []:
            if not self.is_valid(item):
                continue
            k = key(item)
            if k not in seen:
                seen.add(k)
                out.append(item)
        return out

    def clean_reply(self, value: Any) -> Any:
        """Recursively replace every "evidence" list in a reply with its cleaned version."""
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k == "evidence" and isinstance(v, list):
                    out[k] = self.clean(v)
                else:
                    out[k] = self.clean_reply(v)
            return out
        if isinstance(value, list):
            return [self.clean_reply(v) for v in value]
        return value

    def code_range(self, repo: str, path: str, start_line: int, end_line: Optional[int] = None
                   ) -> Optional[Dict[str, Any]]:
        """A code evidence object clamped into the file, or None when the file cannot be cited."""
        count = self.line_count(repo, path)
        if not count:
            return None
        end = start_line if end_line is None else end_line
        start = min(max(1, int(start_line)), count)
        end = min(max(start, int(end)), count)
        return code(repo, path, start, end)

    def resolve_commit(self, repo: str, prefix: str) -> Optional[str]:
        """Full id of the single commit on main starting with `prefix`, else None."""
        if not _COMMIT_ID.fullmatch(prefix or ""):
            return None
        hits = [sha for sha in self.commit_ids(repo) if sha.startswith(prefix)]
        return hits[0] if len(hits) == 1 else None

    # -- internals ----------------------------------------------------------------------------------

    def _valid_code(self, item: Dict[str, Any]) -> bool:
        repo, path = item.get("repo"), item.get("path")
        start, end = item.get("start_line"), item.get("end_line")
        if not isinstance(repo, str) or not isinstance(path, str) or not path or path.startswith("/"):
            return False
        if not (isinstance(start, int) and isinstance(end, int)) or isinstance(start, bool) \
                or isinstance(end, bool):
            return False
        if start < 1 or end < start:
            return False
        count = self.line_count(repo, path)
        return count is not None and end <= count

    def _valid_commit(self, item: Dict[str, Any]) -> bool:
        repo, sha = item.get("repo"), item.get("commit")
        if not isinstance(repo, str) or repo not in self._repo_paths or not isinstance(sha, str):
            return False
        return self.resolve_commit(repo, sha) is not None

    def _valid_build(self, item: Dict[str, Any]) -> bool:
        repo = item.get("repo")
        if not isinstance(repo, str) or repo not in self._repo_paths:
            return False
        if "quote" not in item:
            return True
        return self._quote_in(item.get("quote"), self._builds.get(repo, []))

    def _valid_answer(self, item: Dict[str, Any]) -> bool:
        turn = item.get("turn")
        if not isinstance(turn, int) or isinstance(turn, bool) or turn not in self._answers:
            return False
        source = self._answers[turn]
        return bool(source) and self._quote_in(item.get("quote"), [source])

    @staticmethod
    def _quote_in(quote: Any, sources: List[str]) -> bool:
        if not isinstance(quote, str):
            return False
        wanted = normalize_space(quote)
        return bool(wanted) and any(wanted in source for source in sources)
