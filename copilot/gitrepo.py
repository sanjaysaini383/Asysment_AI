"""Low-level, read-only git access. Every call is deterministic and bounded by a timeout.

The repositories given to `start` are read-only clones with one branch, `main`.
All reads go through `main` (not the working tree) because the harness checks
evidence against `main`.
"""
from __future__ import annotations

import re
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

from . import config
from .model import Commit, CommitDiff, CommitFile

_GIT = ["git", "-c", "safe.directory=*", "-c", "core.quotepath=off", "-c", "color.ui=never"]
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
FILE_MODES = ("100644", "100755")


class GitError(RuntimeError):
    pass


def run(repo_path: str, args: List[str], check: bool = True) -> bytes:
    """Run git in `repo_path` and return stdout bytes. Raises GitError on failure when `check`."""
    try:
        done = subprocess.run(
            _GIT + args,
            cwd=repo_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=config.GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError("git %s failed: %s" % (" ".join(args[:2]), exc))
    if check and done.returncode != 0:
        raise GitError("git %s failed: %s" % (" ".join(args[:2]), done.stderr.decode("utf-8", "replace")[:300]))
    return done.stdout


def text(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def ls_tree(repo_path: str) -> Dict[str, str]:
    """{path: mode} for every entry on main (recursive). Paths use "/"."""
    out = run(repo_path, ["ls-tree", "-r", "-z", "main"])
    entries: Dict[str, str] = {}
    for entry in out.split(b"\0"):
        if not entry:
            continue
        meta, _tab, name = entry.partition(b"\t")
        mode = meta.split(b" ")[0].decode("ascii", "replace")
        entries[name.decode("utf-8", "replace")] = mode
    return entries


def blob(repo_path: str, path: str) -> Optional[bytes]:
    """Content of `path` on main, or None when it cannot be read."""
    try:
        return run(repo_path, ["cat-file", "blob", "main:" + path])
    except GitError:
        return None


def line_count(data: bytes) -> int:
    """Lines exactly as the harness counts them: split on \\n and drop one trailing empty element."""
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    return len(lines)


def rev_list(repo_path: str) -> List[str]:
    """Full ids of every commit reachable from main, oldest first."""
    out = text(run(repo_path, ["rev-list", "--reverse", "main"]))
    return [line.strip() for line in out.splitlines() if line.strip()]


def log(repo_path: str) -> List[Commit]:
    """Commits on main, oldest first, with per-file line counts (renames disabled)."""
    fmt = "%x1e%H%x1f%an%x1f%ae%x1f%at%x1f%ad%x1f%P%x1f%s%x1f%b%x1d"
    out = text(run(repo_path, [
        "log", "main", "--reverse", "--no-renames", "--date=short", "--numstat", "--format=" + fmt,
    ]))
    commits: List[Commit] = []
    for record in out.split("\x1e"):
        if not record.strip():
            continue
        header, _sep, rest = record.partition("\x1d")
        fields = header.split("\x1f")
        if len(fields) < 8:
            continue
        sha, name, email, stamp, date, parents, subject, body = fields[:8]
        files: List[CommitFile] = []
        insertions = deletions = 0
        for line in rest.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            added_s, deleted_s, path = parts
            if added_s == "-" or deleted_s == "-":
                files.append(CommitFile(path=path, added=-1, deleted=-1))
                continue
            try:
                added, deleted = int(added_s), int(deleted_s)
            except ValueError:
                continue
            files.append(CommitFile(path=path, added=added, deleted=deleted))
            insertions += added
            deletions += deleted
        commits.append(Commit(
            sha=sha.strip(),
            author_name=name.strip(),
            author_email=email.strip(),
            timestamp=int(stamp) if stamp.strip().isdigit() else 0,
            date=date.strip(),
            subject=subject.strip(),
            body=body.strip(),
            files=files,
            insertions=insertions,
            deletions=deletions,
            parents=len(parents.split()),
        ))
    return commits


def diff(repo_path: str, sha: str, parents: int, main_identifiers: Optional[set] = None,
         keep: Optional[Callable[[str], bool]] = None, max_lines: int = 0) -> CommitDiff:
    """Added and removed lines of one commit (against its first parent; root commits against empty).

    `main_identifiers`: identifiers present anywhere on main; used to mark removed identifiers that
    no longer exist (history-only knowledge). `keep(path)` says which files' lines are collected
    (default all); `max_lines` caps the lines kept per file and side (0: no cap), so one commit that
    rewrites a lock file or a generated file of tens of thousands of lines stays cheap to use.
    """
    if parents == 0:
        args = ["show", "--format=", "--unified=0", "--no-renames", "--no-ext-diff", sha]
    else:
        args = ["diff", "--unified=0", "--no-renames", "--no-ext-diff", sha + "^1", sha]
    out = text(run(repo_path, args, check=False))
    added: Dict[str, List[Tuple[int, str]]] = {}
    removed: Dict[str, List[Tuple[int, str]]] = {}
    old_path = new_path = None
    old_ok = new_ok = False
    old_no = new_no = 0
    for line in out.splitlines():
        if line.startswith("--- "):
            old_path = None if line[4:] == "/dev/null" else line[4:].split("/", 1)[-1]
            old_ok = old_path is not None and (keep is None or keep(old_path))
            continue
        if line.startswith("+++ "):
            new_path = None if line[4:] == "/dev/null" else line[4:].split("/", 1)[-1]
            new_ok = new_path is not None and (keep is None or keep(new_path))
            continue
        hunk = _HUNK.match(line)
        if hunk:
            old_no = int(hunk.group(1))
            new_no = int(hunk.group(3))
            continue
        if line.startswith("+") and new_path is not None:
            if new_ok and (not max_lines or len(added.get(new_path, ())) < max_lines):
                added.setdefault(new_path, []).append((new_no, line[1:]))
            new_no += 1
        elif line.startswith("-") and old_path is not None:
            if old_ok and (not max_lines or len(removed.get(old_path, ())) < max_lines):
                removed.setdefault(old_path, []).append((old_no, line[1:]))
            old_no += 1
    added_ids = _identifiers(t for rows in added.values() for _n, t in rows)
    removed_ids = _identifiers(t for rows in removed.values() for _n, t in rows)
    gone = sorted(i for i in removed_ids - added_ids if main_identifiers is None or i not in main_identifiers)
    return CommitDiff(
        sha=sha,
        added=added,
        removed=removed,
        identifiers_added=sorted(added_ids - removed_ids),
        identifiers_removed=gone,
    )


def _identifiers(lines) -> set:
    found = set()
    for line in lines:
        found.update(_IDENT.findall(line))
    return found


_BATCH_SHA = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def read_blobs(repo_path: str, paths) -> Dict[str, bytes]:
    """Contents of many files on main, read with one `git cat-file --batch` process.

    Returns {path: bytes} for every requested path that is a blob on main. Paths that are
    missing, are not blobs, or contain a line break (the batch protocol cannot express them)
    are left out. Raises GitError when git cannot be run at all.
    """
    wanted: List[str] = []
    request: List[bytes] = []
    seen = set()
    for path in paths:
        if not path or path in seen or "\n" in path or "\r" in path:
            continue
        seen.add(path)
        try:
            line = ("main:" + path + "\n").encode("utf-8", "surrogateescape")
        except UnicodeEncodeError:
            continue
        wanted.append(path)
        request.append(line)
    if not wanted:
        return {}
    try:
        done = subprocess.run(
            _GIT + ["cat-file", "--batch"],
            cwd=repo_path,
            input=b"".join(request),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=config.GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError("git cat-file --batch failed: %s" % exc)
    out = done.stdout
    if done.returncode != 0 and not out:
        raise GitError("git cat-file --batch failed: %s" % done.stderr.decode("utf-8", "replace")[:300])
    blobs: Dict[str, bytes] = {}
    pos, end = 0, len(out)
    for path in wanted:
        newline = out.find(b"\n", pos)
        if newline < 0:
            break
        header = out[pos:newline]
        pos = newline + 1
        fields = header.split(b" ")
        # "<sha> <type> <size>" is followed by the content and one LF; "<name> missing" (or
        # "ambiguous") is followed by nothing. A requested name always starts with "main:", so it
        # can never look like a sha.
        if len(fields) != 3 or not fields[2].isdigit() or not _BATCH_SHA.fullmatch(fields[0]):
            continue
        size = int(fields[2])
        if pos + size > end:
            break
        if fields[1] == b"blob":
            blobs[path] = out[pos:pos + size]
        pos += size + 1
    return blobs
