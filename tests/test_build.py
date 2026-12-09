"""Tests for copilot.ingest.build: copied fields, test counts, error lines, missing files."""
from __future__ import annotations

import pytest

from copilot import evidence
from copilot.ingest.build import find_error_lines, find_missing_files, parse_build, summarize_tests
from tests.fixtures import read, sample_ids, start_params

# Hand-checked against every sample build log and run output:
# repo -> (tests_total, tests_passed, tests_failed, test_summary_line)
SAMPLE_BUILDS = {
    "tlawng-raft": (30, 30, 0, "# tests 30"),                  # node --test TAP summary in the run output
    "selfchat": (61, 61, 0, "Ran 61 tests in 0.051s"),         # unittest after the demo output
    "campus-eats": (52, 52, 0, "52 passed, 0 failed"),         # custom runner, generic summary
    "splitkar": (16, 16, 0, "all ledger checks ok"),           # 16 "ok  <check>" lines, no numeric summary
    "parcel-tracker": (68, 68, 0, "Ran 68 tests in 1.142s"),   # tests ran as the build command
    "roomsplit": (26, 26, 0, "Ran 26 tests in 0.021s"),
    "jotter-api": (9, 9, 0, "Ran 9 tests in 1.013s"),
    "logtally": (8, 8, 0, "Ran 8 tests in 0.001s"),
    "sprint-board": (27, 27, 0, "# tests 27"),                 # the run output holds only smoke checks
    "timetable-ics": (13, 13, 0, "# tests 13"),
    "emberkv": (None, None, None, None),                       # build failed, nothing ran
    "pagesim": (None, None, None, None),                       # no tests in the run
}


def _sample_results():
    for cid in sample_ids():
        for result in start_params(cid)["build_results"]:
            yield cid, result


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return str(path)


def _facts(tmp_path, build_log="", run_output=None, **fields):
    result = {"repo": "demo", "status": "success", "environment": "Docker image x", "build_command": "make",
              "build_exit_code": 0, "build_log_path": _write(tmp_path, "build.log", build_log),
              "run_command": "make test", "run_exit_code": 0,
              "run_output_path": _write(tmp_path, "run_output.txt", run_output) if run_output is not None else None}
    result.update(fields)
    return parse_build(result)


def _counts(text):
    return summarize_tests(text)


# ------------------------------------------------------------------------------------------ samples


def test_all_sample_builds_parse():
    seen = set()
    for cid, result in _sample_results():
        facts = parse_build(result)
        seen.add(facts.repo)
        assert facts.repo == result["repo"] and facts.status == result["status"], cid
        assert facts.environment == result["environment"] and facts.build_command == result["build_command"]
        assert facts.build_exit_code == result["build_exit_code"]
        assert facts.run_command == result["run_command"] and facts.run_exit_code == result["run_exit_code"]
        assert facts.build_log and facts.build_log == read(result["build_log_path"])   # full text, LF files
        if result["run_output_path"]:
            assert facts.run_output and facts.run_output == read(result["run_output_path"])
        else:
            assert facts.run_output is None
        expected = SAMPLE_BUILDS[facts.repo]
        assert (facts.tests_total, facts.tests_passed, facts.tests_failed, facts.test_summary_line) == expected
        if facts.status == "success":
            assert facts.error_lines == [] and facts.missing_files == [], facts.repo
    assert seen == set(SAMPLE_BUILDS)


def test_reported_lines_are_exact_substrings_and_valid_build_quotes():
    for _cid, result in _sample_results():
        facts = parse_build(result)
        texts = [facts.build_log] + ([facts.run_output] if facts.run_output else [])
        checker = evidence.EvidenceChecker("", "", {facts.repo: "/nowhere"}, {facts.repo: texts})
        for line in ([facts.test_summary_line] if facts.test_summary_line else []) + facts.error_lines:
            assert any(line in text for text in texts), line
            assert line == line.strip()
            assert checker.is_valid(evidence.build(facts.repo, line))


def test_failing_cpp_build():
    facts = [parse_build(r) for _cid, r in _sample_results() if r["status"] == "failure"]
    assert len(facts) == 1
    (ember,) = facts
    assert ember.build_exit_code == 2 and ember.run_output is None and ember.run_exit_code is None
    assert ember.missing_files == ["core.hpp"]
    assert "src/table.cpp:5:10: fatal error: core.hpp: No such file or directory" in ember.error_lines
    assert "make: *** [Makefile:13: src/table.o] Error 1" in ember.error_lines
    assert ember.tests_total is None and ember.test_summary_line is None


# ------------------------------------------------------------------------------- test-runner formats

UNITTEST_FAILING = """test_a (t.T.test_a) ... ok
test_b (t.T.test_b) ... FAIL
test_c (t.T.test_c) ... ERROR
test_d (t.T.test_d) ... skipped 'later'
test_e (t.T.test_e) ... ok

======================================================================
FAIL: test_b (t.T.test_b)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "t.py", line 9, in test_b
    self.assertEqual(1, 2)
AssertionError: 1 != 2

----------------------------------------------------------------------
Ran 5 tests in 0.003s

FAILED (failures=1, errors=1, skipped=1)
"""

NODE_TAP_FAILING = """TAP version 13
# Subtest: adds
ok 1 - adds
  ---
  duration_ms: 0.5
  ...
# Subtest: subtracts
not ok 2 - subtracts
  ---
  duration_ms: 0.7
  failureType: 'testCodeFailure'
  error: 'Expected values to be strictly equal'
  code: 'ERR_ASSERTION'
  ...
1..2
# tests 2
# suites 0
# pass 1
# fail 1
# cancelled 0
# skipped 0
# todo 0
# duration_ms 50.1
"""

NODE_SPEC = u"""✔ adds (0.5ms)
✖ subtracts (0.7ms)
ℹ tests 2
ℹ suites 0
ℹ pass 1
ℹ fail 1
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 52.2
"""

JEST = """PASS src/sum.test.js
FAIL src/sub.test.js
Test Suites: 1 failed, 1 passed, 2 total
Tests:       1 failed, 3 passed, 4 total
Snapshots:   0 total
Time:        0.5 s
"""

VITEST = u""" ✓ src/a.test.ts (3)
 ❯ src/b.test.ts (2)
 Test Files  1 failed | 1 passed (2)
      Tests  1 failed | 4 passed (5)
"""

MOCHA = u"""  Calculator
    ✓ adds
    1) subtracts

  1 passing (8ms)
  1 pending
  1 failing
"""

MAVEN = """[INFO] Tests run: 3, Failures: 0, Errors: 0, Skipped: 0, Time elapsed: 0.05 s - in com.x.ATest
[ERROR] Tests run: 2, Failures: 1, Errors: 0, Skipped: 1, Time elapsed: 0.02 s <<< FAILURE! - in com.x.BTest
[INFO] Results:
[ERROR] Tests run: 5, Failures: 1, Errors: 0, Skipped: 1
"""

JUNIT5 = """[         2 containers found      ]
[        10 tests found           ]
[         1 tests skipped         ]
[         9 tests started         ]
[         0 tests aborted         ]
[         8 tests successful      ]
[         1 tests failed          ]
"""

GTEST = """[==========] Running 3 tests from 1 test suite.
[ RUN      ] MathTest.Add
[       OK ] MathTest.Add (0 ms)
[ RUN      ] MathTest.Sub
[  FAILED  ] MathTest.Sub (0 ms)
[==========] 3 tests from 1 test suite ran. (0 ms total)
[  PASSED  ] 2 tests.
[  FAILED  ] 1 test, listed below:
[  FAILED  ] MathTest.Sub
"""

CATCH2_FAILING = """===============================================================================
test cases: 3 | 2 passed | 1 failed
assertions: 7 | 6 passed | 1 failed
"""

DOCTEST = """[doctest] test cases: 2 | 2 passed | 0 failed | 0 skipped
[doctest] assertions: 4 | 4 passed | 0 failed |
[doctest] Status: SUCCESS!
"""

GO_VERBOSE = """=== RUN   TestPut
--- PASS: TestPut (0.00s)
=== RUN   TestGet
--- FAIL: TestGet (0.00s)
    store_test.go:12: got 1 want 2
=== RUN   TestSplit
=== RUN   TestSplit/simple
--- PASS: TestSplit (0.00s)
    --- PASS: TestSplit/simple (0.00s)
FAIL
FAIL\texample.com/kv\t0.012s
ok  \texample.com/kv/util\t0.004s
"""

AUTOMAKE = """============================================================================
Testsuite summary for demo 1.0
============================================================================
# TOTAL: 5
# PASS:  4
# SKIP:  0
# XFAIL: 0
# FAIL:  1
# XPASS: 0
# ERROR: 0
"""


@pytest.mark.parametrize("text, expected", [
    (UNITTEST_FAILING, (5, 2, 2, "Ran 5 tests in 0.003s")),
    ("Ran 4 tests in 0.1s\n\nOK (skipped=1)\n", (4, 3, 0, "Ran 4 tests in 0.1s")),
    ("Ran 0 tests in 0.000s\n\nNO TESTS RAN\n", (0, 0, 0, "Ran 0 tests in 0.000s")),
    (NODE_TAP_FAILING, (2, 1, 1, "# tests 2")),
    (NODE_SPEC, (2, 1, 1, u"ℹ tests 2")),
    ("# tests 5\n# pass  5\n\n# ok\n", (5, 5, 0, "# tests 5")),
    ("============ 3 passed, 1 failed, 1 skipped in 0.12s ============\n",
     (5, 3, 1, "============ 3 passed, 1 failed, 1 skipped in 0.12s ============")),
    ("collected 5 items\n\n5 passed in 0.01s\n", (5, 5, 0, "5 passed in 0.01s")),
    ("1 failed, 2 passed, 1 error in 0.30s\n", (4, 2, 2, "1 failed, 2 passed, 1 error in 0.30s")),
    ("===== no tests ran in 0.01s =====\n", (0, 0, 0, "===== no tests ran in 0.01s =====")),
    (JEST, (4, 3, 1, "Tests:       1 failed, 3 passed, 4 total")),
    (VITEST, (5, 4, 1, "Tests  1 failed | 4 passed (5)")),
    (MOCHA, (3, 1, 1, "1 passing (8ms)")),
    (MAVEN, (5, 3, 1, "[ERROR] Tests run: 5, Failures: 1, Errors: 0, Skipped: 1")),
    ("JUnit version 4.13\n.....\nTime: 0.01\n\nOK (12 tests)\n", (12, 12, 0, "OK (12 tests)")),
    ("FAILURES!!!\nTests run: 4,  Failures: 1\n", (4, 3, 1, "Tests run: 4,  Failures: 1")),
    (JUNIT5, (10, 8, 1, "[         8 tests successful      ]")),
    ("> Task :test\n5 tests completed, 1 failed, 1 skipped\n", (5, 3, 1, "5 tests completed, 1 failed, 1 skipped")),
    (GTEST, (3, 2, 1, "[  PASSED  ] 2 tests.")),
    ("All tests passed (12 assertions in 3 test cases)\n", (3, 3, 0, "All tests passed (12 assertions in 3 test cases)")),
    (CATCH2_FAILING, (3, 2, 1, "test cases: 3 | 2 passed | 1 failed")),
    (DOCTEST, (2, 2, 0, "[doctest] test cases: 2 | 2 passed | 0 failed | 0 skipped")),
    (GO_VERBOSE, (3, 2, 1, "ok  \texample.com/kv/util\t0.004s")),
    # without -v go reports packages, not tests: no counts, only the line
    ("ok  \texample.com/kv\t0.012s\nok  \texample.com/kv/util\t(cached)\n",
     (None, None, None, "ok  \texample.com/kv/util\t(cached)")),
    ("ok  \texample.com/kv\t0.012s\nFAIL\texample.com/kv/util\t0.020s\n",
     (None, None, None, "FAIL\texample.com/kv/util\t0.020s")),
    ("100% tests passed, 0 tests failed out of 4\n", (4, 4, 0, "100% tests passed, 0 tests failed out of 4")),
    ("75% tests passed, 1 tests failed out of 4\n\nThe following tests FAILED:\n\t  3 - parse (Failed)\n",
     (4, 3, 1, "75% tests passed, 1 tests failed out of 4")),
    ("Finished in 0.01 seconds\n5 examples, 1 failure, 1 pending\n", (5, 3, 1, "5 examples, 1 failure, 1 pending")),
    ("5 runs, 10 assertions, 1 failures, 0 errors, 1 skips\n",
     (5, 3, 1, "5 runs, 10 assertions, 1 failures, 0 errors, 1 skips")),
    ("OK (5 tests, 10 assertions)\n", (5, 5, 0, "OK (5 tests, 10 assertions)")),
    ("FAILURES!\nTests: 5, Assertions: 9, Failures: 1, Errors: 1.\n",
     (5, 3, 2, "Tests: 5, Assertions: 9, Failures: 1, Errors: 1.")),
    ("running 6 tests\ntest result: FAILED. 4 passed; 1 failed; 1 ignored; 0 measured; 0 filtered out\n",
     (6, 4, 1, "test result: FAILED. 4 passed; 1 failed; 1 ignored; 0 measured; 0 filtered out")),
    (AUTOMAKE, (5, 4, 1, "# PASS:  4")),
    ("52 passed, 0 failed\n", (52, 52, 0, "52 passed, 0 failed")),
    ("Summary: 5/6 tests passed\n", (6, 5, 1, "Summary: 5/6 tests passed")),
    ("All 8 tests passed.\n", (8, 8, 0, "All 8 tests passed.")),
    ("12 tests passed\n1 test failed\n", (13, 12, 1, "12 tests passed")),
    ("passed: 7 failed: 2\n", (9, 7, 2, "passed: 7 failed: 2")),
    ("Failed!  - Failed:     1, Passed:    11, Skipped:     0, Total:    12, Duration: 49 ms\n",
     (12, 11, 1, "Failed!  - Failed:     1, Passed:    11, Skipped:     0, Total:    12, Duration: 49 ms")),
    ("PASS parser handles empty input\nPASS parser handles comments\nFAIL parser handles unicode\n",
     (3, 2, 1, "FAIL parser handles unicode")),
    ("ok 1 - a\nok 2 - b\nnot ok 3 - c\n1..3\n", (3, 2, 1, "not ok 3 - c")),
    (u"  ✓ adds\n  ✓ subtracts\n  ✗ divides\n", (3, 2, 1, u"✗ divides")),
])
def test_runner_formats(text, expected):
    assert _counts(text) == expected
    line = expected[3]
    assert line is None or line in text


def test_nothing_to_count():
    assert _counts("") == (None, None, None, None)
    assert _counts("ok    src/a.js\nok    src/b.js\n16 files checked, 0 with errors\n") == (None, None, None, None)
    assert _counts("8 of 8 rivers survived for 120 seconds\nsmoke run passed\n") == (None, None, None, None)
    assert _counts("requests: 48\nskipped lines: 2\n") == (None, None, None, None)


def test_run_output_first_then_build_log_and_last_summary_wins(tmp_path):
    facts = _facts(tmp_path, build_log="Ran 3 tests in 0.1s\n\nOK\n", run_output="Ran 10 tests in 0.2s\n\nOK\n")
    assert (facts.tests_total, facts.test_summary_line) == (10, "Ran 10 tests in 0.2s")
    # a generic line counts only when no text holds a runner's own summary
    facts = _facts(tmp_path, build_log="compiled into out/\n", run_output="10 passed, 0 failed\n")
    assert (facts.tests_total, facts.test_summary_line) == (10, "10 passed, 0 failed")
    facts = _facts(tmp_path, build_log="Ran 3 tests in 0.1s\n\nOK\n", run_output="10 passed, 0 failed\n")
    assert (facts.tests_total, facts.test_summary_line) == (3, "Ran 3 tests in 0.1s")
    facts = _facts(tmp_path, build_log="Ran 3 tests in 0.1s\n\nOK\n", run_output="demo output only\n")
    assert (facts.tests_total, facts.tests_passed, facts.test_summary_line) == (3, 3, "Ran 3 tests in 0.1s")
    two_runs = "Ran 3 tests in 0.1s\n\nOK\n...\nRan 5 tests in 0.2s\n\nFAILED (failures=1)\n"
    facts = _facts(tmp_path, build_log="", run_output=two_runs)
    assert (facts.tests_total, facts.tests_passed, facts.tests_failed) == (5, 4, 1)
    # per-line counting only when no text has a summary: smoke checks do not hide the unit tests
    facts = _facts(tmp_path, build_log="1..4\n# tests 4\n# pass 4\n# fail 0\n",
                   run_output="ok   GET /api  200\nok   POST /api  201\nsmoke run passed\n")
    assert (facts.tests_total, facts.test_summary_line) == (4, "# tests 4")


@pytest.mark.parametrize("run_output", [
    "Imported 12 notes: 12 succeeded, 0 failed\n",
    "Requests: 100 total, 98 successful, 2 failed\n",
    "Health check passed: 3/3\n",
    "Result: passed=4 failed=0\n",
])
def test_program_counters_never_hide_a_runner_summary(tmp_path, run_output):
    # review finding: a generic line in the run output replaced the build log's unittest summary
    facts = _facts(tmp_path, build_log="....\n---\nRan 61 tests in 0.05s\n\nOK\n", run_output=run_output)
    assert (facts.tests_total, facts.tests_passed, facts.tests_failed, facts.test_summary_line) == (
        61, 61, 0, "Ran 61 tests in 0.05s")


def test_succeeded_counts_tests_only_on_a_line_that_names_tests():
    assert _counts("Imported 12 notes: 12 succeeded, 0 failed\n") == (None, None, None, None)
    assert _counts("Requests: 100 total, 98 successful, 2 failed\n") == (None, None, None, None)
    assert _counts("Uploads: success=5 failed=0\n") == (None, None, None, None)
    assert _counts("12 tests succeeded, 1 failed\n") == (13, 12, 1, "12 tests succeeded, 1 failed")
    assert _counts("Tests: 9, successful: 9, failed: 0\n") == (9, 9, 0, "Tests: 9, successful: 9, failed: 0")


def test_a_summary_without_tests_does_not_replace_one_with_tests():
    cargo = ("running 20 tests\n"
             "test result: ok. 20 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"
             "\n   Doc-tests kv\n\nrunning 0 tests\n"
             "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
    assert _counts(cargo) == (20, 20, 0, "test result: ok. 20 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out")
    assert _counts("Ran 0 tests in 0.000s\n\nNO TESTS RAN\n") == (0, 0, 0, "Ran 0 tests in 0.000s")


def test_go_packages_without_counts(tmp_path):
    # review finding: tests_failed held a number of packages while the other counts were None
    packages = "ok  \texample.com/x\t0.003s\nFAIL\texample.com/y\t0.100s\n"
    total, passed, failed, line = _counts(packages)
    assert (total, passed, failed) == (None, None, None) and line == "FAIL\texample.com/y\t0.100s"
    # a package line is not a test: it neither hides counts elsewhere nor is counted as one
    facts = _facts(tmp_path, build_log="Ran 3 tests in 0.1s\n\nOK\n", run_output=packages)
    assert (facts.tests_total, facts.test_summary_line) == (3, "Ran 3 tests in 0.1s")
    facts = _facts(tmp_path, build_log="ok 1 - adds\nok 2 - subtracts\n", run_output=packages)
    assert (facts.tests_total, facts.tests_passed, facts.test_summary_line) == (2, 2, "ok 2 - subtracts")


# ------------------------------------------------------------------------- errors and missing files


def test_error_lines_of_failing_runs():
    lines = find_error_lines(UNITTEST_FAILING)
    assert lines == ["test_b (t.T.test_b) ... FAIL", "test_c (t.T.test_c) ... ERROR", "FAIL: test_b (t.T.test_b)",
                     "Traceback (most recent call last):", "AssertionError: 1 != 2",
                     "FAILED (failures=1, errors=1, skipped=1)"]
    assert find_error_lines(NODE_TAP_FAILING) == ["not ok 2 - subtracts", "error: 'Expected values to be strictly equal'"]
    assert "--- FAIL: TestGet (0.00s)" in find_error_lines(GO_VERBOSE)
    assert find_error_lines(AUTOMAKE) == ["# FAIL:  1"]


@pytest.mark.parametrize("log, missing, error", [
    ("Error: Cannot find module 'express'\nRequire stack:\n- /app/server.js\n", ["express"],
     "Error: Cannot find module 'express'"),
    ("Traceback (most recent call last):\n  File \"/app/main.py\", line 1, in <module>\n    import requests\n"
     "ModuleNotFoundError: No module named 'requests'\n", ["requests"], "ModuleNotFoundError: No module named 'requests'"),
    ("FileNotFoundError: [Errno 2] No such file or directory: 'data/input.csv'\n", ["data/input.csv"],
     "FileNotFoundError: [Errno 2] No such file or directory: 'data/input.csv'"),
    ("src/App.java:3: error: package org.junit does not exist\nimport org.junit.Test;\n              ^\n"
     "src/App.java:9: error: cannot find symbol\n", ["org.junit"], "src/App.java:9: error: cannot find symbol"),
    ("sh: 1: pytest: not found\n", ["pytest"], "sh: 1: pytest: not found"),
    ("make: *** No rule to make target 'src/core.hpp', needed by 'src/table.o'.  Stop.\n", ["src/core.hpp"],
     "make: *** No rule to make target 'src/core.hpp', needed by 'src/table.o'.  Stop."),
    ("/usr/bin/ld: cannot find -lsqlite3: No such file or directory\n", ["-lsqlite3"],
     "/usr/bin/ld: cannot find -lsqlite3: No such file or directory"),
    ("src/a.c:1:10: fatal error: 'core.h' file not found\n", ["core.h"],
     "src/a.c:1:10: fatal error: 'core.h' file not found"),
    ("main.cpp:(.text+0x1e): undefined reference to `kv_open'\ncollect2: error: ld returned 1 exit status\n", [],
     "main.cpp:(.text+0x1e): undefined reference to `kv_open'"),
    ("Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'express' imported from /app/index.js\n", ["express"],
     "Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'express' imported from /app/index.js"),
    ("make: g++: Command not found\nmake: *** [Makefile:4: all] Error 127\n", ["g++"], "make: g++: Command not found"),
    ("main.go:4:2: no required module provides package github.com/x/kv; to add it:\n\tgo get github.com/x/kv\n",
     ["github.com/x/kv"], "main.go:4:2: no required module provides package github.com/x/kv; to add it:"),
    ('main.go:4:2: cannot find package "github.com/x/kv" in any of:\n', ["github.com/x/kv"],
     'main.go:4:2: cannot find package "github.com/x/kv" in any of:'),
])
def test_missing_files_and_errors(tmp_path, log, missing, error):
    facts = _facts(tmp_path, build_log=log, status="failure", build_exit_code=1, run_command=None,
                   run_exit_code=None)
    assert facts.missing_files == missing
    assert error in facts.error_lines
    assert all(line in log for line in facts.error_lines)


def test_lines_that_are_not_errors():
    text = "\n".join([
        "   mistyped tracking code   -> 404 parcel not found",
        'GET    /notes/1                     -> 404  {"error": "note not found"}',
        "16 files checked, 0 with errors",
        "ok 3 - throws TypeError on bad input",
        "# Subtest: throws TypeError on bad input",
        "test_unexpected_error_is_a_json_500 (test_api.ApiTest.test_unexpected_error_is_a_json_500) ... ok",
        "PASS OrderServiceTest.testErrorIsReported",
        "[INFO] Tests run: 3, Failures: 0, Errors: 0, Skipped: 0",
        "PASSED: 5 FAILED: 0",
        "# FAIL:  0",
        "# ERROR: 0",
        "there is no note 3",
    ])
    assert find_error_lines(text) == []
    assert find_missing_files(text) == []
    assert find_missing_files("GET /notes/9 -> 404\nStatus: Not Found\n") == []   # an HTTP reply, not a file


def test_npm_error_lines():
    log = ("> app@1.0.0 test\n> node --test\n\nnot ok 1 - adds\n"
           "npm ERR! code ELIFECYCLE\nnpm ERR! Test failed.  See above for more details.\n")
    assert find_error_lines(log) == ["not ok 1 - adds", "npm ERR! code ELIFECYCLE",
                                     "npm ERR! Test failed.  See above for more details."]
    assert find_error_lines("npm error code 1\nnpm error path /app\n") == ["npm error code 1", "npm error path /app"]


def test_error_lines_are_capped_and_unique():
    log = "\n".join(["error: problem %d" % n for n in range(15)] + ["error: problem 0"])
    lines = find_error_lines(log)
    assert lines == ["error: problem %d" % n for n in range(10)]


# ------------------------------------------------------------------------------------- robustness


def test_unreadable_or_missing_files_never_raise(tmp_path):
    facts = parse_build({"repo": "x", "status": "failure", "environment": "e", "build_command": "make",
                         "build_exit_code": 2, "build_log_path": str(tmp_path / "missing.log"),
                         "run_command": None, "run_exit_code": None, "run_output_path": None})
    assert facts.build_log == "" and facts.run_output is None and facts.tests_total is None
    facts = _facts(tmp_path, build_log="ok", run_output_path=str(tmp_path / "nope.txt"))
    assert facts.run_output is None
    facts = _facts(tmp_path, build_log_path=str(tmp_path), run_output_path=None)   # a folder, not a file
    assert facts.build_log == ""
    facts = parse_build({})
    assert facts.repo == "" and facts.build_log == "" and facts.status == "failure" and facts.error_lines == []
    assert parse_build(None).build_log == ""


def test_binary_and_crlf_logs(tmp_path):
    path = tmp_path / "build.log"
    path.write_bytes(b"\xff\xfe garbage\r\nRan 2 tests in 0.1s\r\n\r\nOK\r\n")
    facts = parse_build({"repo": "x", "status": "success", "build_exit_code": 0, "build_log_path": str(path)})
    assert (facts.tests_total, facts.tests_passed, facts.tests_failed) == (2, 2, 0)
    assert facts.test_summary_line == "Ran 2 tests in 0.1s"


def test_deterministic():
    for _cid, result in _sample_results():
        assert parse_build(result) == parse_build(result)


def test_empty_build_log_and_run_output(tmp_path):
    """A build that printed nothing: both files exist and are empty (status is still what the result says)."""
    facts = _facts(tmp_path, build_log="", run_output="")
    assert facts.status == "success" and facts.build_log == "" and facts.run_output == ""
    assert (facts.tests_total, facts.tests_passed, facts.tests_failed, facts.test_summary_line) == (None, None, None, None)
    assert facts.error_lines == [] and facts.missing_files == []
    checker = evidence.EvidenceChecker("", "", {"demo": str(tmp_path)}, {"demo": [facts.build_log]})
    assert checker.is_valid(evidence.build("demo")) and not checker.is_valid(evidence.build("demo", "anything"))
