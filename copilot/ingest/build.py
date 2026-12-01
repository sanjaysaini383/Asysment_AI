"""Build results -> BuildFacts: status, test counts, error lines and missing files.

`parse_build(result)` takes one `build_results` entry of `start` and reads its build log and
run output. Either file may be missing or unreadable: the log then becomes "" and the output
None, and nothing raises. Everything reported is copied from those two texts:

- Test counts come from a test-runner summary, searched in this order: a runner's own summary
  in the run output, then in the build log (unittest, node --test / TAP, pytest, jest, vitest,
  mocha, Maven/Surefire, JUnit 4 and 5, Gradle, googletest, Catch2, doctest, CTest, go test,
  RSpec, minitest, PHPUnit, cargo, automake); then a generic line in the run output, then in the
  build log ("52 passed, 0 failed", "5/6 tests passed", "All 8 tests passed", "passed: 5
  failed: 1"), so a program's own counters ("12 succeeded, 0 failed") never hide a runner's
  summary. Within one text the last summary wins, except that a summary that counted no test
  does not replace one that did. Without any summary, per-test result lines ("PASS name",
  "ok 3 - name", "test_x ... ok", "✓ name") are counted.
- `test_summary_line` is the exact line the counts came from.
- `error_lines` are up to 10 exact lines that show errors, in order (build log first).
- `missing_files` are the files, modules and packages the build or the run could not find.

Count semantics: `tests_total` includes skipped tests, `tests_failed` includes errors, so
passed + failed can be lower than total. `go test` without -v reports packages, not tests: then
the three counts are None and `test_summary_line` is the last package line ("ok  pkg  0.01s");
whether the packages passed is in `status` and the exit codes.

Reported lines are stripped of surrounding whitespace only, so each one is a substring of its
log and can be the quote of a `build` evidence item.
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from ..model import BuildFacts

MAX_ERROR_LINES = 10
MAX_MISSING_FILES = 20
MAX_LOG_BYTES = 32 * 1024 * 1024  # a larger log keeps its first quarter and its end

Counts = Tuple[Optional[int], Optional[int], Optional[int]]  # total, passed, failed
Summary = Tuple[Optional[int], Optional[int], Optional[int], Optional[str]]  # ... and the line

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# Cheap first tests that every summary line passes (a superset of what the parsers below accept),
# so that a log of many thousand lines only meets the parsers on a handful of them: a pattern
# anchored at the start of the line, or one of a few lower-case words anywhere in it.
_SUMMARY_START = re.compile(
    r"Ran \d|[#ℹ]\s*tests\s|Tests\b|\d+ passing|OK \(|\[\s*PASSED|(?:ok|FAIL)\s|\d+ examples?,"
    r"|\d+ (?:runs|tests),|#?\s*PASS:|\[\s*\d+ tests "
)
_SUMMARY_WORDS = ("pass", "fail", "error", "skip", "succe", "tests run", "test cases", "completed,", "no tests")
# Count lines that sit next to a real summary but count something else (assertions, suites, files).
_NOT_SUMMARY = re.compile(r"^(?:\[doctest\]\s*)?assertions\s*:|^Test Suites:|^Snapshots:|^Test Files\b",
                          re.IGNORECASE)


# ---------------------------------------------------------------------------------------- reading


def read_log(path: Any) -> Optional[str]:
    """Text of a log file, decoded like the harness does (UTF-8, bad bytes replaced), or None."""
    if not isinstance(path, str) or not path:
        return None
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            if size <= MAX_LOG_BYTES:
                data = handle.read()
            else:
                head = handle.read(MAX_LOG_BYTES // 4)
                handle.seek(size - (MAX_LOG_BYTES - MAX_LOG_BYTES // 4))
                data = head + b"\n" + handle.read()
    except (OSError, ValueError, TypeError, OverflowError):
        return None
    return data.decode("utf-8", "replace")


def _plain(line: str) -> str:
    """The line without terminal color codes and surrounding whitespace (used for matching only)."""
    return (_ANSI.sub("", line) if "\x1b" in line else line).strip()


def _exact(line: str) -> str:
    """The line as reported: stripped of surrounding whitespace only, so it stays a substring."""
    return line.strip()


# ------------------------------------------------------------------------------- summary parsers
#
# Each parser looks at one line (already plain) and, when that line is a summary it knows,
# returns (total, passed, failed). Companion lines (unittest's "OK", node's "# pass") are read
# from the neighbouring lines. The last line any parser accepts is the summary of the text.


class _Text(object):
    """The lines of one log plus lazily computed whole-text tallies."""

    def __init__(self, text: str):
        self.raw = text.split("\n")
        self.plain = [_plain(line) for line in self.raw]
        self._go: Optional[Tuple[int, int, int]] = None

    def go_tally(self) -> Tuple[int, int, int]:
        """(passed, failed, skipped) tests of `go test -v` output ("--- PASS: TestX")."""
        if self._go is None:
            passed = failed = skipped = 0
            for raw in self.raw:
                test = _GO_TEST.match(_ANSI.sub("", raw).rstrip())
                if test:
                    word = test.group(1)
                    passed += word == "PASS"
                    failed += word == "FAIL"
                    skipped += word == "SKIP"
            self._go = (passed, failed, skipped)
        return self._go

    def following(self, i: int, count: int) -> List[str]:
        """Up to `count` non-blank plain lines after line i."""
        out = []
        for j in range(i + 1, len(self.plain)):
            if self.plain[j]:
                out.append(self.plain[j])
                if len(out) >= count:
                    break
        return out

    def around(self, i: int, before: int, after: int) -> List[str]:
        lo, hi = max(0, i - before), min(len(self.plain), i + after + 1)
        return [self.plain[j] for j in range(lo, hi) if j != i and self.plain[j]]


def _counts(total: Optional[int], passed: Optional[int], failed: Optional[int]) -> Counts:
    if total is not None and passed is not None and failed is None:
        failed = max(0, total - passed)
    return total, passed, failed


# unittest (also Django, twisted trial): "Ran 61 tests in 0.051s" then "OK" / "FAILED (failures=1)"
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in [\d.]+s\b")
_UNITTEST_END = re.compile(r"^(OK|PASSED|FAILED|NO TESTS RAN)\b(?:\s*\((.*)\))?")
_KEY_VALUE = re.compile(r"([A-Za-z][A-Za-z ]*?)\s*=\s*(\d+)")


def _unittest(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _UNITTEST_RAN.match(s)
    if not m:
        return None
    total = int(m.group(1))
    for line in text.following(i, 3):
        end = _UNITTEST_END.match(line)
        if not end:
            continue
        values = {k.strip().lower(): int(v) for k, v in _KEY_VALUE.findall(end.group(2) or "")}
        failed = values.get("failures", 0) + values.get("errors", 0) + values.get("unexpected successes", 0)
        passed = max(0, total - failed - values.get("skipped", 0))
        return total, passed, failed
    return total, None, None


# node --test (TAP or spec reporter), tape, mocha's TAP reporter: "# tests 30", "# pass 30", "# fail 0"
_TAP_TESTS = re.compile(r"^[#ℹ]\s*tests\s+(\d+)$")
_TAP_FIELD = re.compile(r"^[#ℹ]\s*(pass|fail|cancelled|skipped|todo|suites|duration_ms|ok|not ok)\b\s*([\d.]*)$")


def _tap_summary(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _TAP_TESTS.match(s)
    if not m:
        return None
    total = int(m.group(1))
    fields: Dict[str, int] = {}
    for line in text.following(i, 10):
        field = _TAP_FIELD.match(line)
        if not field:
            break
        if field.group(2) and "." not in field.group(2):
            fields[field.group(1)] = int(field.group(2))
    if "pass" not in fields and "fail" not in fields:
        return total, None, None
    failed = fields.get("fail", 0) + fields.get("cancelled", 0)
    passed = fields.get("pass", max(0, total - failed - fields.get("skipped", 0) - fields.get("todo", 0)))
    return total, passed, failed


# pytest: "===== 3 passed, 1 failed in 0.12s =====", "5 passed in 0.01s", "no tests ran in 0.01s"
_PYTEST = re.compile(r"^=*\s*(\d+ [a-z]+(?:, \d+ [a-z]+)*) in [\d.]+s\b[^=]*=*$")
_PYTEST_ITEM = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|warnings?|deselected|rerun)\b")
_PYTEST_NONE = re.compile(r"^=*\s*no tests ran in [\d.]+s\b")


def _pytest(text: _Text, i: int, s: str) -> Optional[Counts]:
    if _PYTEST_NONE.match(s):
        return 0, 0, 0
    m = _PYTEST.match(s)
    if not m:
        return None
    items: Dict[str, int] = {}
    for number, word in _PYTEST_ITEM.findall(m.group(1)):
        key = "error" if word.startswith("error") else word
        items[key] = items.get(key, 0) + int(number)
    counted = ("passed", "failed", "error", "skipped", "xfailed", "xpassed")
    if not any(k in items for k in counted):
        return None
    passed = items.get("passed", 0)
    failed = items.get("failed", 0) + items.get("error", 0)
    return sum(items.get(k, 0) for k in counted), passed, failed


# jest: "Tests:       1 failed, 2 passed, 3 total"
_JEST = re.compile(r"^Tests:\s+(.*\b\d+ total\b.*)$")
_JEST_ITEM = re.compile(r"(\d+) (failed|passed|skipped|todo|pending|total)\b")


def _jest(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _JEST.match(s)
    if not m:
        return None
    items = {word: int(number) for number, word in _JEST_ITEM.findall(m.group(1))}
    return items.get("total"), items.get("passed", 0), items.get("failed", 0)


# vitest: "Tests  1 failed | 3 passed (4)"
_VITEST = re.compile(r"^Tests\s+((?:\d+ [a-z]+\s*\|?\s*)+)\((\d+)\)")
_VITEST_ITEM = re.compile(r"(\d+) (failed|passed|skipped|todo)\b")


def _vitest(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _VITEST.match(s)
    if not m:
        return None
    items = {word: int(number) for number, word in _VITEST_ITEM.findall(m.group(1))}
    if not items:
        return None
    return int(m.group(2)), items.get("passed", 0), items.get("failed", 0)


# mocha: "  5 passing (12ms)", "  1 failing", "  2 pending"
_MOCHA_PASSING = re.compile(r"^(\d+) passing\b")
_MOCHA_OTHER = re.compile(r"^(\d+) (failing|pending)\b")


def _mocha(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _MOCHA_PASSING.match(s)
    if not m:
        return None
    passed = int(m.group(1))
    other = {"failing": 0, "pending": 0}
    for line in text.following(i, 2):
        extra = _MOCHA_OTHER.match(line)
        if extra:
            other[extra.group(2)] = int(extra.group(1))
    return passed + other["failing"] + other["pending"], passed, other["failing"]


# Maven Surefire / JUnit 4 text runner: "Tests run: 10, Failures: 1, Errors: 0, Skipped: 0"
_SUREFIRE = re.compile(r"\bTests run:\s*(\d+),\s*Failures:\s*(\d+)(?:,\s*Errors:\s*(\d+))?(?:,\s*Skipped:\s*(\d+))?")


def _surefire(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _SUREFIRE.search(s)
    if not m:
        return None
    total = int(m.group(1))
    failed = int(m.group(2)) + int(m.group(3) or 0)
    return total, max(0, total - failed - int(m.group(4) or 0)), failed


# JUnit 4 and PHPUnit success: "OK (5 tests)", "OK (5 tests, 10 assertions)"
_OK_TESTS = re.compile(r"^OK \((\d+) tests?(?:, \d+ assertions?)?\)$")


def _ok_tests(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _OK_TESTS.match(s)
    return (int(m.group(1)), int(m.group(1)), 0) if m else None


# PHPUnit failure: "Tests: 5, Assertions: 9, Failures: 1, Errors: 1."
_PHPUNIT = re.compile(r"^Tests: (\d+), Assertions: \d+(.*)$")
_PHPUNIT_ITEM = re.compile(r"(Failures|Errors|Skipped|Incomplete|Risky|Warnings): (\d+)")


def _phpunit(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _PHPUNIT.match(s)
    if not m:
        return None
    total = int(m.group(1))
    items = {k: int(v) for k, v in _PHPUNIT_ITEM.findall(m.group(2))}
    failed = items.get("Failures", 0) + items.get("Errors", 0)
    not_passed = failed + items.get("Skipped", 0) + items.get("Incomplete", 0)
    return total, max(0, total - not_passed), failed


# JUnit 5 console launcher: "[        10 tests successful      ]", "[ 0 tests failed ]", "[ 10 tests found ]"
_JUNIT5 = re.compile(r"^\[\s*(\d+) tests (successful|failed|found|skipped|aborted|started)\s*\]$")


def _junit5(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _JUNIT5.match(s)
    if not m or m.group(2) != "successful":
        return None
    values = {"successful": int(m.group(1))}
    for line in text.around(i, 8, 8):
        other = _JUNIT5.match(line)
        if other:
            values.setdefault(other.group(2), int(other.group(1)))
    failed = values.get("failed", 0) + values.get("aborted", 0)
    total = values.get("found", values["successful"] + failed + values.get("skipped", 0))
    return total, values["successful"], failed


# Gradle: "5 tests completed, 1 failed, 1 skipped"
_GRADLE = re.compile(r"\b(\d+) tests? completed, (\d+) failed(?:, (\d+) skipped)?")


def _gradle(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _GRADLE.search(s)
    if not m:
        return None
    total, failed = int(m.group(1)), int(m.group(2))
    return total, max(0, total - failed - int(m.group(3) or 0)), failed


# googletest: "[==========] 6 tests from 2 test suites ran.", "[  PASSED  ] 5 tests.", "[  FAILED  ] 1 test, listed below:"
_GTEST_PASSED = re.compile(r"^\[\s*PASSED\s*\]\s*(\d+) tests?\b")
_GTEST_RAN = re.compile(r"^\[=+\]\s*(\d+) tests? from \d+ test (?:suites?|cases?) ran\b")
_GTEST_FAILED = re.compile(r"^\[\s*FAILED\s*\]\s*(\d+) tests?, listed below")


def _gtest(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _GTEST_PASSED.match(s)
    if not m:
        return None
    passed = int(m.group(1))
    total = failed = None
    for line in text.around(i, 3, 0):
        ran = _GTEST_RAN.match(line)
        if ran:
            total = int(ran.group(1))
    for line in text.following(i, 3):
        fail = _GTEST_FAILED.match(line)
        if fail:
            failed = int(fail.group(1))
            break
    failed = failed or 0
    return (total if total is not None else passed + failed), passed, failed


# Catch2 and doctest: "All tests passed (12 assertions in 3 test cases)", "test cases: 3 | 2 passed | 1 failed"
_CATCH_ALL = re.compile(r"\bAll tests passed \((\d+) assertions? in (\d+) test cases?\)")
_CATCH_CASES = re.compile(r"\btest cases:\s*(\d+)\s*\|(.*)$")
_CATCH_ITEM = re.compile(r"(\d+)\s+(passed|failed|skipped)\b")


def _catch(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _CATCH_ALL.search(s)
    if m:
        cases = int(m.group(2))
        return cases, cases, 0
    m = _CATCH_CASES.search(s)
    if not m:
        return None
    items = {word: int(number) for number, word in _CATCH_ITEM.findall(m.group(2))}
    return int(m.group(1)), items.get("passed", 0), items.get("failed", 0)


# CTest (CMake): "100% tests passed, 0 tests failed out of 4"
_CTEST = re.compile(r"^(\d+)% tests passed,\s*(\d+) tests? failed out of (\d+)\b")


def _ctest(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _CTEST.match(s)
    if not m:
        return None
    total, failed = int(m.group(3)), int(m.group(2))
    return total, max(0, total - failed), failed


# cargo test: "test result: FAILED. 4 passed; 1 failed; 1 ignored; 0 measured; 0 filtered out"
_CARGO = re.compile(r"^test result: (?:ok|FAILED)\.\s+(\d+) passed;\s+(\d+) failed;\s+(\d+) ignored\b")


def _cargo(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _CARGO.match(s)
    if not m:
        return None
    passed, failed, ignored = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return passed + failed + ignored, passed, failed


# go test: "ok  \tpkg\t0.012s" / "FAIL\tpkg\t0.020s" (anchor), "--- PASS: TestX (0.00s)" (counted)
_GO_PKG = re.compile(r"^(ok|FAIL)\s+(\S+)\s+(?:[\d.]+m?s\b|\(cached\)|\[[^\]]*\])")
_GO_TEST = re.compile(r"^--- (PASS|FAIL|SKIP): ")


def _go(text: _Text, i: int, s: str) -> Optional[Counts]:
    if not _GO_PKG.match(s):
        return None
    passed, failed, skipped = text.go_tally()
    if passed or failed or skipped:
        return passed + failed + skipped, passed, failed
    return None, None, None  # package results only ("go test" without -v): no test counts


# RSpec: "5 examples, 1 failure, 1 pending"
_RSPEC = re.compile(r"^(\d+) examples?, (\d+) failures?(?:, (\d+) pending)?")


def _rspec(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _RSPEC.match(s)
    if not m:
        return None
    total, failed = int(m.group(1)), int(m.group(2))
    return total, max(0, total - failed - int(m.group(3) or 0)), failed


# minitest: "5 runs, 10 assertions, 1 failures, 0 errors, 1 skips"
_MINITEST = re.compile(r"^(\d+) (?:runs|tests), \d+ assertions, (\d+) failures, (\d+) errors(?:, (\d+) skips)?")


def _minitest(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _MINITEST.match(s)
    if not m:
        return None
    total = int(m.group(1))
    failed = int(m.group(2)) + int(m.group(3))
    return total, max(0, total - failed - int(m.group(4) or 0)), failed


# automake test-suite summary: "# TOTAL: 5", "# PASS:  4", "# FAIL:  1"
_AUTOMAKE_PASS = re.compile(r"^#?\s*PASS:\s*(\d+)$")
_AUTOMAKE_OTHER = re.compile(r"^#?\s*(TOTAL|FAIL|ERROR|SKIP|XFAIL|XPASS):\s*(\d+)$")


def _automake(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _AUTOMAKE_PASS.match(s)
    if not m:
        return None
    values = {"PASS": int(m.group(1))}
    for line in text.around(i, 8, 8):
        other = _AUTOMAKE_OTHER.match(line)
        if other:
            values.setdefault(other.group(1), int(other.group(2)))
    failed = values.get("FAIL", 0) + values.get("ERROR", 0) + values.get("XPASS", 0)
    total = values.get("TOTAL", sum(values.values()))
    return total, values["PASS"], failed


# The generic forms below also turn up in a program's own output ("Imported 12 notes: 12
# succeeded, 0 failed", "Requests: 98 successful, 2 failed"). "passed" and "passing" are test
# words; "succeeded" and "successful" count as passed tests only on a line that names tests.
_TEST_WORD = re.compile(r"\b(?:tests?|specs?|checks?|cases?|assertions?|examples?|suites?|testcases?)\b",
                        re.IGNORECASE)

# Generic: "52 passed, 0 failed", "10 passed and 2 failed", "12 tests succeeded, 1 failed"
_GENERIC_ITEM = re.compile(
    r"(\d+)\s+(?:tests?\s+|checks?\s+|test cases?\s+|cases?\s+|specs?\s+)?"
    r"(passed|passing|succeeded|successful|failed|failing|failures?|errors?|skipped|ignored|pending|todo|total)\b",
    re.IGNORECASE,
)
_PASS_WORDS = ("passed", "passing")
_SUCCESS_WORDS = ("succeeded", "successful")
_FAIL_WORDS = ("failed", "failing", "failure", "failures", "error", "errors")
_SKIP_WORDS = ("skipped", "ignored", "pending", "todo")


def _generic_items(text: _Text, i: int, s: str) -> Optional[Counts]:
    passed = failed = skipped = 0
    total = None
    has_pass = has_fail = False
    tests_named = bool(_TEST_WORD.search(s))
    for number, word in _GENERIC_ITEM.findall(s):
        word = word.lower()
        if word in _PASS_WORDS or (tests_named and word in _SUCCESS_WORDS):
            passed += int(number)
            has_pass = True
        elif word in _FAIL_WORDS:
            failed += int(number)
            has_fail = True
        elif word in _SKIP_WORDS:
            skipped += int(number)
        elif word == "total":
            total = int(number)
    if not has_pass or not (has_fail or total is not None):
        return None
    return (total if total is not None else passed + failed + skipped), passed, failed


# Generic: "5/6 tests passed", "5 of 6 tests passed", "Passed 5/6 tests"
_RATIO = re.compile(
    r"(\d+)\s*(?:/|of|out of)\s*(\d+)\s+(?:tests?|checks?|test cases?|cases|specs?)\s+(?:passed|succeeded|passing)\b"
    r"|\b(?:passed|passing)\s*:?\s*(\d+)\s*(?:/|of|out of)\s*(\d+)",
    re.IGNORECASE,
)


def _ratio(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _RATIO.search(s)
    if not m:
        return None
    passed, total = (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(3)), int(m.group(4)))
    if passed > total:
        return None
    return total, passed, total - passed


# Generic: "All 16 tests passed"
_ALL_PASSED = re.compile(
    r"\ball\s+(\d+)\s+(?:tests?|checks?|test cases?|cases|specs?)\s+(?:passed|succeeded|pass)\b", re.IGNORECASE)


def _all_passed(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _ALL_PASSED.search(s)
    return (int(m.group(1)), int(m.group(1)), 0) if m else None


# Generic: "12 tests passed" (with an optional "1 test failed" on the same or a nearby line)
_N_PASSED = re.compile(r"(\d+)\s+(?:tests?|checks?|test cases?|specs?)\s+(?:passed|succeeded)\b", re.IGNORECASE)
_N_FAILED = re.compile(r"(\d+)\s+(?:tests?|checks?|test cases?|specs?)\s+failed\b", re.IGNORECASE)


def _n_passed(text: _Text, i: int, s: str) -> Optional[Counts]:
    m = _N_PASSED.search(s)
    if not m:
        return None
    passed = int(m.group(1))
    failed = 0
    for line in [s] + text.around(i, 2, 2):
        fail = _N_FAILED.search(line)
        if fail:
            failed = int(fail.group(1))
            break
    return passed + failed, passed, failed


# Generic key-value: "passed: 5 failed: 1", "Failed: 0, Passed: 12, Skipped: 0, Total: 12"
_KV_PASS = re.compile(r"\b(?:passed|passing|pass)\s*[:=]\s*(\d+)", re.IGNORECASE)
_KV_SUCCESS = re.compile(r"\b(?:successful|succeeded|success)\s*[:=]\s*(\d+)", re.IGNORECASE)
_KV_FAIL = re.compile(r"\b(?:failed|failing|fail|failures?|errors?)\s*[:=]\s*(\d+)", re.IGNORECASE)
_KV_TOTAL = re.compile(r"\b(?:total|tests|ran)\s*[:=]\s*(\d+)", re.IGNORECASE)
_KV_SKIP = re.compile(r"\b(?:skipped|ignored|pending|skips?)\s*[:=]\s*(\d+)", re.IGNORECASE)


def _key_values(text: _Text, i: int, s: str) -> Optional[Counts]:
    passed = _KV_PASS.search(s) or (_KV_SUCCESS.search(s) if _TEST_WORD.search(s) else None)
    if not passed:
        return None
    failed, total, skipped = _KV_FAIL.search(s), _KV_TOTAL.search(s), _KV_SKIP.search(s)
    if not failed and not total:
        return None
    n_pass = int(passed.group(1))
    n_fail = int(failed.group(1)) if failed else None
    n_total = int(total.group(1)) if total else None
    if n_total is None:
        n_total = n_pass + (n_fail or 0) + (int(skipped.group(1)) if skipped else 0)
    return _counts(n_total, n_pass, n_fail)


Parser = Callable[[_Text, int, str], Optional[Counts]]

# A test runner's own summary format: always a test count.
_RUNNER_PARSERS: Sequence[Parser] = (
    _unittest, _tap_summary, _pytest, _jest, _vitest, _mocha, _surefire, _ok_tests, _phpunit, _junit5,
    _gradle, _gtest, _catch, _ctest, _cargo, _go, _rspec, _minitest, _automake,
)
# Generic wording: only used when no text holds a runner's summary.
_GENERIC_PARSERS: Sequence[Parser] = (_generic_items, _ratio, _all_passed, _n_passed, _key_values)


def _counted(summary: Summary) -> bool:
    """True when the summary counted at least one test."""
    return any(n for n in summary[:3])


def _last_summary(text: _Text, parsers: Sequence[Parser]) -> Optional[Summary]:
    """The last summary line of the text that one of the parsers accepts. A summary that counted
    no test (cargo's doc tests, a second run that found nothing) does not replace an earlier one
    that did."""
    found: Optional[Summary] = None
    for i, s in enumerate(text.plain):
        if not s or (not any(c.isdigit() for c in s) and "cached" not in s):
            continue
        if not _SUMMARY_START.match(s):
            low = s.lower()
            if not any(word in low for word in _SUMMARY_WORDS):
                continue
        if _NOT_SUMMARY.search(s):
            continue
        for parser in parsers:
            counts = parser(text, i, s)
            if counts is not None:
                summary = (counts[0], counts[1], counts[2], _exact(text.raw[i]))
                if found is None or _counted(summary) or not _counted(found):
                    found = summary
                break
    return found


# ------------------------------------------------------------------------- per-test line counting

_TAP_LINE = re.compile(r"^(not ok|ok)\b(?:\s+\d+)?(?:\s+-)?\s*(.*)$")
_WORD_LINE = re.compile(r"^(PASSED|PASS|FAILED|FAIL|ERROR)\b[:\s]\s*(.+)$")
_MARK_LINE = re.compile(u"^([✓✔√✗✘×✕✖])\\s+(.+)$")
_DOTS_LINE = re.compile(r"^(.+?)\s+\.\.\.\s+(ok|FAIL|FAILED|ERROR|skipped\b.*|expected failure|unexpected success)$")
_PATH_LIKE = re.compile(r"^[\w./\\-]+\.[A-Za-z]{1,5}$")
_CONCLUSION = re.compile(
    r"^(?:all|every)\b.*\b(?:ok|pass(?:ed|es)?|succeeded|successful|green)\b"
    r"|\b(?:tests?|checks?)\s+(?:ok|passed)\b",
    re.IGNORECASE,
)


def _line_result(raw: str) -> Optional[Tuple[str, str]]:
    """(family, "pass" | "fail" | "skip") of one per-test result line, else None."""
    line = _ANSI.sub("", raw).rstrip()
    if not line or _GO_PKG.match(line.strip()):
        return None  # "ok  \tpkg\t0.01s" reports a package, not a test
    if not line[0].isspace():
        m = _TAP_LINE.match(line)
        if m:
            rest = m.group(2).strip()
            if not rest or _PATH_LIKE.match(rest):
                return None
            if re.search(r"#\s*(SKIP|TODO)\b", rest, re.IGNORECASE):
                return "tap", "skip"
            return "tap", "pass" if m.group(1) == "ok" else "fail"
        m = _WORD_LINE.match(line)
        if m:
            rest = m.group(2).strip()
            if rest.isdigit() or _PATH_LIKE.match(rest):
                return None
            return "word", "pass" if m.group(1).startswith("PASS") else "fail"
        m = _DOTS_LINE.match(line)
        if m:
            word = m.group(2)
            if word in ("ok", "expected failure"):
                return "dots", "pass"
            if word.startswith("skipped"):
                return "dots", "skip"
            return "dots", "fail"
    m = _MARK_LINE.match(line.strip())
    if m:
        return "mark", "pass" if m.group(1) in u"✓✔√" else "fail"
    return None


def _count_lines(text: _Text) -> Optional[Summary]:
    """Counts from per-test result lines, for runners that print no summary."""
    tallies: Dict[str, Dict[str, int]] = {}
    last: Dict[str, int] = {}
    for i, raw in enumerate(text.raw):
        result = _line_result(raw)
        if result is None:
            continue
        family, outcome = result
        tally = tallies.setdefault(family, {"pass": 0, "fail": 0, "skip": 0})
        tally[outcome] += 1
        last[family] = i
    best = None
    for family in ("tap", "word", "dots", "mark"):
        tally = tallies.get(family)
        if tally and tally["pass"] + tally["fail"] >= 2:
            if best is None or tally["pass"] + tally["fail"] > tallies[best]["pass"] + tallies[best]["fail"]:
                best = family
    if best is None:
        return None
    tally = tallies[best]
    line_index = last[best]
    for j in range(last[best] + 1, min(len(text.raw), last[best] + 4)):
        if text.plain[j] and _line_result(text.raw[j]) is None and _CONCLUSION.search(text.plain[j]):
            line_index = j
            break
    total = tally["pass"] + tally["fail"] + tally["skip"]
    return total, tally["pass"], tally["fail"], _exact(text.raw[line_index])


def summarize_tests(*texts: Optional[str]) -> Summary:
    """(total, passed, failed, summary line) of the tests the texts report.

    Pass the run output before the build log. A runner's own summary in any text comes first
    (in the order given), then a generic summary line ("52 passed, 0 failed"), then per-test
    result lines, again in the order given. A summary without counts (`go test` without -v)
    is returned only when nothing else is found. All four are None when nothing is found.
    """
    parsed = [_Text(t) for t in texts if t]
    countless: Optional[Summary] = None
    for parsers in (_RUNNER_PARSERS, _GENERIC_PARSERS):
        for text in parsed:
            found = _last_summary(text, parsers)
            if found is None:
                continue
            if found[0] is None and found[1] is None and found[2] is None:
                countless = countless or found
                continue
            return found
    for text in parsed:
        found = _count_lines(text)
        if found is not None:
            return found
    return countless or (None, None, None, None)


# --------------------------------------------------------------------------------------- errors

_ERROR_PATTERNS = (
    re.compile(r"\berror\b\s*(?:\[[^\]]*\]\s*)?:", re.IGNORECASE),  # "error:", "Error:", "error[E0425]:"
    re.compile(r"\bfatal error\b", re.IGNORECASE),
    re.compile(r"\b(?:[A-Z][A-Za-z0-9]*)?Error\b"),                   # "Error 1", "TypeError", "AssertionError"
    re.compile(r"\bERROR\b"),                                         # "[ERROR] ...", "test_x ... ERROR"
    re.compile(r"\bFAIL(?:ED|URES?)?\b(?!\s*[:=]?\s*0\b)"),
    re.compile(r"^make(?:\[\d+\])?: \*\*\*|\bNo rule to make target\b"),
    re.compile(r"^not ok\b"),
    re.compile(r"\bTraceback \(most recent call last\)|^Traceback\b"),
    re.compile(r"\b(?:[A-Z][A-Za-z0-9]*)?Exception\b"),
    re.compile(r"\bundefined reference\b", re.IGNORECASE),
    re.compile(r"\bno such file\b", re.IGNORECASE),
    re.compile(r"\bcannot find\b", re.IGNORECASE),
    re.compile(r"\bcommand not found\b|:\s*not found\s*$"
               r"|\b(?:module|package|file|class|symbol|header|library|target|executable|program|directory)s?\b"
               r"[^.]{0,40}\bnot found\b", re.IGNORECASE),
    re.compile(r"\bsegmentation fault\b|\bcore dumped\b|^panic:", re.IGNORECASE),
    re.compile(r"^npm (?:ERR!|error)(?:\s|$)"),                     # npm 6-9 "npm ERR!", npm 10 "npm error"
    re.compile(r"\bno required module provides package\b"),         # go modules
)
# Lines that report a passing test: never error lines, even when the test name mentions an error.
_PASS_LINE = re.compile(
    u"^(?:ok\\b|PASS(?:ED)?\\b|[✓✔√]|# Subtest:|--- PASS|\\[\\s*(?:OK|PASSED|RUN)\\s*\\])"
    r"|\.\.\.\s*ok$"
)
# A counter that reports zero ("# ERROR: 0", "errors = 0") shows that nothing went wrong.
_ZERO_COUNTER = re.compile(r"^#?\s*[A-Za-z][A-Za-z ]*\s*[:=]\s*0\s*$")
# Cheap first tests (lower-case words), so that only candidate lines meet the full pattern lists.
_ERROR_WORDS = ("error", "fail", "traceback", "exception", "undefined", "no such", "cannot", "not found", "not ok",
                "segmentation", "core dumped", "panic", "***", "no rule", "npm err", "no required module")
_MISSING_WORDS = ("no such", "not found", "cannot", "can't", "no module", "does not exist", "enoent", "no rule",
                  "could not find", "source file", "no required module")


def _has_word(line: str, words: Sequence[str]) -> bool:
    low = line.lower()
    return any(word in low for word in words)


def find_error_lines(*texts: Optional[str], limit: int = MAX_ERROR_LINES) -> List[str]:
    """Up to `limit` exact lines (stripped) that show errors, in order, without repeats."""
    out: List[str] = []
    seen = set()
    for text in texts:
        if not text:
            continue
        for raw in text.split("\n"):
            if not _has_word(raw, _ERROR_WORDS):
                continue
            plain = _plain(raw)
            if not plain or _PASS_LINE.search(plain) or _ZERO_COUNTER.match(plain):
                continue
            if any(p.search(plain) for p in _ERROR_PATTERNS):
                line = _exact(raw)
                if line not in seen:
                    seen.add(line)
                    out.append(line)
                    if len(out) >= limit:
                        return out
    return out


_MISSING_PATTERNS = (
    re.compile(r"fatal error:\s*['\"<]?([^'\"<>:\s]+)['\">]?:?\s*(?:No such file or directory|file not found)",
               re.IGNORECASE),                                                         # gcc, clang
    re.compile(r"Cannot find (?:module|package)\s+['\"]([^'\"]+)['\"]"),               # node (CommonJS, ESM)
    re.compile(r"No module named\s+['\"]?([\w.]+)['\"]?"),                             # python
    re.compile(r"No such file or directory:\s*['\"]([^'\"]+)['\"]"),                   # python FileNotFoundError
    re.compile(r"\bpackage\s+([\w.]+)\s+does not exist"),                               # javac
    re.compile(r"can't open file\s+['\"]([^'\"]+)['\"]"),                              # python launcher
    re.compile(r"ENOENT: no such file or directory, \w+ ['\"]([^'\"]+)['\"]"),         # node fs
    re.compile(r"No rule to make target\s+['`‘]([^'`’]+)['’`]"),        # make
    re.compile(r"cannot find\s+(-l[\w.+-]+)"),                                          # ld
    re.compile(r"Could not find or load main class\s+([\w.$]+)"),                       # java
    re.compile(r"cannot open source file\s+\"([^\"]+)\""),                              # EDG / MSVC
    re.compile(r"([^\s:'\"]+):\s*No such file or directory"),                           # sh, cat, gcc
    re.compile(r"([^\s:'\"]+):\s*(?:[Cc]ommand )?not found\s*$"),                       # sh, make (not "404 Not Found")
    re.compile(r"no required module provides package\s+([\w./-]+)"),                   # go modules
    re.compile(r"cannot find package\s+\"([^\"]+)\""),                                  # go (GOPATH)
)
_NOT_A_FILE = frozenset("error warning fatal note info debug sh bash zsh dash make line npm err err! "
                        "command module package file".split())


def find_missing_files(*texts: Optional[str], limit: int = MAX_MISSING_FILES) -> List[str]:
    """Files, modules and packages that the build or the run reported as missing, in order."""
    out: List[str] = []
    for text in texts:
        if not text:
            continue
        for raw in text.split("\n"):
            if not _has_word(raw, _MISSING_WORDS):
                continue
            plain = _plain(raw)
            if not plain:
                continue
            for pattern in _MISSING_PATTERNS:
                for m in pattern.finditer(plain):
                    name = m.group(1).strip().strip("'\"`<>()[],;").rstrip(".")
                    if not name or name.isdigit() or name.lower() in _NOT_A_FILE or name in out:
                        continue
                    out.append(name)
                    if len(out) >= limit:
                        return out
    return out


# ------------------------------------------------------------------------------------------ main


def _int(value: Any, default: Optional[int]) -> Optional[int]:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _text_field(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def parse_build(result: Dict[str, Any]) -> BuildFacts:
    """BuildFacts of one `build_results` entry of `start`. Never raises on unreadable files."""
    if not isinstance(result, dict):
        result = {}
    build_exit = _int(result.get("build_exit_code"), None)
    status = _text_field(result.get("status")).strip()
    if not status:
        status = "success" if build_exit == 0 else "failure"
    if build_exit is None:
        build_exit = 0 if status == "success" else 1
    run_command = result.get("run_command")

    build_log = read_log(result.get("build_log_path")) or ""
    run_path = result.get("run_output_path")
    run_output = read_log(run_path) if run_path else None

    total, passed, failed, line = summarize_tests(run_output, build_log)
    return BuildFacts(
        repo=_text_field(result.get("repo")),
        status=status,
        environment=_text_field(result.get("environment")),
        build_command=_text_field(result.get("build_command")),
        build_exit_code=build_exit,
        run_command=None if run_command is None else _text_field(run_command),
        run_exit_code=_int(result.get("run_exit_code"), None) if result.get("run_exit_code") is not None else None,
        build_log=build_log,
        run_output=run_output,
        tests_total=total,
        tests_passed=passed,
        tests_failed=failed,
        test_summary_line=line,
        error_lines=find_error_lines(build_log, run_output),
        missing_files=find_missing_files(build_log, run_output),
    )
