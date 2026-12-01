"""Helpers shared by the synthetic candidate generators.

File text is written flush-left in triple-quoted strings (`src`). Build logs and run outputs are
produced in the exact formats of the real tools (unittest, compileall, npm, the Node.js test
runner in TAP mode, `go test -v`) from the tests that really exist in a generator's final tree,
so a log can never disagree with the code. Durations are fixed numbers derived from test names
(no clock, no randomness).

The recorded outputs are what the commands print in the build environment (SAMPLES.md): a fresh
clone, built without network access, so a repository cannot use anything it would first have to
download. Like the samples, an output holds the command's stdout followed by its stderr.
"""
from __future__ import annotations

import re
import zlib
from typing import Dict, List, Optional, Sequence, Tuple

_PY_CLASS = re.compile(r"class\s+(\w+)\s*\(([^)]*)\)\s*:")
_PY_TEST = re.compile(r"    def\s+(test\w*)\s*\(")
_JS_TEST = re.compile(r"""^\s*(?:test|it)\(\s*(['"`])(.+?)\1\s*,""", re.M)
_GO_TEST = re.compile(r"^func\s+(Test\w+)\s*\(\s*\w+\s+\*testing\.T\s*\)", re.M)


def src(text: str) -> str:
    """File text written flush-left in a triple-quoted string: drop the newline after the quotes."""
    return text[1:] if text.startswith("\n") else text


def tabify(text: str, width: int = 4) -> str:
    """Leading spaces become tabs, `width` spaces per tab (Makefile recipes, gofmt-style Go code)."""
    out = []
    for line in text.split("\n"):
        stripped = line.lstrip(" ")
        spaces = len(line) - len(stripped)
        out.append("\t" * (spaces // width) + " " * (spaces % width) + stripped)
    return "\n".join(out)


def assemble(parts: Sequence, enabled: Sequence[str]) -> str:
    """File text for a history that grows feature by feature.

    A part is plain text (always included) or (condition, text). A condition is a comma-separated
    list of feature names that must all be enabled; "!name" requires that feature to be absent.
    Example: ("subs,!pause", old_query) is in the file after "subs" and before "pause".
    """
    on = set(enabled)
    out: List[str] = []
    for part in parts:
        if isinstance(part, str):
            out.append(part)
            continue
        condition, text = part
        terms = [t.strip() for t in condition.split(",") if t.strip()]
        if all((t[1:] not in on) if t.startswith("!") else (t in on) for t in terms):
            out.append(text)
    return "".join(out)


def stable_ms(name: str, low: float, high: float) -> float:
    """A fixed duration in milliseconds for `name`, between low and high."""
    fraction = (zlib.crc32(name.encode("utf-8")) % 1000003) / 1000003.0
    return low + (high - low) * fraction


def _ms_text(value: float) -> str:
    return ("%.6f" % value).rstrip("0").rstrip(".")


# ------------------------------------------------------------------------------------------ Python


def python_tests(tree: Dict[str, str], folder: str = "tests", package: Optional[str] = None
                 ) -> List[Tuple[str, str, str]]:
    """(module, class, method) of every unittest test method in folder/test*.py, in unittest's run order.

    `package` is the dotted prefix of the module names: "tests" when the tests run with
    `-s tests -t .`, None when they run with `-s tests` only.
    """
    found: List[Tuple[str, str, str]] = []
    prefix = folder.rstrip("/") + "/"
    for path in sorted(tree):
        name = path[len(prefix):]
        if not path.startswith(prefix) or "/" in name or not (name.startswith("test") and name.endswith(".py")):
            continue
        module = name[:-3] if package is None else "%s.%s" % (package, name[:-3])
        current = None
        for line in tree[path].split("\n"):
            match = _PY_CLASS.match(line)
            if match:
                current = match.group(1) if "TestCase" in match.group(2) else None
                continue
            match = _PY_TEST.match(line)
            if match and current:
                found.append((module, current, match.group(1)))
    return sorted(found)


def unittest_log(tests: Sequence[Tuple[str, str, str]], seconds: str) -> str:
    """Verbose `python -m unittest` output (it goes to stderr) for tests that all pass."""
    lines = ["%s (%s.%s.%s) ... ok" % (method, module, cls, method) for module, cls, method in tests]
    count = len(tests)
    tail = ["", "-" * 70, "Ran %d test%s in %ss" % (count, "" if count == 1 else "s", seconds), "", "OK", ""]
    return "\n".join(lines + tail)


def compileall_log(tree: Dict[str, str], targets: Sequence[str]) -> str:
    """Output of `python -m compileall <targets>` in a fresh checkout (every .py file is compiled)."""
    out: List[str] = []

    def walk(folder: str) -> None:
        out.append("Listing %r..." % folder)
        prefix = folder + "/"
        names = sorted({p[len(prefix):].split("/", 1)[0] for p in tree if p.startswith(prefix)})
        for name in names:
            if name == "__pycache__":
                continue
            full = prefix + name
            if full in tree:
                if name.endswith(".py"):
                    out.append("Compiling %r..." % full)
            else:
                walk(full)

    for target in targets:
        if target in tree:
            out.append("Compiling %r..." % target)
        else:
            walk(target)
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------------------- JavaScript


def npm_header(package: str, version: str, script: str, command: str) -> str:
    """The lines npm prints before it runs a package script."""
    return "\n> %s@%s %s\n> %s\n\n" % (package, version, script, command)


def js_tests_by_file(tree: Dict[str, str], folder: str = "test", suffix: str = ".test.js"
                     ) -> List[Tuple[str, List[str]]]:
    """(path, names of its test('...') / it('...') calls) for every folder/*<suffix>, in name order
    (the order of a shell glob such as test/*.test.js in the C locale)."""
    out: List[Tuple[str, List[str]]] = []
    prefix = folder.rstrip("/") + "/"
    for path in sorted(tree):
        if path.startswith(prefix) and path.endswith(suffix) and "/" not in path[len(prefix):]:
            out.append((path, [match.group(2) for match in _JS_TEST.finditer(tree[path])]))
    return out


def js_tests(tree: Dict[str, str], folder: str = "test", suffix: str = ".test.js") -> List[str]:
    """Names of test('...') / it('...') calls in folder/*<suffix>, files in name order."""
    return [name for _path, names in js_tests_by_file(tree, folder, suffix) for name in names]


def node_experimental_warning(pid: int, feature: str) -> List[str]:
    """The two lines Node.js 22 writes to stderr the first time a process uses an experimental feature."""
    return ["(node:%d) ExperimentalWarning: %s is an experimental feature and might change at any time"
            % (pid, feature),
            "(Use `node --trace-warnings ...` to show where the warning was created)"]


def node_tap_files(files: Sequence[Tuple[Sequence[str], Sequence[str]]], startup_ms: float = 40.0) -> str:
    """TAP output of `node --test` (Node.js 22, not a terminal) over test files whose tests all pass.

    `files`: (stderr lines, test names) per test file, in run order. The runner starts one process
    per file and reports what that process wrote to stderr as '# ' comments ahead of its tests.
    `startup_ms` is the part of the total duration that is not spent in tests.
    """
    out = ["TAP version 13"]
    total = startup_ms
    names: List[str] = []
    for stderr, tests in files:
        out += ["# " + line for line in stderr if line]
        for name in tests:
            names.append(name)
            ms = stable_ms(name, 0.1, 4.0)
            total += ms + 3.0
            out += ["# Subtest: %s" % name, "ok %d - %s" % (len(names), name), "  ---",
                    "  duration_ms: %s" % _ms_text(ms), "  ..."]
    count = len(names)
    out += ["1..%d" % count, "# tests %d" % count, "# suites 0", "# pass %d" % count, "# fail 0", "# cancelled 0",
            "# skipped 0", "# todo 0", "# duration_ms %s" % _ms_text(total + stable_ms("|".join(names), 10, 60))]
    return "\n".join(out) + "\n"


def node_tap(names: Sequence[str], startup_ms: float = 40.0) -> str:
    """TAP output of `node --test` (Node.js 22, not a terminal) when every test passes."""
    return node_tap_files([((), names)], startup_ms)


# ----------------------------------------------------------------------------------------------- Go


def go_tests(tree: Dict[str, str], folder: str) -> List[str]:
    """Test function names of the Go package in `folder`, in the order `go test` runs them."""
    names: List[str] = []
    prefix = folder.rstrip("/") + "/" if folder else ""
    for path in sorted(tree):
        rest = path[len(prefix):]
        if path.startswith(prefix) and path.endswith("_test.go") and "/" not in rest:
            names.extend(_GO_TEST.findall(tree[path]))
    return names


def go_test_v(packages: Sequence[Tuple[str, Optional[Sequence[str]], str]]) -> str:
    """Output of `go test -v ./...` when every test passes.

    `packages`: (import path, test names or None for a package without test files, elapsed such
    as "0.004s"), in import path order.
    """
    out: List[str] = []
    for path, tests, elapsed in packages:
        if tests is None:
            out.append("?   \t%s\t[no test files]" % path)
            continue
        for name in tests:
            out.append("=== RUN   %s" % name)
            out.append("--- PASS: %s (0.00s)" % name)
        out.append("PASS")
        out.append("ok  \t%s\t%s" % (path, elapsed))
    return "\n".join(out) + "\n"
