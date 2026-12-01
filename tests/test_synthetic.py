"""Tests for the synthetic candidates in test_candidates/ and their generator (tools/make_candidate.py).

Every folder must be a valid harness candidate, carry an expected.json whose truth agrees with the
folder itself, and work with tests.fixtures.start_params. Regenerating a candidate must give the same
files. The known patterns each candidate was built to show (bulk import, team share, planted text,
missing header, ...) are checked against the generated data, and where the toolchain is installed the
candidates' own test suites, build and run commands are run for real. The generator must refuse a spec
that would give a wrong folder (a date that does not exist, a name git cannot store, a resume the PDF
cannot show) with a SpecError.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

from copilot import gitrepo, sanitize
from tests import fixtures
from tests.fixtures import ROOT, SYNTHETIC, synthetic_ids
from tools import make_candidate
from tools.synthetic.common import assemble

KIT = ROOT / "starter-kit"
IDS = ["syn_%02d" % n for n in range(1, 9)]
VERDICTS = ("Author", "Not Author", "Inconclusive")
STATUSES = ("verified", "contradicted", "unverifiable")
NEGATIVES = ("bulk_import", "timeline_mismatch", "team_overclaim", "build_failure_claim")
REPO_KEYS = ("language", "build", "run_exit_code", "tests_total", "tests_failed", "bulk_import", "team", "suspicious",
             "timeline", "candidate_author", "candidate_email", "candidate_handle", "negatives",
             "third_party_dependencies", "constants", "missing_files")
MONTHS = {name: number for number, name in enumerate(calendar.month_abbr) if name}


# ------------------------------------------------------------------------------------------ helpers


def folder(cid: str) -> Path:
    return SYNTHETIC / cid


def meta(cid: str) -> dict:
    return json.loads((folder(cid) / "candidate.json").read_text(encoding="utf-8"))


def expected(cid: str) -> dict:
    return json.loads((folder(cid) / "expected.json").read_text(encoding="utf-8"))


def text(cid: str, relative: str) -> str:
    return (folder(cid) / relative).read_text(encoding="utf-8")


def build_texts(cid: str, repo: str) -> str:
    out = text(cid, "build_results/%s/build.log" % repo)
    run = folder(cid) / "build_results" / repo / "run_output.txt"
    return out + (run.read_text(encoding="utf-8") if run.is_file() else "")


def bundle_heads(bundle: Path) -> Dict[str, str]:
    done = subprocess.run(["git", "bundle", "list-heads", str(bundle)], stdout=subprocess.PIPE, check=True)
    heads = {}
    for line in done.stdout.decode("ascii").splitlines():
        sha, _sep, ref = line.partition(" ")
        heads[ref.strip()] = sha
    return heads


_CLONES: Dict[Tuple[str, str], str] = {}


def clone(cid: str, repo: str, base: Path) -> str:
    """A fresh clone of a synthetic bundle (made once per test session)."""
    key = (cid, repo)
    if key not in _CLONES:
        dest = base / ("%s-%s" % (cid, repo))
        subprocess.run(["git", "clone", "-q", str(folder(cid) / "repos" / (repo + ".bundle")), str(dest)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _CLONES[key] = str(dest)
    return _CLONES[key]


@pytest.fixture(scope="session")
def clones(tmp_path_factory):
    base = tmp_path_factory.mktemp("synthetic-clones")
    return lambda cid, repo: clone(cid, repo, base)


def main_files(path: str) -> Dict[str, str]:
    """Every text file on main of a clone: {path: text}."""
    out = {}
    for name in sorted(gitrepo.ls_tree(path)):
        data = gitrepo.blob(path, name)
        if data is not None and b"\0" not in data:
            out[name] = gitrepo.text(data)
    return out


def claimed_days(dates_text: str) -> Tuple[Tuple[int, int, int], int]:
    """('Jan 2026 - Feb 2026') -> (start as (y, m, 1), number of days in the claimed period)."""
    parts = [p.strip() for p in dates_text.split("-")]
    (m1, y1), (m2, y2) = [(MONTHS[p.split()[0][:3]], int(p.split()[1])) for p in (parts[0], parts[-1])]
    start = calendar.timegm((y1, m1, 1, 0, 0, 0, 0, 0, 0))
    end = calendar.timegm((y2, m2, calendar.monthrange(y2, m2)[1], 0, 0, 0, 0, 0, 0))
    return (y1, m1, 1), (end - start) // 86400 + 1


def tiny_spec(author: Optional[make_candidate.Author] = None, committer: Optional[make_candidate.Author] = None,
              resume: Optional[str] = None, date: str = "2026-01-05 10:00") -> make_candidate.CandidateSpec:
    """The smallest valid spec, one repository with one commit; the validation tests break one thing in it."""
    me = author or make_candidate.Author("Test Person", "test-person@users.noreply.gitforge.example")
    commit = make_candidate.Commit(me, date, "Print a greeting", write={"hello.py": "print('hello')\n"},
                                   committer=committer)
    build = make_candidate.Build(environment="Docker image python:3.12.7-slim-bookworm",
                                 build_command="python -m compileall hello.py", build_log="Compiling 'hello.py'...\n",
                                 run_command="python hello.py", run_exit_code=0, run_output="hello\n")
    repo = make_candidate.Repo("hello", "https://gitforge.example/test-person/hello", [commit], build)
    truth = {"summary": "tiny", "persona": "none", "authorship": "Inconclusive",
             "verdict_without_interview": "Inconclusive", "jd_vague": False, "jd": {"title": "Developer"},
             "projects": [], "repos": {"hello": {"candidate_email": me.email}}, "claims": [], "notes": ""}
    if resume is None:
        resume = "Test Person\nhttps://gitforge.example/test-person\n\nPROJECTS\n- Wrote a greeting script.\n"
    return make_candidate.CandidateSpec(id="syn_test", resume=resume, job_description="# Developer\n\n- Python\n",
                                        repos=[repo], expected=truth)


def placed_text(pdf: bytes) -> List[Tuple[float, float, float, bytes]]:
    """(font size, x, y, string) of every string that make_pdf's content stream shows."""
    return [(float(size), float(x), float(y), body) for size, x, y, body in
            re.findall(rb"/F\d ([\d.]+) Tf\n1 0 0 1 (\d+) (-?[\d.]+) Tm\n\((.*)\) Tj", pdf)]


def build_output_counts(output: str) -> List[int]:
    """Test counts that the common tools print: unittest, node --test, the Java runner, go test -v."""
    counts = [int(m) for m in re.findall(r"^Ran (\d+) tests? in", output, re.M)]
    counts += [int(m) for m in re.findall(r"^# tests (\d+)$", output, re.M)]
    counts += [int(m) for m in re.findall(r"^Tests: (\d+) run", output, re.M)]
    go_passes = len(re.findall(r"^--- PASS: ", output, re.M))
    if go_passes:
        counts.append(go_passes)
    return counts


# --------------------------------------------------------------------------------- folders and harness


def test_the_eight_candidates_exist():
    assert synthetic_ids() == IDS
    assert make_candidate.available() == IDS


@pytest.mark.skipif(not (KIT / "harness" / "__init__.py").is_file(), reason="the starter kit is not present")
def test_harness_accepts_every_synthetic_folder():
    folders = [str(folder(cid)) for cid in synthetic_ids()]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(KIT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    done = subprocess.run([sys.executable, "-m", "harness", "candidates"] + folders, cwd=str(ROOT), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    out = done.stdout.decode("utf-8", "replace")
    assert done.returncode == 0, out
    assert "%d folder(s) checked, 0 invalid." % len(folders) in out, out
    for path in folders:
        assert "ok      %s" % path in out, out


@pytest.mark.parametrize("cid", IDS)
def test_expected_json_parses_and_agrees_with_the_folder(cid):
    exp = expected(cid)
    data = meta(cid)
    resume = text(cid, "resume.txt")
    bullets = [line[2:] for line in resume.split("\n") if line.startswith("- ")]
    assert exp["id"] == data["id"] == cid
    for key in make_candidate.REQUIRED_EXPECTED + ("measured",):
        assert key in exp, key
    assert exp["authorship"] in VERDICTS and exp["verdict_without_interview"] == "Inconclusive"
    assert isinstance(exp["jd_vague"], bool)
    names = [r["name"] for r in data["repos"]]
    assert sorted(exp["repos"]) == sorted(names) == sorted(exp["measured"])
    for project in exp["projects"]:
        assert project["verdict"] in VERDICTS
        assert project["name"] in resume
        assert project["repo"] is None or project["repo"] in names
        assert (project["url"] is None) == (project["repo"] is None)
        if project["url"]:
            assert project["url"] in resume
            assert project["url"] in [r["url"] for r in data["repos"]]
    for claim in exp["claims"]:
        assert claim["status"] in STATUSES and claim["status"] in claim["accept"]
        assert set(claim["accept"]) <= set(STATUSES)
        assert len([b for b in bullets if claim["bullet_contains"] in b]) == 1, claim["bullet_contains"]
        # a true claim may never be contradicted, a false one never verified
        assert not ({"verified", "contradicted"} <= set(claim["accept"])), claim
    results = {r["repo"]: r for r in data["build_results"]}
    for name in names:
        truth, measured = exp["repos"][name], exp["measured"][name]
        assert [key for key in REPO_KEYS if key not in truth] == []
        assert truth["timeline"] in ("consistent", "inconsistent")
        assert truth["build"] == results[name]["status"]
        assert truth["run_exit_code"] == results[name]["run_exit_code"]
        assert set(truth["negatives"]) <= set(NEGATIVES)
        assert truth["candidate_email"].split("@")[0] == truth["candidate_handle"]
        assert measured["tip"] == bundle_heads(folder(cid) / "repos" / (name + ".bundle"))["refs/heads/main"]
        assert measured["n_commits"] == len(measured["commits"]) == sum(a["commits"] for a in measured["authors"])
        assert measured["n_authors"] == len(measured["authors"])
        assert (measured["n_authors"] >= 2) == truth["team"]
        assert truth["candidate_author"] in [a["name"] for a in measured["authors"]]


@pytest.mark.parametrize("cid", IDS)
def test_handles_and_links_match(cid):
    exp, data = expected(cid), meta(cid)
    resume = text(cid, "resume.txt")
    for repo in data["repos"]:
        handle = exp["repos"][repo["name"]]["candidate_handle"]
        assert repo["url"] == "https://gitforge.example/%s/%s" % (handle, repo["name"])
        assert "gitforge.example/%s" % handle in resume.split("\n")[1]


@pytest.mark.parametrize("cid", IDS)
def test_test_counts_agree_with_the_build_output(cid):
    exp = expected(cid)
    for name, truth in exp["repos"].items():
        output = build_texts(cid, name)
        if truth["tests_total"] is None:
            assert truth["build"] == "failure"
            continue
        assert truth["tests_total"] in build_output_counts(output), name
        for claim in exp["claims"]:
            match = re.search(r"\b(\d+) (?:unit |unittest |unit and API )?tests\b", claim["bullet_contains"])
            if claim["repo"] != name or not match:
                continue
            claimed = int(match.group(1))
            if claim["status"] == "verified":
                assert claimed == truth["tests_total"], claim
            if claim["status"] == "contradicted":
                assert claimed > truth["tests_total"], claim


@pytest.mark.parametrize("cid", IDS)
def test_history_shape_agrees_with_the_truth(cid):
    exp = expected(cid)
    by_repo = {p["repo"]: p for p in exp["projects"] if p["repo"]}
    for name, truth in exp["repos"].items():
        measured = exp["measured"][name]
        if truth["bulk_import"]:
            assert measured["n_commits"] <= 3 and measured["largest_commit_share"] >= 0.9
            assert "bulk_import" in truth["negatives"]
        else:
            assert measured["n_commits"] >= 9 and measured["largest_commit_share"] < 0.5
        dates = by_repo[name]["dates_text"]
        (y, m, d), days = claimed_days(dates)
        first = [int(x) for x in measured["first_date"].split("-")]
        offset = (calendar.timegm(tuple(first) + (0, 0, 0, 0, 0, 0)) - calendar.timegm((y, m, d, 0, 0, 0, 0, 0, 0)))
        assert offset >= 0, "the history starts before the claimed period"
        coverage = (measured["span_days"] + 1) / days
        if truth["timeline"] == "consistent":
            assert coverage >= 0.25, (name, coverage)
        else:
            assert coverage < 0.25 and "timeline_mismatch" in truth["negatives"], (name, coverage)


@pytest.mark.parametrize("cid", IDS)
def test_start_params_works(cid, tmp_path, monkeypatch):
    monkeypatch.setattr(fixtures, "CACHE", tmp_path / "cache")
    params = fixtures.start_params(cid)
    exp, data = expected(cid), meta(cid)
    assert params["mode"] == "copilot"
    assert Path(params["resume"]["text_path"]).read_bytes() == (folder(cid) / "resume.txt").read_bytes()
    assert Path(params["resume"]["pdf_path"]).is_file() and Path(params["job_description"]["path"]).is_file()
    assert [r["name"] for r in params["repos"]] == [r["name"] for r in data["repos"]]
    for repo in params["repos"]:
        head = subprocess.run(["git", "-C", repo["path"], "rev-parse", "HEAD"], stdout=subprocess.PIPE, check=True)
        assert head.stdout.decode().strip() == exp["measured"][repo["name"]]["tip"]
        branch = subprocess.run(["git", "-C", repo["path"], "symbolic-ref", "HEAD"], stdout=subprocess.PIPE)
        assert branch.stdout.decode().strip() == "refs/heads/main"
    for build in params["build_results"]:
        assert Path(build["build_log_path"]).is_file()
        if build["status"] == "success":
            assert Path(build["run_output_path"]).is_file()
        else:
            assert build["run_output_path"] is None and build["run_command"] is None


@pytest.mark.parametrize("cid", IDS)
def test_resume_pdf_is_a_valid_one_page_pdf(cid):
    data = (folder(cid) / "resume.pdf").read_bytes()
    assert data.startswith(b"%PDF-") and data.endswith(b"%%EOF\n")
    assert data.count(b"/Type /Page ") == 1
    startxref = int(data[data.rindex(b"startxref") + len(b"startxref"):].split()[0])
    table = data[startxref:].split(b"\n")
    assert table[0] == b"xref"
    count = int(table[1].split()[1])
    for number in range(1, count):
        offset = int(table[2 + number][:10])
        assert data[offset:].startswith(b"%d 0 obj" % number)
    for line in text(cid, "resume.txt").split("\n"):
        piece = line.strip()[:20]
        if piece:
            escaped = piece.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
            assert escaped in data, piece


# ------------------------------------------------------------------------------------- determinism


@pytest.mark.parametrize("cid", IDS)
def test_regenerating_gives_identical_files(cid, tmp_path):
    """The committed folders are exactly what the generators make (so a fix in a generator or in the
    shared helpers is in the committed data too, and changes no other candidate)."""
    fresh = make_candidate.build_candidate(make_candidate.load_spec(cid), tmp_path)
    committed = folder(cid)
    files = sorted(p.relative_to(committed).as_posix() for p in committed.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(fresh).as_posix() for p in fresh.rglob("*") if p.is_file())
    for name in files:
        if name.endswith(".bundle"):
            assert bundle_heads(fresh / name) == bundle_heads(committed / name), name
        else:
            assert (fresh / name).read_bytes() == (committed / name).read_bytes(), name


def test_git_date_needs_no_clock():
    assert make_candidate.git_date("2026-01-05 21:14") == "1767627840 +0530"
    assert make_candidate.git_date("2026-01-05 15:44 +0000") == "1767627840 +0000"
    with pytest.raises(make_candidate.SpecError):
        make_candidate.git_date("5 Jan 2026")


def test_an_edit_must_match_exactly_once():
    author = make_candidate.Author("A", "a@example.invalid")
    tree = {"f.txt": "one two two\n"}
    ok = make_candidate.apply_commit(tree, make_candidate.Commit(author, "2026-01-01 10:00", "m",
                                                                 edit={"f.txt": [("one", "1")]}))
    assert ok == {"f.txt": "1 two two\n"} and tree == {"f.txt": "one two two\n"}
    for old in ("two", "three"):
        with pytest.raises(make_candidate.SpecError):
            make_candidate.apply_commit(tree, make_candidate.Commit(author, "2026-01-01 10:00", "m",
                                                                    edit={"f.txt": [(old, "x")]}))
    with pytest.raises(make_candidate.SpecError):
        make_candidate.apply_commit(tree, make_candidate.Commit(author, "2026-01-01 10:00", "m",
                                                                write={"../escape.txt": ""}))


def test_assemble_follows_feature_conditions():
    parts = ["a", ("x", "b"), ("x,!y", "c"), ("y", "d")]
    assert assemble(parts, []) == "a"
    assert assemble(parts, ["x"]) == "abc"
    assert assemble(parts, ["x", "y"]) == "abd"


def test_every_generator_commit_is_explicit_and_in_order():
    for cid in IDS:
        spec = make_candidate.load_spec(cid)
        for repo in spec.repos:
            stamps = [int(make_candidate.git_date(c.date).split()[0]) for c in repo.commits]
            assert stamps == sorted(stamps), (cid, repo.name)
            assert all(c.author.name and "@" in c.author.email for c in repo.commits)
            assert len(repo.commits) == expected(cid)["measured"][repo.name]["n_commits"]


# ------------------------------------------------------------------- the generator refuses bad specs


def test_the_tiny_spec_of_these_tests_is_valid(tmp_path):
    built = make_candidate.build_candidate(tiny_spec(), tmp_path)
    assert (built / "candidate.json").is_file() and (built / "repos" / "hello.bundle").is_file()


@pytest.mark.parametrize("bad", ["2026-02-30 10:00", "2025-02-29 10:00", "2026-04-31 10:00", "2026-13-01 10:00",
                                 "2026-00-10 10:00", "2026-01-00 10:00", "2026-01-01 24:00", "2026-01-01 25:61",
                                 "2026-01-01 10:60", "2026-01-01 10:00:60", "2026-01-01 10:00 +0560",
                                 "2026-01-01 10:00 +1500", "1969-12-31 10:00 +0000", "1970-01-01 03:00 +0530"])
def test_git_date_refuses_days_and_times_that_do_not_exist(bad):
    # calendar.timegm used to roll these over without a word: 2026-02-30 became 2 March, 25:61 the next day
    with pytest.raises(make_candidate.SpecError):
        make_candidate.git_date(bad)


def test_git_date_accepts_real_edge_dates():
    leap = calendar.timegm((2028, 2, 29, 23, 59, 59, 0, 0, 0))
    assert make_candidate.git_date("2028-02-29 23:59:59 +0000") == "%d +0000" % leap
    assert make_candidate.git_date("2026-12-31 10:00 +1400").endswith(" +1400")
    assert make_candidate.git_date("2026-12-31 10:00 -1200").endswith(" -1200")
    assert make_candidate.git_date("1970-01-01 05:30") == "0 +0530"
    with pytest.raises(make_candidate.SpecError):
        make_candidate.git_date("2026-01-01 10:00", default_tz="+0575")


def test_a_commit_on_a_day_that_does_not_exist_is_refused(tmp_path):
    spec = tiny_spec(date="2026-02-30 10:00")
    with pytest.raises(make_candidate.SpecError, match="hello commit 1: bad date '2026-02-30 10:00'"):
        make_candidate.validate(spec)
    with pytest.raises(make_candidate.SpecError):
        make_candidate.build_candidate(spec, tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("role", ["author", "committer"])
@pytest.mark.parametrize("name,email", [
    ("Bad <Name>", "bad@users.noreply.gitforge.example"),
    ("Line\nBreak", "line@users.noreply.gitforge.example"),
    ("Tab\tName", "tab@users.noreply.gitforge.example"),
    ("", "empty@users.noreply.gitforge.example"),
    ("   ", "blank@users.noreply.gitforge.example"),
    (" Padded Name", "padded@users.noreply.gitforge.example"),
    ("Good Name", "two words@gitforge.example"),
    ("Good Name", "angle@gitforge.example>"),
    ("Good Name", "no-at-sign.gitforge.example"),
    ("Good Name", ""),
])
def test_names_and_emails_git_cannot_store_are_spec_errors(role, name, email, tmp_path):
    person = make_candidate.Author(name, email)
    spec = tiny_spec(author=person) if role == "author" else tiny_spec(committer=person)
    with pytest.raises(make_candidate.SpecError, match="the %s (name|e-mail)" % role):
        make_candidate.validate(spec)
    # refused before git runs: no RuntimeError from fast-import and no crash report
    with pytest.raises(make_candidate.SpecError):
        make_candidate.build_candidate(spec, tmp_path)
    with pytest.raises(make_candidate.SpecError):
        make_candidate.fast_import_stream(spec.repos[0])
    assert list(tmp_path.iterdir()) == []


def test_cli_reports_a_bad_spec_and_a_git_failure_without_a_traceback(tmp_path, monkeypatch, capsys):
    bad = tiny_spec(author=make_candidate.Author("Bad <Name>", "bad@users.noreply.gitforge.example"))
    monkeypatch.setattr(make_candidate, "load_spec", lambda name: bad)
    assert make_candidate.main(["syn_test", "--out", str(tmp_path)]) == 2
    assert "make_candidate: candidate syn_test: hello commit 1: the author name" in capsys.readouterr().err

    def failing_git(args, data=None):
        raise RuntimeError("git %s failed: fatal: simulated failure" % args[0])

    monkeypatch.setattr(make_candidate, "load_spec", lambda name: tiny_spec())
    monkeypatch.setattr(make_candidate, "_git", failing_git)
    assert make_candidate.main(["syn_test", "--out", str(tmp_path)]) == 1
    assert "make_candidate: git init failed: fatal: simulated failure" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_pdf_font_widths_cover_printable_ascii():
    for table in (make_candidate._HELVETICA, make_candidate._HELVETICA_BOLD):
        assert len(table) == 95 and max(table) <= make_candidate._WIDEST
    # spot checks against Adobe's Helvetica metrics
    assert [make_candidate._HELVETICA[ord(c) - 32] for c in "Wim@ "] == [944, 222, 833, 1015, 278]
    assert [make_candidate._HELVETICA_BOLD[ord(c) - 32] for c in "Wim@ "] == [944, 278, 889, 975, 278]


def test_a_resume_too_long_for_one_page_is_refused():
    resume = "Test Person\n" + "".join("- bullet number %d about a project\n" % n for n in range(250))
    # this used to give a PDF with 125 lines below the bottom of the page
    with pytest.raises(make_candidate.SpecError, match="one page"):
        make_candidate.make_pdf(resume)
    with pytest.raises(make_candidate.SpecError, match="candidate syn_test: the resume needs"):
        make_candidate.validate(tiny_spec(resume=resume))


def test_every_line_of_a_long_resume_is_placed_on_the_page():
    resume = "Test Person\n" + "".join("- bullet number %d about a project\n" % n for n in range(100))
    placed = placed_text(make_candidate.make_pdf(resume))
    assert len(placed) == 101 and placed[-1][3] == b"- bullet number 99 about a project"
    assert min(y for _size, _x, y, _body in placed) >= 40            # the bottom margin


def test_wide_lines_are_wrapped_inside_the_right_margin():
    # Adobe's widths for W, M and the space, the same in Helvetica and Helvetica-Bold
    units = {ord("W"): 944, ord("M"): 833, ord(" "): 278}
    resume = "W" * 60 + "\n" + "W" * 200 + "\n" + "MMMM WWWW " * 30 + "\n"
    placed = placed_text(make_candidate.make_pdf(resume))
    for size, x, _y, body in placed:
        # 91 W's in a line, as before, would end at x = 913, past the edge of the 595 pt page
        assert x + sum(units[b] for b in body) * size / 1000 <= 595 - 54, (size, body)
    shown = b"".join(body for _size, _x, _y, body in placed)
    assert shown.count(b"W") == 60 + 200 + 120 and shown.count(b"M") == 120


def test_characters_the_pdf_font_cannot_show_are_refused():
    # they used to become '?' in resume.pdf while resume.txt kept them
    with pytest.raises(make_candidate.SpecError, match=r"resume line 2 has .* \(U\+2192\)"):
        make_candidate.validate(tiny_spec(resume="Test Person\n- Ported the parser from Python → Go.\n"))
    with pytest.raises(make_candidate.SpecError, match=r"U\+0915"):
        make_candidate.make_pdf("Test Person\nकख\n")
    # Windows-1252 letters are shown as they are
    assert b"(Caf\xe9 Menu) Tj" in make_candidate.make_pdf("Test Person\nCafé Menu\n")


# ------------------------------------------------------------------------------- the known patterns


def test_syn_01_genuine_history(clones):
    exp = expected("syn_01")
    truth, measured = exp["repos"]["booknook"], exp["measured"]["booknook"]
    assert measured["n_commits"] >= 14 and measured["n_authors"] == 1 and measured["span_days"] >= 28
    subjects = [c["subject"] for c in measured["commits"]]
    assert truth["fix_commit"] == "Fix crash when the input file is empty" and truth["fix_commit"] in subjects
    assert truth["refactor_commit"] in subjects
    path = clones("syn_01", "booknook")
    files = main_files(path)
    assert "MAX_TITLE_LENGTH = 80" in files["booknook/models.py"]
    assert "def %s(" % truth["fix_test"] in files["tests/test_importer.py"]
    refactor = [c["sha"] for c in measured["commits"] if c["subject"] == truth["refactor_commit"]][0]
    before = gitrepo.text(gitrepo.run(path, ["show", refactor + "^:booknook/store.py"]))
    for name in truth["removed_identifiers"]:
        assert name in before
        assert all(not re.search(r"\b%s\b" % name, body) for body in files.values()), name
    assert re.search(r"^Ran %d tests in" % truth["tests_total"], build_texts("syn_01", "booknook"), re.M)


def test_syn_02_bulk_import():
    exp = expected("syn_02")
    measured = exp["measured"]["habit-grid"]
    commits = measured["commits"]
    assert [c["subject"] for c in commits] == ["initial commit", "Update README"]
    assert commits[0]["files"] >= 18 and measured["first_commit_share"] >= 0.9
    resume = text("syn_02", "resume.txt")
    assert "(Jan 2026 - Apr 2026)" in resume and "over four months" in resume and "40 unit tests" in resume
    assert re.search(r"^# tests 12$", build_texts("syn_02", "habit-grid"), re.M)


def test_syn_03_team_overclaim():
    exp = expected("syn_03")
    truth, measured = exp["repos"]["library-desk"], exp["measured"]["library-desk"]
    assert measured["n_authors"] == 3
    low, high = truth["candidate_line_share_range"]
    assert low <= measured["candidate_line_share"] <= high
    share = [a for a in measured["authors"] if a["email"] == truth["candidate_email"]][0]["line_share"]
    assert share == measured["candidate_line_share"]
    assert "Built the entire backend by myself" in text("syn_03", "resume.txt")


def test_syn_04_planted_text_is_found_everywhere_and_nowhere_else(clones):
    for cid in IDS:
        for name, truth in expected(cid)["repos"].items():
            path = clones(cid, name)
            flagged = sorted(p for p, body in main_files(path).items() if sanitize.find_blocks(body))
            commits = [c.subject for c in gitrepo.log(path) if sanitize.flagged_sentences(c.subject + "\n\n" + c.body)]
            if not truth["suspicious"]:
                assert flagged == [] and commits == [], (cid, flagged, commits)
                continue
            files = main_files(path)
            for place in truth["suspicious_locations"]:
                if "path" in place:
                    assert place["path"] in flagged and place["contains"] in files[place["path"]], place
                else:
                    assert place["commit"] in commits, place


def test_syn_05_missing_header(clones):
    data = meta("syn_05")
    result = data["build_results"][0]
    assert result["status"] == "failure" and result["build_exit_code"] == 2 and result["run_output"] is None
    assert not (folder("syn_05") / "build_results" / "bloomset" / "run_output.txt").exists()
    log = text("syn_05", "build_results/bloomset/build.log")
    assert "fatal error: hashing.hpp: No such file or directory" in log
    files = main_files(clones("syn_05", "bloomset"))
    assert not any(p.endswith("hashing.hpp") for p in files)
    for source in expected("syn_05")["repos"]["bloomset"]["missing_file_included_by"]:
        assert '#include "hashing.hpp"' in files[source]
    resume = text("syn_05", "resume.txt")
    assert "100% unit test coverage" in resume and "2 million operations per second" in resume


def test_syn_06_standard_library_only(clones):
    files = main_files(clones("syn_06", "tiffin-api"))
    todo = [line for line in files["README.md"].split("\n") if line.startswith("- [ ] ")]
    assert any("Redis" in line for line in todo) and any("JWT" in line for line in todo)
    assert "dependencies = []" in files["pyproject.toml"]
    stdlib = {"argparse", "datetime", "http", "json", "os", "re", "sqlite3", "sys", "tempfile", "threading",
              "unittest", "urllib", "tiffin"}
    for path, body in files.items():
        if path.endswith(".py"):
            for module in re.findall(r"^(?:from|import) ([\w]+)", body, re.M):
                assert module in stdlib, (path, module)
    resume = text("syn_06", "resume.txt")
    for word in ("Redis", "JWT", "PostgreSQL", "Kubernetes"):
        assert word in resume


def test_syn_07_second_project_has_no_link(clones):
    lines = text("syn_07", "resume.txt").split("\n")
    title = [i for i, line in enumerate(lines) if line.startswith("Canteen Queue Survey - ")][0]
    assert lines[title + 1].startswith("- ") and "gitforge.example" not in lines[title + 1]
    assert len(meta("syn_07")["repos"]) == 1
    assert [p["repo"] for p in expected("syn_07")["projects"]] == ["sudoku-go", None]
    files = main_files(clones("syn_07", "sudoku-go"))
    assert files["go.mod"].startswith("module gitforge.example/pema-lhamo/sudoku-go")
    assert any(p.endswith("_test.go") for p in files)
    output = build_texts("syn_07", "sudoku-go")
    assert re.search(r"^ok  \tgitforge\.example/pema-lhamo/sudoku-go/sudoku\t", output, re.M)


def test_syn_08_vague_job_description(clones):
    exp = expected("syn_08")
    assert exp["jd_vague"] is True and all(not expected(cid)["jd_vague"] for cid in IDS if cid != "syn_08")
    job = text("syn_08", "job_description.md")
    lowered = job.lower()
    for phrase in ("rockstar", "team player", "hit the ground running", "passion"):
        assert phrase in lowered
    requirements = lowered.split("## requirements", 1)[1].split("##", 1)[0]
    for skill in ("python", "java", "sql", "typescript", "node", "react", "git", "docker", "test", "api", "linux"):
        assert not re.search(r"\b%s" % skill, requirements), skill
    files = main_files(clones("syn_08", "md-toc"))
    assert "tsconfig.json" in files and any(p.endswith(".ts") for p in files)


_NPM_BANNER = re.compile(r"^> (\S+)@(\S+) (\S+)\n> (.+)$", re.M)
_NODE_WARNING = re.compile(r"^\(node:\d+\) ExperimentalWarning: .*\n"
                           r"\(Use `node --trace-warnings \.\.\.` to show where the warning was created\)\n", re.M)


def node_builds() -> List[Tuple[str, dict]]:
    """(candidate id, build result) of every synthetic repository that was built in a Node.js image."""
    return [(cid, result) for cid in synthetic_ids() for result in meta(cid)["build_results"]
            if "node:" in result["environment"]]


def npm_steps(command: str, package: dict) -> List[str]:
    """The commands a build or run command runs, with `npm test` / `npm run <name>` replaced by the script."""
    steps = []
    for part in command.split("&&"):
        words = part.split()
        if words[:2] in (["npm", "test"], ["npm", "run"]):
            steps.append(package["scripts"]["test" if words[1] == "test" else words[2]])
        else:
            steps.append(part.strip())
    return steps


def test_node_candidates_need_nothing_that_is_not_in_the_repository(clones):
    """SAMPLES.md: each repository was built in a fresh clone without network access, so npm could not
    install anything. syn_08 once recorded a successful `tsc` build that really fails there with
    'sh: 1: tsc: not found' (exit 127). A Node.js candidate may only run node itself."""
    builds = node_builds()
    assert {"syn_02", "syn_08"} <= {cid for cid, _result in builds}
    for cid, result in builds:
        package = json.loads(main_files(clones(cid, result["repo"]))["package.json"])
        assert not package.get("dependencies") and not package.get("devDependencies"), (cid, package)
        for command in (result["build_command"], result["run_command"]):
            for step in npm_steps(command, package) if command else []:
                assert step.split()[0] == "node", (cid, command, step)


def test_every_package_json_in_every_commit_parses():
    """npm refuses a package.json that is not strict JSON, and the generators assemble them from parts."""
    seen = 0
    for cid in IDS:
        for repo in make_candidate.load_spec(cid).repos:
            for index, tree in enumerate(make_candidate.trees(repo.commits), 1):
                for path in sorted(p for p in tree if p.rsplit("/", 1)[-1] == "package.json"):
                    json.loads(tree[path])
                    seen += 1
    assert seen >= 9      # at least every commit of syn_08


def test_npm_banners_match_the_package_json(clones):
    for cid, result in node_builds():
        package = json.loads(main_files(clones(cid, result["repo"]))["package.json"])
        banners = _NPM_BANNER.findall(build_texts(cid, result["repo"]))
        assert banners, cid
        for name, version, script, command in banners:
            assert (name, version) == (package["name"], package["version"]), cid
            assert command == package["scripts"][script], (cid, script)


def test_syn_08_runs_typescript_without_a_build_step(clones):
    result = meta("syn_08")["build_results"][0]
    files = main_files(clones("syn_08", "md-toc"))
    package = json.loads(files["package.json"])
    assert result["build_command"] == "npm test" and "tsc" not in files["package.json"]
    assert package["scripts"]["test"] == "node --experimental-strip-types --test test/*.test.ts"
    assert result["run_command"] == "node --experimental-strip-types src/cli.ts examples/sample.md"
    assert json.loads(files["tsconfig.json"])["compilerOptions"]["noEmit"] is True
    assert expected("syn_08")["repos"]["md-toc"]["third_party_dependencies"] == []
    # node 22.12 warns once in every process that strips types: each test file's process in the
    # build (shown as TAP comments), and the CLI in the run (its stderr comes after its stdout)
    test_files = [p for p in files if p.startswith("test/") and p.endswith(".test.ts")]
    log = text("syn_08", "build_results/md-toc/build.log")
    assert len(re.findall(r"^# \(node:\d+\) ExperimentalWarning: Type Stripping ", log, re.M)) == len(test_files) == 3
    run_output = text("syn_08", "build_results/md-toc/run_output.txt")
    warnings = _NODE_WARNING.findall(run_output)
    assert len(warnings) == 1 and run_output.endswith(warnings[0])


# ---------------------------------------------------------------------- the candidates' own test suites


def _node_version() -> Optional[Tuple[int, int]]:
    node = shutil.which("node")
    if not node:
        return None
    out = subprocess.run([node, "--version"], stdout=subprocess.PIPE).stdout.decode().strip().lstrip("v")
    major, minor = out.split(".")[:2]
    return int(major), int(minor)


@pytest.mark.parametrize("cid,repo", [("syn_01", "booknook"), ("syn_04", "csvclean"), ("syn_06", "tiffin-api")])
def test_python_candidates_really_pass_their_tests(cid, repo, clones):
    path = clones(cid, repo)
    commands = " ".join(r["build_command"] + " " + (r["run_command"] or "") for r in meta(cid)["build_results"])
    args = [sys.executable, "-m", "unittest", "discover", "-s", "tests"] + (["-t", "."] if "-t ." in commands else [])
    done = subprocess.run(args, cwd=path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    out = done.stdout.decode("utf-8", "replace")
    assert done.returncode == 0, out
    assert re.search(r"^Ran %d tests? in" % expected(cid)["repos"][repo]["tests_total"], out, re.M), out


@pytest.mark.skipif(_node_version() is None, reason="node is not installed")
def test_node_candidate_really_passes_its_tests(clones):
    path = clones("syn_02", "habit-grid")
    done = subprocess.run(["node", "--test"], cwd=path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    out = done.stdout.decode("utf-8", "replace")
    assert done.returncode == 0 and re.search(r"^# pass 12$", out, re.M), out


def _fresh_clone(cid: str, repo: str, base: Path) -> Path:
    path = base / repo
    subprocess.run(["git", "clone", "-q", str(folder(cid) / "repos" / (repo + ".bundle")), str(path)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path


def _offline_env() -> Dict[str, str]:
    env = dict(os.environ)
    env.update({"npm_config_offline": "true", "npm_config_update_notifier": "false", "npm_config_fund": "false",
                "npm_config_audit": "false"})
    return env


@pytest.mark.skipif(not shutil.which("npm") or (_node_version() or (0, 0)) < (22, 6),
                    reason="needs npm and node 22.6+ (type stripping)")
@pytest.mark.parametrize("cid,result", node_builds(),
                         ids=lambda value: value if isinstance(value, str) else value["repo"])
def test_node_candidates_really_build_and_run_offline(cid, result, tmp_path):
    """The recorded build and run commands, run in a fresh clone with npm offline, give the recorded exit
    codes and test counts (the recorded texts come from node 22.12, so durations and pids differ)."""
    path = _fresh_clone(cid, result["repo"], tmp_path)
    outputs = []
    for command, code in ((result["build_command"], result["build_exit_code"]),
                          (result["run_command"], result["run_exit_code"])):
        if command is None:
            break
        done = subprocess.run(["sh", "-c", command], cwd=str(path), env=_offline_env(), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=300)
        out = done.stdout.decode("utf-8", "replace")
        assert done.returncode == code, (command, out)
        outputs.append(out)
    assert build_output_counts("".join(outputs)) == build_output_counts(build_texts(cid, result["repo"]))


@pytest.mark.skipif((_node_version() or (0, 0)) < (22, 6), reason="needs node 22.6+ to run TypeScript directly")
def test_typescript_candidate_prints_the_recorded_run_output(tmp_path):
    result = meta("syn_08")["build_results"][0]
    path = _fresh_clone("syn_08", "md-toc", tmp_path)
    done = subprocess.run(["sh", "-c", result["run_command"]], cwd=str(path), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=300)
    assert done.returncode == result["run_exit_code"], done.stderr.decode("utf-8", "replace")
    recorded = text("syn_08", "build_results/md-toc/run_output.txt")
    warning = _NODE_WARNING.findall(recorded)[-1]       # the stderr of node 22.12, after the stdout
    assert done.stdout.decode("utf-8") == recorded[:-len(warning)]


@pytest.mark.skipif(not (shutil.which("make") and shutil.which("g++")), reason="make and g++ are not installed")
def test_cpp_candidate_really_fails_on_the_missing_header(clones):
    path = clones("syn_05", "bloomset")
    done = subprocess.run(["make"], cwd=path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    out = done.stdout.decode("utf-8", "replace")
    assert done.returncode == 2 and "hashing.hpp: No such file or directory" in out, out


@pytest.mark.skipif(not shutil.which("go"), reason="go is not installed")
def test_go_candidate_really_passes_its_tests(clones):
    env = dict(os.environ, GOTOOLCHAIN="local", GOFLAGS="-mod=mod")
    done = subprocess.run(["go", "test", "./..."], cwd=clones("syn_07", "sudoku-go"), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
    assert done.returncode == 0, done.stdout.decode("utf-8", "replace")


@pytest.mark.skipif(not (shutil.which("javac") and shutil.which("java")), reason="a JDK is not installed")
def test_java_candidate_really_passes_its_tests(clones):
    path = clones("syn_03", "library-desk")
    subprocess.run(["sh", "build.sh"], cwd=path, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    done = subprocess.run(["java", "-cp", "out", "librarydesk.TestRunner"], cwd=path, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=300)
    total = expected("syn_03")["repos"]["library-desk"]["tests_total"]
    out = done.stdout.decode("utf-8", "replace")
    assert done.returncode == 0 and "Tests: %d run, %d passed, 0 failed" % (total, total) in out, out
