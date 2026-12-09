#!/usr/bin/env python3
"""Stress the system on repositories it has never seen: small public projects in many languages,
plus edge cases generated locally with git. Each one is run through a full in-process interview.

    python3 tools/stress_repos.py                          # built-in repositories + edge cases
    python3 tools/stress_repos.py https://github.com/o/r   # the given repositories + edge cases
    python3 tools/stress_repos.py --only lazy-static.rs edge_one_commit
    python3 tools/stress_repos.py --no-network             # edge cases only (no clone)
    python3 tools/stress_repos.py --cache ~/asys-stress --json runs/stress.json

For every repository the tool

1. clones it into <cache>/repos/<name> (full history; skipped when the clone exists) and makes
   sure the checked-out branch is named `main` (renamed when it is not);
2. writes a candidate folder in the harness layout under <cache>/candidates/<name>: resume.txt
   and resume.pdf (the repository as one project, linked as https://gitforge.example/<owner>/<repo>,
   with two or three bullets taken from the README), job_description.md (the starter kit's ranking
   job description), repos/<name>.bundle (`git bundle create HEAD main`), build_results with a
   successful status, and candidate.json;
3. runs, in-process, Copilot.start and two full simulated interviews (the genuine and the reader
   personas of tools/simulate.py), and validates every evidence object of every reply (brief,
   suggestions, feedback, notes, report) with copilot.evidence.EvidenceChecker.

The edge cases (built with git, no network): one commit; merge commits; a 3 MB text file and a
binary file; a file that is not UTF-8; a default branch that had to be renamed to main; a resume
with three projects when only two repositories exist; an empty build.log; no README; only a README.

Output: one table row per repository (language, files, commits, start seconds, slowest other
call, questions in the bank by kind, areas the schedule covers, genuine verdict, reader verdict,
invalid evidence, exceptions), then the details of every problem. Exit code 1 when any evidence
is invalid, any method raised, or start took longer than --start-limit seconds.

Note: WSL recreates /tmp at boot, so the default cache does not survive a WSL restart; pass
--cache to keep the clones.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for extra in (ROOT, os.path.join(ROOT, "starter-kit")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from copilot import evidence, questions  # noqa: E402
from copilot import prep as prep_module  # noqa: E402
from copilot import system as system_module  # noqa: E402
from copilot.ingest import repo as repo_module  # noqa: E402
from copilot.model import AREAS  # noqa: E402
from copilot.system import Copilot  # noqa: E402
from tests import fixtures  # noqa: E402
from tools.make_candidate import make_pdf  # noqa: E402
from tools.simulate import PERSONAS  # noqa: E402

# Small, permissively licensed, student-project-sized public repositories (each well under 5 MB).
DEFAULT_REPOS = [
    "https://github.com/rust-lang-nursery/lazy-static.rs",   # Rust, Cargo
    "https://github.com/kittinunf/Result",                   # Kotlin, Gradle (kts)
    "https://github.com/tonerdo/readline",                   # C#, .csproj
    "https://github.com/janlelis/paint",                     # Ruby, Gemfile + gemspec, spec/
    "https://github.com/nikic/FastRoute",                    # PHP, composer.json, test/
    "https://github.com/JohnSundell/Files",                  # Swift, Package.swift, Tests/
    "https://github.com/google/uuid",                        # Go, go.mod, *_test.go
    "https://github.com/jamiebuilds/tinykeys",               # TypeScript, package.json
    "https://github.com/EsotericSoftware/reflectasm",        # Java, Maven (pom.xml)
    "https://github.com/agronholm/exceptiongroup",           # Python, pyproject.toml, tests/
    "https://github.com/kgabis/parson",                      # C, CMake
    "https://github.com/tezc/sc",                            # monorepo-style: many C libraries, each with CMake
]

JOB_DESCRIPTION = os.path.join(ROOT, "starter-kit", "ranking", "job_description.md")
START_LIMIT_SECONDS = 60.0
OTHER_LIMIT_SECONDS = 5.0
KIND_CODES = {
    "overview": "ov", "walkthrough": "wk", "history_fix": "hf", "history_change": "hc", "history_order": "ho",
    "constant_why": "cw", "dependency_why": "dw", "structure_why": "sw", "adapt": "ad", "claim_probe": "cp",
    "contradiction_probe": "xp", "team_part": "tp", "build_failure": "bf", "requirement": "rq",
}
AREA_CODES = {"ownership": "O", "understanding": "U", "design_reasoning": "D", "job_fit": "J"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# =============================================================================================== git


def _git_env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                "LC_ALL": "C"})
    return env


def git(args: Sequence[str], cwd: Optional[Path] = None, check: bool = True, env: Optional[Dict[str, str]] = None,
        timeout: int = 600) -> str:
    command = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", "gc.auto=0",
               "-c", "safe.directory=*", "-c", "core.quotepath=off"] + list(args)
    done = subprocess.run(command, cwd=str(cwd) if cwd else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env or _git_env(), timeout=timeout)
    if check and done.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args[:3]), done.stderr.decode("utf-8", "replace")[:500]))
    return done.stdout.decode("utf-8", "replace")


def repo_name(url: str) -> str:
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    return tail[:-4] if tail.endswith(".git") else tail


def repo_owner(url: str) -> str:
    parts = url.rstrip("/").split("/")
    return parts[-2] if len(parts) >= 2 else "owner"


def clone(url: str, cache: Path) -> Path:
    dest = cache / "repos" / repo_name(url)
    if not (dest / ".git").is_dir():
        if dest.exists():
            shutil.rmtree(str(dest))
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            git(["clone", "-q", url, str(dest)])
        except Exception:
            shutil.rmtree(str(dest), ignore_errors=True)
            raise
    ensure_main(dest)
    return dest


def ensure_main(path: Path) -> bool:
    """Make `main` the checked-out branch; True when a branch had to be renamed or switched."""
    head = git(["symbolic-ref", "--short", "-q", "HEAD"], cwd=path, check=False).strip()
    if head == "main":
        return False
    branches = {b.strip().lstrip("* ") for b in git(["branch", "--list"], cwd=path).splitlines()}
    if "main" in branches:
        git(["checkout", "-q", "main"], cwd=path)
    elif head:
        git(["branch", "-m", head, "main"], cwd=path)
    else:
        git(["checkout", "-q", "-b", "main"], cwd=path)
    return True


def make_bundle(path: Path, bundle: Path) -> None:
    bundle.parent.mkdir(parents=True, exist_ok=True)
    if bundle.exists():
        bundle.unlink()
    git(["bundle", "create", str(bundle), "HEAD", "main"], cwd=path)


def history_facts(path: Path) -> Dict[str, Any]:
    """Commit count, file count, top author and first/last author dates of main."""
    out = git(["log", "main", "--format=%an%x1f%ad", "--date=short"], cwd=path)
    authors: Counter = Counter()
    dates: List[str] = []
    for line in out.splitlines():
        name, _sep, date = line.partition("\x1f")
        if name.strip():
            authors[name.strip()] += 1
        if date.strip():
            dates.append(date.strip())
    files = [p for p in git(["ls-files"], cwd=path).split("\n") if p]
    return {
        "commits": len(dates),
        "files": len(files),
        "paths": files,
        "author": authors.most_common(1)[0][0] if authors else "Candidate",
        "first": min(dates) if dates else None,
        "last": max(dates) if dates else None,
    }


# ============================================================================================ resume


_EXT_LANGUAGE = {
    ".rs": "Rust", ".kt": "Kotlin", ".kts": "Kotlin", ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift",
    ".go": "Go", ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".java": "Java", ".py": "Python",
    ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++",
}


def guess_language(paths: Sequence[str]) -> str:
    counts: Counter = Counter()
    for p in paths:
        ext = os.path.splitext(p)[1].lower()
        if ext in _EXT_LANGUAGE and "/vendor/" not in p and "node_modules" not in p:
            counts[_EXT_LANGUAGE[ext]] += 1
    return counts.most_common(1)[0][0] if counts else "code"


def readme_text(path: Path) -> str:
    tree = [p for p in git(["ls-tree", "--name-only", "main"], cwd=path).split("\n") if p]
    names = sorted((p for p in tree if p.lower().startswith("readme")),
                   key=lambda p: ({".md": 0, ".markdown": 1, ".rst": 2, ".txt": 3}.get(os.path.splitext(p)[1].lower(), 4), p))
    for name in names:
        try:
            return git(["show", "main:" + name], cwd=path)
        except RuntimeError:
            continue
    return ""


_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MD_REF = re.compile(r"\[([^\]]*)\]\[[^\]]*\]")
_HTML_TAG = re.compile(r"<[^>\n]+>")
_INLINE = re.compile(r"[`*_]{1,3}")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def _clean_markdown(text: str) -> str:
    text = _MD_LINK.sub(r"\1", text)
    text = _MD_REF.sub(r"\1", text)
    text = _HTML_TAG.sub(" ", text)
    text = _INLINE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def readme_sentences(text: str, limit: int = 3) -> List[str]:
    """Up to `limit` plain prose sentences of a README, from its first paragraphs."""
    paragraphs: List[str] = []
    current: List[str] = []
    in_fence = False
    for raw in text.split("\n"):
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            current = []
            continue
        if in_fence:
            continue
        skip = (not stripped or stripped.startswith(("#", "[![", "![", "<", "|", ">", "=", "-", "*", "+", ".. ", "::"))
                or line.startswith(("    ", "\t")) or re.match(r"^\d+\.\s", stripped) or "http" in stripped)
        if skip:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        current.append(stripped)
    if current:
        paragraphs.append(" ".join(current))
    out: List[str] = []
    for paragraph in paragraphs:
        cleaned = _clean_markdown(paragraph)
        for sentence in _SENTENCE_END.split(cleaned):
            sentence = sentence.strip()
            words = sentence.split()
            if len(words) < 5 or len(sentence) > 200 or sentence.endswith(":") or sentence.count("(") != sentence.count(")"):
                continue
            if not sentence[:1].isalpha():
                continue
            if sentence[-1] not in ".!?":
                sentence += "."
            out.append(sentence)
            if len(out) >= limit:
                return out
    return out


def _month(date: Optional[str]) -> str:
    if not date:
        return "Jan 2026"
    year, month = date[:4], int(date[5:7])
    return "%s %s" % (MONTHS[max(1, min(12, month)) - 1], year)


def _ascii(text: str) -> str:
    return text.encode("ascii", "ignore").decode("ascii")


def resume_text(name: str, owner: str, projects: List[Dict[str, Any]], language: str) -> str:
    """A resume in the style of the samples: contact lines, EDUCATION, SKILLS, PROJECTS."""
    lines = [
        name,
        "Nagpur, Maharashtra | candidate@mailbox.example | https://gitforge.example/%s" % owner,
        "",
        "EDUCATION",
        "B.Tech in Computer Science and Engineering, Vidarbha Institute of Technology, Nagpur (2023 - 2027)",
        "",
        "SKILLS",
        "Languages: %s" % language,
        "Tools: Git, Linux command line",
        "",
        "PROJECTS",
    ]
    for project in projects:
        lines.append("%s - %s (%s)" % (project["title"], project["tagline"], project["dates"]))
        lines.append(project["url"])
        for bullet in project["bullets"]:
            lines.append("- " + bullet)
        lines.append("")
    lines.append("ACTIVITIES")
    lines.append("- Member of the college coding club.")
    return "\n".join(lines) + "\n"


def write_pdf(path: Path, text: str) -> None:
    for attempt in (text, _ascii(text), "Resume\n"):
        try:
            path.write_bytes(make_pdf(attempt))
            return
        except Exception:  # noqa: BLE001 - a character the PDF font lacks; try a plainer text
            continue
    path.write_bytes(b"%PDF-1.4\n%%EOF\n")


def write_candidate(folder: Path, cid: str, resume: str, repos: List[Dict[str, Any]],
                    builds: List[Dict[str, Any]]) -> Path:
    """Write a candidate folder in the harness layout. `repos`: [{"name", "url", "path"}] (path: a git
    checkout whose branch is main). `builds`: one per repo: {"repo", "status", "build_log", "run_output"}."""
    if folder.exists():
        shutil.rmtree(str(folder))
    folder.mkdir(parents=True)
    (folder / "resume.txt").write_bytes(resume.encode("utf-8"))
    write_pdf(folder / "resume.pdf", resume)
    shutil.copyfile(JOB_DESCRIPTION, str(folder / "job_description.md"))
    results = []
    for repo, build in zip(repos, builds):
        make_bundle(Path(repo["path"]), folder / "repos" / (repo["name"] + ".bundle"))
        out = folder / "build_results" / repo["name"]
        out.mkdir(parents=True)
        (out / "build.log").write_bytes(build["build_log"].encode("utf-8"))
        success = build["status"] == "success"
        if success:
            (out / "run_output.txt").write_bytes((build.get("run_output") or "").encode("utf-8"))
        results.append({
            "repo": repo["name"], "status": build["status"],
            "environment": "Docker image stress-test:local",
            "build_command": build.get("build_command", "sh build.sh"),
            "build_exit_code": 0 if success else 1,
            "build_log": "build_results/%s/build.log" % repo["name"],
            "run_command": "sh run.sh" if success else None,
            "run_exit_code": 0 if success else None,
            "run_output": "build_results/%s/run_output.txt" % repo["name"] if success else None,
        })
    meta = {
        "id": cid,
        "resume": {"pdf": "resume.pdf", "text": "resume.txt"},
        "job_description": "job_description.md",
        "repos": [{"name": r["name"], "url": r["url"], "bundle": "repos/%s.bundle" % r["name"]} for r in repos],
        "build_results": results,
    }
    (folder / "candidate.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return folder


def public_candidate(url: str, cache: Path) -> Tuple[Path, Dict[str, Any]]:
    """Clone (or reuse) a public repository and write its candidate folder."""
    name = repo_name(url)
    owner = repo_owner(url)
    path = clone(url, cache)
    facts = history_facts(path)
    language = guess_language(facts["paths"])
    sentences = readme_sentences(readme_text(path))
    bullets = list(sentences[:3])
    if len(bullets) < 2:
        bullets.append("Wrote %s in %s, organised in %d files." % (name, language, facts["files"]))
    if len(bullets) < 2:
        bullets.append("Kept the whole history in git, %d commits in all." % facts["commits"])
    tagline = language + " project"
    if sentences:
        first = sentences[0].rstrip(".")
        tagline = (first[:1].lower() + first[1:])[:70].rstrip(" ,;:")
    project = {
        "title": name, "tagline": tagline, "url": "https://gitforge.example/%s/%s" % (owner, name),
        "dates": "%s - %s" % (_month(facts["first"]), _month(facts["last"])), "bullets": bullets,
    }
    resume = resume_text(facts["author"], owner, [project], language)
    build = {"repo": name, "status": "success", "build_log": "Build started.\nBuild finished with exit code 0.\n",
             "run_output": "Run finished with exit code 0.\n"}
    folder = write_candidate(cache / "candidates" / name, "stress_" + re.sub(r"[^A-Za-z0-9_]+", "_", name),
                             resume, [{"name": name, "url": project["url"], "path": str(path)}], [build])
    return folder, {"commits": facts["commits"], "files": facts["files"], "language_guess": language}


# ======================================================================================== edge cases

EDGE_AUTHOR = ("Asha Verma", "asha-verma@users.noreply.gitforge.example")
EDGE_OWNER = "asha-verma"

PY_README = """# notesy

A small command-line notes tool written in Python with the standard library only.

Notes are stored in an append-only file with one JSON object per line, so a save that is cut off
cannot damage older notes. Tags, word search and pinning are supported.

## Usage

```
python -m notesy add "buy milk" --tag home
python -m notesy list --tag home
```
"""
PY_FILES_V1 = {
    "README.md": PY_README,
    "pyproject.toml": '[project]\nname = "notesy"\nversion = "0.1.0"\nrequires-python = ">=3.9"\n'
                      '\n[project.scripts]\nnotesy = "notesy.cli:main"\n',
    "notesy/__init__.py": '"""notesy: command-line notes."""\n',
    "notesy/store.py": (
        "import json\n"
        "import os\n"
        "\n"
        "NOTES_FILE = \"notes.jsonl\"\n"
        "MAX_TITLE_LENGTH = 80\n"
        "\n"
        "\n"
        "class NoteStore:\n"
        "    def __init__(self, path=NOTES_FILE):\n"
        "        self.path = path\n"
        "\n"
        "    def load_notes(self):\n"
        "        if not os.path.exists(self.path):\n"
        "            return []\n"
        "        with open(self.path, 'r', encoding='utf-8') as handle:\n"
        "            return [json.loads(line) for line in handle if line.strip()]\n"
        "\n"
        "    def add_note(self, text, tags=()):\n"
        "        note = {'text': text[:MAX_TITLE_LENGTH], 'tags': sorted(tags), 'pinned': False}\n"
        "        with open(self.path, 'a', encoding='utf-8') as handle:\n"
        "            handle.write(json.dumps(note) + '\\n')\n"
        "        return note\n"
        "\n"
        "    def search(self, word):\n"
        "        return [n for n in self.load_notes() if word.lower() in n['text'].lower()]\n"
    ),
    "notesy/cli.py": (
        "import argparse\n"
        "\n"
        "from .store import NoteStore\n"
        "\n"
        "\n"
        "def build_parser():\n"
        "    parser = argparse.ArgumentParser(prog='notesy')\n"
        "    sub = parser.add_subparsers(dest='command')\n"
        "    add = sub.add_parser('add')\n"
        "    add.add_argument('text')\n"
        "    add.add_argument('--tag', action='append', default=[])\n"
        "    sub.add_parser('list')\n"
        "    find = sub.add_parser('find')\n"
        "    find.add_argument('word')\n"
        "    return parser\n"
        "\n"
        "\n"
        "def main(argv=None):\n"
        "    args = build_parser().parse_args(argv)\n"
        "    store = NoteStore()\n"
        "    if args.command == 'add':\n"
        "        store.add_note(args.text, args.tag)\n"
        "    elif args.command == 'find':\n"
        "        for note in store.search(args.word):\n"
        "            print(note['text'])\n"
        "    else:\n"
        "        for note in store.load_notes():\n"
        "            print(note['text'])\n"
        "\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ),
    "tests/test_store.py": (
        "import os\n"
        "import tempfile\n"
        "import unittest\n"
        "\n"
        "from notesy.store import NoteStore\n"
        "\n"
        "\n"
        "class StoreTests(unittest.TestCase):\n"
        "    def setUp(self):\n"
        "        self.dir = tempfile.mkdtemp()\n"
        "        self.store = NoteStore(os.path.join(self.dir, 'n.jsonl'))\n"
        "\n"
        "    def test_add_and_load(self):\n"
        "        self.store.add_note('milk', ['home'])\n"
        "        self.assertEqual(len(self.store.load_notes()), 1)\n"
        "\n"
        "    def test_search_is_case_insensitive(self):\n"
        "        self.store.add_note('Buy Milk')\n"
        "        self.assertEqual(len(self.store.search('milk')), 1)\n"
    ),
}
PY_STORE_V2 = PY_FILES_V1["notesy/store.py"].replace(
    "    def search(self, word):\n",
    "    def pin(self, index):\n"
    "        notes = self.load_notes()\n"
    "        notes[index]['pinned'] = True\n"
    "        with open(self.path, 'w', encoding='utf-8') as handle:\n"
    "            for note in notes:\n"
    "                handle.write(json.dumps(note) + '\\n')\n"
    "\n"
    "    def search(self, word):\n",
)
PY_STORE_V3 = PY_STORE_V2.replace(
    "            return [json.loads(line) for line in handle if line.strip()]\n",
    "            notes = []\n"
    "            for line in handle:\n"
    "                if line.strip():\n"
    "                    try:\n"
    "                        notes.append(json.loads(line))\n"
    "                    except ValueError:\n"
    "                        continue  # a save that was cut off\n"
    "            return notes\n",
)
PY_TEST_V3 = PY_FILES_V1["tests/test_store.py"] + (
    "\n"
    "    def test_truncated_line_is_skipped(self):\n"
    "        self.store.add_note('ok')\n"
    "        with open(self.store.path, 'a', encoding='utf-8') as handle:\n"
    "            handle.write('{\"text\": \"cut')\n"
    "        self.assertEqual(len(self.store.load_notes()), 1)\n"
)
PY_COMMITS = [
    ("Add the note store and the command line", dict(PY_FILES_V1)),
    ("Add pinning of notes", {"notesy/store.py": PY_STORE_V2}),
    ("Fix crash when a line of the notes file is cut off", {"notesy/store.py": PY_STORE_V3,
                                                            "tests/test_store.py": PY_TEST_V3}),
    ("Rename the notes file constant", {"notesy/store.py": PY_STORE_V3.replace("NOTES_FILE", "DEFAULT_PATH")}),
]

JS_README = "# kvlite\n\nA tiny key-value store for Node.js that keeps its data in one JSON file.\n"
JS_FILES = {
    "README.md": JS_README,
    "package.json": '{\n  "name": "kvlite",\n  "version": "1.0.0",\n  "main": "src/index.js",\n'
                    '  "scripts": {"test": "node --test"}\n}\n',
    "src/store.js": (
        "const fs = require('fs');\n"
        "\n"
        "const FLUSH_EVERY = 10;\n"
        "\n"
        "class Store {\n"
        "  constructor(file) {\n"
        "    this.file = file;\n"
        "    this.data = {};\n"
        "    this.dirty = 0;\n"
        "  }\n"
        "\n"
        "  set(key, value) {\n"
        "    this.data[key] = value;\n"
        "    this.dirty += 1;\n"
        "    if (this.dirty >= FLUSH_EVERY) {\n"
        "      this.flush();\n"
        "    }\n"
        "  }\n"
        "\n"
        "  get(key) {\n"
        "    return this.data[key];\n"
        "  }\n"
        "\n"
        "  flush() {\n"
        "    fs.writeFileSync(this.file, JSON.stringify(this.data));\n"
        "    this.dirty = 0;\n"
        "  }\n"
        "}\n"
        "\n"
        "module.exports = { Store, FLUSH_EVERY };\n"
    ),
    "src/index.js": (
        "const { Store } = require('./store');\n"
        "\n"
        "function main() {\n"
        "  const store = new Store(process.argv[2] || 'kv.json');\n"
        "  store.set('started', Date.now());\n"
        "  store.flush();\n"
        "}\n"
        "\n"
        "if (require.main === module) {\n"
        "  main();\n"
        "}\n"
        "\n"
        "module.exports = { main };\n"
    ),
    "test/store.test.js": (
        "const test = require('node:test');\n"
        "const assert = require('node:assert');\n"
        "const { Store } = require('../src/store');\n"
        "\n"
        "test('set then get', () => {\n"
        "  const s = new Store('/tmp/kv-test.json');\n"
        "  s.set('a', 1);\n"
        "  assert.strictEqual(s.get('a'), 1);\n"
        "});\n"
    ),
}
JS_COMMITS = [
    ("Add the store", {k: v for k, v in JS_FILES.items() if k != "src/index.js"}),
    ("Add the command line entry", {"src/index.js": JS_FILES["src/index.js"]}),
    ("Flush less often", {"src/store.js": JS_FILES["src/store.js"].replace("FLUSH_EVERY = 10", "FLUSH_EVERY = 25")}),
]


def _edge_env(index: int) -> Dict[str, str]:
    stamp = "2026-02-%02dT10:%02d:00+0530" % (1 + index % 27, index % 60)
    env = _git_env()
    env.update({"GIT_AUTHOR_NAME": EDGE_AUTHOR[0], "GIT_AUTHOR_EMAIL": EDGE_AUTHOR[1],
                "GIT_COMMITTER_NAME": EDGE_AUTHOR[0], "GIT_COMMITTER_EMAIL": EDGE_AUTHOR[1],
                "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
    return env


def _write_files(root: Path, files: Dict[str, Any]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def make_edge_repo(root: Path, commits: Sequence[Tuple[str, Dict[str, Any]]], branch: str = "main",
                   merge: bool = False) -> Path:
    """A git repository built from (message, files) commits with fixed authors and dates. With
    `merge`, the commits after the first go on a feature branch that is then merged with --no-ff."""
    if root.exists():
        shutil.rmtree(str(root))
    root.mkdir(parents=True)
    git(["init", "-q", str(root)])
    git(["symbolic-ref", "HEAD", "refs/heads/" + branch], cwd=root)
    index = 0
    for message, files in commits:
        if merge and index == 1:
            git(["checkout", "-q", "-b", "feature"], cwd=root, env=_edge_env(index))
        _write_files(root, files)
        git(["add", "-A"], cwd=root, env=_edge_env(index))
        git(["commit", "-q", "-m", message], cwd=root, env=_edge_env(index))
        index += 1
    if merge and len(commits) > 1:
        git(["checkout", "-q", branch], cwd=root, env=_edge_env(index))
        _write_files(root, {"CHANGELOG.md": "# Changes\n\n- first release\n"})
        git(["add", "-A"], cwd=root, env=_edge_env(index))
        git(["commit", "-q", "-m", "Add a changelog"], cwd=root, env=_edge_env(index))
        index += 1
        git(["merge", "-q", "--no-ff", "-m", "Merge branch 'feature'", "feature"], cwd=root, env=_edge_env(index))
        git(["branch", "-D", "feature"], cwd=root)
    return root


def _edge_project(name: str, tagline: str, bullets: List[str], dates: str = "Feb 2026 - Mar 2026") -> Dict[str, Any]:
    return {"title": name, "tagline": tagline, "url": "https://gitforge.example/%s/%s" % (EDGE_OWNER, name),
            "dates": dates, "bullets": bullets}


NOTESY_BULLETS = [
    "Wrote a Python command-line tool for quick notes with tags, word search and pinning, using only the standard library.",
    "Notes are stored in an append-only file with one JSON object per line, so a save that is cut off cannot damage older notes.",
    "Wrote 3 unittest tests, including one for a crash on a truncated notes file that I found and fixed.",
]
KVLITE_BULLETS = [
    "Built a tiny key-value store for Node.js that keeps its data in one JSON file.",
    "Writes are batched and flushed to disk every 25 changes to keep the file small.",
]
OK_BUILD = {"status": "success", "build_log": "Build started.\nBuild finished with exit code 0.\n",
            "run_output": "Ran 3 tests in 0.004s\n\nOK\n"}


def edge_candidates(cache: Path) -> List[Tuple[str, Path, str]]:
    """[(name, candidate folder, what the case checks)] for every built-in edge case."""
    work = cache / "edge"
    out: List[Tuple[str, Path, str]] = []

    def candidate(name: str, projects: List[Dict[str, Any]], repos: List[Dict[str, Any]],
                  builds: List[Dict[str, Any]], note: str, language: str = "Python") -> None:
        resume = resume_text("Asha Verma", EDGE_OWNER, projects, language)
        full = [dict(OK_BUILD, repo=r["name"], **b) for r, b in zip(repos, builds)]
        folder = write_candidate(cache / "candidates" / name, name, resume, repos, full)
        out.append((name, folder, note))

    def repo(name: str, path: Path) -> Dict[str, Any]:
        return {"name": name, "url": "https://gitforge.example/%s/%s" % (EDGE_OWNER, name), "path": str(path)}

    one = make_edge_repo(work / "notesy-one", [("Add notesy", {k: v for c in PY_COMMITS for k, v in c[1].items()})])
    candidate("edge_one_commit", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", one)], [{}], "one commit only")

    merged = make_edge_repo(work / "notesy-merge", PY_COMMITS, merge=True)
    candidate("edge_merge_commits", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", merged)], [{}], "a merge commit in the history")

    big_text = "".join("line %07d: the quick brown fox jumps over the lazy dog\n" % k for k in range(60000))
    binary = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 64
    big = make_edge_repo(work / "notesy-big", PY_COMMITS + [
        ("Add sample data and a logo", {"data/sample.txt": big_text, "assets/logo.png": binary})])
    candidate("edge_big_and_binary", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", big)], [{}], "a 3 MB text file and a binary file")

    latin = make_edge_repo(work / "notesy-latin1", PY_COMMITS + [
        ("Add a legacy helper", {"notesy/legacy.py": b"# caf\xe9 helper (latin-1 file)\n\ndef caf\xe9_name():\n"
                                                      b"    return 'caf\xe9'\n",
                                 "README.md": PY_README.replace("standard library only",
                                                                "standard library only, na\u00efve but small")
                                 .encode("cp1252")})])
    candidate("edge_not_utf8", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", latin)], [{}], "files that are not UTF-8")

    renamed = make_edge_repo(work / "notesy-master", PY_COMMITS, branch="master")
    ensure_main(renamed)
    candidate("edge_renamed_branch", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", renamed)], [{}], "default branch renamed from master to main")

    kv = make_edge_repo(work / "kvlite", JS_COMMITS)
    candidate("edge_three_projects",
              [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS),
               _edge_project("kvlite", "key-value store for Node.js", KVLITE_BULLETS, "Jan 2026 - Feb 2026"),
               _edge_project("weather-dash", "weather dashboard", ["Built a weather dashboard with a public API."],
                             "Dec 2025 - Jan 2026")],
              [repo("notesy", merged), repo("kvlite", kv)], [{}, {"run_output": "ok 1 - set then get\n"}],
              "three resume projects, two repositories", language="Python, JavaScript")

    candidate("edge_empty_build_log", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", merged)], [{"build_log": "", "run_output": ""}], "an empty build.log")

    no_readme = make_edge_repo(work / "notesy-noreadme",
                               [(m, {k: v for k, v in f.items() if k != "README.md"}) for m, f in PY_COMMITS])
    candidate("edge_no_readme", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", no_readme)], [{}], "no README")

    only_readme = make_edge_repo(work / "notesy-onlyreadme", [("Add a README", {"README.md": PY_README})])
    candidate("edge_only_readme", [_edge_project("notesy", "command-line notes tool", NOTESY_BULLETS)],
              [repo("notesy", only_readme)], [{"run_output": ""}], "only a README")
    return out


# ========================================================================================== running


def _checker(params: Dict[str, Any]) -> evidence.EvidenceChecker:
    builds = {}
    for b in params["build_results"]:
        texts = [fixtures.read(b["build_log_path"])]
        if b["run_output_path"]:
            texts.append(fixtures.read(b["run_output_path"]))
        builds[b["repo"]] = texts
    return evidence.EvidenceChecker(fixtures.read(params["resume"]["text_path"]),
                                    fixtures.read(params["job_description"]["path"]),
                                    {r["name"]: r["path"] for r in params["repos"]}, builds)


def collect_evidence(value: Any, where: str, out: List[Tuple[str, Any]]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "evidence":
                if isinstance(item, list):
                    for i, element in enumerate(item):
                        out.append(("%s.evidence[%d]" % (where, i), element))
                else:
                    out.append((where + ".evidence", item))
            else:
                collect_evidence(item, "%s.%s" % (where, key), out)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            collect_evidence(item, "%s[%d]" % (where, i), out)


class Capture(object):
    """Collects what the system logs as failures and what repository analysis could not parse."""

    def __init__(self):
        self.failures: List[str] = []
        self.analysis_errors: List[str] = []

    def __enter__(self):
        self._log = system_module._log
        self._analyze = prep_module.analyze_repo

        def log(message: str) -> None:
            lines = message.strip().split("\n")
            if "failed" in lines[0] or "Traceback" in message:   # not the peak-memory line
                self.failures.append(lines[0] + " | " + lines[-1][:200])
            self._log(message)

        def analyze(name: str, path: str, url: str):
            facts = self._analyze(name, path, url)
            self.analysis_errors.extend("%s: %s: %s" % (name, p, e) for p, e in repo_module._LAST_ERRORS)
            return facts

        system_module._log = log
        prep_module.analyze_repo = analyze
        return self

    def __exit__(self, *exc):
        system_module._log = self._log
        prep_module.analyze_repo = self._analyze
        return False


def run_interview(params: Dict[str, Any], persona: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """One full interview; fills `result` with timings, evidence problems and the system state."""
    checker = _checker(params)
    system = Copilot()
    t0 = time.perf_counter()
    brief = system.start(**params)
    result.setdefault("start_s", []).append(time.perf_counter() - t0)
    replies: List[Tuple[str, Any]] = [("brief", brief)]
    other: List[float] = []

    def timed(label: str, call):
        t = time.perf_counter()
        reply = call()
        other.append(time.perf_counter() - t)
        replies.append((label, reply))
        return reply

    turns = 0
    while turns < 10:
        suggestion = timed("suggest[%d]" % (turns + 1), system.suggest)
        if not isinstance(suggestion, dict) or suggestion.get("question") is None:
            break
        question = system._state.suggested
        timed("asked[%d]" % (turns + 1), lambda: system.asked(question=suggestion["question"]))
        answer = PERSONAS[persona](question, system._prep, turns) if question is not None else "I do not know."
        timed("record[%d]" % (turns + 1), lambda: system.record(candidate_answer=answer))
        if system._state is not None:
            checker.add_answer(system._state.turn, answer)
        turns += 1
        if turns == 3:
            timed("notes[3]", system.notes)
    timed("notes", system.notes)
    report = timed("report", system.report)
    items: List[Tuple[str, Any]] = []
    for label, reply in replies:
        collect_evidence(reply, "%s:%s" % (persona, label), items)
    invalid = [(where, item) for where, item in items if not checker.is_valid(item)]
    result.setdefault("evidence_total", 0)
    result["evidence_total"] += len(items)
    result.setdefault("invalid", []).extend("%s %s" % (where, json.dumps(item, sort_keys=True)[:160])
                                            for where, item in invalid)
    result["other_s"] = max(result.get("other_s", 0.0), max(other) if other else 0.0)
    result.setdefault("turns", {})[persona] = turns
    result.setdefault("verdicts", {})[persona] = (report or {}).get("verdict")
    if isinstance(brief, dict) and brief.get("summary", "").startswith("Preparation failed"):
        result.setdefault("problems", []).append("%s: start returned the fallback brief" % persona)
    if persona == "genuine" and system._prep is not None:
        prep = system._prep
        result["bank"] = dict(Counter(q.kind for q in prep.bank))
        try:
            result["areas"] = dict(Counter(q.area for q in questions.schedule(prep)))
        except Exception as exc:  # noqa: BLE001
            result["areas"] = {}
            result.setdefault("problems", []).append("schedule raised %r" % exc)
        result["plan_areas"] = dict(Counter(item.get("area") for item in (brief.get("plan") or [])))
        repos = [prep.repos[name] for name in sorted(prep.repos)]
        result["language"] = "/".join(str(r.primary_language) for r in repos)
        result["files"] = sum(len(r.files) for r in repos)
        result["commits"] = sum(len(r.commits) for r in repos)
        result["symbols"] = sum(len(r.symbols) for r in repos)
        result["tests"] = sum(len(r.test_files) for r in repos)
        result["entry_points"] = sum(len(r.entry_points) for r in repos)
        result["dependencies"] = sum(len(r.dependencies) for r in repos)
        result["manifests"] = sum(len(r.manifests) for r in repos)
        result["project_verdicts"] = [p.get("verdict") for p in (report or {}).get("projects") or []
                                      if isinstance(p, dict)]
    return report


def run_candidate(name: str, folder: Path, personas: Sequence[str], mode: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {"name": name, "folder": str(folder)}
    with Capture() as cap:
        try:
            params = fixtures.start_params(str(folder), mode=mode)
            for persona in personas:
                run_interview(params, persona, result)
        except Exception:  # noqa: BLE001 - the driver itself must report, not crash
            result.setdefault("problems", []).append("driver: " + traceback.format_exc().strip().split("\n")[-1])
        result["failures"] = list(cap.failures)
        result["analysis_errors"] = list(cap.analysis_errors)
    return result


# ========================================================================================== report


def _bank_text(bank: Dict[str, int]) -> str:
    parts = []
    for kind in list(KIND_CODES) + sorted(k for k in bank if k not in KIND_CODES):
        n = bank.get(kind, 0)
        if n:
            parts.append("%s%d" % (KIND_CODES.get(kind, kind), n))
    return " ".join(parts) or "-"


def _areas_text(areas: Dict[str, int]) -> str:
    parts = []
    for area in AREAS:
        n = areas.get(area, 0)
        parts.append("%s%d%s" % (AREA_CODES[area], n, "!" if n == 0 else ""))
    return " ".join(parts)


def _problems(result: Dict[str, Any], start_limit: float) -> List[str]:
    out = list(result.get("problems", []))
    out.extend("exception: " + f for f in result.get("failures", []))
    out.extend("analysis: " + e for e in result.get("analysis_errors", []))
    starts = result.get("start_s") or []
    if starts and max(starts) > start_limit:
        out.append("start took %.1f s (limit %.0f s)" % (max(starts), start_limit))
    if result.get("other_s", 0.0) > OTHER_LIMIT_SECONDS:
        out.append("a method other than start took %.2f s" % result["other_s"])
    return out


def print_table(results: List[Dict[str, Any]], start_limit: float) -> None:
    head = ["repo", "lang", "files", "commits", "start s", "other s", "bank by kind", "schedule areas",
            "genuine", "reader", "bad ev", "exc"]
    rows = []
    for r in results:
        starts = r.get("start_s") or [0.0]
        verdicts = r.get("verdicts", {})
        exc = len(r.get("failures", [])) + len(r.get("analysis_errors", [])) + len(r.get("problems", []))
        rows.append([
            r["name"], r.get("language", "?"), str(r.get("files", "?")), str(r.get("commits", "?")),
            "%.1f" % starts[0], "%.2f" % r.get("other_s", 0.0), _bank_text(r.get("bank", {})),
            _areas_text(r.get("areas", {})), str(verdicts.get("genuine")), str(verdicts.get("reader")),
            "%d/%d" % (len(r.get("invalid", [])), r.get("evidence_total", 0)), str(exc) + ("!" if exc else ""),
        ])
    widths = [max(len(h), *(len(row[i]) for row in rows)) if rows else len(h) for i, h in enumerate(head)]
    line = "| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(head)) + " |"
    print(line)
    print("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for row in rows:
        print("| " + " | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) + " |")
    print("\nbank kinds: " + ", ".join("%s=%s" % (code, kind) for kind, code in KIND_CODES.items()))
    print("schedule areas: O=ownership U=understanding D=design_reasoning J=job_fit ('!' = area not covered); "
          "bad ev = invalid evidence objects / all evidence objects checked")
    for r in results:
        problems = _problems(r, start_limit)
        if not problems and not r.get("invalid"):
            continue
        print("\n%s:" % r["name"])
        for p in problems:
            print("  - " + p)
        for item in r.get("invalid", [])[:8]:
            print("  - invalid " + item)
        if len(r.get("invalid", [])) > 8:
            print("  - ... %d more invalid evidence objects" % (len(r["invalid"]) - 8))


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls", nargs="*", help="git URLs (default: the built-in list)")
    ap.add_argument("--cache", default="/tmp/asys-stress", help="clones, candidate folders and results")
    ap.add_argument("--only", nargs="*", default=None, help="run only these repository or edge-case names")
    ap.add_argument("--no-network", action="store_true", help="skip the public repositories")
    ap.add_argument("--no-edge", action="store_true", help="skip the built-in edge cases")
    ap.add_argument("--personas", nargs="*", default=["genuine", "reader"])
    ap.add_argument("--mode", default="copilot", choices=["copilot", "ai_only"])
    ap.add_argument("--start-limit", type=float, default=START_LIMIT_SECONDS)
    ap.add_argument("--json", default=None, help="write the results here (default: <cache>/results.json)")
    args = ap.parse_args(argv)

    cache = Path(os.path.expanduser(args.cache)).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    fixtures.CACHE = cache / "fixtures"
    shutil.rmtree(str(fixtures.CACHE), ignore_errors=True)   # candidate folders are rebuilt on every run
    only = set(args.only or [])

    jobs: List[Tuple[str, Any]] = []   # (name, callable -> (folder, extra))
    if not args.no_network:
        for url in (args.urls or DEFAULT_REPOS):
            name = repo_name(url)
            if only and name not in only:
                continue
            jobs.append((name, (lambda u=url: public_candidate(u, cache))))
    results: List[Dict[str, Any]] = []
    for name, build in jobs:
        print("== %s" % name, file=sys.stderr)
        try:
            folder, extra = build()
        except Exception as exc:  # noqa: BLE001 - a clone that failed is a row, not a crash
            results.append({"name": name, "problems": ["setup: %r" % exc], "failures": [], "analysis_errors": []})
            continue
        result = run_candidate(name, folder, args.personas, args.mode)
        result["git"] = extra
        results.append(result)
    if not args.no_edge:
        for name, folder, note in edge_candidates(cache):
            if only and name not in only:
                continue
            print("== %s (%s)" % (name, note), file=sys.stderr)
            result = run_candidate(name, folder, args.personas, args.mode)
            result["note"] = note
            results.append(result)

    print_table(results, args.start_limit)
    out = Path(args.json) if args.json else cache / "results.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print("\nresults written to %s" % out)
    bad = [r for r in results if r.get("invalid") or _problems(r, args.start_limit)]
    print("%d of %d repositories with problems" % (len(bad), len(results)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
