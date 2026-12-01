"""Tests for the dev tools: tools/summarize_runs.py on tiny fake run folders, and tools/run_all.sh basics."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SUMMARIZE = ROOT / "tools" / "summarize_runs.py"
RUN_ALL = ROOT / "tools" / "run_all.sh"
EXAMPLE_CLASS = "starter-kit/examples/docker/copilot.py:MinimalCopilot"


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def call(method, result, seconds=0.01, params=None):
    return {"method": method, "params": params or {}, "result": result, "error": None, "seconds": seconds}


def make_run(folder: Path, problems=(), slow=None, violation=None, turns=3, verdict="Inconclusive"):
    """A run folder with the files the harness writes, for a scripted interview of `turns` turns."""
    calls = [call("start", {"summary": "s", "projects": [], "plan": []}, 1.5)]
    for turn in range(1, turns + 1):
        calls.append(call("suggest", {"question": "Question %d?" % turn, "reason": "r"}))
        calls.append(call("asked", {}, params={"question": "Question %d?" % turn}))
        calls.append(call("record", {"assessment": "a", "follow_up": None}, params={"candidate_answer": "x"}))
    calls.append(call("suggest", {"question": None, "reason": "enough evidence"}))
    calls.append(call("report", {"verdict": verdict}))
    methods = {
        "start": {"count": 1, "mean_seconds": 1.5, "max_seconds": 1.5},
        "suggest": {"count": turns + 1, "mean_seconds": 0.01, "max_seconds": 0.01},
        "record": {"count": turns, "mean_seconds": 0.02, "max_seconds": 0.02},
    }
    if slow:
        methods[slow[0]]["max_seconds"] = slow[1]
    violations = [violation] if violation else []
    code = 2 if violations else 1 if problems else 0
    write_json(folder / "transcript.json", {"candidate": folder.name, "mode": "class", "interview_mode": "ai_only",
                                            "lenient": True, "failure": None, "calls": calls, "run_warnings": []})
    write_json(folder / "latency.json", {"start_seconds": 1.5, "methods": methods, "violations": violations,
                                         "limits": {"start_seconds": 600, "other_seconds": 20}})
    write_json(folder / "validation.json", {"valid": not problems, "exit_code": code, "problems": list(problems),
                                            "warnings": [{"where": "start#1 $", "message": "no repository evidence"}]})
    write_json(folder / "brief.json", {"summary": "s", "projects": [], "plan": []})
    write_json(folder / "report.json", {"verdict": verdict})


def summarize(out: Path):
    proc = subprocess.run([sys.executable, str(SUMMARIZE), str(out)], capture_output=True, text=True, timeout=120)
    return proc, json.loads((out / "summary.json").read_text(encoding="utf-8"))


def flags_of(summary, where):
    return sorted(item["kind"] for item in summary["flags"] if item["where"] == where)


def flagged_rows(stdout):
    """Names of the table rows that carry the flag marker."""
    table = stdout.split("== Repro")[0]
    return sorted(line.split()[1] for line in table.splitlines() if line.startswith("!!"))


def test_clean_run_passes(tmp_path):
    make_run(tmp_path / "cand_a-copilot", turns=4, verdict="Author")
    proc, summary = summarize(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert summary["exit_code"] == 0 and summary["flags"] == []
    run = summary["runs"][0]
    assert (run["turns"], run["verdict"], run["null_questions"]) == (4, "Author", 1)
    assert (run["max_other_method"], run["start_seconds"]) == ("record", 1.5)
    assert "!!" not in proc.stdout and "RESULT: OK" in proc.stdout


def test_problem_and_slow_method_are_flagged(tmp_path):
    make_run(tmp_path / "cand_a-copilot")
    problem = {"where": "report#1 $.verdict", "kind": "format", "message": "verdict must be one of the three words"}
    make_run(tmp_path / "cand_b-ai_only", problems=[problem], slow=("record", 15.0))
    proc, summary = summarize(tmp_path)
    assert proc.returncode == 1 and summary["exit_code"] == 1
    assert flags_of(summary, "cand_b-ai_only") == ["PROBLEM", "SLOW"]
    assert flags_of(summary, "cand_a-copilot") == []
    assert flagged_rows(proc.stdout) == ["cand_b-ai_only"]
    assert "verdict must be one of the three words" in proc.stdout      # the first problem messages
    assert re.search(r"!!.*cand_b-ai_only.*SLOW.*record took 15\.00 s", proc.stdout)
    slow_row = [row for row in summary["runs"] if row["name"] == "cand_b-ai_only"][0]
    assert (slow_row["max_other_seconds"], slow_row["max_other_method"]) == (15.0, "record")


def test_slow_method_alone_is_flagged_but_passes_and_violation_fails(tmp_path):
    make_run(tmp_path / "slow-copilot", slow=("start", 400.0))
    proc, summary = summarize(tmp_path)
    assert proc.returncode == 0 and flags_of(summary, "slow-copilot") == ["SLOW"]
    assert flagged_rows(proc.stdout) == ["slow-copilot"]
    make_run(tmp_path / "late-ai_only", slow=("record", 21.0),
             violation={"method": "record", "call": 2, "seconds": 21.0, "limit_seconds": 20})
    proc, summary = summarize(tmp_path)
    assert proc.returncode == 2 and flags_of(summary, "late-ai_only") == ["LIMIT", "SLOW"]


def make_ranking(folder: Path, order):
    write_json(folder / "ranking.json", {"ranking": [{"candidate": cid, "reason": "r"} for cid in order]})
    write_json(folder / "validation.json", {"valid": True, "exit_code": 0, "problems": [], "warnings": []})
    write_json(folder / "transcript.json", {"mode": "class", "failure": None, "run_warnings": [],
                                            "calls": [call("rank", {}, 0.5)]})


def test_repro_difference_and_unstable_ranking_fail(tmp_path):
    make_run(tmp_path / "cand_a-copilot")
    make_run(tmp_path / "repro-cand_a" / "run1")
    make_run(tmp_path / "repro-cand_a" / "run2")
    write_json(tmp_path / "repro-cand_a" / "repro.json", {"identical": True, "exit_code": 0, "differences": []})
    make_ranking(tmp_path / "ranking-a", ["cand_a", "cand_b"])
    make_ranking(tmp_path / "ranking-b", ["cand_a", "cand_b"])
    proc, summary = summarize(tmp_path)
    assert proc.returncode == 0, proc.stdout
    assert summary["ranking"]["status"] == "stable" and summary["ranking"]["order"] == ["cand_a", "cand_b"]
    assert summary["repro"]["candidates"][0]["identical"] is True
    assert summary["repro"]["candidates"][0]["other_process"] is True     # cand_a-copilot against run1

    write_json(tmp_path / "repro-cand_a" / "repro.json", {"identical": False, "exit_code": 1, "differences": [
        {"where": "suggest#2", "message": "The reply of run 1 is not the same as the reply of run 2."}]})
    make_ranking(tmp_path / "ranking-b", ["cand_b", "cand_a"])
    proc, summary = summarize(tmp_path)
    assert proc.returncode == 1
    assert flags_of(summary, "repro-cand_a") == ["REPRO"] and flags_of(summary, "ranking") == ["RANKING"]
    assert summary["ranking"]["status"] == "unstable"
    assert "suggest#2" in proc.stdout and "stable: NO" in proc.stdout


@pytest.mark.parametrize("file_name, field, code, prefix", [
    ("latency.json", "start_seconds", 1, "missing or unusable"),
    ("validation.json", "problems", 2, "missing or unusable"),
    ("transcript.json", "turns", 2, "missing or unusable"),
    ("report.json", "verdict", 2, "no failure is recorded, but missing or unusable"),
])
def test_run_file_that_is_not_an_object_counts_as_missing(tmp_path, file_name, field, code, prefix):
    # latency.json holding [] used to hide this missed limit: no flag, RESULT: OK, exit code 0
    folder = tmp_path / "cand_a-copilot"
    make_run(folder, violation={"method": "record", "call": 2, "seconds": 25.0, "limit_seconds": 20})
    validation = json.loads((folder / "validation.json").read_text(encoding="utf-8"))
    write_json(folder / "validation.json", dict(validation, exit_code=0))
    (folder / file_name).write_text("[]", encoding="utf-8")
    proc, summary = summarize(tmp_path)
    assert proc.returncode == code and "RESULT: NOT OK" in proc.stdout, proc.stdout
    assert [item["text"] for item in summary["flags"] if item["kind"] == "MISSING"] == [
        "%s: %s (not a JSON object but an array)" % (prefix, file_name)]
    assert summary["runs"][0][field] is None              # shown as "-", not read from an empty object


def test_repro_and_ranking_files_that_are_not_objects_count_as_missing(tmp_path):
    make_run(tmp_path / "cand_a-copilot")
    for sub in ("run1", "run2"):
        make_run(tmp_path / "repro-cand_a" / sub)
    (tmp_path / "repro-cand_a" / "repro.json").write_text('"identical"', encoding="utf-8")
    make_ranking(tmp_path / "ranking-a", ["cand_a", "cand_b"])
    make_ranking(tmp_path / "ranking-b", ["cand_a", "cand_b"])
    (tmp_path / "ranking-a" / "validation.json").write_text("[]", encoding="utf-8")
    (tmp_path / "ranking-b" / "transcript.json").write_text("null", encoding="utf-8")
    proc, summary = summarize(tmp_path)
    assert proc.returncode == 1, proc.stdout
    assert sorted((item["where"], item["text"]) for item in summary["flags"]) == [
        ("ranking-a", "missing or unusable: validation.json (not a JSON object but an array)"),
        ("ranking-b", "missing or unusable: transcript.json (not a JSON object but null)"),
        ("repro-cand_a", "repro.json not a JSON object but a string (exit code -)"),
    ]


# ----------------------------------------------------------------------------------- run_all.sh

needs_bash = pytest.mark.skipif(shutil.which("bash") is None or sys.platform == "win32",
                                reason="run_all.sh runs in bash inside WSL")


def run_all(*args):
    env = {"PATH": "/usr/bin:/bin", "PYTHON": sys.executable}
    return subprocess.run(["bash", str(RUN_ALL)] + list(args), capture_output=True, text=True, timeout=120,
                          cwd=str(ROOT), env=env)


def test_default_script_is_a_valid_ten_turn_script(tmp_path):
    from harness.script import load_script

    data = RUN_ALL.read_bytes()                  # bytes: read_text would turn CRLF into LF
    assert b"\r" not in data, "run_all.sh must have LF line endings"
    body = data.decode("utf-8").split("<<'JSON'\n", 1)[1].split("\nJSON\n", 1)[0]
    (tmp_path / "script.json").write_text(body, encoding="utf-8")
    script = load_script(str(tmp_path / "script.json"))
    answers = [turn["answer"] for turn in script["turns"]]
    assert len(answers) == 10 and len(set(answers)) == 10
    assert all(turn["question"] is None for turn in script["turns"])


@needs_bash
def test_run_all_checks_its_options_before_deleting_anything(tmp_path):
    assert subprocess.run(["bash", "-n", str(RUN_ALL)]).returncode == 0
    help_run = run_all("--help")
    assert help_run.returncode == 0 and "--skip-rank" in help_run.stdout
    assert run_all("--no-such-option").returncode == 3
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "notes.txt").write_text("not a run", encoding="utf-8")
    refused = run_all("--class", EXAMPLE_CLASS, "--candidates", "candidate_01", "--skip-repro", "--skip-rank",
                      "--out", str(keep))
    assert refused.returncode == 3 and "not inside runs/" in refused.stderr
    assert (keep / "notes.txt").is_file()
    assert run_all("--class", EXAMPLE_CLASS, "--candidates", "no_such_candidate", "--out", str(keep)).returncode == 3
    assert run_all("--class", EXAMPLE_CLASS, "--modes", "interview", "--out", str(keep)).returncode == 3


@needs_bash
def test_run_all_keeps_candidate_paths_with_spaces_whole(tmp_path):
    keep = tmp_path / "keep"                # every call stops at the --out refusal, which comes after
    keep.mkdir()                            # the candidates are resolved, so nothing is run
    (keep / "notes.txt").write_text("not a run", encoding="utf-8")
    spaced = tmp_path / "with space" / "cand_x"
    spaced.mkdir(parents=True)
    (spaced / "candidate.json").write_text("{}", encoding="utf-8")
    common = ("--class", EXAMPLE_CLASS, "--out", str(keep))
    assert "--candidate ID|DIR" in run_all("--help").stdout

    whole = run_all(*common, "--candidate", str(spaced), "--candidates", str(spaced))
    assert whole.returncode == 3 and "not inside runs/" in whole.stderr, whole.stderr
    assert "candidate cand_x is listed twice; using %s\n" % spaced.resolve() in whole.stderr

    split = run_all(*common, "--candidates", "%s %s" % (spaced, spaced))
    assert split.returncode == 3 and "no candidate folder named" in split.stderr
    assert "give a folder whose path has spaces with --candidate DIR" in split.stderr
    typo = run_all(*common, "--candidates", "candidate_01 no_such_id")          # no path: no hint
    assert typo.returncode == 3 and "no candidate folder named no_such_id" in typo.stderr
    assert "--candidate DIR" not in typo.stderr

    lines = run_all(*common, "--candidates", "candidate_01\ncandidate_01")     # every line is read
    assert lines.returncode == 3 and "candidate candidate_01 is listed twice" in lines.stderr
    assert run_all(*common, "--candidate", "").returncode == 3
