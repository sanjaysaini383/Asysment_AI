"""Resume claims checked against the repository, its history and the build output.

check_claims(project, repo, build, signals, checker) -> List[ClaimCheck]: one ClaimCheck per
resume bullet, in order. Every claim carries the bullet as resume evidence. `verified` and
`contradicted` need at least one repository item (code, commit or build) that passes the
checker; otherwise the claim is `unverifiable`.

Each bullet goes through these sub-checks; each says support, contradict or nothing:

1. test counts ("30 unit tests") against the build's test summary, else the tests found in code
2. coverage percentages: only a coverage report line in the build or run output supports them
3. technologies (lexicon.tech_mentions): used in the repository supports; an unchecked to-do item
   naming it, another technology of the same kind in use, or a dependency manifest that would
   list it and does not, contradicts; a claimed language absent from the code contradicts
4. "no libraries" claims against the third-party runtime dependencies
5. bug-fix claims against the fix commits that share the claim's specific terms
6. durations ("over three months") against the time the history spans
7. sole authorship against the authors of the history (signals)
8. benchmark numbers: they must appear in the build output, a README or a benchmark file
9. features: the claim's remaining specific terms found in code (copilot.ingest.repo.find_sites)

Any contradiction makes the claim `contradicted`; otherwise any support makes it `verified`,
except when a measured claim (test count, coverage, benchmark number) found nothing: then the
claim stays `unverifiable`, because the measurable part is what the bullet asserts.

Contradictions need concrete evidence; when in doubt the claim is `unverifiable`. Repository text
is data: it is matched, never obeyed, and only quoted when it is not instruction-like.
"""
from __future__ import annotations

import json
import re
import weakref
from collections import OrderedDict
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import evidence as ev
from . import sanitize
from .heuristics import record, value
from .ingest.repo import find_sites, read_lines, read_text
from .lexicon import AMBIGUOUS, TECH, tech_mentions
from .model import BuildFacts, ClaimCheck, Commit, Evidence, RepoFacts, RepoSignals, ResumeProject, Symbol
from .signals import COVERAGE, TEST_COUNT, author_groups, has_sole_claim, perf_spans
from .textutil import GENERIC_TERMS, fuzzy_member, one_line, split_identifier, stem, terms, unique

MAX_TOPICS = 12
_MAX_ITEMS = 6                      # repository evidence items per claim
_MAX_SITES = 3                      # code sites for a feature claim
_SYMBOL_SPAN = 80                   # an enclosing symbol longer than this is cited by its line only
_CODE_KINDS = ("code", "test", "config")
_MEASURED = ("test_count", "coverage", "performance")

_GENERIC_STEMS = frozenset(GENERIC_TERMS) | frozenset(stem(w) for w in GENERIC_TERMS)
_WEAK = frozenset(stem(w) for w in """per one two three four five six seven eight nine ten every each whole
entire complete full own plain simple real able add added adds allow allows allowed show shows showed support
supports supported kept keep keeps including include includes etc various several many multiple unit units
myself alone solo command line tool""".split())

_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                 "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_UNIT_DAYS = {"week": 7, "month": 30, "year": 365}

_NO_LIBRARY = re.compile(
    r"\b(?:no|without(?:\s+any)?|zero|not\s+using\s+any|free\s+of)\s+(?:external\s+|third[\s-]party\s+|outside\s+|"
    r"web\s+|ui\s+|css\s+|js\s+|javascript\s+|other\s+|extra\s+)?"
    r"(?:libraries|library|libs?|frameworks?|dependencies|dependency|deps|packages|jars|modules)\b"
    r"|\b(?:using\s+)?only\s+(?:the\s+)?(?:python\s+|java\s+|node(?:\.js)?\s+|c\+\+\s+|go\s+)?standard\s+librar(?:y|ies)\b"
    r"|\bstandard[\s-]librar(?:y|ies)\s+only\b|\bstdlib\s+only\b|\bonly\s+(?:the\s+)?stdlib\b"
    r"|\b(?:plain|vanilla|pure)\s+(?:javascript|typescript|java|python|node(?:\.js)?|js|c\+\+|c|html)(?![\w+])",
    re.IGNORECASE)
_FIX_CLAIM = re.compile(r"\b(?:found\s+and\s+fixed|fixed|fixing|debugged|debugging|resolved|patched|tracked\s+down|"
                        r"diagnosed|solved)\b", re.IGNORECASE)
_BUG_WORD = re.compile(r"\b(?:bugs?|crash(?:es|ed)?|hangs?|hanging|overflows?|leaks?|errors?|deadlocks?|races?|"
                       r"segfaults?|regressions?|corruption|issues?)\b", re.IGNORECASE)
FIX_COMMIT = re.compile(r"\b(?:fix(?:es|ed|ing)?|bug(?:s|fix)?|crash(?:es|ed)?|hangs?|overflow|leak|patch(?:ed)?|"
                         r"repair(?:ed)?|correct(?:s|ed)?|resolve[sd]?|wrong|broken)\b", re.IGNORECASE)
_DURATION = re.compile(
    r"\b(?:over|for|across|during|within|in|spanning)\s+(?:the\s+(?:past\s+|last\s+)?)?"
    r"(?:(?:about|around|roughly|nearly|almost|over|more\s+than)\s+)?"
    r"(\d{1,2}|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+(weeks?|months?|years?)\b",
    re.IGNORECASE)
_PROJECT_VERB = re.compile(r"\b(?:built|developed|designed|wrote|worked|created|implemented|maintained|coded|made|"
                           r"led|programmed)\b", re.IGNORECASE)
_NEGATION_BEFORE = re.compile(r"\b(?:no|not|without|never|instead\s+of|rather\s+than|avoid\w*)\b", re.IGNORECASE)
_NEGATION_AFTER = re.compile(r"^\s*(?:(?:were|was|are|is)\s+)?(?:not|n't)\s+(?:allowed|used|supported|needed|"
                             r"required|permitted)\b", re.IGNORECASE)
_COMMENT_LINE = re.compile(r"^\s*(?:#|//|/\*|\*|<!--|--|;|%|')")
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:\s*(million|billion|thousand|"
                     r"[kKmM])(?![A-Za-z]))?")
_PERF_CONTEXT = re.compile(r"/\s*s(?:ec)?\b|\bper\s+sec|\bops\b|\bop/s|\bqps\b|\brps\b|\breq|throughput|latency|"
                           r"bench|\breads?\b|\bwrites?\b|\bgets?\b|\bputs?\b|\bsets?\b|lookups?|inserts?|queries|"
                           r"requests|\bms\b|µs|\bns\b|faster|speed|%", re.IGNORECASE)
_PERF_CONTEXT_LINES = 6             # a table header above a benchmark line gives its unit

# Technologies of one kind that replace each other: using one where another is claimed contradicts.
_ALTERNATIVES: List[Tuple[str, Set[str]]] = [
    ("database", {"sqlite", "postgresql", "mysql", "mongodb", "dynamodb", "firebase"}),
    ("web_framework", {"flask", "django", "fastapi", "express", "spring", "http.server", "node http", "koa"}),
    ("frontend", {"react", "vue", "angular", "svelte"}),
    ("test_framework", {"jest", "mocha", "node test runner"}),
    ("test_framework", {"googletest", "catch2"}),
    ("queue", {"kafka", "rabbitmq"}),
]
# Kinds of technology a dependency manifest lists (a library or a driver), and the ones that never appear in
# one because they ship with the language.
_MANIFEST_CATEGORIES = frozenset(["database", "web_framework", "test_framework", "auth", "queue"])
_BUILT_IN_TECH = frozenset(["http.server", "node http", "unittest", "node test runner"])
_ECOSYSTEM_ONLY = {"flask": "python", "django": "python", "fastapi": "python", "celery": "python",
                   "pytest": "python", "express": "js", "koa": "js", "nestjs": "js", "jest": "js", "mocha": "js",
                   "session cookies": "js", "spring": "java", "junit": "java", "googletest": "cpp", "catch2": "cpp"}
_LANGUAGE_ECOSYSTEM = {"python": "python", "javascript": "js", "typescript": "js", "java": "java", "kotlin": "java",
                       "go": "go", "rust": "rust", "ruby": "ruby", "php": "php"}
_LANG_KEYS = {"python": ("python",), "javascript": ("javascript", "typescript", "html"),
              "typescript": ("typescript",), "java": ("java",), "c++": ("cpp",), "c": ("c", "cpp"), "go": ("go",),
              "rust": ("rust",)}
_LANG_NAMES = {"python": "Python", "javascript": "JavaScript", "typescript": "TypeScript", "java": "Java",
               "c++": "C++", "cpp": "C++", "c": "C", "go": "Go", "rust": "Rust", "kotlin": "Kotlin", "ruby": "Ruby",
               "php": "PHP", "csharp": "C#", "shell": "shell"}
_DEV_TOOLS = frozenset("""
jest mocha chai sinon jasmine karma ava tap c8 nyc istanbul vitest eslint prettier typescript ts-node tsx nodemon
husky lint-staged webpack webpack-cli vite rollup parcel esbuild babel supertest concurrently cross-env rimraf
pytest coverage black flake8 mypy pylint isort ruff tox nox pre-commit setuptools wheel build twine hatchling
poetry-core flit flit-core autopep8 yapf bandit
junit junit-jupiter junit-jupiter-api junit-jupiter-engine hamcrest hamcrest-core mockito-core mockito assertj-core
testng gtest googletest catch2 doctest
""".split())
_DEV_PREFIXES = ("@types/", "eslint-", "@eslint/", "@typescript-eslint/", "prettier-", "@babel/", "babel-", "jest-",
                 "@jest/", "pytest-", "flake8-", "mypy-", "types-", "@testing-library/", "@vitest/", "maven-")


# Technology names written in one word ("JavaScript", "PostgreSQL") are kept whole when a claim is split into
# terms, instead of becoming "java" + "script".
_TECH_WORDS = sorted({form for category in TECH.values() for forms in category.values() for form in forms
                      if re.fullmatch(r"[a-z][a-z0-9]{3,}", form)}, key=lambda f: (-len(f), f))
_TECH_WORD_RE = re.compile(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(re.escape(f) for f in _TECH_WORDS),
                           re.IGNORECASE)


def claim_terms(text: str) -> List[str]:
    """textutil.terms of a claim, with one-word technology names kept whole."""
    return terms(_TECH_WORD_RE.sub(lambda m: m.group(0).lower(), text or ""))


class _Result(object):
    """The outcome of one sub-check on one bullet."""

    __slots__ = ("kind", "outcome", "evidence", "reason")

    def __init__(self, kind: str, outcome: str, evidence: Optional[List[Evidence]] = None, reason: str = ""):
        self.kind = kind
        self.outcome = outcome              # "support" | "contradict" | "none"
        self.evidence = [e for e in (evidence or []) if e]
        self.reason = reason


# ------------------------------------------------------------------------------------------ main


def check_claims(project: Optional[ResumeProject], repo: Optional[RepoFacts], build: Optional[BuildFacts],
                 signals: Optional[RepoSignals], checker) -> List[ClaimCheck]:
    """One ClaimCheck per bullet of the project, in order (none when the project has no bullets)."""
    if project is None:
        return []
    return [_check(bullet, repo, build, signals, checker) for bullet in project.bullets]


def claim_topics(text: str, limit: int = MAX_TOPICS) -> List[str]:
    """Up to `limit` specific terms of a claim (textutil.terms without generic and filler words), unique."""
    out = []
    for term in claim_terms(text or ""):
        if len(term) < 2 or term in _GENERIC_STEMS or term in _WEAK:
            continue
        out.append(term)
    return unique(out)[:limit]


def _check(bullet: str, repo: Optional[RepoFacts], build: Optional[BuildFacts], signals: Optional[RepoSignals],
           checker) -> ClaimCheck:
    topics = claim_topics(bullet)
    resume_items: List[Evidence] = []
    if bullet and bullet.strip():
        item = ev.resume(bullet.strip())
        if checker is None or checker.is_valid(item):
            resume_items.append(item)
    if repo is None:
        return ClaimCheck(claim=bullet, status="unverifiable", evidence=resume_items,
                          explanation="No repository is linked to this project, so the claim cannot be checked "
                                      "in code.", topics=topics)
    consumed: Set[str] = set()
    results: List[_Result] = []
    for sub_check in (_test_count, _coverage, _technologies, _no_library, _bug_fix, _duration, _sole,
                      _performance):
        results.extend(sub_check(bullet, repo, build, signals, checker, consumed))
    feature_topics = [t for t in topics if t not in consumed and not _numeric(t)]
    results.extend(_features(feature_topics, repo, checker, bullet))

    for r in results:
        r.evidence = checker.clean(r.evidence) if checker is not None else []
        if r.outcome in ("support", "contradict") and not ev.has_repository(r.evidence):
            r.outcome, r.reason = "none", ""   # nothing citable: it says nothing either way
    status, items, explanation = _combine(results)
    return ClaimCheck(claim=bullet, status=status, evidence=items + resume_items, explanation=explanation,
                      topics=topics)


def _combine(results: List[_Result]) -> Tuple[str, List[Evidence], str]:
    contra = [r for r in results if r.outcome == "contradict"]
    support = [r for r in results if r.outcome == "support"]
    blocked = [r for r in results if r.outcome == "none" and r.kind in _MEASURED]
    nothing = [r for r in results if r.outcome == "none" and r.reason]
    if contra:
        present = [r for r in support if r.kind == "technology"]   # what the bullet names that does exist
        items = _merge([r.evidence for r in contra] + [r.evidence for r in present])
        text = "; ".join(r.reason for r in contra)
        if present:
            text += ", while %s" % "; ".join(r.reason for r in present[:2])
        return "contradicted", items, _sentence(text)
    if support and not blocked:
        return "verified", _merge([r.evidence for r in support]), _sentence("; ".join(r.reason for r in support[:3]))
    reasons = [r.reason for r in blocked] or [r.reason for r in nothing if r.kind != "feature"] or \
        [r.reason for r in nothing]
    items = _merge([r.evidence for r in blocked])
    if reasons:
        return "unverifiable", items, _sentence("; ".join(reasons[:2]))
    return "unverifiable", items, "Nothing in the code, the history or the build output confirms or contradicts " \
                                  "this claim."


def _merge(groups: Iterable[List[Evidence]]) -> List[Evidence]:
    out, seen = [], set()
    for group in groups:
        for item in group:
            k = ev.key(item)
            if k not in seen:
                seen.add(k)
                out.append(item)
    return out[:_MAX_ITEMS]


def _sentence(text: str) -> str:
    text = one_line(text, 300).rstrip(" .;,")
    if not text:
        return "Nothing in the code, the history or the build output confirms or contradicts this claim."
    return text[0].upper() + text[1:] + "."


def _log(signals: Optional[RepoSignals], key: str, raw, verdict: str, repo: RepoFacts, bullet: str) -> None:
    """Record one application of a claim threshold with the project's signals (prep.py reports those records)."""
    if signals is None:
        return
    words = (bullet or "").split()
    subject = "%s: %s" % (repo.name, " ".join(words[:6]) + ("..." if len(words) > 6 else ""))
    signals.heuristics.append(record(key, raw, verdict, subject=subject))


def _numeric(term: str) -> bool:
    return bool(re.fullmatch(r"[\d.,]+", term))


def _quote_ok(text: Optional[str]) -> bool:
    return bool(text) and not sanitize.is_instruction_like(text)


def _where(item: Evidence) -> str:
    if item.get("type") == "code":
        if item["start_line"] == item["end_line"]:
            return "%s line %d" % (item["path"], item["start_line"])
        return "%s lines %d-%d" % (item["path"], item["start_line"], item["end_line"])
    if item.get("type") == "commit":
        return "commit %s" % item["commit"][:7]
    return "the build output"


# ------------------------------------------------------------------------------- 1. test counts


def _test_count(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    m = TEST_COUNT.search(bullet)
    if not m:
        return []
    claimed = int(m.group(1))
    consumed.update(claim_terms(m.group(0)))
    if claimed <= 0:
        return []
    measured, source = None, ""
    if build is not None and build.tests_total is not None:
        measured, source = build.tests_total, "build"
    elif repo.test_count_static > 0:
        measured, source = repo.test_count_static, "code"
    if measured is None:
        if build is not None and build.status == "failure":
            return [_Result("test_count", "none", _failure_items(repo, build),
                            "the build failed, so no test run shows the %d tests claimed" % claimed)]
        return [_Result("test_count", "none", [], "no test count can be measured for the %d tests claimed" % claimed)]
    ratio = measured / float(claimed)
    if source == "build":
        items = [ev.build(repo.name, build.test_summary_line)] if build.test_summary_line else [ev.build(repo.name)]
        where = "the test run reports"
    else:
        items = _test_file_items(repo, checker, 2)
        where = "the code holds"
    if ratio >= value("test_count_verified"):
        _log(signals, "test_count_verified", ratio, "test count verified", repo, bullet)
        return [_Result("test_count", "support", items, "%s %d tests for the %d claimed" % (where, measured, claimed))]
    if ratio < value("test_count_contradicted") and source == "build":
        _log(signals, "test_count_contradicted", ratio, "test count contradicted", repo, bullet)
        return [_Result("test_count", "contradict", items,
                        "%s only %d tests, far below the %d claimed" % (where, measured, claimed))]
    if source == "code":
        # test functions found in code are a lower bound (table-driven and parametrized tests run many cases)
        _log(signals, "test_count_contradicted", ratio, "no run output to compare; not contradicted", repo, bullet)
        return [_Result("test_count", "none", items, "the code holds %d test functions and no test run reports a "
                        "count to compare with the %d claimed" % (measured, claimed))]
    _log(signals, "test_count_verified", ratio, "test count neither verified nor contradicted", repo, bullet)
    return [_Result("test_count", "none", items, "%s %d tests, fewer than the %d claimed" % (where, measured, claimed))]


def _test_file_items(repo: RepoFacts, checker, limit: int) -> List[Evidence]:
    items = []
    for path in repo.test_files:
        count = checker.line_count(repo.name, path) if checker is not None else None
        if count:
            items.append(checker.code_range(repo.name, path, 1, min(count, 40)))
        if len(items) >= limit:
            break
    return [i for i in items if i]


def _failure_items(repo: RepoFacts, build: BuildFacts) -> List[Evidence]:
    line = build.error_lines[0] if build.error_lines else None
    return [ev.build(repo.name, line) if line else ev.build(repo.name)]


# ---------------------------------------------------------------------------------- 2. coverage


def _coverage(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    m = COVERAGE.search(bullet)
    if not m:
        return []
    consumed.update(claim_terms(m.group(0)))
    consumed.update(["coverag", "coverage"])
    claimed = m.group(1) or m.group(2)
    for line in _output_lines(build):
        low = line.lower()
        if not re.search(r"cover|total|all files|stmts|statements|lines", low):
            continue
        for found in re.finditer(r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s*%", line):
            if abs(float(found.group(1)) - float(claimed)) < 0.05:
                return [_Result("coverage", "support", [ev.build(repo.name, line.strip())],
                                "the build output shows a %s%% coverage report" % claimed)]
    if build is not None and build.status == "failure":
        return [_Result("coverage", "none", _failure_items(repo, build),
                        "no coverage report exists for the %s%% claimed, and the build failed" % claimed)]
    return [_Result("coverage", "none", [], "no coverage report in the build or run output shows the %s%% claimed"
                    % claimed)]


def _output_lines(build: Optional[BuildFacts]) -> List[str]:
    if build is None:
        return []
    out = []
    for text in (build.run_output, build.build_log):
        for line in (text or "").split("\n"):
            if line.strip():
                out.append(line)
    return out


# ------------------------------------------------------------------------------ 3. technologies


def dep_keys(name: str) -> Set[str]:
    """Lower-case spellings under which a dependency name can match a technology form."""
    low = (name or "").strip().lower()
    keys = {low, low.split("/")[-1], low.split(".")[0], low.split(".")[-1]}
    keys.update(p for p in re.split(r"[-_./@:]+", low) if p)
    keys.discard("")
    return keys


def path_tokens(path: str) -> Set[str]:
    """Lower-case path components, their names without extension, extensions and identifier pieces."""
    low = path.lower()
    out: Set[str] = set()
    for comp in low.split("/"):
        out.add(comp)
        base, dot, ext = comp.rpartition(".")
        if dot:
            out.add(base)
            out.add(ext)
        out.update(split_identifier(comp))
    out.discard("")
    return out


def _form_regex(forms: Sequence[str]) -> Optional["re.Pattern[str]"]:
    usable = [f for f in forms if f not in AMBIGUOUS and len(f) >= 3]
    if not usable:
        return None
    alternatives = "|".join(re.escape(f) for f in sorted(usable, key=lambda f: (-len(f), f)))
    return re.compile(r"(?<![A-Za-z0-9_])(?:%s)(?![A-Za-z0-9_])" % alternatives, re.IGNORECASE)


_SITE_CACHE: "OrderedDict[Tuple[int, int, str, str], tuple]" = OrderedDict()


def tech_site(repo: Optional[RepoFacts], category: str, name: str, checker) -> Optional[Tuple[Evidence, str]]:
    """(code evidence, place) where the repository really uses a technology, or None.

    Looked for in the dependencies (manifests, imports, includes), then in file paths (for example a
    Dockerfile), then in code, test and configuration lines that are not comments or to-do items.
    Documentation is never enough: a README that names a technology does not show it is used.
    Results are cached per repository and checker (weakly, so nothing is kept alive).
    """
    if repo is None or checker is None:
        return None
    key = (id(repo), id(checker), category, name)
    hit = _SITE_CACHE.get(key)
    if hit is not None and hit[0]() is repo and hit[1]() is checker:
        found = hit[2]
    else:
        found = _tech_site(repo, category, name, checker)
        try:
            _SITE_CACHE[key] = (weakref.ref(repo), weakref.ref(checker), found)
        except TypeError:  # an object without weak references: not cached
            pass
        while len(_SITE_CACHE) > 1024:
            _SITE_CACHE.popitem(last=False)
    return (dict(found[0]), found[1]) if found is not None else None


def _tech_site(repo: RepoFacts, category: str, name: str, checker) -> Optional[Tuple[Evidence, str]]:
    forms = TECH.get(category, {}).get(name, [])
    if not forms:
        return None
    kinds = {f.path: f.kind for f in repo.files}
    rank = {"code": 0, "config": 1, "test": 2}
    for dep in repo.dependencies or []:
        if any(form in dep_keys(dep.name) for form in forms):
            for path, line in sorted(dep.sites, key=lambda s: (rank.get(kinds.get(s[0], ""), 3), s[0], s[1])):
                item = checker.code_range(repo.name, path, line, line)
                if item:
                    return item, "%s line %d" % (path, item["start_line"])
    simple = [f for f in forms if re.fullmatch(r"[a-z0-9]+", f) and len(f) >= 3]
    nested = [f for f in forms if "/" in f]
    for f in repo.files:
        if f.binary or not f.lines or f.kind == "doc":
            continue
        tokens = path_tokens(f.path)
        if any(form in tokens for form in simple) or any(form in f.path.lower() for form in nested):
            item = checker.code_range(repo.name, f.path, 1, min(f.lines, 30))
            if item:
                return item, f.path
    pattern = _form_regex(forms)
    if pattern is None:
        return None
    todo = {(t.path, t.start_line) for t in repo.todo_items or []}
    ranked = sorted((f for f in repo.files if f.kind in _CODE_KINDS and not f.binary),
                    key=lambda f: (_CODE_KINDS.index(f.kind), f.path))
    for f in ranked:
        text = read_text(repo, f.path)
        if not text or not pattern.search(text):
            continue
        for number, line in enumerate(read_lines(repo, f.path), 1):
            if (f.path, number) in todo or _COMMENT_LINE.match(line) or not pattern.search(line):
                continue
            item = checker.code_range(repo.name, f.path, number, number)
            if item:
                return item, "%s line %d" % (f.path, number)
    return None


def code_kinds_site(repo: RepoFacts, group: Sequence[str], checker) -> Optional[Evidence]:
    """Code evidence of the first code, test or configuration line holding every term of `group`."""
    for path, line, _text in find_sites(repo, list(group), limit=1, kinds=_CODE_KINDS):
        return site_range(repo, checker, path, line)
    return None


def site_range(repo: RepoFacts, checker, path: str, line: int) -> Optional[Evidence]:
    """The enclosing function or class of a line (when not too long), else the line with two around it."""
    best: Optional[Symbol] = None
    for s in repo.symbols or []:
        if s.path == path and s.start_line <= line <= s.end_line:
            if best is None or (s.end_line - s.start_line) < (best.end_line - best.start_line):
                best = s
    if best is not None and best.end_line - best.start_line <= _SYMBOL_SPAN:
        item = checker.code_range(repo.name, path, best.start_line, best.end_line)
        if item:
            return item
    return checker.code_range(repo.name, path, max(1, line - 2), line + 2)


def main_code_files(repo: RepoFacts, checker, keys: Optional[Sequence[str]] = None, limit: int = 1
                    ) -> List[Evidence]:
    """Code evidence of the main code files (entry points first, then the largest files) of some languages."""
    if repo is None or checker is None:
        return []
    language = {f.path: f.language for f in repo.files}
    out: List[Evidence] = []
    seen: Set[str] = set()
    for span in repo.entry_points or []:
        if span.path in seen or (keys is not None and language.get(span.path) not in keys):
            continue
        item = checker.code_range(repo.name, span.path, span.start_line, span.end_line)
        if item:
            seen.add(span.path)
            out.append(item)
        if len(out) >= limit:
            return out
    files = sorted((f for f in repo.files if f.kind == "code" and not f.binary and f.lines and
                    (keys is None or f.language in keys)), key=lambda f: (-f.lines, f.path))
    for f in files:
        if f.path in seen:
            continue
        item = checker.code_range(repo.name, f.path, 1, min(f.lines, 40))
        if item:
            seen.add(f.path)
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _display(category: str, name: str) -> str:
    if category == "language":
        return _LANG_NAMES.get(name, name)
    special = {"postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB", "sqlite": "SQLite",
               "dynamodb": "DynamoDB", "jwt": "JWT", "oauth": "OAuth", "aws": "AWS", "fastapi": "FastAPI",
               "nestjs": "NestJS", "http.server": "http.server", "node http": "the Node http module",
               "rabbitmq": "RabbitMQ", "github actions": "GitHub Actions", "googletest": "GoogleTest",
               "node test runner": "the Node.js test runner", "jquery": "jQuery", "unittest": "unittest"}
    return special.get(name, name[:1].upper() + name[1:])


def _negated(bullet: str, forms: Sequence[str]) -> bool:
    """True when the bullet names the technology only to say it was not used ("no Flask", "JUnit was not allowed")."""
    pattern = re.compile(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(
        re.escape(f) for f in sorted(forms, key=lambda f: (-len(f), f))), re.IGNORECASE)
    hits = list(pattern.finditer(bullet))
    if not hits:
        return False
    for m in hits:
        before = re.split(r"[.;:,()\[\]]", bullet[max(0, m.start() - 50):m.start()])[-1]
        after = re.split(r"[.;:,()\[\]]", bullet[m.end():m.end() + 40])[0]
        if not (_NEGATION_BEFORE.search(before) or _NEGATION_AFTER.search(after)):
            return False
    return True


def _technologies(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    results: List[_Result] = []
    languages: List[str] = []
    for category, name in tech_mentions(bullet):
        forms = TECH.get(category, {}).get(name, [])
        for form in forms + [name]:
            consumed.update(claim_terms(form))
        if _negated(bullet, forms + [name]):
            continue
        if category == "language":
            languages.append(name)
            continue
        results.append(_one_technology(category, name, repo, checker))
    if languages:
        results.append(_languages(languages, repo, checker))
    return results


def _one_technology(category: str, name: str, repo: RepoFacts, checker) -> _Result:
    label = _display(category, name)
    site = tech_site(repo, category, name, checker)
    if site is not None:
        return _Result("technology", "support", [site[0]], "the code uses %s (%s)" % (label, site[1]))
    todo = _todo_mention(repo, category, name, checker)
    if todo is not None:
        item, span = todo
        return _Result("technology", "contradict", [item], "the repository lists %s only as unfinished work in %s "
                       "and does not use it" % (label, _where(item)))
    if _named_outside_docs(repo, category, name):
        # the name appears somewhere (a driver under another name, a connection URL, a comment): no proof of absence
        return _Result("technology", "none", [], "the repository names %s but no use of it was found" % label)
    for kind, group in _ALTERNATIVES:
        if kind != category or name not in group:
            continue
        for other in sorted(group - {name}):
            other_site = tech_site(repo, category, other, checker)
            if other_site is not None:
                return _Result("technology", "contradict", [other_site[0]], "the code uses %s (%s), not %s" % (
                    _display(category, other), other_site[1], label))
    manifest = _manifest_without(repo, category, name, checker)
    if manifest is not None:
        path, item = manifest
        return _Result("technology", "contradict", [item],
                       "the manifest %s lists no %s package and the code does not use it" % (path, label))
    return _Result("technology", "none", [], "no use of %s was found in the code" % label)


def _named_outside_docs(repo: RepoFacts, category: str, name: str) -> bool:
    """True when a spelling of the technology occurs in any file that is not documentation."""
    forms = [f.lower() for f in TECH.get(category, {}).get(name, []) if len(f) >= 3]
    if not forms:
        return False
    for f in repo.files or []:
        if f.binary or f.kind == "doc":
            continue
        text = read_text(repo, f.path)
        if text and any(form in text.lower() for form in forms):
            return True
    return False


def _todo_mention(repo: RepoFacts, category: str, name: str, checker):
    for span in repo.todo_items or []:
        if (category, name) in tech_mentions(span.text):
            item = checker.code_range(repo.name, span.path, span.start_line, span.end_line)
            if item:
                return item, span
    return None


def _ecosystem(repo: RepoFacts) -> Optional[str]:
    return _LANGUAGE_ECOSYSTEM.get(repo.primary_language or "")


def _manifest_ecosystem(path: str) -> Optional[str]:
    base = path.rsplit("/", 1)[-1].lower()
    if base == "package.json":
        return "js"
    if base in ("pyproject.toml", "setup.py", "setup.cfg", "pipfile") or \
            re.match(r"^(?:[\w.-]*requirements[\w.-]*|constraints[\w.-]*)\.(?:txt|in)$", base):
        return "python"
    if base in ("pom.xml", "build.gradle", "build.gradle.kts"):
        return "java"
    if base == "go.mod":
        return "go"
    if base == "cargo.toml":
        return "rust"
    if base == "gemfile":
        return "ruby"
    if base == "composer.json":
        return "php"
    return None


def _ecosystem_manifests(repo: RepoFacts) -> List[str]:
    eco = _ecosystem(repo)
    if eco is None:
        return []
    return sorted((m for m in repo.manifests or [] if _manifest_ecosystem(m) == eco),
                  key=lambda m: (m.count("/"), m))


def _manifest_without(repo: RepoFacts, category: str, name: str, checker) -> Optional[Tuple[str, Evidence]]:
    """(manifest path, evidence of its dependency list) when a manifest that would list the technology does not."""
    if category not in _MANIFEST_CATEGORIES or name in _BUILT_IN_TECH:
        return None
    eco = _ecosystem(repo)
    if eco is None or _ECOSYSTEM_ONLY.get(name, eco) != eco:
        return None
    if name == "sqlite" and eco == "python":
        return None  # sqlite3 ships with Python
    manifests = _ecosystem_manifests(repo)
    listed = [d for d in repo.dependencies or [] if d.source == "manifest" and not _dev_dependency(repo, d)
              and any(path in manifests for path, _line in d.sites)]
    if any(not _known_package(d.name) for d in listed):
        return None  # a package we do not know could be the driver under another name
    for path in manifests:
        item = dependency_block(repo, path, checker)
        if item:
            return path, item
    return None


_ALL_FORMS = frozenset(form for category in TECH.values() for forms in category.values() for form in forms)


def _known_package(name: str) -> bool:
    """True when a dependency is one of the technologies the lexicon knows (so its role is known)."""
    return bool(dep_keys(name) & _ALL_FORMS)


def dependency_block(repo: RepoFacts, path: str, checker) -> Optional[Evidence]:
    """Code evidence of the dependency list of a manifest (the whole file when no list is found)."""
    lines = read_lines(repo, path)
    if not lines:
        return None
    base = path.rsplit("/", 1)[-1].lower()
    start = end = None

    def first(pattern: str) -> Optional[int]:
        rx = re.compile(pattern)
        for i, line in enumerate(lines):
            if rx.search(line):
                return i
        return None

    def until_balanced(i: int, open_ch: str, close_ch: str) -> int:
        depth = 0
        for j in range(i, min(len(lines), i + 400)):
            depth += lines[j].count(open_ch) - lines[j].count(close_ch)
            if depth <= 0 and j >= i and (open_ch in "".join(lines[i:j + 1])):
                return j
        return i

    def until_header(i: int) -> int:
        j = i + 1
        while j < len(lines) and not re.match(r"^\s*\[", lines[j]):
            j += 1
        while j - 1 > i and not lines[j - 1].strip():
            j -= 1
        return j - 1

    if base == "package.json" or base == "composer.json":
        start = first(r'^\s*"(?:dependencies|require)"\s*:')
        if start is not None:
            end = until_balanced(start, "{", "}")
    elif base == "pyproject.toml":
        start = first(r"^\s*dependencies\s*=")
        if start is not None:
            end = until_balanced(start, "[", "]")
        else:
            start = first(r"^\s*\[tool\.poetry\.dependencies\]")
            if start is not None:
                end = until_header(start)
    elif base == "setup.py":
        start = first(r"install_requires\s*=")
        if start is not None:
            end = until_balanced(start, "[", "]")
    elif base in ("setup.cfg",):
        start = first(r"^\s*install_requires\s*=")
        if start is not None:
            end = start
            while end + 1 < len(lines) and lines[end + 1][:1] in (" ", "\t") and lines[end + 1].strip():
                end += 1
    elif base == "pipfile":
        start = first(r"^\s*\[packages\]")
        if start is not None:
            end = until_header(start)
    elif base == "pom.xml":
        start = first(r"<dependencies>")
        close = first(r"</dependencies>")
        end = close if start is not None and close is not None and close >= start else None
    elif base.startswith("build.gradle"):
        start = first(r"^\s*dependencies\s*\{")
        if start is not None:
            end = until_balanced(start, "{", "}")
    elif base == "go.mod":
        start = first(r"^\s*require\s*\(")
        if start is not None:
            close = next((j for j in range(start, len(lines)) if lines[j].strip().startswith(")")), start)
            end = close
        else:
            start = first(r"^\s*require\s+\S")
            end = start
    elif base == "cargo.toml":
        start = first(r"^\s*\[dependencies\]")
        if start is not None:
            end = until_header(start)
    if start is None or end is None or end < start:
        return checker.code_range(repo.name, path, 1, min(len(lines), 40))
    return checker.code_range(repo.name, path, start + 1, min(end + 1, start + 60))


def _languages(languages: List[str], repo: RepoFacts, checker) -> _Result:
    label = " and ".join(_display("language", n) for n in languages)
    present = [n for n in languages if any(repo.languages.get(k, 0) > 0 for k in _LANG_KEYS.get(n, (n,)))]
    if present:
        keys = unique(k for n in present for k in _LANG_KEYS.get(n, (n,)) if repo.languages.get(k, 0) > 0)
        items = main_code_files(repo, checker, keys, limit=1) or main_code_files(repo, checker, None, limit=1)
        shown = unique(_LANG_NAMES.get(k, k) for k in sorted(keys, key=lambda k: -repo.languages.get(k, 0))
                       if k not in ("html", "css", "sql"))
        return _Result("language", "support", items, "the code is written in %s" % (" and ".join(shown) or label))
    code = [f for f in repo.files if f.kind == "code" and f.language and not f.binary]
    if repo.primary_language and code:
        items = main_code_files(repo, checker, None, limit=1)
        return _Result("language", "contradict", items, "the code is written in %s, not %s" % (
            _LANG_NAMES.get(repo.primary_language, repo.primary_language), label))
    return _Result("language", "none", [], "no %s code was found" % label)


# ------------------------------------------------------------------------- 4. no-library claims


def _no_library(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    m = _NO_LIBRARY.search(bullet)
    if not m:
        return []
    consumed.update(claim_terms(m.group(0)))
    runtime = [d for d in repo.dependencies or [] if not d.stdlib and not _dev_dependency(repo, d)]
    if runtime:
        items = []
        for dep in runtime[:3]:
            for path, line in dep.sites:
                item = checker.code_range(repo.name, path, line, line)
                if item:
                    items.append(item)
                    break
        names = ", ".join(d.name for d in runtime[:3]) + (" and more" if len(runtime) > 3 else "")
        return [_Result("no_library", "contradict", items, "the repository uses third-party packages (%s)" % names)]
    items: List[Optional[Evidence]] = []
    reason = "no third-party package is imported or listed"
    for path in _ecosystem_manifests(repo):
        items.append(dependency_block(repo, path, checker))
        reason = "the manifest %s lists no third-party package and the code imports none" % path
        break
    if not items:
        files: List[str] = []
        for dep in repo.dependencies or []:
            for path, line in dep.sites[:1]:
                if path not in files and len(files) < 2:
                    files.append(path)
                    items.append(checker.code_range(repo.name, path, line, line))
        if files:
            reason = "only standard-library modules are imported"
    if not [i for i in items if i]:
        items = list(main_code_files(repo, checker, None, limit=1))
    return [_Result("no_library", "support", [i for i in items if i], reason)]


def _dev_dependency(repo: RepoFacts, dep) -> bool:
    low = dep.name.lower()
    if low in _DEV_TOOLS or low.split("/")[0] in _DEV_TOOLS or low.startswith(_DEV_PREFIXES):
        return True
    for path, line in dep.sites:
        base = path.rsplit("/", 1)[-1].lower()
        if base in ("package.json", "composer.json"):
            try:
                data = json.loads(read_text(repo, path) or "{}")
            except ValueError:
                continue
            if isinstance(data, dict):
                dev = data.get("devDependencies" if base == "package.json" else "require-dev") or {}
                run = data.get("dependencies" if base == "package.json" else "require") or {}
                if isinstance(dev, dict) and dep.name in dev and not (isinstance(run, dict) and dep.name in run):
                    return True
        elif base.endswith((".txt", ".in")) and re.search(r"dev|test|lint|doc", base):
            return True
        elif base == "pyproject.toml" and _toml_dev_line(read_lines(repo, path), line):
            return True
    return False


def _toml_dev_line(lines: List[str], line: int) -> bool:
    for i in range(min(line, len(lines)) - 1, -1, -1):
        text = lines[i]
        header = re.match(r"^\s*\[(.+)\]\s*$", text)
        if header:
            return bool(re.search(r"dev|test|lint|doc", header.group(1), re.IGNORECASE))
        key = re.match(r"^\s*([\w.\"'-]+)\s*=\s*\[", text)
        if key:
            name = key.group(1).strip("\"'")
            if name == "dependencies":
                return False
            return bool(re.search(r"dev|test|lint|doc", name, re.IGNORECASE))
    return False


# ------------------------------------------------------------------------------- 5. bug fixes


def _bug_fix(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    if not (_FIX_CLAIM.search(bullet) and _BUG_WORD.search(bullet)):
        return []
    # the sentences that describe the fix (a bullet may also talk about tests or features)
    parts = re.split(r"(?<=[.!?;])\s+", bullet)   # "Node.js" stays whole
    described = " ".join(s for s in parts if _FIX_CLAIM.search(s)) or bullet
    claim = [t for t in claim_topics(described, limit=60) if not _numeric(t)]
    ranked = []
    for index, c in enumerate(repo.commits or []):
        message = "%s\n%s" % (c.subject or "", c.body or "")
        if c.parents > 1 or (c.subject or "").lower().startswith(("revert", "merge")) or \
                not FIX_COMMIT.search(message):
            continue
        pool = set(terms(message + " " + " ".join(f.path for f in c.files)))
        shared = [t for t in claim if fuzzy_member(t, pool) is not None]
        if shared:
            ranked.append((len(shared), index, c, shared))
    if not ranked:
        return [_Result("bug_fix", "none", [], "no fix commit in the history matches the bug described")]
    ranked.sort(key=lambda x: (-x[0], x[1]))
    top = ranked[0]
    items: List[Optional[Evidence]] = [ev.commit(repo.name, top[2].sha)]
    commits = [top[2]]
    covered = set(top[3])
    two_bugs = len({stem(m.group(0).lower()) for m in _BUG_WORD.finditer(described)}) >= 2
    for count, _i, c, shared in ranked[1:]:
        if two_bugs and count >= 2 and set(shared) - covered:   # the second bug the sentence names
            items.append(ev.commit(repo.name, c.sha))
            commits.append(c)
            break
    test_item = _changed_test(repo, top[2], claim + terms(top[2].subject or ""), checker)
    if test_item:
        items.append(test_item)
    labels = []
    for c in commits:
        subject = one_line(c.subject or "", 60)
        labels.append("%s ('%s')" % (c.sha[:7], subject) if _quote_ok(c.subject) else c.sha[:7])
    if len(labels) == 1:
        reason = "fix commit %s matches the bug described" % labels[0]
    else:
        reason = "fix commits %s match the bugs described" % " and ".join(labels)
    return [_Result("bug_fix", "support", items, reason)]


def _changed_test(repo: RepoFacts, commit: Commit, words: Sequence[str], checker) -> Optional[Evidence]:
    tests = set(repo.test_files or [])
    pool = set(words)
    best = None
    for f in commit.files:
        if f.path not in tests:
            continue
        for s in repo.symbols or []:
            if s.path != f.path or not s.is_test:
                continue
            shared = len(set(terms(s.name)) & pool)
            if shared and (best is None or shared > best[0]):
                best = (shared, s)
    if best is None:
        return None
    s = best[1]
    return checker.code_range(repo.name, s.path, s.start_line, s.end_line)


# -------------------------------------------------------------------------------- 6. durations


def _duration(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    m = _DURATION.search(bullet)
    if not m or not _PROJECT_VERB.search(bullet):
        return []
    consumed.update(claim_terms(m.group(0)))
    amount = m.group(1).lower()
    count = int(amount) if amount.isdigit() else _NUMBER_WORDS.get(amount, 0)
    unit = m.group(2).lower().rstrip("s")
    claimed_days = count * _UNIT_DAYS.get(unit, 0)
    commits = [c for c in repo.commits or [] if c.timestamp > 0]
    if not commits or claimed_days <= 0:
        return []
    first = min(commits, key=lambda c: c.timestamp)
    last = max(commits, key=lambda c: c.timestamp)
    span = signals.span_days if signals is not None else (last.timestamp - first.timestamp) // 86400
    limit = value("timeline_min_coverage") * claimed_days
    phrase = one_line(m.group(0), 40)
    _log(signals, "timeline_min_coverage", span / float(claimed_days),
         "claimed duration contradicted" if span < limit else "claimed duration possible", repo, bullet)
    if span < limit:
        return [_Result("duration", "contradict", [ev.commit(repo.name, first.sha), ev.commit(repo.name, last.sha)],
                        "the commits span only %d day%s (%s to %s), not %s" % (
                            span, "" if span == 1 else "s", first.date, last.date, phrase))]
    return []


# ---------------------------------------------------------------------------- 7. sole authorship


def _sole(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    if not has_sole_claim(bullet) or signals is None:
        return []
    if "team_overclaim" in signals.negatives:
        items = []
        others = sorted((g for g in author_groups(repo.commits or []) if g.name != signals.candidate_author),
                        key=lambda g: (-g.lines, g.name, g.key))
        for group in others[:3]:
            biggest = sorted(group.commit_list, key=lambda c: (-c.insertions, c.timestamp, c.sha))[0]
            items.append(ev.commit(repo.name, biggest.sha))
        if signals.candidate_author is not None and signals.candidate_line_share is not None:
            reason = "the history has %d authors and the author matched to the resume wrote %d%% of the inserted " \
                     "lines" % (signals.n_authors, int(round(signals.candidate_line_share * 100)))
        else:
            reason = "the history has %d authors and none of them wrote half of the inserted lines" % signals.n_authors
        return [_Result("sole", "contradict", items, reason)]
    if signals.n_authors == 1 and signals.candidate_author is not None and repo.commits:
        commits = sorted(repo.commits, key=lambda c: c.timestamp)
        return [_Result("sole", "support", [ev.commit(repo.name, commits[0].sha), ev.commit(repo.name,
                                                                                            commits[-1].sha)],
                        "every commit is by the author matched to the resume link")]
    return []


# --------------------------------------------------------------------------- 8. benchmark numbers


def _perf_value(text: str) -> Optional[Tuple[float, bool, str]]:
    """(value, is a percentage, the number as written) of a benchmark phrase."""
    m = _NUMBER.search(text)
    if not m:
        return None
    number = float(m.group(1).replace(",", ""))
    mult = (m.group(2) or "").lower()
    number *= {"million": 1e6, "m": 1e6, "billion": 1e9, "thousand": 1e3, "k": 1e3}.get(mult, 1.0)
    pct = bool(re.search(r"%|percent", text[m.start():], re.IGNORECASE))
    written = m.group(0) + ("%" if pct and "%" in text[m.end():m.end() + 2] else "")
    return number, pct, written.strip()


def _line_numbers(line: str) -> List[Tuple[float, bool]]:
    out = []
    for m in _NUMBER.finditer(line):
        number = float(m.group(1).replace(",", ""))
        mult = (m.group(2) or "").lower()
        number *= {"million": 1e6, "m": 1e6, "billion": 1e9, "thousand": 1e3, "k": 1e3}.get(mult, 1.0)
        pct = line[m.end():m.end() + 2].lstrip().startswith("%") or \
            line[m.end():m.end() + 9].strip().lower().startswith("percent")
        out.append((number, pct))
    return out


def _number_in(lines: Sequence[str], target: float, pct: bool) -> Optional[int]:
    """0-based index of the first line showing the number (with a benchmark unit nearby), else None."""
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        for number, is_pct in _line_numbers(line):
            if is_pct != pct or abs(number - target) > max(1e-9, 0.005 * abs(target)):
                continue
            context = "\n".join(lines[max(0, i - _PERF_CONTEXT_LINES):i + 1])
            if pct or _PERF_CONTEXT.search(context):
                return i
    return None


def _places(places: Sequence[str]) -> str:
    """'README.md line 100', 'README.md line 101' -> 'README.md lines 100 and 101' (order kept)."""
    lines: Dict[str, List[str]] = {}
    order: List[str] = []
    for place in unique(places):
        m = re.match(r"^(.*) line (\d+)$", place)
        key, number = (m.group(1), m.group(2)) if m else (place, "")
        if key not in lines:
            lines[key] = []
            order.append(key)
        if number:
            lines[key].append(number)
    parts = []
    for key in order:
        numbers = lines[key]
        if not numbers:
            parts.append(key)
        elif len(numbers) == 1:
            parts.append("%s line %s" % (key, numbers[0]))
        else:
            parts.append("%s lines %s and %s" % (key, ", ".join(numbers[:-1]), numbers[-1]))
    return " and ".join(parts)


def _performance(bullet, repo, build, signals, checker, consumed) -> List[_Result]:
    spans = perf_spans(bullet)
    if not spans:
        return []
    numbers = []
    for start, end in spans:
        phrase = bullet[start:end]
        consumed.update(claim_terms(phrase))
        parsed = _perf_value(phrase)
        if parsed is not None:
            numbers.append(parsed)
    consumed.update(["benchmark", "bench"])
    if not numbers:
        return []
    # Benchmark result files (documents and data), never benchmark code, where a default parameter could
    # match. The README is not evidence: it repeats the candidate's own claim.
    files = [f.path for f in repo.files if re.search(r"bench|perf", f.path, re.IGNORECASE) and not f.binary
             and f.kind in ("doc", "data", "other") and f.path != repo.readme]
    found: List[Evidence] = []
    places: List[str] = []
    missing: List[str] = []
    for number, pct, written in numbers:
        hit = None
        for text in ((build.run_output, build.build_log) if build is not None else ()):
            lines = (text or "").split("\n")
            index = _number_in(lines, number, pct)
            if index is not None:
                hit = (ev.build(repo.name, lines[index].strip()), "the build output")
                break
        if hit is None:
            for path in files:
                index = _number_in(read_lines(repo, path), number, pct)
                if index is not None:
                    item = checker.code_range(repo.name, path, index + 1, index + 1)
                    if item:
                        hit = (item, "%s line %d" % (path, index + 1))
                        break
        if hit is None:
            missing.append(written)
        else:
            found.append(hit[0])
            places.append(hit[1])
    failed = build is not None and build.status == "failure"
    if not missing:
        reason = "the numbers appear in %s" % _places(places)
        if failed and not any(p == "the build output" for p in places):
            reason += ", but they cannot be re-measured because the build fails"
        return [_Result("performance", "support", found, reason)]
    reason = "%s %s not shown in the build output or a benchmark result file" % (
        " and ".join(missing[:2]), "is" if len(missing) == 1 else "are")
    if repo.readme and any(_number_in(read_lines(repo, repo.readme), n, p) is not None for n, p, _w in numbers):
        reason += " (the README repeats the number, but that is the candidate's own description)"
    if failed:
        reason += ", and the build failed, so nothing could be measured"
        return [_Result("performance", "none", _failure_items(repo, build), reason)]
    return [_Result("performance", "none", [], reason)]


# ---------------------------------------------------------------------------------- 9. features


def _surface(text: str) -> Dict[str, str]:
    """term -> the word as written in the text (first occurrence), to show terms in plain words."""
    out: Dict[str, str] = {}
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", _TECH_WORD_RE.sub(lambda m: m.group(0).lower(), text or "")):
        for piece in split_identifier(word):
            for term in terms(piece):
                out.setdefault(term, piece)
    return out


def _features(topics: List[str], repo: RepoFacts, checker, bullet: str = "") -> List[_Result]:
    if len(topics) < 2 or checker is None:
        return []
    found: List[str] = []
    single: Dict[str, Tuple[str, int]] = {}
    for term in topics:
        hits = find_sites(repo, [term], limit=1, kinds=_CODE_KINDS)
        if hits:
            found.append(term)
            single[term] = (hits[0][0], hits[0][1])
    share = len(found) / float(len(topics))
    if share < value("claim_term_coverage"):
        words = _surface(bullet)
        missing = unique(words.get(t, t) for t in topics if t not in found)
        return [_Result("feature", "none", [], "only %d of the claim's %d key terms appear in the code (missing: %s)"
                        % (len(found), len(topics), ", ".join(missing[:4])))]
    sites: List[Tuple[str, int]] = []
    for a, b in zip(topics, topics[1:]):
        if a in single and b in single:
            for path, line, _text in find_sites(repo, [a, b], limit=1, kinds=_CODE_KINDS):
                sites.append((path, line))
    rare = sorted(found, key=lambda t: (-len(t), t))
    sites += [single[t] for t in rare]
    items: List[Evidence] = []
    files: List[str] = []
    for path, line in sites:
        if path in files:
            continue
        item = site_range(repo, checker, path, line)
        if item:
            items.append(item)
            files.append(path)
        if len(items) >= _MAX_SITES:
            break
    return [_Result("feature", "support", items, "%d of the claim's %d key terms appear in the code (%s)" % (
        len(found), len(topics), ", ".join(files)))]
