#!/usr/bin/env python3
"""Summarize the output folder of tools/run_all.sh.

    python3 tools/summarize_runs.py runs/all

Reads only files on disk: in every run folder the harness files validation.json, latency.json,
report.json, transcript.json and brief.json; in every repro folder repro.json, run1/ and run2/;
the ranking folders ranking-a/ and ranking-b/; and status.tsv and logs/ that run_all.sh writes
(both optional). It prints

  * a fixed-width table with one row per run: exit code, problems, warnings, start seconds, the
    slowest call of any other method, turns, report verdict, suggestions with a null question;
  * per candidate, whether the two repro runs are identical and whether the copilot run, which
    ran in another process, gives the same replies;
  * whether the two rank calls gave the same ranking, and the ranking order;
  * the first problem and warning messages of every run, and where a crash happened;
  * every flag, marked "!!", and one RESULT line,

and writes the same data to summary.json in that folder. Rows and flags come in a fixed order.

Flags: a method above half of its time limit (start and rank 600 s, the others 20 s), a problem,
a failed run, a missed time limit, missing or unusable outputs (a file that parses but is not a
JSON object counts as missing), a repro difference, an unstable or missing ranking.
Exit code: 0 when nothing but slow methods is flagged (harness warnings never count);
2 when a run failed or missed a time limit; 1 for every other flag; 3 for bad usage.

Standard library only, Python 3.9 or later.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SLOW_FRACTION = 0.5                 # flag a method that used more than half of its time limit
START_LIMIT = 600.0                 # harness limits, used when latency.json does not state them
RANK_LIMIT = 600.0
OTHER_LIMIT = 20.0
COMPARED_METHODS = ("start", "suggest", "record", "notes", "report")   # what `harness repro` compares
MESSAGES_PER_RUN = 3
MESSAGE_WIDTH = 600
SUPPORT_DIRS = ("logs", "scripts")
RUN_FILES = ("validation.json", "latency.json", "transcript.json", "report.json", "brief.json")
REQUIRED_FILES = ("transcript.json", "validation.json", "latency.json")   # written by every run past start
RANKING_DIRS = ("ranking-a", "ranking-b")
LOG_BOILERPLATE = ("Files saved in:", "Exit code:", "The harness checks formats", "=== ", "##### ")
MARK = "!!"

# The exit code each kind of flag forces. SLOW is shown but does not fail the check.
SEVERITY = {
    "FAILED": 2, "LIMIT": 2,
    "PROBLEM": 1, "MISSING": 1, "EXIT": 1, "REPRO": 1, "RANKING": 1,
    "SLOW": 0,
}

Messages = List[List[str]]


# ------------------------------------------------------------------------------------ small helpers


def one_line(text: Any, width: int = MESSAGE_WIDTH) -> str:
    out = " ".join(str(text).split())
    return out if len(out) <= width else out[: max(0, width - 3)].rstrip() + "..."


def as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def integer(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def show(value: Any) -> str:
    return "-" if value is None else str(value)


def secs(value: Optional[float], digits: int = 2) -> str:
    return "-" if value is None else "%.*f" % (digits, value)


def yes_no(value: Optional[bool]) -> str:
    return "-" if value is None else ("yes" if value else "NO")


def plural(count: int, word: str) -> str:
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def limit_text(value: float) -> str:
    return ("%d" % value) if value == int(value) else ("%g" % value)


def canonical(value: Any) -> str:
    """JSON with sorted keys: key order inside objects does not matter, list order does."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def read_json(path: Path) -> Tuple[Any, Optional[str]]:
    """(value, None), or (None, "missing"), or (None, "unreadable: ...")."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle), None
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError, RecursionError) as exc:
        return None, "unreadable: %s" % one_line(exc, 160)


def json_kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "a string"
    return "an array" if isinstance(value, list) else "an object"


def read_object(path: Path) -> Tuple[Dict[str, Any], Optional[str]]:
    """For a file that must hold a JSON object: (object, None), or ({}, why it cannot be used).

    A file that parses but holds something else, such as [] or null, is unusable like a missing
    one, so it is flagged instead of being read as an empty object that hides its contents."""
    value, error = read_json(path)
    if error is None and not isinstance(value, dict):
        error = "not a JSON object but %s" % json_kind(value)
    return as_dict(value), error


def add_flag(flags: List[Dict[str, Any]], where: str, kind: str, text: str,
             severity: Optional[int] = None) -> None:
    flags.append({
        "where": where,
        "kind": kind,
        "text": one_line(text),
        "severity": SEVERITY[kind] if severity is None else severity,
    })


def code_severity(code: Optional[int]) -> int:
    """Harness exit code 2 is a failure or a missed limit; 130 an interruption; the rest is 1."""
    return 2 if code in (2, 130) else 1


def problem_text(problem: Any) -> str:
    data = as_dict(problem)
    if not data:
        return one_line(problem)
    kind = data.get("kind")
    return one_line("%s%s: %s" % ("[%s] " % kind if kind else "", data.get("where", "?"), data.get("message", "")))


def warning_text(warning: Any) -> str:
    data = as_dict(warning)
    if not data:
        return one_line(warning)
    return one_line("%s: %s" % (data.get("where", "?"), data.get("message", "")))


def failure_text(failure: Any) -> str:
    data = as_dict(failure)
    if not data:
        return one_line(failure)
    method = data.get("method")
    return one_line("%s failure%s: %s" % (data.get("kind") or "unknown", " in %s" % method if method else "",
                                          data.get("message") or ""))


def add_messages(messages: Messages, label: str, items: List[Any], render: Callable[[Any], str]) -> None:
    for item in items[:MESSAGES_PER_RUN]:
        messages.append([label, render(item)])
    if len(items) > MESSAGES_PER_RUN:
        messages.append([label, "... and %d more in validation.json" % (len(items) - MESSAGES_PER_RUN)])


def log_hint(log: Optional[Path]) -> List[str]:
    """Where the last Python traceback in a harness log ended, else its error lines."""
    if log is None:
        return []
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    starts = [i for i, line in enumerate(lines) if line.startswith("Traceback (most recent call last):")]
    if starts:
        block: List[str] = []
        for line in lines[starts[-1] + 1:]:
            block.append(line)
            if line.strip() and not line[:1].isspace():     # the exception line ends the traceback
                break
        hint = []
        frames = [i for i, line in enumerate(block) if line.lstrip().startswith('File "')]
        if frames:
            last = frames[-1]
            hint.append(block[last].strip())
            following = block[last + 1] if last + 1 < len(block) else ""
            if following[:1].isspace() and not following.lstrip().startswith(('File "', "^", "~")):
                hint.append(following.strip())
        if block and block[-1].strip() and not block[-1][:1].isspace():
            hint.append(block[-1].strip())
        return [one_line(item, 300) for item in hint]
    for index, line in enumerate(lines):            # a harness usage error and its indented reasons
        if line.startswith("harness:"):
            hint = [one_line(line)]
            for following in lines[index + 1:index + 1 + MESSAGES_PER_RUN]:
                if not following.strip() or not following[:1].isspace():
                    break
                hint.append(one_line(following.strip(), 300))
            return hint
    useful = [line for line in lines if line.strip() and not line.startswith(LOG_BOILERPLATE)]
    return [one_line(item, 300) for item in useful[-2:]]


# ------------------------------------------------------------------------------------- status.tsv


def read_status(out: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """status.tsv of run_all.sh, one step per line: kind, name, exit code ("-": not run), seconds, detail.

    Kind "skip" records a step that was left out on purpose (name "repro" or "ranking")."""
    steps: Dict[str, Dict[str, Any]] = {}
    skips: Dict[str, str] = {}
    try:
        lines = (out / "status.tsv").read_text(encoding="utf-8").splitlines()
    except OSError:
        return steps, skips
    for line in lines:
        kind, name, code, seconds, detail = [part.strip() for part in (line.split("\t") + [""] * 5)[:5]]
        if not kind or not name:
            continue
        if kind == "skip":
            skips[name] = detail
            continue
        try:
            exit_code: Optional[int] = int(code)
        except ValueError:
            exit_code = None
        try:
            took: Optional[float] = float(seconds)
        except ValueError:
            took = None
        steps[name] = {"kind": kind, "exit_code": exit_code, "seconds": took, "detail": detail}
    return steps, skips


# --------------------------------------------------------------------------------- one run folder


def is_null_suggestion(call: Dict[str, Any]) -> bool:
    result = call.get("result")
    return (call.get("method") == "suggest" and call.get("error") is None and isinstance(result, dict)
            and "question" in result and result["question"] is None)


def brief_stats(brief: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(brief, dict):
        return None
    projects = [project for project in as_list(brief.get("projects")) if isinstance(project, dict)]
    claims: Dict[str, int] = {}
    statements = 0
    for project in projects:
        for claim in as_list(project.get("claims")):
            status = str(as_dict(claim).get("status"))
            claims[status] = claims.get(status, 0) + 1
        statements += len(as_list(project.get("statements")))
    return {"projects": len(projects), "claims": dict(sorted(claims.items())), "statements": statements,
            "plan": len(as_list(brief.get("plan")))}


def analyze_run(folder: Path, name: str, step: Optional[Dict[str, Any]] = None,
                log: Optional[Path] = None) -> Dict[str, Any]:
    """Everything the table, the flags and summary.json need about one interview run folder."""
    run: Dict[str, Any] = {
        "name": name,
        "exit_code": step["exit_code"] if step else None,
        "problems": None,
        "warnings": None,
        "start_seconds": None,
        "max_other_seconds": None,
        "max_other_method": None,
        "turns": None,
        "verdict": None,
        "null_questions": None,
        "failure": None,
        "violations": [],
        "slow": [],
        "brief": None,
        "messages": [],
        "flags": [],
    }
    flags: List[Dict[str, Any]] = run["flags"]
    messages: Messages = run["messages"]
    code = run["exit_code"]

    if not folder.is_dir():
        if step is not None and code is None and step.get("detail"):
            reason = step["detail"]
        elif code == 3:
            reason = "exit code 3: bad usage or bad input files, nothing was run"
        else:
            reason = "exit code %s" % show(code)
        add_flag(flags, name, "MISSING", "no run folder (%s)" % reason,
                 severity=code_severity(code) if code not in (None, 0) else 1)
        messages.extend(["log", line] for line in log_hint(log))
        return run

    # A file that is not a JSON object counts as missing: an empty latency.json must not hide a
    # missed time limit, nor an empty validation.json the problems.
    files = {file_name: read_object(folder / file_name) for file_name in RUN_FILES}
    validation = files["validation.json"][0]
    latency = files["latency.json"][0]
    transcript = files["transcript.json"][0]
    missing = ["%s (%s)" % (file_name, files[file_name][1]) for file_name in REQUIRED_FILES
               if files[file_name][1] is not None]

    # validation.json: exit code, problems and warnings
    if code is None:
        code = run["exit_code"] = integer(validation.get("exit_code"))
    problems = as_list(validation.get("problems"))
    warnings = as_list(validation.get("warnings"))
    if files["validation.json"][1] is None:
        run["problems"], run["warnings"] = len(problems), len(warnings)

    # transcript.json: turns, null suggestions and the failure, if any
    failure = None
    if files["transcript.json"][1] is None:
        calls = [call for call in as_list(transcript.get("calls")) if isinstance(call, dict)]
        run["turns"] = sum(1 for call in calls if call.get("method") == "asked")
        run["null_questions"] = sum(1 for call in calls if is_null_suggestion(call))
        failure = transcript.get("failure")
        if failure is not None:
            run["failure"] = failure_text(failure)

    # latency.json: start time, the slowest other method, slow methods, missed limits
    limits = as_dict(latency.get("limits"))
    start_limit = number(limits.get("start_seconds")) or START_LIMIT
    other_limit = number(limits.get("other_seconds")) or OTHER_LIMIT
    run["start_seconds"] = number(latency.get("start_seconds"))
    methods = as_dict(latency.get("methods"))
    others = []
    for method in sorted(methods):
        seconds = number(as_dict(methods[method]).get("max_seconds"))
        if seconds is None:
            continue
        limit = start_limit if method == "start" else RANK_LIMIT if method == "rank" else other_limit
        if seconds > SLOW_FRACTION * limit:
            run["slow"].append({"method": method, "seconds": seconds, "limit_seconds": limit})
        if method != "start":
            others.append((-seconds, method))
    if others:
        slowest = min(others)                   # largest time first, ties broken by method name
        run["max_other_seconds"], run["max_other_method"] = -slowest[0], slowest[1]
    for violation in as_list(latency.get("violations")):
        data = as_dict(violation)
        run["violations"].append({
            "method": data.get("method"), "call": data.get("call"),
            "seconds": number(data.get("seconds")), "limit_seconds": number(data.get("limit_seconds")),
        })

    report, report_error = files["report.json"]
    if report_error is None:
        verdict = report.get("verdict")
        run["verdict"] = verdict if isinstance(verdict, str) else one_line(json.dumps(verdict), 20)
    if files["brief.json"][1] is None:
        run["brief"] = brief_stats(files["brief.json"][0])

    # flags, most severe first
    if failure is not None and not (as_dict(failure).get("kind") == "limit" and run["violations"]):
        add_flag(flags, name, "FAILED", run["failure"])
    for item in run["violations"]:
        add_flag(flags, name, "LIMIT", "%s call %s took %s s, the limit is %s s" % (
            show(item["method"]), show(item["call"]), secs(item["seconds"]),
            limit_text(item["limit_seconds"]) if item["limit_seconds"] is not None else "?"))
    if run["problems"]:
        add_flag(flags, name, "PROBLEM", "%s in the replies" % plural(run["problems"], "problem"))
    if missing:
        add_flag(flags, name, "MISSING", "missing or unusable: %s" % ", ".join(missing))
    elif failure is None:
        absent = ["%s (%s)" % (file_name, files[file_name][1]) for file_name in ("brief.json", "report.json")
                  if files[file_name][1] is not None]
        if absent:
            add_flag(flags, name, "MISSING", "no failure is recorded, but missing or unusable: %s" % ", ".join(absent))
    if code not in (None, 0) and not any(item["severity"] > 0 for item in flags):
        add_flag(flags, name, "EXIT", "exit code %d" % code, severity=code_severity(code))
    for item in run["slow"]:
        add_flag(flags, name, "SLOW", "%s took %s s, more than %d%% of its %s s limit" % (
            item["method"], secs(item["seconds"]), round(SLOW_FRACTION * 100), limit_text(item["limit_seconds"])))

    # messages: the failure and its crash site, then the first problems and warnings
    if run["failure"]:
        messages.append(["failed", run["failure"]])
    if run["failure"] or missing or (code not in (None, 0) and not problems and not run["violations"]):
        messages.extend(["log", line] for line in log_hint(log))
    add_messages(messages, "problem", problems, problem_text)
    add_messages(messages, "warning", warnings, warning_text)
    return run


# ----------------------------------------------------------------------------------- repro folders


def compared_replies(folder: Path) -> Optional[List[Tuple[str, str]]]:
    transcript, error = read_object(folder / "transcript.json")
    if error is not None:
        return None
    counts: Dict[str, int] = {}
    replies = []
    for call in as_list(transcript.get("calls")):
        if not isinstance(call, dict):
            continue
        method = str(call.get("method"))
        counts[method] = counts.get(method, 0) + 1
        if method in COMPARED_METHODS:
            replies.append(("%s#%d" % (method, counts[method]),
                            canonical([call.get("result"), call.get("error") is None])))
    return replies


def compare_runs(first: Path, second: Path) -> Optional[List[str]]:
    """Differences between the replies of two runs, compared like `harness repro`; None if unreadable."""
    one, two = compared_replies(first), compared_replies(second)
    if one is None or two is None:
        return None
    differences = []
    for (label_one, reply_one), (label_two, reply_two) in zip(one, two):
        if label_one != label_two:
            differences.append("%s: the other run made the call %s here" % (label_one, label_two))
            break
        if reply_one != reply_two:
            differences.append("%s: the replies differ" % label_one)
    if len(one) != len(two):
        differences.append("calls: %d compared replies against %d" % (len(one), len(two)))
    return differences


def analyze_repro(out: Path, name: str, step: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    folder = out / name
    candidate = name[len("repro-"):]
    entry: Dict[str, Any] = {
        "name": name,
        "candidate": candidate,
        "exit_code": step["exit_code"] if step else None,
        "identical": None,
        "differences": [],
        "other_process": None,
        "other_process_differences": [],
        "run_exit_codes": [None, None],
        "messages": [],
        "flags": [],
    }
    flags: List[Dict[str, Any]] = entry["flags"]
    messages: Messages = entry["messages"]
    log = out / "logs" / (name + ".log")
    if not folder.is_dir():
        code = entry["exit_code"]
        add_flag(flags, name, "MISSING", "no repro folder (exit code %s)" % show(code),
                 severity=code_severity(code) if code not in (None, 0) else 1)
        messages.extend(["log", line] for line in log_hint(log))
        return entry

    want_log = False
    repro, error = read_object(folder / "repro.json")
    if error is None:
        entry["identical"] = repro.get("identical") is True
        if entry["exit_code"] is None:
            entry["exit_code"] = integer(repro.get("exit_code"))
        entry["differences"] = [
            one_line("%s: %s" % (as_dict(item).get("where", "?"), as_dict(item).get("message", "")))
            for item in as_list(repro.get("differences"))
        ]
    else:
        want_log = True
        add_flag(flags, name, "MISSING", "repro.json %s (exit code %s)" % (error, show(entry["exit_code"])))
    if entry["identical"] is False:
        first = entry["differences"][0] if entry["differences"] else "no details"
        add_flag(flags, name, "REPRO", "the two runs differ (%s); first: %s" % (
            plural(len(entry["differences"]), "difference"), first))
    for difference in entry["differences"][:MESSAGES_PER_RUN]:
        messages.append(["differs", difference])

    # The copilot run of the same candidate used the same script in another process, so it also
    # catches order that depends on the hash seed of the process.
    main_run = out / ("%s-copilot" % candidate)
    if (main_run / "transcript.json").is_file() and (folder / "run1" / "transcript.json").is_file():
        differences = compare_runs(main_run, folder / "run1")
        if differences is not None:
            entry["other_process"] = not differences
            entry["other_process_differences"] = differences
            if differences:
                add_flag(flags, name, "REPRO", "%s (another process) differs from run1 (%s); first: %s" % (
                    main_run.name, plural(len(differences), "difference"), differences[0]))
            for difference in differences[:MESSAGES_PER_RUN]:
                messages.append(["other process", difference])

    # Problems inside run1 and run2 are usually the same as in the copilot run, so the messages of
    # the first failing repro run are enough.
    issues = []
    for index, sub in enumerate(("run1", "run2")):
        run = analyze_run(folder / sub, "%s/%s" % (name, sub))
        entry["run_exit_codes"][index] = run["exit_code"]
        failing = [item for item in run["flags"] if item["severity"] > 0]
        issues.extend((sub, item) for item in failing)
        if failing and len(issues) == len(failing):
            if run["failure"]:
                want_log = True
                messages.append(["%s failed" % sub, run["failure"]])
            messages.extend(["%s problem" % sub, text] for label, text in run["messages"] if label == "problem")
    if issues:
        add_flag(flags, name, "REPRO", "inside the repro runs: " + "; ".join(
            "%s %s %s" % (sub, item["kind"], item["text"]) for sub, item in issues[:3]),
            severity=max(item["severity"] for _, item in issues))
    code = entry["exit_code"]
    if code not in (None, 0) and not any(item["severity"] > 0 for item in flags):
        want_log = True
        add_flag(flags, name, "EXIT", "repro exit code %d" % code, severity=code_severity(code))
    if want_log:
        messages.extend(["log", line] for line in log_hint(log))
    return entry


# ---------------------------------------------------------------------------------------- ranking


def ranking_order(ranking: Dict[str, Any]) -> List[str]:
    return [str(as_dict(item).get("candidate")) for item in as_list(ranking.get("ranking"))]


def analyze_ranking(out: Path, steps: Dict[str, Dict[str, Any]], skips: Dict[str, str]) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "status": "skipped",
        "skip_reason": None,
        "stable": None,
        "order": [],
        "reasons": [],
        "calls": [],
        "messages": [],
        "flags": [],
    }
    flags: List[Dict[str, Any]] = info["flags"]
    if not any((out / name).is_dir() or name in steps for name in RANKING_DIRS):
        info["skip_reason"] = skips.get("ranking") or "no ranking folders"
        return info

    replies: Dict[str, Dict[str, Any]] = {}
    for name in RANKING_DIRS:
        folder = out / name
        step = steps.get(name)
        call: Dict[str, Any] = {"name": name, "exit_code": step["exit_code"] if step else None,
                                "problems": None, "warnings": None, "seconds": None, "failure": None}
        info["calls"].append(call)
        messages: Messages = []
        log = out / "logs" / (name + ".log")
        code = call["exit_code"]
        if not folder.is_dir():
            detail = step.get("detail") if step and code is None else "exit code %s" % show(code)
            add_flag(flags, name, "MISSING", "no ranking folder (%s)" % detail,
                     severity=code_severity(code) if code not in (None, 0) else 1)
            if code is not None:
                messages.extend(["log", line] for line in log_hint(log))
            info["messages"].append([name, messages])
            continue
        validation, validation_error = read_object(folder / "validation.json")
        transcript, transcript_error = read_object(folder / "transcript.json")
        ranking, ranking_error = read_object(folder / "ranking.json")
        if code is None:
            code = call["exit_code"] = integer(validation.get("exit_code"))
        problems = as_list(validation.get("problems"))
        warnings = as_list(validation.get("warnings"))
        if validation_error is None:
            call["problems"], call["warnings"] = len(problems), len(warnings)
        failure = transcript.get("failure")
        for item in as_list(transcript.get("calls")):
            if isinstance(item, dict) and item.get("method") == "rank":
                call["seconds"] = number(item.get("seconds"))
                break
        if failure is not None:
            call["failure"] = failure_text(failure)
            messages.append(["failed", call["failure"]])
            messages.extend(["log", line] for line in log_hint(log))
            if as_dict(failure).get("kind") == "limit":
                add_flag(flags, name, "LIMIT", call["failure"])
            else:
                add_flag(flags, name, "FAILED", call["failure"])
        elif call["seconds"] is not None and call["seconds"] > RANK_LIMIT:
            add_flag(flags, name, "LIMIT", "rank took %s s, the limit is %s s" % (
                secs(call["seconds"]), limit_text(RANK_LIMIT)))
        if problems:
            add_flag(flags, name, "PROBLEM", "%s in the ranking" % plural(len(problems), "problem"))
        if ranking_error is None and isinstance(ranking.get("ranking"), list):
            replies[name] = ranking
        elif failure is None:
            add_flag(flags, name, "MISSING", "ranking.json %s" % (ranking_error or "has no ranking list"))
        missing = ["%s (%s)" % (file_name, error) for file_name, error in (("validation.json", validation_error),
                                                                         ("transcript.json", transcript_error))
                   if error]
        if missing:
            add_flag(flags, name, "MISSING", "missing or unusable: %s" % ", ".join(missing))
        if code not in (None, 0) and not any(item["severity"] > 0 and item["where"] == name for item in flags):
            add_flag(flags, name, "EXIT", "exit code %d" % code, severity=code_severity(code))
        if call["seconds"] is not None and call["seconds"] > SLOW_FRACTION * RANK_LIMIT:
            add_flag(flags, name, "SLOW", "rank took %s s, more than %d%% of its %s s limit" % (
                secs(call["seconds"]), round(SLOW_FRACTION * 100), limit_text(RANK_LIMIT)))
        add_messages(messages, "problem", problems, problem_text)
        add_messages(messages, "warning", warnings, warning_text)
        info["messages"].append([name, messages])

    first, second = replies.get(RANKING_DIRS[0]), replies.get(RANKING_DIRS[1])
    if first is not None and second is not None:
        info["stable"] = canonical(first) == canonical(second)
        info["status"] = "stable" if info["stable"] else "unstable"
        if not info["stable"]:
            order_one, order_two = ranking_order(first), ranking_order(second)
            what = "the order differs" if order_one != order_two else "the order is the same, the reasons differ"
            add_flag(flags, "ranking", "RANKING", "the two rank calls disagree: %s (a: %s; b: %s)" % (
                what, " > ".join(order_one), " > ".join(order_two)))
    else:
        info["status"] = "missing"
        add_flag(flags, "ranking", "RANKING", "stability not checked: %s has no usable ranking.json" % (
            " and ".join(name for name in RANKING_DIRS if name not in replies)))
    chosen = first if first is not None else second
    if chosen is not None:
        info["order"] = ranking_order(chosen)
        info["reasons"] = [{"candidate": str(as_dict(item).get("candidate")),
                            "reason": one_line(as_dict(item).get("reason", ""), 300)}
                           for item in as_list(chosen.get("ranking"))]
    return info


# ---------------------------------------------------------------------------------- whole folder


def is_run_dir(folder: Path) -> bool:
    return folder.is_dir() and (any((folder / name).is_file() for name in RUN_FILES) or (folder / "data").is_dir())


def run_order(name: str) -> Tuple[bool, str]:
    return name.startswith("rank-"), name           # interviews first, the ranking interviews last


def summarize(out: Path) -> Dict[str, Any]:
    steps, skips = read_status(out)
    names = set(steps)
    try:
        names.update(child.name for child in out.iterdir() if child.is_dir() and child.name not in SUPPORT_DIRS)
    except OSError:
        pass
    run_names, repro_names = [], []
    for name in sorted(names):
        step = steps.get(name)
        if name.startswith("repro-"):
            repro_names.append(name)
        elif name.startswith("ranking-"):
            continue
        elif (step is not None and step["kind"] == "run") or is_run_dir(out / name):
            run_names.append(name)

    runs = [analyze_run(out / name, name, steps.get(name), out / "logs" / (name + ".log"))
            for name in sorted(run_names, key=run_order)]
    repro = {
        "status": "done" if repro_names else "skipped",
        "skip_reason": None if repro_names else (skips.get("repro") or "no repro folders"),
        "candidates": [analyze_repro(out, name, steps.get(name)) for name in repro_names],
    }
    ranking = analyze_ranking(out, steps, skips)

    flags: List[Dict[str, Any]] = []
    for run in runs:
        flags.extend(run["flags"])
    for entry in repro["candidates"]:
        flags.extend(entry["flags"])
    flags.extend(ranking["flags"])
    if not runs and not repro["candidates"] and ranking["status"] == "skipped":
        add_flag(flags, out.name or str(out), "MISSING", "no runs found in this folder")

    counts = {
        "runs": len(runs),
        "problems": sum(run["problems"] or 0 for run in runs),
        "runs_with_problems": sum(1 for run in runs if run["problems"]),
        "failed_runs": sum(1 for run in runs if run["failure"]),
        "violations": sum(len(run["violations"]) for run in runs),
        "warnings": sum(run["warnings"] or 0 for run in runs),
        "repro_checks": len(repro["candidates"]),
        "repro_differences": sum(1 for entry in repro["candidates"]
                                 if entry["identical"] is False or entry["other_process"] is False),
        "slow": sum(1 for item in flags if item["kind"] == "SLOW"),
        "flags": len(flags),
    }
    exit_code = max([item["severity"] for item in flags] + [0])
    return {
        "runs": runs,
        "repro": repro,
        "ranking": ranking,
        "flags": flags,
        "counts": counts,
        "exit_code": exit_code,
        "result": "ok" if exit_code == 0 else "not ok",
    }


# ------------------------------------------------------------------------------------- rendering


def table(header: Optional[List[str]], rows: List[List[str]], align: str) -> List[str]:
    lines = ([header] if header else []) + rows
    widths = [max(len(line[i]) for line in lines) for i in range(len(align))]

    def cells(line: List[str]) -> str:
        return "  ".join(cell.rjust(widths[i]) if align[i] == "r" else cell.ljust(widths[i])
                         for i, cell in enumerate(line)).rstrip()

    return [cells(line) for line in lines]


def message_blocks(items: List[Tuple[str, Messages]]) -> List[str]:
    """One block per name; a block equal to an earlier one is printed as a reference to it."""
    lines: List[str] = []
    seen: Dict[str, str] = {}
    for title, messages in items:
        if not messages:
            continue
        key = canonical(messages)
        if key in seen:
            lines.append("%s: the same messages as %s" % (title, seen[key]))
            continue
        seen[key] = title
        width = max(len(label) for label, _ in messages)
        lines.append(title)
        lines.extend("  %s  %s" % (label.ljust(width), text) for label, text in messages)
    return lines


def flag_rows(flags: List[Dict[str, Any]]) -> List[List[str]]:
    """Flags with the same kind and text are shown once, with the number of other places."""
    groups: Dict[Tuple[str, str], List[str]] = {}
    for item in flags:
        groups.setdefault((item["kind"], item["text"]), []).append(item["where"])
    rows = []
    for (kind, text), places in groups.items():            # insertion order: the order of the flags
        where = places[0] if len(places) == 1 else "%s (+%d more)" % (places[0], len(places) - 1)
        rows.append([MARK, where, kind, text])
    return rows


def result_line(summary: Dict[str, Any]) -> str:
    counts, ranking = summary["counts"], summary["ranking"]
    parts = ["%d runs" % counts["runs"]]
    if counts["problems"]:
        parts.append("%s in %s" % (plural(counts["problems"], "problem"), plural(counts["runs_with_problems"], "run")))
    if counts["failed_runs"]:
        parts.append(plural(counts["failed_runs"], "failed run"))
    if counts["violations"]:
        parts.append(plural(counts["violations"], "missed time limit"))
    if counts["repro_checks"]:
        parts.append("%s of %d repro checks" % (plural(counts["repro_differences"], "difference"),
                                                counts["repro_checks"]))
    else:
        parts.append("repro skipped")
    parts.append("ranking %s" % ranking["status"])
    if counts["slow"]:
        parts.append(plural(counts["slow"], "slow method"))
    word = "OK" if summary["exit_code"] == 0 else "NOT OK"
    return "RESULT: %s (exit code %d): %s" % (word, summary["exit_code"], ", ".join(parts))


def render(summary: Dict[str, Any], written: str) -> str:
    lines: List[str] = []
    runs = summary["runs"]
    lines.append("== Runs (%d) ==" % len(runs))
    if runs:
        header = ["", "RUN", "EXIT", "PROB", "WARN", "START_S", "MAX_S", "METHOD", "TURNS", "VERDICT", "NULL_Q"]
        rows = [[MARK if run["flags"] else "", run["name"], show(run["exit_code"]), show(run["problems"]),
                 show(run["warnings"]), secs(run["start_seconds"]), secs(run["max_other_seconds"], 3),
                 show(run["max_other_method"]), show(run["turns"]), show(run["verdict"]),
                 show(run["null_questions"])] for run in runs]
        lines.extend(table(header, rows, "llrrrrrlrlr"))
        lines.append("MAX_S, METHOD: the slowest call of any method but start. "
                     "NULL_Q: suggestions with a null question.")
    else:
        lines.append("(no runs)")

    repro = summary["repro"]
    lines.append("")
    if repro["status"] == "skipped":
        lines.append("== Repro: skipped (%s) ==" % repro["skip_reason"])
    else:
        lines.append("== Repro: the same copilot script twice (%d) ==" % len(repro["candidates"]))
        rows = [[MARK if entry["flags"] else "", entry["candidate"], yes_no(entry["identical"]),
                 yes_no(entry["other_process"]), show(entry["exit_code"]), show(entry["run_exit_codes"][0]),
                 show(entry["run_exit_codes"][1])] for entry in repro["candidates"]]
        lines.extend(table(["", "CANDIDATE", "IDENTICAL", "OTHER_PROCESS", "EXIT", "RUN1", "RUN2"], rows,
                           "lllllrr"))
        lines.append("IDENTICAL: harness repro, two runs in one process. "
                     "OTHER_PROCESS: the <candidate>-copilot run, made in another process, against run1.")

    ranking = summary["ranking"]
    lines.append("")
    if ranking["status"] == "skipped":
        lines.append("== Ranking: skipped (%s) ==" % ranking["skip_reason"])
    else:
        lines.append("== Ranking: rank called twice on the same reports ==")
        calls = "; ".join("%s exit %s, %s s" % (call["name"], show(call["exit_code"]), secs(call["seconds"]))
                          for call in ranking["calls"])
        stable = {"stable": "yes", "unstable": "NO", "missing": "not checked"}[ranking["status"]]
        lines.append("%sstable: %s (%s)" % (MARK + " " if ranking["flags"] else "", stable, calls))
        if ranking["order"]:
            lines.append("order: " + " > ".join(ranking["order"]))
            for position, item in enumerate(ranking["reasons"], 1):
                lines.append("  %d. %s: %s" % (position, item["candidate"], item["reason"]))

    lines.append("")
    lines.append("== Messages: the first %d problems and warnings of each run ==" % MESSAGES_PER_RUN)
    items = [(run["name"], run["messages"]) for run in runs]
    items += [(entry["name"], entry["messages"]) for entry in repro["candidates"]]
    items += [(name, messages) for name, messages in ranking["messages"]]
    lines.extend(message_blocks(items) or ["(none)"])

    flags = summary["flags"]
    rows = flag_rows(flags)
    lines.append("")
    lines.append("== Flags (%d%s) ==" % (len(flags), ", %d distinct" % len(rows) if len(rows) < len(flags) else ""))
    if flags:
        lines.extend(table(None, rows, "llll"))
    else:
        lines.append("(none)")
    lines.append("")
    lines.append(written)
    lines.append(result_line(summary))
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="summarize_runs.py",
        description="Summarize the output folder of tools/run_all.sh: a table of the runs, the repro and "
                    "ranking checks, flags, and summary.json. Exit code 0 only when nothing failing is flagged.",
    )
    parser.add_argument("out", metavar="OUT", help="the output folder of tools/run_all.sh, for example runs/all")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else 3
    out = Path(args.out)
    if not out.is_dir():
        print("summarize_runs: %s is not a folder" % args.out, file=sys.stderr)
        return 3
    summary = summarize(out)
    target = out / "summary.json"
    try:
        target.write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                          encoding="utf-8")
        written = "Written: %s" % target
    except OSError as exc:
        written = "summary.json could not be written: %s" % one_line(exc, 200)
    try:
        sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    print(render(summary, written))
    return summary["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
