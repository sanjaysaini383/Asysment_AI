"""Tests for the synthetic candidates in test_candidates/ and their generator (tools/make_candidate.py).

Every folder must be a valid harness candidate, carry an expected.json whose truth agrees with the
folder itself, and work with tests.fixtures.start_params. Regenerating a candidate must give the same
files. The known patterns each candidate was built to show (bulk import, team share, planted text,
missing header, ...) are checked against the generated data, and where the toolchain is installed the
candidates' own test suites are run for real.
"""
from __future__ import annotations

import calendar
import glob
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


def test_regenerating_syn_01_gives_identical_files(tmp_path):
    fresh = make_candidate.build_candidate(make_candidate.load_spec("syn_01"), tmp_path)
    committed = folder("syn_01")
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


@pytest.mark.skipif((_node_version() or (0, 0)) < (22, 6), reason="needs node 22.6+ to run TypeScript directly")
def test_typescript_candidate_really_passes_its_tests(clones):
    path = clones("syn_08", "md-toc")
    files = sorted(os.path.relpath(p, path) for p in glob.glob(os.path.join(path, "test", "*.test.ts")))
    done = subprocess.run(["node", "--experimental-strip-types", "--test"] + files, cwd=path,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    out = done.stdout.decode("utf-8", "replace")
    total = expected("syn_08")["repos"]["md-toc"]["tests_total"]
    assert done.returncode == 0 and re.search(r"^# pass %d$" % total, out, re.M), out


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
