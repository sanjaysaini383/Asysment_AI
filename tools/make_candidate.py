#!/usr/bin/env python3
"""Build synthetic candidate folders in the harness layout from small Python specs.

The sample candidates come without ground truth, so the test suite also uses candidates whose
truth is known because we wrote them. Each generator in `tools/synthetic/<id>.py` describes one
candidate (resume, job description, repositories as lists of commits, build results and the
expected truth) and this module turns that description into a folder the harness accepts:

    <out>/<id>/candidate.json
    <out>/<id>/resume.txt, resume.pdf, job_description.md
    <out>/<id>/repos/<repo>.bundle             one branch, main; HEAD is main; no tags
    <out>/<id>/build_results/<repo>/build.log  (+ run_output.txt when the build succeeded)
    <out>/<id>/expected.json                   the truth, plus facts measured from git

Usage, inside WSL from the repo root:

    python3 tools/make_candidate.py --all                  # every tools/synthetic/syn_*.py
    python3 tools/make_candidate.py syn_01 syn_04          # some of them
    python3 tools/make_candidate.py syn_01 --out /tmp/x    # into another folder
    python3 tools/make_candidate.py --all --check          # then run `harness candidates` on them

Library:

    from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, build_candidate

A commit is an author, a date, a message and the file changes it makes: `write` (full text),
`edit` (exact replacements, each old text must occur exactly once), `append` and `delete`.
Dates are written "YYYY-MM-DD HH:MM" with an optional "+HHMM" offset (default +0530).

`validate` (run by `build_candidate` before anything is written) raises SpecError for whatever
would give a wrong or broken folder instead of letting it through: a day or time that does not
exist (2026-02-30 is not moved to March), a name or e-mail git cannot store, a resume that does not
fit on one PDF page or holds a character the PDF font lacks, an edit that does not apply, ...

Determinism: commits are written with `git fast-import` from explicit authors, committers, dates
and file contents, so commit ids are identical on every run and every machine. Text files are
written byte for byte (UTF-8, LF). The PDF holds no dates or ids. Bundles are packed with one
thread, so they are byte-identical when made with the same git version.

expected.json (all keys except "measured" come from the generator; see tools/synthetic/*.py):

    id                  candidate id
    summary             one sentence: what this candidate tests
    persona             how the candidate answers in the interview the verdict below assumes
    authorship          overall verdict expected after an interview with that persona
    verdict_without_interview   verdict expected when no answer gives evidence (always the
                        asymmetric "Inconclusive": static signals alone never decide)
    jd_vague            true when the job description has no concrete requirement
    jd                  {"title", "must", "nice"} or {"title", "concrete_requirements": 0}
    projects            resume projects in order: {"name", "repo" (or null), "url" (or null),
                        "dates_text" (or null), "bullets", "verdict"}
    repos               per repo, always: language, build ("success" | "failure"), run_exit_code,
                        tests_total / tests_failed (as the build output reports them; null when
                        nothing ran), bulk_import, team, suspicious, timeline ("consistent" |
                        "inconsistent"), candidate_author, candidate_email, candidate_handle,
                        negatives (the expected RepoSignals.negatives), third_party_dependencies,
                        constants ({name: value as written}), missing_files;
                        when the pattern applies: fix_commit (+ fix_test, fix_commit_author),
                        refactor_commit + removed_identifiers (identifiers gone from main),
                        break_commit + missing_file_included_by, bulk_commit (+ bulk_commit_files),
                        claimed_tests, claimed_months, candidate_line_share_range,
                        candidate_files, other_authors, suspicious_locations ([{"path" or
                        "commit", "contains"}]), stdlib_only, technologies_used,
                        technologies_claimed_but_absent, todo_items, manifests, benchmark_code,
                        coverage_tooling, build_exit_code, tests_reported_as
    claims              one per resume bullet, in resume order: {"project", "repo" (or null),
                        "bullet_contains" (exact substring of the bullet), "status" (the ideal
                        ClaimCheck status), "accept" (statuses that are still correct; never
                        "contradicted" for a true claim, never "verified" for a false one), "why"}
    notes               free text
    measured            per repo, computed from git after building: tip, n_commits, n_authors,
                        authors [{name, email, commits, insertions, line_share}],
                        candidate_line_share, first_date, last_date, span_days, active_days,
                        largest_commit_share, first_commit_share, files_on_main,
                        commits [{sha, date, author, email, subject, insertions, deletions, files}]
"""
from __future__ import annotations

import argparse
import calendar
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_DIR = ROOT / "tools" / "synthetic"
DEFAULT_OUT = ROOT / "test_candidates"
KIT = ROOT / "starter-kit"
DEFAULT_TZ = "+0530"

VERDICTS = ("Author", "Not Author", "Inconclusive")
CLAIM_STATUSES = ("verified", "contradicted", "unverifiable")
REQUIRED_EXPECTED = ("summary", "persona", "authorship", "verdict_without_interview", "jd_vague", "jd",
                     "projects", "repos", "claims", "notes")

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_REPO_NAME = re.compile(r"[a-z0-9-]+")
_PATH = re.compile(r"[A-Za-z0-9._@+-]+(?:/[A-Za-z0-9._@+-]+)*")
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?(?:\s*([+-])(\d{2}):?(\d{2}))?")


class SpecError(ValueError):
    """The generator spec is inconsistent (bad path, edit that does not apply, ...)."""


# ------------------------------------------------------------------------------------------ the spec


@dataclass(frozen=True)
class Author:
    name: str
    email: str


@dataclass
class Commit:
    author: Author
    date: str                                    # "YYYY-MM-DD HH:MM" (+ optional " +HHMM")
    message: str                                 # subject, blank line, body
    write: Dict[str, str] = field(default_factory=dict)                     # path -> full text
    edit: Dict[str, List[Tuple[str, str]]] = field(default_factory=dict)    # path -> [(old, new)]
    append: Dict[str, str] = field(default_factory=dict)                    # path -> text to add
    delete: List[str] = field(default_factory=list)
    committer: Optional[Author] = None           # defaults to the author
    commit_date: Optional[str] = None            # defaults to the author date

    @property
    def subject(self) -> str:
        return self.message.strip().split("\n", 1)[0].strip()


@dataclass
class Build:
    environment: str
    build_command: str
    build_log: str
    build_exit_code: int = 0
    run_command: Optional[str] = None
    run_exit_code: Optional[int] = None
    run_output: Optional[str] = None

    @property
    def status(self) -> str:
        return "success" if self.build_exit_code == 0 else "failure"


@dataclass
class Repo:
    name: str
    url: str
    commits: List[Commit]
    build: Build
    executable: List[str] = field(default_factory=list)   # paths stored with mode 100755


@dataclass
class CandidateSpec:
    id: str
    resume: str
    job_description: str
    repos: List[Repo]
    expected: Dict[str, Any]


# ------------------------------------------------------------------------------------- file trees


def _check_path(path: str, where: str) -> None:
    if not _PATH.fullmatch(path) or any(part in (".", "..") for part in path.split("/")):
        raise SpecError("%s: %r is not a plain relative path" % (where, path))


def apply_commit(tree: Dict[str, str], commit: Commit, where: str = "commit") -> Dict[str, str]:
    """The file tree after `commit`: delete, then write, then edit, then append."""
    new = dict(tree)
    for path in commit.delete:
        if path not in new:
            raise SpecError("%s: cannot delete %s, it does not exist" % (where, path))
        del new[path]
    for path, text in commit.write.items():
        _check_path(path, where)
        new[path] = text
    for path, edits in commit.edit.items():
        if path not in new:
            raise SpecError("%s: cannot edit %s, it does not exist" % (where, path))
        text = new[path]
        for old, replacement in edits:
            count = text.count(old) if old else 0
            if count != 1:
                raise SpecError("%s: edit of %s: the old text occurs %d times, it must occur once: %r"
                                % (where, path, count, old[:80]))
            text = text.replace(old, replacement)
        new[path] = text
    for path, text in commit.append.items():
        if path not in new:
            raise SpecError("%s: cannot append to %s, it does not exist" % (where, path))
        new[path] = new[path] + text
    return new


def trees(commits: Sequence[Commit]) -> List[Dict[str, str]]:
    """The file tree after each commit, in order."""
    out: List[Dict[str, str]] = []
    tree: Dict[str, str] = {}
    for index, commit in enumerate(commits, 1):
        tree = apply_commit(tree, commit, "commit %d (%s)" % (index, commit.subject))
        out.append(tree)
    return out


def final_tree(commits: Sequence[Commit]) -> Dict[str, str]:
    """The file tree on main: what the last commit leaves."""
    all_trees = trees(commits)
    return all_trees[-1] if all_trees else {}


# ------------------------------------------------------------------------------------------- dates


def git_date(text: str, default_tz: str = DEFAULT_TZ) -> str:
    """'2026-01-05 21:14' (+ optional '+0530') -> git raw date '1767627840 +0530'. No clock involved.

    Raises SpecError for any other format and for a day, time or offset that does not exist
    (2026-02-30, 25:61, +0575): calendar.timegm would roll those over into another date without
    a word, and the commit dates are the ground truth of the timeline checks.
    """
    match = _DATE.fullmatch(text.strip())
    if not match:
        raise SpecError("bad date %r: write YYYY-MM-DD HH:MM with an optional +HHMM offset" % text)
    year, month, day, hour, minute = (int(match.group(i)) for i in range(1, 6))
    second = int(match.group(6) or 0)
    if match.group(7):
        sign, off_h, off_m = match.group(7), int(match.group(8)), int(match.group(9))
    else:
        tz = re.fullmatch(r"([+-])(\d{2})(\d{2})", default_tz)
        if not tz:
            raise SpecError("bad default time zone %r" % default_tz)
        sign, off_h, off_m = tz.group(1), int(tz.group(2)), int(tz.group(3))
    if year < 1970:
        raise SpecError("bad date %r: git cannot store dates before 1970" % text)
    if not (1 <= month <= 12 and 1 <= day <= calendar.monthrange(year, month)[1]):
        raise SpecError("bad date %r: there is no such day" % text)
    if not (hour < 24 and minute < 60 and second < 60):
        raise SpecError("bad date %r: there is no such time of day" % text)
    if off_m >= 60 or off_h * 100 + off_m > 1400:      # git refuses offsets beyond +-1400
        raise SpecError("bad date %r: %s%02d%02d is not a time zone offset" % (text, sign, off_h, off_m))
    offset = (off_h * 60 + off_m) * 60 * (1 if sign == "+" else -1)
    stamp = calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0)) - offset
    if stamp < 0:
        raise SpecError("bad date %r: git cannot store a time before 1970-01-01 00:00 UTC" % text)
    return "%d %s%02d%02d" % (stamp, sign, off_h, off_m)


# --------------------------------------------------------------------------------------------- git


def _git_env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    })
    return env


def _git(args: List[str], data: Optional[bytes] = None) -> bytes:
    command = ["git", "-c", "pack.threads=1", "-c", "core.autocrlf=false", "-c", "gc.auto=0"] + args
    done = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_git_env())
    if done.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args[:3]), done.stderr.decode("utf-8", "replace")))
    return done.stdout


_BAD_NAME = re.compile(r"[<>\x00-\x1f\x7f]")
_EMAIL = re.compile(r"[^<>\s@\x00-\x1f\x7f]+@[^<>\s@\x00-\x1f\x7f]+")


def check_person(person: Author, role: str, where: str) -> None:
    """Raise SpecError for a name or e-mail that git cannot store as written.

    '<', '>' or a line break would break the fast-import stream (git then fails with a RuntimeError
    and a crash report), and `git commit` itself never writes an empty name or one with spaces at
    either end, so neither can appear in a genuine history.
    """
    name, email = person.name, person.email
    if not name.strip():
        raise SpecError("%s: the %s name is empty" % (where, role))
    if name != name.strip() or _BAD_NAME.search(name):
        raise SpecError("%s: the %s name %r must not hold '<', '>', control characters or spaces at either end"
                        % (where, role, name))
    if not _EMAIL.fullmatch(email):
        raise SpecError("%s: the %s e-mail %r must look like user@host, without spaces, '<' or '>'"
                        % (where, role, email))


def _clean_message(message: str) -> str:
    """What `git commit` stores: trailing spaces and outer blank lines removed, one final newline."""
    lines = [line.rstrip() for line in message.strip("\n").split("\n")]
    out: List[str] = []
    for line in lines:
        if line == "" and out and out[-1] == "":
            continue
        out.append(line)
    return "\n".join(out).strip("\n") + "\n"


def fast_import_stream(repo: Repo) -> bytes:
    """A `git fast-import` stream that writes every commit of the repo onto refs/heads/main."""
    out = bytearray()
    for index, (commit, tree) in enumerate(zip(repo.commits, trees(repo.commits)), 1):
        if not tree:
            raise SpecError("%s: commit %d leaves the repository empty" % (repo.name, index))
        author = commit.author
        committer = commit.committer or author
        check_person(author, "author", "%s: commit %d" % (repo.name, index))
        check_person(committer, "committer", "%s: commit %d" % (repo.name, index))
        message = _clean_message(commit.message).encode("utf-8")
        out += b"commit refs/heads/main\n"
        out += b"mark :%d\n" % index
        out += ("author %s <%s> %s\n" % (author.name, author.email, git_date(commit.date))).encode("utf-8")
        out += ("committer %s <%s> %s\n" % (committer.name, committer.email,
                                            git_date(commit.commit_date or commit.date))).encode("utf-8")
        out += b"data %d\n" % len(message) + message + b"\n"
        out += b"deleteall\n"
        for path in sorted(tree):
            data = tree[path].encode("utf-8")
            mode = b"100755" if path in repo.executable else b"100644"
            out += b"M " + mode + b" inline " + path.encode("utf-8") + b"\n"
            out += b"data %d\n" % len(data) + data + b"\n"
    out += b"done\n"
    return bytes(out)


def make_repo(repo: Repo, workdir: Path) -> Path:
    """A bare repository holding the commits of `repo` on main, with HEAD pointing at main."""
    git_dir = workdir / (repo.name + ".git")
    _git(["init", "-q", "--bare", "--template=", str(git_dir)])
    _git(["--git-dir", str(git_dir), "symbolic-ref", "HEAD", "refs/heads/main"])
    _git(["--git-dir", str(git_dir), "fast-import", "--quiet", "--done"], data=fast_import_stream(repo))
    return git_dir


def make_bundle(git_dir: Path, bundle: Path) -> str:
    """Write `git bundle create <bundle> HEAD main`; return the id of main."""
    bundle.parent.mkdir(parents=True, exist_ok=True)
    _git(["--git-dir", str(git_dir), "bundle", "create", str(bundle), "HEAD", "main"])
    return _git(["--git-dir", str(git_dir), "rev-parse", "main"]).decode("ascii").strip()


def measure(git_dir: Path, candidate_email: Optional[str] = None) -> Dict[str, Any]:
    """History facts straight from git: what a correct analysis of the repository must find."""
    fmt = "%x1e%H%x1f%an%x1f%ae%x1f%ad%x1f%s"
    out = _git(["--git-dir", str(git_dir), "log", "main", "--reverse", "--no-renames", "--date=short",
                "--numstat", "--format=" + fmt]).decode("utf-8")
    commits: List[Dict[str, Any]] = []
    for record in out.split("\x1e"):
        if not record.strip():
            continue
        header, _sep, rest = record.partition("\n")
        sha, name, email, date, subject = header.split("\x1f")
        insertions = deletions = files = 0
        for line in rest.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            files += 1
            if parts[0] != "-":
                insertions += int(parts[0])
                deletions += int(parts[1])
        commits.append({"sha": sha, "date": date, "author": name, "email": email, "subject": subject,
                        "insertions": insertions, "deletions": deletions, "files": files})
    total = sum(c["insertions"] for c in commits) or 1
    authors: Dict[str, Dict[str, Any]] = {}
    for c in commits:
        entry = authors.setdefault(c["email"].lower(), {"name": c["author"], "email": c["email"], "commits": 0,
                                                        "insertions": 0})
        entry["commits"] += 1
        entry["insertions"] += c["insertions"]
    author_list = sorted(authors.values(), key=lambda a: (-a["insertions"], a["email"]))
    for a in author_list:
        a["line_share"] = round(a["insertions"] / total, 4)
    candidate_share = None
    if candidate_email:
        hit = authors.get(candidate_email.lower())
        candidate_share = hit["line_share"] if hit else 0.0
    dates = [c["date"] for c in commits]
    first, last = (dates[0], dates[-1]) if dates else (None, None)
    span = 0
    if first and last:
        y1, m1, d1 = (int(x) for x in first.split("-"))
        y2, m2, d2 = (int(x) for x in last.split("-"))
        span = (calendar.timegm((y2, m2, d2, 0, 0, 0, 0, 0, 0)) - calendar.timegm((y1, m1, d1, 0, 0, 0, 0, 0, 0))) // 86400
    files_on_main = sorted(p for p in _git(["--git-dir", str(git_dir), "ls-tree", "-r", "-z", "--name-only", "main"])
                           .decode("utf-8").split("\0") if p)
    return {
        "tip": commits[-1]["sha"] if commits else None,
        "n_commits": len(commits),
        "n_authors": len(authors),
        "authors": author_list,
        "candidate_line_share": candidate_share,
        "first_date": first,
        "last_date": last,
        "span_days": span,
        "active_days": len(set(dates)),
        "largest_commit_share": round(max((c["insertions"] for c in commits), default=0) / total, 4),
        "first_commit_share": round((commits[0]["insertions"] if commits else 0) / total, 4),
        "files_on_main": files_on_main,
        "commits": commits,
    }


# --------------------------------------------------------------------------------------------- PDF


MIN_PDF_FONT_SIZE = 5.0

# Advance widths of the printable ASCII characters 32..126 in Helvetica and Helvetica-Bold, in
# 1/1000 em, from Adobe's font metrics (AFM) of the standard PDF fonts, as WinAnsiEncoding maps
# them (39 is quotesingle, 96 is grave). Any other Windows-1252 character counts as _WIDEST, the
# widest glyph of both fonts ('@'), so a measured line is never narrower than the real one.
_HELVETICA = tuple(int(w) for w in """
278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 556 556 556 556 556 556 556 556 556 556
278 278 584 584 584 556 1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 667 778 722 667
611 722 667 944 667 667 611 278 278 278 469 556 333 556 556 500 556 556 278 556 556 222 222 500 222 833
556 556 556 556 333 500 278 556 500 722 500 500 500 334 260 334 584
""".split())
_HELVETICA_BOLD = tuple(int(w) for w in """
278 333 474 556 556 889 722 238 333 333 389 584 278 333 278 278 556 556 556 556 556 556 556 556 556 556
333 333 584 584 584 611 975 722 722 722 722 667 611 778 722 278 556 722 611 833 722 778 667 778 722 667
611 722 667 944 667 667 611 333 278 333 584 556 333 556 611 556 611 556 333 611 611 278 278 556 278 889
611 611 611 611 389 556 333 611 556 778 556 556 500 389 280 389 584
""".split())
_WIDEST = 1015


def _pdf_escape(text: str) -> bytes:
    try:
        data = text.encode("cp1252")
    except UnicodeEncodeError as exc:
        bad = text[exc.start]
        raise SpecError("the PDF font (WinAnsiEncoding) cannot show %r (U+%04X); write it in plain text"
                        % (bad, ord(bad)))
    return data.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _pdf_number(value: float) -> str:
    text = ("%.2f" % value).rstrip("0").rstrip(".")
    return text or "0"


def _text_width(text: str, size: float, bold: bool) -> float:
    """Width in points of `text` set in Helvetica (or Helvetica-Bold) at `size`."""
    table = _HELVETICA_BOLD if bold else _HELVETICA
    return sum(table[ord(ch) - 32] if 32 <= ord(ch) <= 126 else _WIDEST for ch in text) * size / 1000.0


def _wrap(line: str, chars: int, room: float, size: float, bold: bool) -> List[str]:
    """textwrap's pieces of at most `chars` characters, narrowed until every piece fits in `room` points."""
    while True:
        pieces = textwrap.wrap(line, chars, break_long_words=True, break_on_hyphens=False) or [""]
        if chars <= 1 or all(_text_width(piece, size, bold) <= room for piece in pieces):
            return pieces
        chars -= 1


def make_pdf(text: str, title: str = "Resume") -> bytes:
    """A minimal valid one-page A4 PDF that shows `text` in Helvetica. Deterministic: no dates, no ids.

    The first line and the upper-case section titles are set in bold. Long lines are wrapped by the
    real glyph widths, so no line runs past the right margin, and the font size shrinks (down to
    MIN_PDF_FONT_SIZE) until every line fits above the bottom margin. resume.pdf must show the
    same text as resume.txt, so a text that still does not fit, or that holds a character the
    font's encoding (Windows-1252) lacks, raises SpecError instead of being cut or garbled.
    """
    width, height, margin_x, top, bottom = 595, 842, 54, 60, 40
    room = width - 2 * margin_x
    source = text.rstrip("\n").split("\n")
    size = 10.0
    lines: List[Tuple[str, bool]] = []
    while True:
        leading = size * 1.25
        max_chars = max(20, int(room / (size * 0.53)))
        lines = []
        for index, line in enumerate(source):
            bold = index == 0 or (line.strip().isupper() and len(line.strip()) <= 40)
            pieces = _wrap(line, max_chars, room, size + (1 if bold else 0), bold)
            lines.extend((piece, bold) for piece in pieces)
        if len(lines) * leading <= height - top - bottom:
            break
        if size <= MIN_PDF_FONT_SIZE:
            raise SpecError("the resume needs %d lines, but one page holds %d even at %g pt; shorten it"
                            % (len(lines), int((height - top - bottom) // leading), size))
        size -= 0.5
    ops = [b"BT"]
    y = height - top
    for piece, bold in lines:
        if piece.strip():
            font = b"/F2" if bold else b"/F1"
            ops.append(b"%s %s Tf" % (font, _pdf_number(size + (1 if bold else 0)).encode("ascii")))
            ops.append(b"1 0 0 1 %d %s Tm" % (margin_x, _pdf_number(y).encode("ascii")))
            ops.append(b"(" + _pdf_escape(piece) + b") Tj")
        y -= leading
    ops.append(b"ET")
    stream = b"\n".join(ops) + b"\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> "
        b"/Contents 6 0 R >>" % (width, height),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
        b"<< /Title (" + _pdf_escape(title) + b") /Producer (tools/make_candidate.py) >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n" % (len(objects) + 1)
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\n" % (len(objects) + 1, len(objects))
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)


# ------------------------------------------------------------------------------------- validation


def validate(spec: CandidateSpec) -> None:
    """Raise SpecError when the spec could not give a valid, self-consistent candidate folder."""
    where = "candidate %s" % spec.id
    if not _ID.fullmatch(spec.id):
        raise SpecError("%s: the id must be letters, digits, '_' and '-'" % where)
    if not spec.resume.strip() or not spec.job_description.strip():
        raise SpecError("%s: the resume and the job description must not be empty" % where)
    for number, line in enumerate(spec.resume.split("\n"), 1):
        try:
            line.encode("cp1252")
        except UnicodeEncodeError as exc:
            bad = line[exc.start]
            raise SpecError("%s: resume line %d has %r (U+%04X), which resume.pdf cannot show (its font has "
                            "the Windows-1252 characters only); write it in plain text"
                            % (where, number, bad, ord(bad)))
    try:
        make_pdf(spec.resume)
    except SpecError as exc:
        raise SpecError("%s: %s" % (where, exc))
    names = [r.name for r in spec.repos]
    if len(set(names)) != len(names):
        raise SpecError("%s: repository names must be unique" % where)
    for repo in spec.repos:
        if not _REPO_NAME.fullmatch(repo.name):
            raise SpecError("%s: repo name %r must be lowercase letters, digits and '-'" % (where, repo.name))
        if not repo.url.strip() or not repo.commits:
            raise SpecError("%s: repo %s needs a url and at least one commit" % (where, repo.name))
        b = repo.build
        runs = (b.run_command, b.run_exit_code, b.run_output)
        if b.status == "success" and any(x is None for x in runs):
            raise SpecError("%s: %s built, so it needs run_command, run_exit_code and run_output" % (where, repo.name))
        if b.status == "failure" and any(x is not None for x in runs):
            raise SpecError("%s: %s failed to build, so its run fields must be None" % (where, repo.name))
        if not (b.environment.strip() and b.build_command.strip()):
            raise SpecError("%s: %s needs an environment and a build command" % (where, repo.name))
        for index, commit in enumerate(repo.commits, 1):
            at = "%s: %s commit %d" % (where, repo.name, index)
            check_person(commit.author, "author", at)
            if commit.committer is not None:
                check_person(commit.committer, "committer", at)
            try:
                git_date(commit.date)
                if commit.commit_date:
                    git_date(commit.commit_date)
            except SpecError as exc:
                raise SpecError("%s: %s" % (at, exc))
            if not commit.subject:
                raise SpecError("%s: %s has a commit without a message" % (where, repo.name))
        final_tree(repo.commits)
    exp = spec.expected
    missing = [k for k in REQUIRED_EXPECTED if k not in exp]
    if missing:
        raise SpecError("%s: expected is missing %s" % (where, ", ".join(missing)))
    for key in ("authorship", "verdict_without_interview"):
        if exp[key] not in VERDICTS:
            raise SpecError("%s: expected %s must be one of %s" % (where, key, ", ".join(VERDICTS)))
    if sorted(exp["repos"]) != sorted(names):
        raise SpecError("%s: expected repos must name exactly the repositories %s" % (where, names))
    for project in exp["projects"]:
        if project.get("repo") is not None and project["repo"] not in names:
            raise SpecError("%s: project %s names an unknown repo" % (where, project.get("name")))
        if project.get("verdict") not in VERDICTS:
            raise SpecError("%s: project %s needs a verdict" % (where, project.get("name")))
        for key in ("name", "url", "dates_text"):
            value = project.get(key)
            if value is not None and value not in spec.resume:
                raise SpecError("%s: project %s: %s %r is not in the resume" % (where, project.get("name"), key, value))
    for claim in exp["claims"]:
        if claim["status"] not in CLAIM_STATUSES or claim["status"] not in claim["accept"] \
                or any(s not in CLAIM_STATUSES for s in claim["accept"]):
            raise SpecError("%s: claim %r has a bad status or accept list" % (where, claim["bullet_contains"]))
        hits = [line for line in spec.resume.split("\n") if claim["bullet_contains"] in line]
        if len(hits) != 1 or not hits[0].startswith("- "):
            raise SpecError("%s: claim %r must match exactly one resume bullet" % (where, claim["bullet_contains"]))
        if claim.get("repo") is not None and claim["repo"] not in names:
            raise SpecError("%s: claim %r names an unknown repo" % (where, claim["bullet_contains"]))


# ------------------------------------------------------------------------------------------ build


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def candidate_json(spec: CandidateSpec) -> Dict[str, Any]:
    results = []
    for repo in spec.repos:
        b = repo.build
        built = b.status == "success"
        results.append({
            "repo": repo.name,
            "status": b.status,
            "environment": b.environment,
            "build_command": b.build_command,
            "build_exit_code": b.build_exit_code,
            "build_log": "build_results/%s/build.log" % repo.name,
            "run_command": b.run_command if built else None,
            "run_exit_code": b.run_exit_code if built else None,
            "run_output": "build_results/%s/run_output.txt" % repo.name if built else None,
        })
    return {
        "id": spec.id,
        "resume": {"pdf": "resume.pdf", "text": "resume.txt"},
        "job_description": "job_description.md",
        "repos": [{"name": r.name, "url": r.url, "bundle": "repos/%s.bundle" % r.name} for r in spec.repos],
        "build_results": results,
    }


def _remove_old(folder: Path) -> None:
    """Remove a folder this tool generated before; refuse anything that does not look like one."""
    if not folder.is_dir():
        raise SpecError("%s exists and is not a folder" % folder)
    if any(folder.iterdir()) and not (folder / "candidate.json").is_file():
        raise SpecError("%s exists and is not a candidate folder; not replacing it" % folder)
    shutil.rmtree(str(folder))


def build_candidate(spec: CandidateSpec, out_root: Path = DEFAULT_OUT) -> Path:
    """Write the candidate folder `out_root/<id>` (replacing an earlier one) and return its path."""
    validate(spec)
    out_root = Path(out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    final = out_root / spec.id
    stage = Path(tempfile.mkdtemp(prefix=".%s-" % spec.id, dir=str(out_root)))
    work = Path(tempfile.mkdtemp(prefix="make-candidate-"))
    try:
        resume = spec.resume if spec.resume.endswith("\n") else spec.resume + "\n"
        job = spec.job_description if spec.job_description.endswith("\n") else spec.job_description + "\n"
        _write(stage / "resume.txt", resume)
        (stage / "resume.pdf").write_bytes(make_pdf(resume))
        _write(stage / "job_description.md", job)
        measured: Dict[str, Any] = {}
        for repo in spec.repos:
            git_dir = make_repo(repo, work)
            make_bundle(git_dir, stage / "repos" / (repo.name + ".bundle"))
            email = spec.expected["repos"][repo.name].get("candidate_email")
            measured[repo.name] = measure(git_dir, email)
            _write(stage / "build_results" / repo.name / "build.log", repo.build.build_log)
            if repo.build.status == "success":
                _write(stage / "build_results" / repo.name / "run_output.txt", repo.build.run_output or "")
        _write(stage / "candidate.json", _json(candidate_json(spec)))
        expected = {"id": spec.id}
        expected.update(spec.expected)
        expected["measured"] = measured
        _write(stage / "expected.json", _json(expected))
        if final.exists():
            _remove_old(final)
        os.replace(str(stage), str(final))
    finally:
        shutil.rmtree(str(work), ignore_errors=True)
        if stage.exists():
            shutil.rmtree(str(stage), ignore_errors=True)
    return final


# -------------------------------------------------------------------------------------------- CLI


def available() -> List[str]:
    """Names of the generators in tools/synthetic (syn_01, syn_02, ...)."""
    return sorted(p.stem for p in SYNTHETIC_DIR.glob("syn_*.py"))


def load_spec(name: str) -> CandidateSpec:
    """Run the generator `name` (a name in tools/synthetic or a path to a .py file) and return its spec."""
    path = Path(name)
    if not (path.suffix == ".py" and path.is_file()):
        path = SYNTHETIC_DIR / (name + ".py")
    if not path.is_file():
        raise SpecError("no generator %r (looked for %s)" % (name, path))
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    module_name = "_synthetic_generator_%s" % re.sub(r"\W", "_", path.stem)
    loader = importlib.util.spec_from_file_location(module_name, str(path))
    if loader is None or loader.loader is None:
        raise SpecError("cannot load %s" % path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    make: Optional[Callable[[], CandidateSpec]] = getattr(module, "spec", None)
    if make is None:
        raise SpecError("%s has no spec() function" % path)
    return make()


def harness_check(folders: Sequence[Path]) -> int:
    """Run `python3 -m harness candidates` on the folders (needs the starter kit); return its exit code."""
    if not (KIT / "harness" / "__init__.py").is_file():
        print("starter-kit/harness not found; skipping the harness check", file=sys.stderr)
        return 0
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(KIT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    done = subprocess.run([sys.executable, "-m", "harness", "candidates"] + [str(f) for f in folders],
                          cwd=str(ROOT), env=env)
    return done.returncode


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build synthetic candidate folders from tools/synthetic/*.py.")
    parser.add_argument("generators", nargs="*", help="generator names such as syn_01, or paths to generator files")
    parser.add_argument("--all", action="store_true", help="build every tools/synthetic/syn_*.py")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="folder that receives <id>/ (default: test_candidates)")
    parser.add_argument("--check", action="store_true", help="run `harness candidates` on the folders built")
    args = parser.parse_args(argv)
    names = available() if args.all else list(args.generators)
    if not names:
        parser.error("name at least one generator, or pass --all")
    built = []
    for name in names:
        try:
            folder = build_candidate(load_spec(name), Path(args.out))
        except SpecError as exc:
            print("make_candidate: %s" % exc, file=sys.stderr)
            return 2
        except RuntimeError as exc:          # a git command failed; its stderr is in the message
            print("make_candidate: %s" % exc, file=sys.stderr)
            return 1
        print("built %s" % folder, flush=True)
        built.append(folder)
    return harness_check(built) if args.check else 0


if __name__ == "__main__":
    # Run the package copy of this module, so that the generators (which import
    # tools.make_candidate) and the CLI share one set of classes.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tools.make_candidate import main as package_main

    sys.exit(package_main())
