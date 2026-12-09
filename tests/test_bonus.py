"""Offline tests of the bonus candidate-sourcing pipeline (bonus/).

The GitHub API replies were recorded once with
``python3 -m bonus.source_candidates --job-description starter-kit/ranking/job_description.md
--out runs/bonus-rec --limit 3 --per-query 15`` and copied, trimmed, into tests/fixtures_bonus/
(``manifest.json`` holds the parameters of that run). Every identity in the recording was then
replaced by a fictional one (logins ``dev-<word>``, repositories ``<word>-<noun>``, fictional
descriptions, no topics, ids renumbered, times truncated to the day, names and bios nulled), in an
order-preserving way so the pipeline's tie-breaks pick the same records; the files were re-keyed by
the sha1 of the new URLs. Cloning is replaced by a fake that builds a small synthetic repository for
every candidate but one, which gets a sample bundle whose author is someone else, so no network is
needed anywhere.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import urllib.error
from pathlib import Path

import pytest

from bonus import clone as clone_mod
from bonus import github_api, source_candidates
from bonus.queries import build_queries
from bonus.report import STATUS_RANK, sort_key
from bonus.requirements import extract
from tests.fixtures import RANKING_JD, SAMPLES, SYNTHETIC

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures_bonus"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
VAGUE_JD = SYNTHETIC / "syn_08" / "job_description.md"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HEX = re.compile(r"\b[0-9a-f]{7,40}\b")

pytestmark = pytest.mark.skipif(not RANKING_JD.is_file(), reason="starter kit not present")


# ------------------------------------------------------------------------------- offline helpers


def _no_network(*_args, **_kwargs):
    raise AssertionError("the offline pipeline must not open a network connection")


def _git(args, cwd, env=None):
    subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"] + args, cwd=str(cwd),
                   env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


_STORE = '''import sqlite3


def open_store(path):
    conn = sqlite3.connect(path)
    conn.execute("create table if not exists items (id integer primary key, text text)")
    return conn


def add_item(conn, text):
    conn.execute("insert into items (text) values (?)", (text,))
    conn.commit()


def list_items(conn):
    %s
'''
_API = '''import json
from http.server import BaseHTTPRequestHandler, HTTPServer

from todo.store import list_items, open_store


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(list_items(open_store("todo.db"))).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


def serve(port=8080):
    HTTPServer(("", port), Handler).serve_forever()
'''
_CLI = '''import sys

from todo.store import add_item, list_items, open_store


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    conn = open_store("todo.db")
    if argv and argv[0] == "add":
        add_item(conn, " ".join(argv[1:]))
        return 0
    for item in list_items(conn):
        print(item)
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
_TEST = '''import unittest

from todo.store import add_item, list_items, open_store


class StoreTest(unittest.TestCase):
    def test_add_and_list(self):
        conn = open_store(":memory:")
        add_item(conn, "milk")
        self.assertEqual(list_items(conn), ["milk"])

    def test_empty(self):
        self.assertEqual(list_items(open_store(":memory:")), [])
'''
# (author date, subject, files) of a steady single-author history: six commits on six days.
_COMMITS = [
    ("2024-03-01T10:00:00+0000", "Add the sqlite store",
     {"todo/__init__.py": "", "todo/store.py": _STORE % 'return [row[1] for row in conn.execute("select id, text from items")]'}),
    ("2024-03-03T18:30:00+0000", "Add the HTTP API", {"todo/api.py": _API}),
    ("2024-03-05T09:15:00+0000", "Add the command line tool", {"todo/cli.py": _CLI}),
    ("2024-03-09T20:00:00+0000", "Add unit tests for the store", {"tests/test_store.py": _TEST}),
    ("2024-03-12T21:45:00+0000", "Fix list_items order on an empty table",
     {"todo/store.py": _STORE % 'rows = conn.execute("select id, text from items order by id")\n    return [row[1] for row in rows]'}),
    ("2024-03-15T08:00:00+0000", "Write the README",
     {"README.md": "# Todo\n\nA small todo list with a sqlite store, an HTTP API and a command line tool.\n"}),
]


def make_synthetic_repo(dest: Path, login: str) -> None:
    """A small steady Python repository whose git author e-mail carries ``login`` (GitHub noreply style)."""
    dest.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "12345+%s@users.noreply.github.com" % login,
                "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "12345+%s@users.noreply.github.com" % login,
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    _git(["init", "-q"], dest, env)
    _git(["symbolic-ref", "HEAD", "refs/heads/main"], dest, env)
    for date, subject, files in _COMMITS:
        for path, text in files.items():
            (dest / path).parent.mkdir(parents=True, exist_ok=True)
            (dest / path).write_text(text, encoding="utf-8")
        _git(["add", "-A"], dest, env)
        stamped = dict(env, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        _git(["commit", "-q", "-m", subject], dest, stamped)


class FakeCloner(object):
    """Replaces bonus.clone.clone_repo: synthetic repositories, except the second clone, which gets a
    sample bundle whose author is not the candidate."""

    def __init__(self, bundle: Path):
        self.bundle = bundle
        self.calls = []

    def __call__(self, clone_url, default_branch, dest, timeout=180, offline=False):
        target = Path(dest)
        if (target / ".git").is_dir():
            return True, "reused"
        self.calls.append(clone_url)
        if len(self.calls) == 2:
            _git(["clone", "-q", str(self.bundle), str(target)], target.parent.parent)
        else:
            make_synthetic_repo(target, target.name.split("__")[0])
        return True, "fake clone"


def run_pipeline(out: Path, limit: int = 3) -> int:
    bundle = sorted(SAMPLES.glob("*/repos/*.bundle"))[0]
    out.mkdir(parents=True, exist_ok=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(clone_mod, "clone_repo", FakeCloner(bundle))
        mp.setattr("urllib.request.urlopen", _no_network)
        mp.delenv("GITHUB_TOKEN", raising=False)
        return source_candidates.main([
            "--job-description", str(RANKING_JD), "--out", str(out), "--offline-fixtures", str(FIXTURES),
            "--since", MANIFEST["since"], "--per-query", str(MANIFEST["per_query"]), "--limit", str(limit)])


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """Two independent offline runs of the pipeline (for the determinism check)."""
    first, second = tmp_path_factory.mktemp("bonus-a"), tmp_path_factory.mktemp("bonus-b")
    assert run_pipeline(first) == 0
    assert run_pipeline(second) == 0
    return first, second


def _load(out: Path) -> dict:
    return json.loads((out / "candidates.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------ refusal


def test_vague_job_description_is_refused_with_the_reason(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen", _no_network)
    code = source_candidates.main(["--job-description", str(VAGUE_JD), "--out", str(tmp_path),
                                   "--offline-fixtures", str(FIXTURES)])
    assert code == 2
    refusal = json.loads((tmp_path / "refusal.json").read_text(encoding="utf-8"))
    assert refusal["vague"] is True and refusal["reason"]
    assert refusal["requirements_found"] and all(isinstance(r, str) for r in refusal["requirements_found"])
    assert refusal["reason"] in capsys.readouterr().out
    assert not (tmp_path / "candidates.json").exists()


# ------------------------------------------------------------------------------------ queries


def test_concrete_job_description_gives_deterministic_filtered_queries():
    extraction = extract(RANKING_JD.read_text(encoding="utf-8"))
    assert not extraction.vague and extraction.must and extraction.nice
    queries = build_queries(extraction.requirements, "2024-12-09")
    assert len(queries) >= 2
    for q in queries:
        for qualifier in ("fork:false", "archived:false", "is:public", "stars:1..500", "size:<20000",
                          "pushed:>=2024-12-09"):
            assert qualifier in q.q
    assert queries[0].must and len(queries[0].terms) == 2
    musts = [q.must for q in queries[1:]]
    assert musts == sorted(musts, reverse=True), "must-have queries come before nice-to-have ones"
    again = build_queries(extraction.requirements, "2024-12-09")
    assert [q.q for q in again] == [q.q for q in queries]


def test_languages_qualify_queries_only_from_must_haves():
    extraction = extract("# Backend developer\n\n## Requirements\n\nMust have:\n- Python with Flask\n"
                         "- SQL and PostgreSQL\n\nNice to have:\n- Go\n")
    queries = build_queries(extraction.requirements, "2024-12-09", max_queries=12)
    assert all("language:Python" in q.q for q in queries if q.terms)
    assert any(q.q.startswith("language:Go ") and not q.terms for q in queries)
    assert queries[0].terms == ["flask", "postgresql"], "the first query pairs terms of two requirements"


# ----------------------------------------------------------------------------------- pipeline


def test_offline_pipeline_writes_candidates_and_report(runs):
    out = runs[0]
    data = _load(out)
    assert (out / "report.md").is_file()
    assert data["queries"] and all(q["error"] is None for q in data["queries"]), "every query is in the fixtures"
    assert sum(q["returned"] for q in data["queries"]) > 0
    assert data["candidates"], "the fixtures hold the looked-up repositories and profiles"
    for c in data["candidates"]:
        assert c["status"] in STATUS_RANK
        assert c["login"] and c["profile_url"].startswith("https://github.com/")
        assert c["repository"]["url"].startswith("https://github.com/")
        assert c["reasons"] and all("\n" not in r for r in c["reasons"])
        assert set(c["checks"]) == {"owner_identified", "owner_wrote_most", "steady_history",
                                    "covers_half_of_must_haves", "tests_present"}
    report = (out / "report.md").read_text(encoding="utf-8")
    for heading in ("## Requirements extracted", "## Queries", "## Ranked shortlist", "## Not verified",
                    "## Thresholds"):
        assert heading in report
    for c in data["candidates"]:
        assert c["login"] in report


def test_statuses_follow_the_owner_match(runs):
    data = _load(runs[0])
    statuses = [c["status"] for c in data["candidates"]]
    assert "verified" in statuses, "synthetic repositories whose author carries the login are verified"
    assert "not verified" in statuses, "the sample bundle's author is not the candidate"
    for c in data["candidates"]:
        if c["status"] == "verified":
            assert c["checks"]["owner_identified"] and c["signals"]["owner_line_share"] >= 0.6
            assert c["must_have_coverage"]["covered"] >= c["must_have_coverage"]["total"] / 2.0
        if not c["checks"]["owner_identified"]:
            assert c["status"] == "not verified"
            assert any("no git author matches" in r.lower() for r in c["reasons"])


def test_ordering_is_deterministic_and_verified_first(runs):
    first, second = runs
    assert (first / "candidates.json").read_bytes() == (second / "candidates.json").read_bytes()
    assert (first / "report.md").read_bytes() == (second / "report.md").read_bytes()
    candidates = _load(first)["candidates"]
    assert [c["rank"] for c in candidates] == list(range(1, len(candidates) + 1))
    keys = [sort_key(c) for c in candidates]
    assert keys == sorted(keys)
    ranks = [STATUS_RANK[c["status"]] for c in candidates]
    assert ranks == sorted(ranks)


def test_no_email_anywhere_in_outputs_or_fixtures(runs):
    texts = [(runs[0] / "candidates.json").read_text(encoding="utf-8"),
             (runs[0] / "report.md").read_text(encoding="utf-8")]
    texts += [p.read_text(encoding="utf-8") for p in sorted(FIXTURES.glob("*.json"))]
    for text in texts:
        assert not EMAIL.search(text)
        assert '"email"' not in text


def test_reasons_cite_real_commit_ids_and_paths(runs):
    out = runs[0]
    for c in _load(out)["candidates"]:
        clone = out / "repos" / clone_mod.safe_name(c["login"], c["repository"]["name"])
        shas = subprocess.run(["git", "-C", str(clone), "rev-list", "main"], check=True, stdout=subprocess.PIPE,
                              text=True).stdout.split()
        tree = subprocess.run(["git", "-C", str(clone), "ls-tree", "-r", "--name-only", "main"], check=True,
                              stdout=subprocess.PIPE, text=True).stdout.splitlines()
        cited = [h for r in c["reasons"] for h in HEX.findall(r)]
        assert cited, "every candidate's reasons name commits"
        for prefix in cited:
            assert any(sha.startswith(prefix) for sha in shas), prefix
        for items in c["coverage"].values():
            assert items
            for item in items:
                if item["type"] == "commit":
                    assert item["commit"] in shas
                else:
                    assert item["type"] == "code" and item["path"] in tree
                    blob = subprocess.run(["git", "-C", str(clone), "cat-file", "blob", "main:" + item["path"]],
                                          check=True, stdout=subprocess.PIPE).stdout
                    lines = blob.split(b"\n")
                    if lines and lines[-1] == b"":
                        lines.pop()
                    assert 1 <= item["start_line"] <= item["end_line"] <= len(lines)
        for path in c["signals"]["test_files"]:
            assert path in tree
        assert c["signals"]["first_commit"] in shas and c["signals"]["last_commit"] in shas


# -------------------------------------------------------------------------------- unit checks


def test_filters_are_rechecked_on_every_record():
    base = {"fork": False, "archived": False, "disabled": False, "private": False, "visibility": "public",
            "stargazers_count": 5, "size": 100, "pushed_at": "2025-06-01T00:00:00Z", "name": "tool",
            "owner": {"login": "someone", "type": "User"}}
    assert source_candidates.passes_filters(base, "2024-12-09") == (True, "")
    for change in ({"fork": True}, {"archived": True}, {"stargazers_count": 0}, {"stargazers_count": 501},
                   {"size": 20000}, {"pushed_at": "2024-01-01T00:00:00Z"}, {"owner": {"login": "org", "type":
                                                                                       "Organization"}},
                   {"name": "../x"}):
        item = dict(base)
        item.update(change)
        ok, why = source_candidates.passes_filters(item, "2024-12-09")
        assert not ok and why, change


def test_scrub_drops_email_fields_and_addresses():
    raw = {"login": "x", "email": "x@example.org", "bio": "write to x@example.org or see the site",
           "items": [{"email": None, "description": "contact: a.b+c@d.co"}]}
    clean = github_api.scrub(raw)
    assert "email" not in clean and "email" not in clean["items"][0]
    assert "@" not in json.dumps(clean)
    assert github_api.trim_user({"login": "x", "email": "x@example.org", "name": "X"}) == {
        "login": "x", "id": None, "type": None, "name": "X", "html_url": None, "bio": None, "public_repos": None,
        "created_at": None}


class _Reply(object):
    def __init__(self, body: bytes, headers: dict):
        self.status, self.headers, self._body = 200, headers, body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return self._body


def test_client_respects_rate_limit_headers_and_caches(tmp_path, monkeypatch):
    replies = [
        urllib.error.HTTPError("u", 403, "rate limited", {"Retry-After": "7", "X-RateLimit-Remaining": "0"},
                               io.BytesIO(b'{"message": "API rate limit exceeded"}')),
        _Reply(json.dumps({"login": "dev", "email": "dev@example.org", "type": "User", "name": "Dev",
                           "html_url": "https://github.com/dev", "public_repos": 3}).encode("utf-8"),
               {"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1000"}),
    ]
    seen = []

    def fake_urlopen(request, timeout=0):
        seen.append(request.get_header("User-agent"))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    slept = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = github_api.GitHubClient(str(tmp_path / "cache"), sleep=slept.append, clock=lambda: 990.0,
                                     log=lambda _m: None)
    user = client.user("dev")
    assert user == {"login": "dev", "id": None, "type": "User", "name": "Dev", "html_url": "https://github.com/dev",
                    "bio": None, "public_repos": 3, "created_at": None}
    assert slept == [8] and client.requests_made == 2
    assert seen[0] and "asysment" in seen[0]
    cached = list((tmp_path / "cache").glob("user-*.json"))
    assert len(cached) == 1 and "example.org" not in cached[0].read_text(encoding="utf-8")
    assert client.user("dev") == user and client.requests_made == 2, "the second call is served from the cache"
    # remaining 0 with a reset in the future: the next network request waits for the reset first
    replies.append(_Reply(b'{"login": "other", "type": "User"}', {}))
    client.user("other")
    assert slept == [8, 11]


def test_copilot_never_imports_bonus():
    for path in sorted((ROOT / "copilot").rglob("*.py")):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")):
                assert "bonus" not in stripped, "%s: %s" % (path.name, stripped)
