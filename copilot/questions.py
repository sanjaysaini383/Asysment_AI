"""Question bank, interview plan, follow-ups and the interviewer's own questions.

    build_bank(prep)                 every candidate question, built once in `start`
    schedule(prep)                   the planned order: at most 10 questions over all four areas
    plan(prep)                       the plan for the brief: [{"area", "focus"}]
    followup(prep, state, judgement) a deeper question after a partial, weak or contradicted answer
    from_free_text(prep, text)       a Question for the interviewer's own wording

Every question is grounded in the candidate's real code, history, claims or the job, and carries
an answer key (`facts`, `min_facts`) that the judge matches on terms. The questions that only the
author can answer well come first: history (what a fix repaired, what an earlier version did),
then decisions (a value, a library, the structure), adaptation (level 4) and walkthroughs.

A question never reveals its own answer key: history questions name the date and the files,
never the commit message or the identifiers that were removed, and every fact term that the
question text already contains is dropped from the key. Repository text is data: commit messages,
comments and README prose from instruction-like spans are never used, and every generated text is
checked with `copilot.sanitize`. Texts are one short, neutral line about the project or the job.
"""
from __future__ import annotations

import dataclasses
import hashlib
import itertools
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import config, heuristics, lexicon, sanitize, textutil
from . import evidence as ev
from .ingest import repo as repo_facts
from .model import (AREAS, Commit, CommitDiff, Constant, Fact, InterviewState, Judgement, Prep, ProjectPrep,
                    Question, RepoFacts, Symbol)
from .textutil import one_line, terms, unique

__all__ = ["build_bank", "schedule", "plan", "followup", "from_free_text", "identifier_group", "file_group",
           "identifier_facts"]

QUESTION_CHARS = 300
REASON_CHARS = 200
FACT_TEXT_CHARS = 200
SCHEDULE_LIMIT = config.QUESTION_LIMIT

# Tests set this to True so that an unexpected error in one builder fails loudly instead of being
# skipped (production keeps going: one odd repository must not cost the whole question bank).
_STRICT = False

_OWNERSHIP_KINDS = ("contradiction_probe", "team_part", "history_fix", "history_change", "history_order")
_HISTORY_KINDS = ("history_fix", "history_change", "history_order")
_WHY_KINDS = ("constant_why", "dependency_why", "structure_why", "adapt")

# Removed names that read like code: used as a call, assignment, index, member, or declared.
_USED_NAME = re.compile(r"(?<![\w$])([A-Za-z_][\w$]*)\s*[(=\[.:]")
_MEMBER_NAME = re.compile(r"[.>]([A-Za-z_]\w*)\b")
_DECLARED_NAME = re.compile(r"\b(def|function|class|const|let|var|func|struct|enum|interface|define|static|void|int|"
                            r"bool|auto|val|fn|type)\s+([A-Za-z_]\w*)\b")
_TEST_NAME_START = re.compile(r"^_*test", re.IGNORECASE)
_TEST_NAME_PART = re.compile(r"(_test|Tests?)(_|$|[A-Z])")
_CAMEL_STEP = re.compile(r"[a-z][A-Z]")
_MAX_REMOVED_NAMES = 400   # bound per commit; names are sorted, so the cut is deterministic


def _stems(words: str) -> frozenset:
    out: Set[str] = set()
    for word in words.split():
        out.update(terms(word, keep_stopwords=True))
    return frozenset(out)


# Identifier pieces that say nothing about a project: a name made only of these is not a fact.
_GENERIC_NAMES = _stems("""
    get set put run main init data value values item items handle handler process helper helpers util utils
    test tests new start stop call do make obj object args arg kwargs self this result res ret out info config
    conf setup teardown constructor tmp temp val var foo bar baz str num int float bool string list dict map
    array index idx key keys name names size count len length id ids next prev all add remove delete update
    create read write open close load save find check is has to from app func fn cb callback print show log
    err error exception ok done default base wrapper inner outer element node entry run runner mock fake stub
""")
# File stems that say nothing about a project.
_GENERIC_FILES = _GENERIC_NAMES | _stems("""
    index main app server cli setup util utils helper helpers common core config constants const types type
    model models lib src mod module package init spec specs readme makefile dockerfile gitignore license
""")
# Words in commit messages and READMEs that carry no fact.
_WEAK = _stems("""
    one two three four five first last new old more less small big proper properly better nicer nice some way
    thing things stuff bit little lot instead rather add added adds adding use used uses using make made makes
    get gets got set sets put let keep kept show shows work works worked now still also every always never
    again back when where which what while into onto over under about after before then than just only even
    much many very same different another other each both all any none no not yes too can could should would
    will may might must does did done doing being been were was are is it its this that these those there
    here able via per etc via like also update updated updates change changed changes changing code file files
    commit commits readme docs doc wip minor small tweak tweaks cleanup without within
""")
# README words that never say what a project is for.
_PURPOSE_SKIP = _stems("""
    line lines time times type types phone people person user users way day days year years thing things lot place
    tool tools app application project program code version module package library libraries standard python java
    javascript typescript node golang rust written write wrote make made built build using used only without break
    summer learn learned understand understanding course assignment semester lab group mini small simple little
    everything something anything really just
""")
_FIX_WORDS = _stems("fix fixed fixes fixing bug bugs bugfix crash crashed crashes crashing hang hangs hung "
                    "overflow leak leaks race regression broken wrong error errors issue problem")
_CHANGE_WORDS = _stems("refactor refactored refactoring switch switched switches switching replace replaced "
                       "replaces replacing move moved moves moving rename renamed renames renaming rewrite "
                       "rewrote rewritten rewriting simplify simplified simplifies perf performance optimize "
                       "optimized optimise optimised migrate migrated migrating convert converted converting "
                       "split splits splitting extract extracted extracting revert reverted reverting instead")
_CLAIM_SKIP = _stems("fix fixed fixing found find finding bug bugs issue issues problem problems debug debugged "
                     "debugging test tests tested testing wrote write written")

_FIX_STRONG = re.compile(r"\b(fix(es|ing)?|bug\w*|crash\w*|hang(s|ing)?|hung|overflow\w*|leak\w*|race|"
                         r"off[- ]by[- ]one|regression\w*)\b", re.IGNORECASE)
# "fixed" is a verb ("fixed the crash", "found and fixed") or an adjective ("fixed timestep"): only the
# verb marks a bug fix.
_FIXED_VERB = re.compile(r"\bfixed\b(?=\s*$|\s*[:,.;)!]|\s+(a|an|the|two|three|several|some|many|multiple|bugs?|"
                         r"crash\w*|hangs?|leaks?|issues?|problems?|errors?|it|them|this|that|my|our|its|wrong|"
                         r"broken|typos?|race|off)\b)|\b(found|and|i|we|has|have|was|were|got|been)\s+fixed\b",
                         re.IGNORECASE)
_FIX_WEAK = re.compile(r"\b(wrong|broken|errors?\s+(when|on|if|with|for|after|in)\b)", re.IGNORECASE)
_CHANGE = re.compile(r"\b(refactor\w*|switch(es|ed|ing)?|replac(e|es|ed|ing)|mov(e|es|ed|ing)|renam(e|es|ed|ing)|"
                     r"rewr(ite|ites|ote|itten|iting)|simplif(y|ies|ied|ying)|perf|performance|"
                     r"optimi[sz](e|es|ed|ing|ation)|instead|migrat(e|es|ed|ing|ion)|convert(s|ed|ing)?|"
                     r"split(s|ting)?|extract(s|ed|ing)?|revert(s|ed|ing)?)\b", re.IGNORECASE)
_DECISION = re.compile(r"\b(instead|switch(es|ed|ing)?|replac(e|es|ed|ing)|migrat\w*|convert\w*|perf|performance|"
                       r"optimi[sz]\w*|faster|simplif\w*|rather)\b", re.IGNORECASE)
# A resume bullet that claims a bug fix: a fix verb or the word bug ("crash recovery" alone is a feature).
_FIX_CLAIM = re.compile(r"\b(fix(es|ing)?|debugg(ed|ing)|resolved|patched|bugs?)\b", re.IGNORECASE)
_FIX_VERB_AT = re.compile(r"^(fix(e[sd]|ing)?|debugg(ed|ing)|resolved|patched)\W*$", re.IGNORECASE)
_MERGE_SUBJECT = re.compile(r"^merge\b", re.IGNORECASE)

_CODE_EXTS = frozenset(""".py .pyw .js .mjs .cjs .jsx .ts .tsx .java .kt .kts .scala .c .h .cc .cpp .cxx .hpp .hh
    .hxx .go .rs .rb .php .cs .swift .m .mm .sh .bash .lua .dart .ex .exs .clj .hs .ml .r .jl .vue .svelte""".split())
_NON_PROGRAM = frozenset(("html", "css", "markdown", "json", "yaml", "toml", "xml", "sql", "shell", "text"))
_AUX_DIR = re.compile(r"(^|/)(scripts?|demos?|examples?|samples?|bench\w*|tools?|docs?|fixtures?|vendor|third_party|"
                      r"node_modules|dist|build)(/|$)|(^|/)demo\.[a-z]+$", re.IGNORECASE)
_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec|specs)(/|$)|(^|/)test_[^/]*$|_test\.[a-z]+$|"
                        r"\.(test|spec)\.[a-z]+$|Tests?\.java$", re.IGNORECASE)

_CALL = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(")
_NEW = re.compile(r"\bnew\s+([A-Za-z_$][\w$]*)")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_LOCATION = re.compile(r"^\s*[^\s:]+:\d+(?::\d+)?:\s*")
_COMMENT = re.compile(r"(?:#|//|/\*|--|;)\s*(.+?)\s*(?:\*/)?\s*$")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")
_NUMERIC_VALUE = re.compile(r"^(?:\s*(?:0[xX][0-9a-fA-F_']+|0[bB][01_']+|0[oO][0-7_]+|\d[\d_']*(?:\.\d+)?"
                            r"(?:[eE][-+]?\d+)?[uUlLfF]*|\.\d+|\*\*|<<|>>|//|[-+*/%()~^|&]))+\s*$")
_HTTP_STATUS = re.compile(r"(?<![\w.])([1-5]\d\d)(?![\w.])")
_PROPER = re.compile(r"^[A-Z][a-z]+$")

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# Languages keywords and builtins that are never facts, even when gone from main.
_KEYWORDS = frozenset("""
    def class return if else elif for while import from as with try except finally raise lambda yield pass break
    continue global nonlocal assert del in is not and or None True False self cls print len range str int float
    list dict set tuple bool function var let const new this typeof instanceof void null undefined true false
    export default require module exports async await static public private protected final abstract interface
    extends implements package throws throw catch switch case struct union enum typedef unsigned signed long
    short char double include define ifdef ifndef endif auto namespace using template typename std vector string
    nullptr sizeof func go chan select defer map nil fmt err package main println printf console log Math JSON
    Object Array String Number Boolean Promise Error assert assertEqual assertTrue expect describe it test
""".split())

# Data structures that are distinctive enough to be a fact when a body uses them.
_DS_TOKENS: List[Tuple[re.Pattern, str, List[List[str]]]] = [
    (re.compile(r"\b(unordered_map|HashMap|LinkedHashMap|ConcurrentHashMap|defaultdict|OrderedDict)\b"),
     "a hash map", [["hash", "map"], ["dict"], ["dictionary"], ["unorder", "map"], ["hash", "tabl"]]),
    (re.compile(r"\b(unordered_set|HashSet|LinkedHashSet)\b"), "a hash set", [["hash", "set"], ["unorder", "set"]]),
    (re.compile(r"\b(TreeMap|TreeSet)\b|\bstd::(map|set)\b"), "a sorted tree", [["tree"], ["sort", "map"]]),
    (re.compile(r"\b(deque|ArrayDeque)\b"), "a deque", [["deque"], ["doubl", "end", "queue"]]),
    (re.compile(r"\b(heapq|PriorityQueue|priority_queue)\b"), "a heap", [["heap"], ["prior", "queue"]]),
    (re.compile(r"\b(LinkedList)\b|\bstd::list\b"), "a linked list", [["link", "list"]]),
    (re.compile(r"\b(bitset|OnesCount\w*|TrailingZeros\w*)\b"), "bit operations", [["bit"], ["mask"], ["bitmask"]]),
    (re.compile(r"\bCounter\("), "a Counter", [["counter"]]),
    (re.compile(r"\bnew Map\("), "a Map", [["map"]]),
    (re.compile(r"\bnew Set\("), "a Set", [["set"]]),
]

# Libraries a body may use, with the words an author would use for them.
_LIB_SYNONYMS: Dict[str, List[List[str]]] = {
    "re": [["regex"], ["regular", "express"], ["pattern"]],
    "json": [["json"]],
    "csv": [["csv"]],
    "sqlite3": [["sqlite"], ["sql"]],
    "fs": [["fs"], ["file", "system"]],
    "threading": [["thread"], ["lock"]],
    "datetime": [["datetime"], ["date"]],
    "argparse": [["argpars"], ["argument"]],
    "unordered_map": [["unorder", "map"], ["hash", "map"]],
    "vector": [["vector"]],
}
_LIB_SKIP = frozenset("""os sys io path typing dataclasses abc functools itertools contextlib util assert test
    unittest string cstdio cstdlib cstring iostream cstdint cstddef utility stdexcept fmt errors strings
    tempfile collections math time child_process testing""".split())

# Notable standard-library or platform modules: name -> (display, purpose, category).
_NOTABLE_STD: Dict[str, Tuple[str, str, str]] = {
    "sqlite3": ("sqlite3", "storage", "database"),
    "http.server": ("http.server", "the HTTP server", "web_framework"),
    "com.sun.net.httpserver": ("the JDK's built-in HttpServer", "the HTTP server", "web_framework"),
    "node http": ("Node's built-in http module", "the HTTP server", "web_framework"),
    "net/http": ("net/http", "the HTTP server", "web_framework"),
    "threading": ("threading", "running work at the same time", "concurrency"),
}
_ALTERNATIVES: Dict[str, Dict[str, List[str]]] = {
    "database": {"*": ["postgresql", "sqlite", "mongodb", "mysql", "redis"]},
    "web_framework": {"python": ["flask", "fastapi", "django"], "javascript": ["express", "koa"],
                      "typescript": ["express", "koa"], "java": ["spring"], "kotlin": ["spring"], "go": ["gin"]},
    "concurrency": {"python": ["asyncio"]},
    "frontend": {"*": ["react", "vue", "svelte"]},
    "test_framework": {"python": ["pytest", "unittest"], "javascript": ["jest", "mocha"],
                       "typescript": ["jest", "mocha"], "java": ["junit"], "cpp": ["googletest", "catch2"]},
    "auth": {"*": ["jwt", "session cookies", "oauth"]},
    "queue": {"*": ["rabbitmq", "kafka", "celery"]},
}
_TECH_DISPLAY = {
    "sqlite": "SQLite", "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB", "redis": "Redis",
    "dynamodb": "DynamoDB", "firebase": "Firebase", "flask": "Flask", "django": "Django", "fastapi": "FastAPI",
    "express": "Express", "spring": "Spring Boot", "http.server": "http.server", "node http": "Node's http module",
    "koa": "Koa", "nestjs": "NestJS", "react": "React", "vue": "Vue", "angular": "Angular", "svelte": "Svelte",
    "jquery": "jQuery", "unittest": "unittest", "pytest": "pytest", "jest": "Jest", "mocha": "Mocha",
    "node test runner": "the Node.js test runner", "junit": "JUnit", "googletest": "GoogleTest", "catch2": "Catch2",
    "jwt": "JWT", "oauth": "OAuth", "session cookies": "session cookies", "bcrypt": "bcrypt", "docker": "Docker",
    "kubernetes": "Kubernetes", "github actions": "GitHub Actions", "aws": "AWS", "kafka": "Kafka",
    "rabbitmq": "RabbitMQ", "celery": "Celery", "asyncio": "asyncio", "gin": "Gin",
}
_TOOLING_DEPS = re.compile(r"^(@types/|typescript$|ts-node$|eslint|prettier|nodemon$|webpack|babel|@babel/|vite$|"
                           r"rollup|jest$|mocha$|pytest$|setuptools$|wheel$|pip$|black$|flake8$|mypy$|pylint$)")

# Project types for the level-4 question: (constraint, component keywords, technique words).
_ADAPT: Dict[str, Tuple[str, str, str]] = {
    "http": ("it got 50 times more requests, with many users at once",
             "store storage db database service repository server handler router app api",
             "cache pool thread lock queue async index replica shard connection rate limit load balancer "
             "horizontal database"),
    "game": ("it had to run on slow phones at 30 frames per second",
             "render draw loop frame step update world game",
             "frame delta timestep throttle batch profile requestanimationframe offscreen fewer cache"),
    "storage": ("the data grew 100 times and no longer fit in memory",
                "store storage db database wal log table repository persist",
                "index disk page paging database sqlite stream shard partition lazy chunk mmap compaction"),
    "file": ("it had to process a 10 GB input file",
             "read reader parse parser load import scan find process clean convert transform filter walk lex token "
             "trace input run",
             "stream chunk iterate iterator generator buffer batch lazy parallel memory"),
    "systems": ("the process could crash or lose power at any moment",
                "table hash tree heap filter cache queue store buffer log",
                "fsync flush journal atomic rename checksum crc transaction recover replay"),
    "default": ("two people used it at the same time",
                "store state service model",
                "lock transaction conflict version merge atomic concurrent mutex"),
}
_ADAPT_GROUPS_EXTRA: Dict[str, List[List[str]]] = {
    "http": [["load", "balanc"], ["rate", "limit"], ["connect", "pool"]],
    "game": [["fix", "timestep"], ["request", "animation", "frame"]],
    "storage": [["b", "tree"], ["memory", "map"]],
    "file": [["line", "by", "line"]],
    "systems": [["write", "ahead"]],
    "default": [],
}
_HTTP_DEPS = frozenset(("http", "http.server", "com.sun.net.httpserver", "net/http", "node:http", "express", "flask",
                        "fastapi", "django", "koa", "spring", "aiohttp", "tornado", "bottle", "starlette"))
# Requirement concepts whose files say enough on their own (a Makefile for Linux, .html for a front end).
_FILE_HINT_CONCEPTS = frozenset(("linux", "frontend", "scheduling", "performance", "etl"))
_WEAK_FRAGMENTS = frozenset(("check", "valid", "data", "test", "spec", "store", "db", "public", "static"))


# ============================================================================================ public API


def build_bank(prep: Prep) -> List[Question]:
    """Every candidate question for this interview, highest priority first (ties break on id)."""
    bank = _Bank(prep)
    for index, p in enumerate(prep.projects):
        ctx = _Ctx(bank, p, index)
        for builder in (bank.overview, bank.walkthroughs, bank.history_fix, bank.history_change, bank.history_order,
                        bank.team_part, bank.constant_why, bank.dependency_why, bank.structure_why, bank.adapt,
                        bank.claim_probes, bank.contradiction_probes, bank.build_failure):
            _safely(builder, ctx)
    _safely(bank.requirements)
    return sorted(bank.questions, key=lambda q: (-q.priority, q.id))


def schedule(prep: Prep) -> List[Question]:
    """The planned order of at most 10 unique questions (doc/PLAN.md section 6).

    1 overview of project 1; 2 its best ownership question; 3 its best design question; 4 the best
    requirement question; 5 a walkthrough or claim probe of project 2 (else project 1); 6 an
    ownership question of project 2 (else project 1); 7 a level-4 question; 8 another contradiction
    probe or requirement; then the highest-priority unused questions, first so that every area
    appears at least twice when the bank has material for it.
    """
    bank = list(prep.bank) if prep.bank else build_bank(prep)
    ordered = sorted(bank, key=lambda q: (-q.priority, q.id))
    names = [p.project.name for p in prep.projects]
    first = names[0] if names else None
    second = names[1] if len(names) > 1 else None
    chosen: List[Question] = []
    used_ids: Set[str] = set()
    used_topics: Set[Tuple[str, str, str]] = set()

    def pick(pred: Callable[[Question], bool]) -> Optional[Question]:
        if len(chosen) >= SCHEDULE_LIMIT:
            return None
        for q in ordered:
            if q.id in used_ids or q.kind == "followup":
                continue
            topics = _topics(q)
            if topics & used_topics or not pred(q):
                continue
            chosen.append(q)
            used_ids.add(q.id)
            used_topics.update(topics)
            return q
        return None

    pick(lambda q: q.kind == "overview" and q.project == first)
    (pick(lambda q: q.project == first and q.kind in _OWNERSHIP_KINDS and q.area == "ownership")
     or pick(lambda q: q.project == first and q.kind in _OWNERSHIP_KINDS))
    pick(lambda q: q.project == first and q.area == "design_reasoning" and q.kind != "adapt")
    pick(lambda q: q.kind == "requirement")
    if second is not None:
        (pick(lambda q: q.project == second and q.kind in ("walkthrough", "claim_probe"))
         or pick(lambda q: q.project == first and q.kind in ("walkthrough", "claim_probe")))
        (pick(lambda q: q.project == second and q.area == "ownership")
         or pick(lambda q: q.project == first and q.area == "ownership" and _new_kind(q, chosen))
         or pick(lambda q: q.project == first and q.area == "ownership"))
    else:
        pick(lambda q: q.project == first and q.kind in ("walkthrough", "claim_probe"))
        (pick(lambda q: q.project == first and q.area == "ownership" and _new_kind(q, chosen))
         or pick(lambda q: q.project == first and q.area == "ownership"))
    pick(lambda q: q.kind == "adapt")
    pick(lambda q: q.kind in ("contradiction_probe", "requirement"))
    while len(chosen) < SCHEDULE_LIMIT:
        counts = {area: sum(1 for q in chosen if q.area == area) for area in AREAS}
        added = False
        for area in AREAS:
            if counts[area] < 2 and (pick(lambda q, a=area: q.area == a and _new_kind(q, chosen))
                                     or pick(lambda q, a=area: q.area == a)):
                added = True
        if not added:
            break
    # Fill the rest by priority, first with kinds of question not yet planned for that project.
    while len(chosen) < SCHEDULE_LIMIT and pick(lambda q: _new_kind(q, chosen)):
        pass
    while len(chosen) < SCHEDULE_LIMIT and pick(lambda q: True):
        pass
    return chosen


def _new_kind(q: Question, chosen: Sequence[Question]) -> bool:
    return not any(c.kind == q.kind and c.project == q.project for c in chosen)


def plan(prep: Prep) -> List[Dict[str, str]]:
    """The interview plan for the brief: one {"area", "focus"} per planned question, all four areas."""
    items = [{"area": q.area, "focus": one_line(q.reason, REASON_CHARS)} for q in schedule(prep)]
    for area in AREAS:
        if any(item["area"] == area for item in items):
            continue
        entry = {"area": area, "focus": _missing_focus(prep, area)}
        if len(items) < SCHEDULE_LIMIT:
            items.append(entry)
            continue
        counts: Dict[str, int] = {}
        for item in items:
            counts[item["area"]] = counts.get(item["area"], 0) + 1
        for index in range(len(items) - 1, -1, -1):
            if counts[items[index]["area"]] >= 2:
                items[index] = entry
                break
    return items[:SCHEDULE_LIMIT]


def followup(prep: Prep, state: InterviewState, judgement: Judgement) -> Optional[Question]:
    """A deeper question on the same topic after a partial, weak or contradicted answer, or None.

    Partial or weak answers get the probe of the first missed fact (a vague answer gets a generic
    probe that names the question's file); a contradicted answer is asked to explain the mismatch
    with the code. The follow-up keeps the area and level, points `parent_id` at the root question
    and carries the missed facts as its answer key.
    """
    try:
        return _followup(prep, state, judgement)
    except Exception:  # noqa: BLE001 - a follow-up is optional; never break the interview
        if _STRICT:
            raise
        return None


def from_free_text(prep: Prep, text: str) -> Question:
    """A Question built from the interviewer's own wording (kind "free"); never raises."""
    try:
        return _free(prep, text)
    except Exception:  # noqa: BLE001 - odd text must never break `asked`
        if _STRICT:
            raise
        flat = one_line(text if isinstance(text, str) else "", QUESTION_CHARS) or "(no question text)"
        project = prep.projects[0] if prep is not None and prep.projects else None
        return Question(id=_free_id(text if isinstance(text, str) else ""), text=flat,
                        reason="The interviewer's own question.",
                        area="understanding", level=2, project=project.project.name if project else "",
                        repo=project.repo.name if project and project.repo else None, kind="free", facts=[],
                        min_facts=0, evidence=[])


# ========================================================================================= fact helpers


def identifier_group(name: str) -> Optional[List[str]]:
    """The AND-group of terms for an identifier ("applyMove" -> ["apply", "move"]), or None when the
    name is too generic to be a fact (get, run, data, handler, ...)."""
    parts = [t for t in unique(terms(name or "")) if len(t) > 1]
    if not parts:
        return None
    if len(parts) == 1:
        term = parts[0]
        if term in _GENERIC_NAMES or term in textutil.GENERIC_TERMS or len(term) < 3:
            return None
        return parts
    if all(t in _GENERIC_NAMES for t in parts):
        return None
    if len(parts) > 3:
        specific = [t for t in parts if t not in _GENERIC_NAMES]
        parts = (specific + [t for t in parts if t in _GENERIC_NAMES])[:3]
    return parts


def file_group(path: str) -> Optional[List[str]]:
    """The AND-group of terms for a file ("src/store.js" -> ["store"]), or None for generic stems."""
    base = (path or "").rsplit("/", 1)[-1]
    stem = base.lstrip(".").split(".")[0]
    parts = [t for t in unique(terms(stem)) if len(t) > 1]
    if not parts or all(t in _GENERIC_FILES for t in parts):
        return None
    if len(parts) == 1 and len(parts[0]) < 3:
        return None
    return parts[:3]


def identifier_facts(prep: Prep, repo: RepoFacts, qid: str, names: Sequence[str], probe: str = "",
                     history_only: bool = False) -> List[Fact]:
    """Facts for identifier names (symbols or constants on main), each with its definition as evidence.

    Names are split into terms; very generic names are skipped. A name that is not defined on main
    gets no fact (facts always carry repository evidence)."""
    bank = _Bank(prep)
    view = bank.view(repo, None)
    out: List[Fact] = []
    for name in names:
        group = identifier_group(name)
        if group is None:
            continue
        items: List[Optional[Dict[str, Any]]] = []
        for sym in repo_facts.symbols_named(repo, name)[:2]:
            items.append(view.symbol_ev(sym))
        for const in [c for c in repo.constants if c.name == name][:1]:
            items.append(view.code(const.path, const.line))
        fact = bank.fact(qid, "id:" + name, "Names %s" % name, [group], "identifier", items,
                         probe or "Which function or name in the code does that part?", history_only)
        if fact is not None:
            out.append(fact)
    return out


# ============================================================================================== internals


def _safely(fn: Callable, *args: Any) -> None:
    try:
        fn(*args)
    except Exception:  # noqa: BLE001
        if _STRICT:
            raise


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "x"


def _anchor(text: str) -> str:
    return (re.sub(r"[^A-Za-z0-9_.]+", "-", text or "").strip("-") or "x")[:60]


def _nice_date(date: str) -> str:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", date or "")
    if not m or not 1 <= int(m.group(2)) <= 12:
        return date or "an earlier date"
    return "%d %s %s" % (int(m.group(3)), _MONTHS[int(m.group(2)) - 1], m.group(1))


def _and(items: Sequence[str]) -> str:
    items = list(items)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return "%s and %s" % (", ".join(items[:-1]), items[-1])


def _files_phrase(paths: Sequence[str]) -> str:
    paths = list(paths)
    if len(paths) <= 2:
        return _and(paths) or "the code"
    rest = len(paths) - 2
    return "%s, %s and %d other file%s" % (paths[0], paths[1], rest, "" if rest == 1 else "s")


def _project_weight(index: int) -> float:
    if index <= 0:
        return float(heuristics.value("question_project_weight_first"))
    if index == 1:
        return float(heuristics.value("question_project_weight_second"))
    return float(heuristics.value("question_project_weight_later"))


def _prio(kind: str) -> float:
    return float(heuristics.value("question_priority_" + kind))


def _term_groups(found: Sequence[str], skip: Set[str], top: int = 4, pair_from: int = 3) -> List[List[str]]:
    """OR-groups from specific terms: single terms when there are few, else every pair of the top ones
    (so that two of them must be mentioned). Terms the question already contains are left out."""
    kept = [t for t in unique(found) if textutil.fuzzy_member(t, skip) is None][:top]
    if len(kept) >= pair_from:
        return [list(pair) for pair in itertools.combinations(kept, 2)]
    return [[t] for t in kept]


def _drop_echo(facts: List[Fact], text: str) -> List[Fact]:
    """Drop every alternative that the question text itself already satisfies (echoing the question
    must never count as knowing the answer), and facts left without alternatives."""
    pool = textutil.term_set(text)
    out: List[Fact] = []
    for fact in facts:
        groups = [g for g in fact.alternatives if not textutil.group_present(g, pool)]
        if not groups:
            continue
        if len(groups) != len(fact.alternatives):
            fact = dataclasses.replace(fact, alternatives=groups)
        out.append(fact)
    return out


def _topics(q: Question) -> Set[Tuple[str, str, str]]:
    """Commits a history-based question is about (two questions on one commit are never both planned)."""
    if q.kind not in _HISTORY_KINDS and q.kind != "requirement":
        return set()
    for item in q.evidence:
        if item.get("type") == "commit":
            return {("commit", str(item.get("repo")), str(item.get("commit"))[:12])}
    return set()


def _looks_test(path: str) -> bool:
    return bool(_TEST_PATH.search(path or ""))


def _ext(path: str) -> str:
    base = (path or "").rsplit("/", 1)[-1].lower()
    return base[base.rfind("."):] if "." in base[1:] else ""


def _sentence_case(label: str) -> str:
    """'Data quality' -> 'data quality'; acronyms and technology names keep their case."""
    words = (label or "").strip().split()
    if not words:
        return label or ""
    first = words[0]
    keep = _stems("git linux docker python java javascript go rust sql redis postgresql kubernetes rest html css "
                  "unix node typescript")
    if first[:1].isupper() and first[1:].islower() and not set(terms(first)) & keep \
            and not lexicon.tech_mentions(first):
        words[0] = first[:1].lower() + first[1:]
    return " ".join(words)


# ============================================================================================ repo view


class _RepoView(object):
    """Indexes over one repository, built lazily and shared by every builder."""

    def __init__(self, repo: RepoFacts, checker: Any, signals: Any):
        self.repo = repo
        self.name = repo.name
        self.checker = checker
        self.signals = signals
        self.files = {f.path: f for f in repo.files}
        self.by_path: Dict[str, List[Symbol]] = {}
        self.by_name: Dict[str, List[Symbol]] = {}
        for sym in repo.symbols:
            self.by_path.setdefault(sym.path, []).append(sym)
            self.by_name.setdefault(sym.name, []).append(sym)
        self.non_test_names = {s.name for s in repo.symbols if not s.is_test}
        # Terms anyone can see in the final code and README: they cannot prove knowledge of the history.
        self.visible_terms: Set[str] = set(repo.vocabulary or [])
        self.callers: Dict[str, int] = {}
        self.test_callers: Dict[str, int] = {}
        for sym in repo.symbols:
            target = self.test_callers if sym.is_test else self.callers
            for name in sorted(set(sym.calls)):
                if name != sym.name:
                    target[name] = target.get(name, 0) + 1
        self.suspicious_files: Dict[str, List[Tuple[int, int]]] = {}
        self.suspicious_commits: Set[str] = set()
        for span in repo.suspicious:
            m = re.match(r"^<commit:([0-9a-f]{7,40})>$", span.path or "")
            if m:
                self.suspicious_commits.add(m.group(1))
            else:
                self.suspicious_files.setdefault(span.path, []).append((span.start_line, span.end_line))
        self._lines: Dict[str, List[str]] = {}
        self._line_index: Dict[str, Dict[str, int]] = {}
        self._diffs: Optional[Dict[str, CommitDiff]] = None
        self._authors: Optional[Tuple[Dict[str, int], int]] = None

    # -- text ------------------------------------------------------------------------------------

    def lines(self, path: str) -> List[str]:
        if path not in self._lines:
            try:
                self._lines[path] = repo_facts.read_lines(self.repo, path)
            except Exception:  # noqa: BLE001 - unreadable file: no lines
                self._lines[path] = []
        return self._lines[path]

    def body(self, sym: Symbol) -> List[str]:
        return self.lines(sym.path)[max(0, sym.start_line - 1):sym.end_line]

    def suspicious_at(self, path: str, start: int, end: Optional[int] = None) -> bool:
        end = start if end is None else end
        return any(a <= end and start <= b for a, b in self.suspicious_files.get(path, []))

    def suspicious_commit(self, c: Commit) -> bool:
        if any(c.sha.startswith(s) or s.startswith(c.sha) for s in self.suspicious_commits):
            return True
        return sanitize.is_instruction_like(c.subject + "\n" + c.body)

    # -- evidence ----------------------------------------------------------------------------------

    def code(self, path: str, start: int, end: Optional[int] = None) -> Optional[Dict[str, Any]]:
        try:
            return self.checker.code_range(self.name, path, start, end)
        except Exception:  # noqa: BLE001
            return None

    def symbol_ev(self, sym: Symbol) -> Optional[Dict[str, Any]]:
        return self.code(sym.path, sym.start_line, sym.end_line)

    def file_ev(self, path: str, max_lines: int = 40) -> Optional[Dict[str, Any]]:
        info = self.files.get(path)
        if info is None or info.lines <= 0:
            return None
        return self.code(path, 1, min(info.lines, max_lines))

    def commit_ev(self, sha: str) -> Optional[Dict[str, Any]]:
        item = ev.commit(self.name, sha)
        return item if self.checker.is_valid(item) else None

    # -- symbols -----------------------------------------------------------------------------------

    def language(self, path: str) -> str:
        info = self.files.get(path)
        return (info.language or "") if info is not None else ""

    def label(self, sym: Symbol) -> str:
        if sym.container and sym.container != sym.name and sym.kind == "method":
            sep = "::" if self.language(sym.path) in ("c", "cpp") else "."
            return "%s%s%s" % (sym.container, sep, sym.name)
        return sym.name

    def innermost(self, path: str, line: int) -> Optional[Symbol]:
        best: Optional[Symbol] = None
        for sym in self.by_path.get(path, []):
            if sym.start_line <= line <= sym.end_line:
                if best is None or (sym.end_line - sym.start_line) < (best.end_line - best.start_line):
                    best = sym
        return best

    def resolve(self, name: str, near: Optional[str] = None) -> Optional[Symbol]:
        """The non-test symbol with this name, preferring the file `near`."""
        cands = [s for s in self.by_name.get(name, []) if not s.is_test]
        if not cands:
            return None
        cands.sort(key=lambda s: (s.path != near, s.kind not in ("function", "method", "class", "struct"),
                                  s.path, s.start_line))
        return cands[0]

    def calls_in(self, path: str, start: int, end: int, exclude: Iterable[str] = ()) -> List[Tuple[str, int]]:
        """(name, line) of repo functions called in a line range, in order of first call."""
        lines = self.lines(path)
        defs = {(s.start_line, s.name) for s in self.by_path.get(path, [])}
        skip = set(exclude)
        out: List[Tuple[str, int]] = []
        seen: Set[str] = set()
        for number in range(max(1, start), min(end, len(lines)) + 1):
            text = lines[number - 1]
            stripped = text.strip()
            if stripped.startswith(("#", "//", "*", "/*", "--")) and not stripped.startswith("#include"):
                continue
            found = sorted([(m.start(), m.group(1)) for m in _CALL.finditer(text)]
                           + [(m.start(), m.group(1)) for m in _NEW.finditer(text)])
            for _pos, name in found:
                if name in seen or name in skip or name not in self.non_test_names or (number, name) in defs:
                    continue
                seen.add(name)
                out.append((name, number))
        return out

    def callees(self, sym: Symbol) -> List[Tuple[str, int]]:
        """Repo symbols called by `sym`, in the order of their first call in its body."""
        ordered = self.calls_in(sym.path, sym.start_line + 1, sym.end_line, exclude=[sym.name])
        names = {n for n, _l in ordered}
        rest = [(n, 0) for n in sorted(sym.calls) if n not in names and n != sym.name and n in self.non_test_names]
        return ordered + rest

    def constants_used(self, sym: Symbol) -> List[Constant]:
        found = [c for c in self.repo.constants if sym.name in c.used_in]
        found.sort(key=lambda c: (c.path != sym.path, c.path, c.line))
        seen: Set[str] = set()
        out = []
        for c in found:
            if c.name not in seen:
                seen.add(c.name)
                out.append(c)
        return out

    def central(self, kinds: Sequence[str] = ("function", "method"), domain: Optional[Set[str]] = None
                ) -> List[Symbol]:
        """Non-test symbols with a body of 5+ lines and a specific name (or a specific Class.method
        label), most called first; names that share words with the project's description get a bonus."""
        entry_starts = {(e.path, e.start_line) for e in self.repo.entry_points}
        domain = domain or set()
        out = []
        for sym in self.repo.symbols:
            if sym.is_test or sym.kind not in kinds or sym.end_line - sym.start_line + 1 < 5:
                continue
            if sym.name in ("main", "Main") or sym.name == sym.container or sym.name.startswith("~"):
                continue
            group = identifier_group(sym.name)
            if group is None and sym.kind == "method" and sym.container:
                group = identifier_group(sym.container + "_" + sym.name)
            if group is None or (sym.path, sym.start_line) in entry_starts or _AUX_DIR.search(sym.path):
                continue
            out.append(sym)

        def score(s: Symbol) -> int:
            # Calls are matched by name, so a generic name (get, add) also counts calls to dict.get or
            # list.add: such names get no caller credit.
            callers = self.callers.get(s.name, 0) if identifier_group(s.name) is not None else 0
            return callers + 2 * len(set(terms(s.name)) & domain)

        out.sort(key=lambda s: (-score(s), -self.test_callers.get(s.name, 0), -(s.end_line - s.start_line),
                                s.path, s.start_line))
        return out

    def methods_of(self, cls: Symbol) -> List[Symbol]:
        out = [s for s in self.repo.symbols if s.container == cls.name and s.kind == "method" and not s.is_test
               and s.name != cls.name and not s.name.startswith("~")]
        out.sort(key=lambda s: (s.path, s.start_line))
        return out

    # -- files -------------------------------------------------------------------------------------

    def code_kind(self, path: str) -> Optional[str]:
        """'code' or 'test' for a program file (on main or, when deleted, by its extension), else None."""
        info = self.files.get(path)
        if info is not None:
            if info.kind == "test":
                return "test"
            if info.kind == "code" and (info.language or "") not in ("html", "css", "markdown"):
                return "code"
            return None
        if _ext(path) in _CODE_EXTS:
            return "test" if _looks_test(path) else "code"
        return None

    def touches_code(self, c: Commit) -> bool:
        return any(self.code_kind(f.path) == "code" for f in c.files)

    def main_line(self, path: str, text: str) -> Optional[int]:
        """Line on main whose text equals `text` (stripped) and is unique in the file."""
        index = self._line_index.get(path)
        if index is None:
            seen: Dict[str, List[int]] = {}
            for number, line in enumerate(self.lines(path), 1):
                key = line.strip()
                if len(key) >= 6 and sum(ch.isalnum() for ch in key) >= 3:
                    seen.setdefault(key, []).append(number)
            index = {k: v[0] for k, v in seen.items() if len(v) == 1}
            self._line_index[path] = index
        return index.get(text.strip())

    # -- history -----------------------------------------------------------------------------------

    def authors(self) -> Tuple[Dict[str, int], int]:
        """(inserted lines per author, total inserted lines)."""
        if self._authors is None:
            counts: Dict[str, int] = {}
            for c in self.repo.commits:
                key = (c.author_name or c.author_email or "?").strip()
                counts[key] = counts.get(key, 0) + max(0, c.insertions)
            self._authors = (counts, sum(counts.values()))
        return self._authors

    def candidate(self) -> Optional[str]:
        cand = getattr(self.signals, "candidate_author", None) if self.signals is not None else None
        return cand.strip() if isinstance(cand, str) and cand.strip() else None

    def by_candidate(self, c: Commit) -> Optional[bool]:
        """True when the commit is the candidate's, False when someone else's, None when unknown."""
        cand = self.candidate()
        if cand:
            low = cand.lower()
            name, email = c.author_name.strip().lower(), c.author_email.strip().lower()
            return low in (name, email) or (bool(email) and email in low) or (bool(name) and low.startswith(name))
        counts, _total = self.authors()
        return True if len(counts) == 1 else None

    def fix_commits(self) -> List[Commit]:
        out = []
        for c in self.repo.commits:
            if c.parents != 1 or _MERGE_SUBJECT.match(c.subject) or self.suspicious_commit(c):
                continue
            if _fix_strength(c.subject) and self.touches_code(c):
                out.append(c)
        return out

    def change_keyword_commits(self) -> List[Commit]:
        out = []
        for c in self.repo.commits:
            if c.parents != 1 or _MERGE_SUBJECT.match(c.subject) or self.suspicious_commit(c):
                continue
            if _CHANGE.search(c.subject) and self.touches_code(c):
                out.append(c)
        return out

    def diffs(self) -> Dict[str, CommitDiff]:
        """Diffs of the commits history questions may use, at most config.MAX_COMMITS_DIFFED."""
        if self._diffs is None:
            budget = config.MAX_COMMITS_DIFFED
            chosen: List[Commit] = []
            seen: Set[str] = set()
            for c in self.fix_commits() + self.change_keyword_commits():
                if c.sha not in seen and len(chosen) < budget:
                    seen.add(c.sha)
                    chosen.append(c)
            rest = [c for c in self.repo.commits if c.sha not in seen and c.parents == 1 and c.deletions > 0
                    and not _MERGE_SUBJECT.match(c.subject) and not self.suspicious_commit(c)
                    and self.touches_code(c)]
            rest.sort(key=lambda c: (-c.deletions, c.sha))
            for c in rest:
                if len(chosen) >= budget:
                    break
                chosen.append(c)
            out: Dict[str, CommitDiff] = {}
            for c in chosen:
                try:
                    out[c.sha] = repo_facts.commit_diff(self.repo, c.sha)
                except Exception:  # noqa: BLE001
                    continue
            self._diffs = out
        return self._diffs

    def removed_identifiers(self, diff: CommitDiff) -> List[str]:
        """Identifiers of the diff that are gone from main and look like code names (not prose)."""
        removed_text = "\n".join(t for rows in diff.removed.values() for _n, t in rows)
        # One pass over the removed text (not one regex per name: a large rewrite has thousands of names).
        used_names = set(_USED_NAME.findall(removed_text)) | set(_MEMBER_NAME.findall(removed_text)) | \
            {m.group(2) for m in _DECLARED_NAME.finditer(removed_text)}
        out = []
        for name in diff.identifiers_removed[:_MAX_REMOVED_NAMES]:
            if name in _KEYWORDS or len(name) < 3 or identifier_group(name) is None:
                continue
            if _TEST_NAME_START.match(name) or _TEST_NAME_PART.search(name):
                continue   # a deleted test says little about the earlier approach
            shaped = "_" in name.strip("_") or bool(_CAMEL_STEP.search(name)) or (name.isupper() and len(name) >= 3)
            used = name in used_names
            if shaped or used:
                out.append((0 if shaped else 1, -len(identifier_group(name) or []), name))
        # Names that are clearly the project's own (load_books, BOOKS_FILE) before single words (dump).
        return [name for _shape, _size, name in sorted(out)]

    def changed_symbols(self, diff: CommitDiff) -> Tuple[List[Symbol], List[Symbol]]:
        """(functions changed by the commit that still exist on main, tests added or changed by it)."""
        hits: Dict[Tuple[str, int, str], int] = {}
        syms: Dict[Tuple[str, int, str], Symbol] = {}
        for path in sorted(diff.added):
            info = self.files.get(path)
            if info is None or info.kind not in ("code", "test"):
                continue
            for _n, text in diff.added[path]:
                line = self.main_line(path, text)
                if line is None:
                    continue
                sym = self.innermost(path, line)
                if sym is None:
                    continue
                key = (sym.path, sym.start_line, sym.name)
                hits[key] = hits.get(key, 0) + 1
                syms[key] = sym
        ranked = sorted(hits, key=lambda k: (-hits[k], k))
        code = [syms[k] for k in ranked if not syms[k].is_test]
        tests = [syms[k] for k in ranked if syms[k].is_test]
        return code, tests

    def first_lines_of(self, sym_or_path: Any) -> Optional[Dict[str, Any]]:
        if isinstance(sym_or_path, Symbol):
            return self.symbol_ev(sym_or_path)
        return self.file_ev(sym_or_path)


# ============================================================================================ contexts


class _Ctx(object):
    """One project of the interview (most relevant first)."""

    def __init__(self, bank: "_Bank", p: ProjectPrep, index: int):
        self.p = p
        self.index = index
        self.repo = p.repo
        self.project = p.project.name or (p.repo.name if p.repo is not None else "the project")
        self.view = bank.view(p.repo, p.signals) if p.repo is not None else None
        self.key = _slug(p.repo.name if p.repo is not None else self.project)
        self.weight = _project_weight(index)
        self.name_terms = set(terms(self.project)) | set(terms(p.repo.name if p.repo is not None else ""))
        # Words of the project's own description (resume bullets, README summary): what it is about.
        texts = [p.project.tagline or ""] + [b for b in p.project.bullets if not sanitize.is_instruction_like(b)]
        summary = p.repo.readme_summary if p.repo is not None else None
        if summary is not None and self.view is not None and not sanitize.is_instruction_like(summary.text) \
                and not self.view.suspicious_at(summary.path, summary.start_line, summary.end_line):
            texts.append(summary.text)
        self.domain = {t for text in texts for t in terms(text) if len(t) >= 4 and not t[:1].isdigit()
                       and t not in textutil.GENERIC_TERMS and t not in _GENERIC_NAMES and t not in _WEAK
                       and t not in self.name_terms}


# =============================================================================================== bank


class _Bank(object):
    def __init__(self, prep: Prep):
        self.prep = prep
        self.checker = prep.checker
        self.questions: List[Question] = []
        self.ids: Set[str] = set()
        self._views: Dict[int, _RepoView] = {}
        self._fix_cache: Dict[int, List[Tuple[Commit, Dict[str, Any]]]] = {}
        self._req_used: Set[Tuple[str, ...]] = set()   # anchors already used by a requirement question

    def view(self, repo: RepoFacts, signals: Any) -> _RepoView:
        key = id(repo)
        if key not in self._views:
            self._views[key] = _RepoView(repo, self.checker, signals)
        return self._views[key]

    # -- building blocks ---------------------------------------------------------------------------

    def qid(self, ctx: Optional[_Ctx], kind: str, anchor: str) -> str:
        return "q:%s:%s:%s" % (ctx.key if ctx is not None else "job", kind, _anchor(anchor))

    def fact(self, qid: str, tag: str, text: str, groups: Iterable[Optional[Sequence[str]]], kind: str,
             items: Iterable[Optional[Dict[str, Any]]], probe: str, history_only: bool = False) -> Optional[Fact]:
        clean: List[List[str]] = []
        seen: Set[Tuple[str, ...]] = set()
        for group in groups:
            if not group:
                continue
            g = [t for t in group if t]
            if g and tuple(g) not in seen:
                seen.add(tuple(g))
                clean.append(g)
        if not clean:
            return None
        evidence = self.checker.clean([i for i in items if i])
        if not ev.has_repository(evidence):
            return None
        text = one_line(text, FACT_TEXT_CHARS)
        probe = one_line(probe, QUESTION_CHARS)
        if sanitize.is_instruction_like(text):
            text = "A fact from the repository"
        if not probe or sanitize.is_instruction_like(probe):
            probe = "Can you be more specific, with the exact file or function?"
        return Fact(id="%s#%s" % (qid, _anchor(tag)), text=text, alternatives=clean, kind=kind,
                    history_only=history_only, evidence=evidence, probe=probe)

    def emit(self, ctx: Optional[_Ctx], kind: str, qid: str, text: str, reason: str, area: str, level: int,
             facts: List[Optional[Fact]], min_facts: int, items: Iterable[Optional[Dict[str, Any]]],
             priority: float, requirement_id: Optional[str] = None,
             forbidden: Optional[List[str]] = None) -> Optional[Question]:
        if qid in self.ids:
            return None
        text = one_line(text, QUESTION_CHARS)
        reason = one_line(reason, REASON_CHARS)
        if not text or not reason or sanitize.is_instruction_like(text) or sanitize.is_instruction_like(reason):
            return None
        kept: List[Fact] = []
        tags: Set[str] = set()
        for fact in _drop_echo([f for f in facts if f is not None], text):
            if fact.id not in tags:
                tags.add(fact.id)
                kept.append(fact)
        evidence = self.checker.clean([i for i in items if i])
        q = Question(id=qid, text=text, reason=reason, area=area, level=level,
                     project=ctx.project if ctx is not None else "",
                     repo=ctx.repo.name if ctx is not None and ctx.repo is not None else None, kind=kind,
                     facts=kept, min_facts=max(0, min(min_facts, len(kept))), evidence=evidence,
                     requirement_id=requirement_id, priority=round(priority, 4),
                     forbidden_terms=list(forbidden or []))
        self.ids.add(qid)
        self.questions.append(q)
        return q

    def symbol_fact(self, view: _RepoView, qid: str, sym: Symbol, probe: str, text: str = "",
                    history_only: bool = False, extra: Iterable[Optional[Dict[str, Any]]] = ()) -> Optional[Fact]:
        group = identifier_group(sym.name)
        if group is None:
            return None
        label = view.label(sym)
        return self.fact(qid, "sym:%s:%s" % (sym.name, sym.start_line), text or "%s in %s" % (label, sym.path),
                         [group], "identifier", [view.symbol_ev(sym)] + list(extra), probe, history_only)

    def file_fact(self, view: _RepoView, qid: str, path: str, probe: str, text: str = "",
                  extra_groups: Iterable[Optional[Sequence[str]]] = (),
                  extra: Iterable[Optional[Dict[str, Any]]] = ()) -> Optional[Fact]:
        groups = [file_group(path)] + list(extra_groups)
        return self.fact(qid, "file:" + path, text or "The file %s" % path, groups, "file",
                         [view.file_ev(path)] + list(extra), probe)

    def constant_fact(self, view: _RepoView, qid: str, const: Constant, probe: str) -> Optional[Fact]:
        groups: List[Optional[List[str]]] = [identifier_group(const.name)]
        value = _value_group(const.value)
        if value:
            groups.append(value)
        return self.fact(qid, "const:" + const.name, "%s = %s (%s)" % (const.name, one_line(const.value, 40),
                                                                        const.path),
                         groups, "value", [view.code(const.path, const.line)], probe)

    def body_facts(self, view: _RepoView, qid: str, sym: Symbol, subject: str, limit: int = 6) -> List[Fact]:
        """Facts from a function body: the repo functions it calls (in call order), the constants it
        uses and the libraries or distinctive data structures it relies on."""
        facts: List[Fact] = []
        previous: Optional[str] = None
        for name, _line in view.callees(sym):
            target = view.resolve(name, near=sym.path)
            if previous is None:
                probe = "Inside %s, which other function does it call first, and what does that function do?" % subject
            else:
                probe = "Inside %s, what happens right after the call to %s?" % (subject, previous)
            previous = name
            if target is None or len(facts) >= 4:
                continue
            fact = self.symbol_fact(view, qid, target, probe, text="%s calls %s (%s)" % (subject, view.label(target),
                                                                                          target.path))
            if fact is not None:
                facts.append(fact)
        for const in view.constants_used(sym)[:2]:
            fact = self.constant_fact(view, qid, const, "Which named constant does %s depend on, and what is its "
                                                        "value?" % subject)
            if fact is not None:
                facts.append(fact)
        facts.extend(self.library_facts(view, qid, sym, subject)[:2])
        return facts[:limit]

    def library_facts(self, view: _RepoView, qid: str, sym: Symbol, subject: str) -> List[Fact]:
        body = "\n".join(view.body(sym))
        if not body:
            return []
        out: List[Fact] = []
        probe = "Which library or built-in data structure does %s use to do its work, and why that one?" % subject
        span = view.symbol_ev(sym)
        for dep in sorted(view.repo.dependencies, key=lambda d: d.name):
            sites = [(p, n) for p, n in dep.sites if p == sym.path]
            if not sites:
                continue
            names = _imported_names(view, dep.name, sites)
            base = dep.name.replace("node:", "").split("/")[-1]
            if base.lower() in _LIB_SKIP or dep.name.lower() in _LIB_SKIP:
                continue
            used = [n for n in names if re.search(r"(?<![\w$])%s\s*[.(<]" % re.escape(n), body)]
            if view.language(sym.path) in ("c", "cpp") and re.search(r"\b(std::)?%s\b" % re.escape(base), body):
                used.append(base)
            if not used:
                continue
            groups = _LIB_SYNONYMS.get(base) or [identifier_group(base)]
            fact = self.fact(qid, "lib:" + dep.name, "%s uses %s" % (subject, dep.name), groups, "library",
                             [span] + [view.code(p, n) for p, n in sites[:1]], probe)
            if fact is not None:
                out.append(fact)
        for pattern, label, groups in _DS_TOKENS:
            if pattern.search(body):
                fact = self.fact(qid, "ds:" + label, "%s uses %s" % (subject, label), groups, "library", [span],
                                 probe)
                if fact is not None:
                    out.append(fact)
        return out

    # -- overview ----------------------------------------------------------------------------------

    def overview(self, ctx: _Ctx) -> None:
        qid = self.qid(ctx, "overview", "project")
        priority = _prio("overview") * ctx.weight
        if ctx.view is None:
            quotes = [ctx.p.project.title_line] + list(ctx.p.project.bullets[:3])
            items = [ev.resume(q.strip()) for q in quotes if q and q.strip()]
            self.emit(ctx, "overview", qid,
                      "In a few sentences, what does %s do, and how does it work step by step?" % ctx.project,
                      "No repository is linked to %s, so the answer can only be compared with the resume; it shows "
                      "what the candidate can explain on their own." % ctx.project,
                      "understanding", 2, [], 0, items, priority)
            return
        view = ctx.view
        entry, calls = _best_entry(view)
        facts: List[Optional[Fact]] = []
        purpose, purpose_ev = _purpose_terms(view, ctx)
        if purpose:
            facts.append(self.fact(qid, "purpose", "what it is for: %s" % ", ".join(purpose), [[t] for t in purpose],
                                   "concept", [purpose_ev], "What is %s for, and who would use it?" % ctx.project))
        items: List[Optional[Dict[str, Any]]] = [purpose_ev]
        if entry is not None:
            items.append(view.code(entry.path, entry.start_line, entry.end_line))
            facts.append(self.file_fact(view, qid, entry.path, "Which file does the program start from, and what "
                                                                "does it set up first?",
                                        text="The program starts in %s" % entry.path))
            previous = None
            for name, _line in calls:
                target = view.resolve(name, near=entry.path)
                if previous is None:
                    probe = "When %s runs, which function does it call first, and what does that do?" % entry.path
                else:
                    probe = "When %s runs, what happens right after the call to %s?" % (entry.path, previous)
                previous = name
                if target is None:
                    continue
                fact = self.symbol_fact(view, qid, target, probe,
                                        text="%s calls %s (%s)" % (entry.path, view.label(target), target.path))
                if fact is not None:
                    facts.append(fact)
                if sum(1 for f in facts if f is not None and f.kind == "identifier") >= 3:
                    break
            when = "%s runs" % entry.path
            reason = ("Opening question: checks that the candidate can explain what %s does and how %s starts it "
                      "(level 2)." % (ctx.project, entry.path))
        else:
            when = "it runs"
            reason = "Opening question: checks that the candidate can explain what %s does and how (level 2)." % (
                ctx.project)
        if view.repo.commits:
            items.append(view.commit_ev(view.repo.commits[-1].sha))
        text = "In a few sentences, what does %s do, and what happens step by step when %s?" % (ctx.project, when)
        self.emit(ctx, "overview", qid, text, reason, "understanding", 2, facts, 2, items, priority)

    # -- walkthrough -------------------------------------------------------------------------------

    def walkthroughs(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        cands = view.central(domain=ctx.domain) or view.central(("function", "method", "class", "struct"),
                                                                domain=ctx.domain)
        built: List[Tuple[int, int, Symbol, str, List[Fact]]] = []
        names: Set[str] = set()
        for rank, sym in enumerate(cands[:10]):
            if sym.name in names:
                continue
            names.add(sym.name)
            label = view.label(sym)
            qid = self.qid(ctx, "walkthrough", "%s:%s" % (sym.path, sym.name))
            facts = self.body_facts(view, qid, sym, label)
            text = ("Walk me through %s in %s: what does it take in, what does it do, and what does it return or "
                    "change?" % (label, sym.path))
            facts = _drop_echo(facts, text)
            if facts:
                built.append((0 if len(facts) >= 2 else 1, rank, sym, qid, facts))
        built.sort(key=lambda b: (b[0], b[1]))
        for _tier, _rank, sym, qid, facts in built[:2]:
            label = view.label(sym)
            n = view.callers.get(sym.name, 0)
            used = ("it is called from %d other place%s" % (n, "" if n == 1 else "s")) if n else \
                "it is one of its larger functions"
            self.emit(ctx, "walkthrough", qid,
                      "Walk me through %s in %s: what does it take in, what does it do, and what does it return or "
                      "change?" % (label, sym.path),
                      "Understanding: %s is a central part of %s (%s); a step-by-step account shows real knowledge."
                      % (label, ctx.project, used),
                      "understanding", 2, facts, 2, [view.symbol_ev(sym)], _prio("walkthrough") * ctx.weight)

    # -- history: fixes ----------------------------------------------------------------------------

    def fix_candidates(self, ctx: _Ctx) -> List[Tuple[Commit, Dict[str, Any]]]:
        """Fix commits of a project with what is known about each, best first (cached)."""
        view = ctx.view
        if view is None:
            return []
        key = id(view)
        if key in self._fix_cache:
            return self._fix_cache[key]
        diffs = view.diffs()
        claims = [b for b in ctx.p.project.bullets if _is_fix_claim(b) and not sanitize.is_instruction_like(b)]
        threshold = int(heuristics.value("question_fix_claim_overlap"))
        scored = []
        for c in view.fix_commits():
            diff = diffs.get(c.sha)
            changed, tests = view.changed_symbols(diff) if diff is not None else ([], [])
            text_terms = set(terms(c.subject + " " + c.body[:300]))
            for path in [f.path for f in c.files]:
                text_terms.update(terms(path.rsplit("/", 1)[-1].split(".")[0]))
            for sym in changed + tests:
                text_terms.update(terms(sym.name))
            best_claim, best_overlap = None, set()
            for bullet in claims:
                overlap = {t for t in set(terms(bullet)) & text_terms
                           if t not in _CLAIM_SKIP and t not in _WEAK and t not in textutil.GENERIC_TERMS
                           and t not in ctx.name_terms and len(t) >= 3}
                if len(overlap) >= threshold and len(overlap) > len(best_overlap):
                    best_claim, best_overlap = bullet, overlap
            own = view.by_candidate(c)
            strong = 1 if _fix_strength(c.subject) >= 2 else 0
            info = {"diff": diff, "changed": changed, "tests": tests, "claim": best_claim, "overlap": best_overlap,
                    "own": own}
            order = (0 if best_claim else 1, 0 if own is not False else 1, -strong, -(len(changed) + len(tests)),
                     c.timestamp, c.sha)
            scored.append((order, c, info))
        scored.sort(key=lambda s: s[0])
        self._fix_cache[key] = [(c, info) for _o, c, info in scored]
        return self._fix_cache[key]

    def fix_facts(self, ctx: _Ctx, qid: str, c: Commit, info: Dict[str, Any], skip: Set[str],
                  neutral: bool) -> List[Optional[Fact]]:
        view = ctx.view
        date = _nice_date(c.date)
        commit_item = view.commit_ev(c.sha)
        facts: List[Optional[Fact]] = []
        groups = _subject_groups(c, set(ctx.name_terms), view.visible_terms, skip)
        if groups:
            facts.append(self.fact(qid, "symptom",
                                   _subject_fact_text(c, set(ctx.name_terms), skip, "the problem the commit fixed"),
                                   groups, "history", [commit_item],
                                   "What input or situation made the problem show up before the change on %s?" % date,
                                   history_only=True))
        for sym in info["changed"][:2]:
            facts.append(self.symbol_fact(view, qid, sym, "Which function in %s did that change touch, and what "
                                                          "does it do differently now?" % sym.path,
                                          text="the fix changed %s in %s" % (view.label(sym), sym.path),
                                          extra=[commit_item]))
        added = self.added_names(view, info["diff"], exclude={s.name for s in info["changed"]})
        for sym in added[:2]:
            facts.append(self.symbol_fact(view, qid, sym, "What new function or name did that change add in %s, and "
                                                          "why?" % sym.path,
                                          text="the fix added %s in %s" % (view.label(sym), sym.path),
                                          extra=[commit_item]))
        for test in info["tests"][:1]:
            specific = [t for t in unique(terms(test.name)) if t not in _GENERIC_NAMES and len(t) >= 3
                        and t not in ("test", "tests")]
            test_groups = [["test", t] for t in specific[:4] if textutil.fuzzy_member(t, skip) is None]
            facts.append(self.fact(qid, "test:" + test.name, "a test was added with the fix: %s in %s" % (
                test.name, test.path), test_groups, "identifier", [view.symbol_ev(test), commit_item],
                ("Which test was added with that change, and what does it check?" if neutral else
                 "Which test did you add with that change, and what does it check?")))
        for name in view.removed_identifiers(info["diff"])[:2] if info["diff"] is not None else []:
            facts.append(self.fact(qid, "removed:" + name, "removed by the fix (no longer on main): %s" % name,
                                   [identifier_group(name)], "history", [commit_item],
                                   "What did the code use before the change on %s, and why was it dropped?" % date,
                                   history_only=True))
        return facts

    def added_names(self, view: _RepoView, diff: Optional[CommitDiff], exclude: Set[str]) -> List[Symbol]:
        if diff is None:
            return []
        added_text = "\n".join(t for rows in diff.added.values() for _n, t in rows)
        out = []
        for name in diff.identifiers_added:
            if name in exclude or name in _KEYWORDS or identifier_group(name) is None:
                continue
            sym = view.resolve(name)
            # Only a function or class the commit DEFINED was added by it; one it merely calls was not.
            if sym is not None and _defines(added_text, name):
                out.append(sym)
        out.sort(key=lambda s: (-view.callers.get(s.name, 0), s.path, s.start_line))
        return out

    def added_constants(self, view: _RepoView, diff: Optional[CommitDiff]) -> List[Constant]:
        """Named constants that the commit introduced and that are still on main."""
        if diff is None:
            return []
        added = set(diff.identifiers_added)
        out = [c for c in view.repo.constants if c.name in added and identifier_group(c.name) is not None
               and view.code_kind(c.path) == "code"]
        out.sort(key=lambda c: (c.path, c.line))
        seen: Set[str] = set()
        unique_out = []
        for c in out:
            if c.name not in seen:
                seen.add(c.name)
                unique_out.append(c)
        return unique_out

    def history_fix(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        made = 0
        for c, info in self.fix_candidates(ctx):
            if made >= 3:
                break
            own = info["own"]
            neutral = own is not True
            files = _changed_code_files(view, c)
            date = _nice_date(c.date)
            qid = self.qid(ctx, "history_fix", c.sha[:7])
            if info["claim"]:
                topic = _claim_topic(info["claim"], info["overlap"])
                text = ("Your resume mentions fixing %s. What exactly was wrong in the code, and what did you change?"
                        % topic)
                priority = _prio("history_fix_claim")
            elif neutral:
                verb = "were" if len(files) > 1 else "was"
                text = ("On %s, %s %s changed to fix a problem. What was going wrong, and how was it found?"
                        % (date, _files_phrase(files), verb))
                priority = _prio("history_fix")
            else:
                text = ("On %s you changed %s to fix a problem. What was going wrong, and how did you find it?"
                        % (date, _files_phrase(files)))
                priority = _prio("history_fix")
            if own is False:
                priority *= float(heuristics.value("question_other_author_weight"))
            if not _safe_history_text(text, c, view, info["diff"]):
                continue
            skip = textutil.term_set(text)
            facts = self.fix_facts(ctx, qid, c, info, skip, neutral)
            items = [view.commit_ev(c.sha)] + [view.symbol_ev(s) for s in info["changed"][:2]]
            if info["claim"]:
                items.append(ev.resume(info["claim"]))
            reason = ("Ownership: the fix of %s in %s is hard to explain for someone who did not make it."
                      % (date, _files_phrase(files[:1])))
            if self.emit(ctx, "history_fix", qid, text, reason, "ownership", 3, facts, 2, items,
                         priority * ctx.weight):
                made += 1

    # -- history: changes of approach --------------------------------------------------------------

    def history_change(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        diffs = view.diffs()
        fixes = {c.sha for c, _i in self.fix_candidates(ctx)}
        need = int(heuristics.value("question_change_removed_identifiers"))
        scored = []
        for c in view.repo.commits:
            if c.sha in fixes or c.sha not in diffs or c.parents != 1:
                continue
            diff = diffs[c.sha]
            removed = view.removed_identifiers(diff)
            keyword = bool(_CHANGE.search(c.subject))
            if not keyword and len(removed) < need:
                continue
            scored.append(((-len(removed), 0 if keyword else 1, c.timestamp, c.sha), c, diff, removed))
        scored.sort(key=lambda s: s[0])
        built = []
        for order, c, diff, removed in scored:
            own = view.by_candidate(c)
            # The file that held the earlier approach: it must have lost lines in this commit.
            code_files = [f for f in c.files if view.code_kind(f.path) == "code" and f.deleted > 0]
            if not code_files or sum(f.deleted for f in code_files) < 3:
                continue
            code_files.sort(key=lambda f: (-(max(0, f.added) + max(0, f.deleted)), -max(0, f.deleted), f.path))
            path = code_files[0].path
            date = _nice_date(c.date)
            qid = self.qid(ctx, "history_change", c.sha[:7])
            why = "why did you change it?" if own is True else "why was it changed?"
            if path in view.files:
                text = ("On %s the code in %s moved away from an earlier approach. What did the earlier version do, "
                        "and %s" % (date, path, why))
            else:  # the file itself was replaced and no longer exists
                text = "On %s %s was replaced by new code. What did it do, and %s" % (date, path, why)
            if not _safe_history_text(text, c, view, diff):
                continue
            skip = textutil.term_set(text)
            commit_item = view.commit_ev(c.sha)
            facts: List[Optional[Fact]] = []
            for name in removed[:3]:
                facts.append(self.fact(qid, "removed:" + name, "the earlier version used %s (gone from main)" % name,
                                       [identifier_group(name)], "history", [commit_item],
                                       "What was the earlier code in %s built around before %s?" % (path, date),
                                       history_only=True))
            changed, _tests = view.changed_symbols(diff)
            added = self.added_names(view, diff, exclude=set())
            for sym in (added + [s for s in changed if s not in added])[:2]:
                facts.append(self.symbol_fact(view, qid, sym, "What took the place of the earlier code, and where is "
                                                              "it now?",
                                              text="the change added or reworked %s in %s" % (view.label(sym),
                                                                                              sym.path),
                                              extra=[commit_item]))
            for const in self.added_constants(view, diff)[:1]:
                facts.append(self.constant_fact(view, qid, const, "Which named value did that change introduce, and "
                                                                  "why that value?"))
            groups = _subject_groups(c, set(ctx.name_terms), view.visible_terms, skip)
            if groups:
                facts.append(self.fact(qid, "subject", "the commit message: %s" % one_line(c.subject, 120), groups,
                                       "history", [commit_item],
                                       "In your own words, what was the earlier approach, and what replaced it?",
                                       history_only=True))
            kept = _drop_echo([f for f in facts if f is not None], text)
            if len(kept) < 2:
                continue   # too little to tell a real account from a guess
            area = "design_reasoning" if _DECISION.search(c.subject) else "ownership"
            priority = _prio("history_change") * ctx.weight
            if own is False:
                priority *= float(heuristics.value("question_other_author_weight"))
            items = [commit_item] + [view.symbol_ev(s) for s in changed[:1]]
            reason = ("History: the change of %s replaced earlier code in %s; only its author is likely to remember "
                      "what it was and why it went." % (date, path))
            built.append(((-sum(1 for f in kept if f.history_only), -len(kept)) + order, qid, text, reason, area,
                          kept, items, priority))
        built.sort(key=lambda b: b[0])
        for _key, qid, text, reason, area, kept, items, priority in built[:3]:
            self.emit(ctx, "history_change", qid, text, reason, area, 3, kept, 2, items, priority)

    # -- history: order ----------------------------------------------------------------------------

    def history_order(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None or not view.repo.commits:
            return
        commits = view.repo.commits
        counts, total = view.authors()
        if _is_team(view):
            return
        qid = self.qid(ctx, "history_order", "first")
        text = "Which part of %s did you write first, and what came after that?" % ctx.project
        bulk = _looks_bulk(view, ctx.p.signals)
        if bulk or len(commits) < 4:
            if not bulk:
                return
            items = [view.commit_ev(c.sha) for c in commits[:2]]
            facts_b = self.first_commit_facts(ctx, qid, commits[:2], textutil.term_set(text))
            self.emit(ctx, "history_order", qid, text,
                      "Ownership: the history of %s is too short to show how it was built, so the candidate's own "
                      "account of the order matters." % ctx.project,
                      "ownership", 2, facts_b, 1 if facts_b else 0, items, _prio("history_order_bulk") * ctx.weight)
            return
        share = float(heuristics.value("question_history_early_share"))
        early_n = max(1, int(round(len(commits) * share + 0.4999)))
        early = commits[:early_n]
        first_added: Dict[str, int] = {}
        for i, c in enumerate(commits):
            for f in c.files:
                if f.path not in first_added and f.added > 0 and view.code_kind(f.path) == "code":
                    first_added[f.path] = i
        all_code = [p for p in first_added]
        early_files = sorted(p for p, i in first_added.items() if i < early_n)
        if not early_files or len(early_files) >= 0.8 * max(1, len(all_code)):
            return
        facts: List[Optional[Fact]] = []
        seen: Set[Tuple[str, ...]] = set()
        for path in early_files:
            group = file_group(path)
            if group is None or tuple(group) in seen:
                continue
            seen.add(tuple(group))
            first_commit = commits[first_added[path]]
            items_f = [view.file_ev(path) if path in view.files else None, view.commit_ev(first_commit.sha)]
            # A file name is visible in today's code: it shows knowledge of the code, not of the order.
            facts.append(self.fact(qid, "early:" + path, "%s was written in the first commits (%s)" % (
                path, first_commit.date), [group], "file", items_f,
                "What was the very first piece of %s that worked, and in which file was it?" % ctx.project))
            if len(seen) >= 4:
                break
        facts.extend(self.first_commit_facts(ctx, qid, early[:2], textutil.term_set(text)))
        items = [view.commit_ev(c.sha) for c in early[:2]]
        self.emit(ctx, "history_order", qid, text,
                  "Ownership: the order in which %s was written is visible only in its history." % ctx.project,
                  "ownership", 2, facts, 1, items, _prio("history_order") * ctx.weight)

    def sql_facts(self, view: _RepoView, qid: str, path: str) -> Tuple[List[Fact], List[Dict[str, Any]]]:
        """Facts for 'show me one SQL query in <path>': the tables its queries use, and how a query
        works or is made fast (join, subquery, index, order, limit, ...). Any query of the file counts."""
        tables: List[str] = []
        sites: List[int] = []
        for number, line in enumerate(view.lines(path), 1):
            for match in _SQL_TABLE.finditer(line):
                name = match.group(1)
                if name.upper() in _SQL_WORDS or name in tables:
                    continue
                tables.append(name)
                sites.append(number)
        if not tables:
            return [], []
        items = [view.checker.code_range(view.name, path, line, line) for line in sites[:2]]
        items = [i for i in items if i]
        groups = [terms(t) for t in tables[:6] if terms(t)]
        facts: List[Fact] = []
        table_fact = self.fact(qid, "sql-tables", "a table the queries in %s use: %s" % (path, ", ".join(tables[:4])),
                               groups, "identifier", items,
                               "Which table does that query read, and what does one row of it hold?")
        if table_fact is not None:
            facts.append(table_fact)
        technique = self.fact(qid, "sql-technique", "how the query works or is made fast (join, subquery, index, "
                              "ordering, limit)", [terms(w) for w in _SQL_TECHNIQUE_WORDS], "concept", items,
                              "What in that query decides which rows come back, and what would you add to keep it "
                              "fast on a large table?")
        if technique is not None:
            facts.append(technique)
        return facts, items

    def first_commit_facts(self, ctx: _Ctx, qid: str, commits: List[Commit], skip: Set[str]) -> List[Fact]:
        """'What the first commits were about', from commit-message words that today's code does not show
        (a reader of the final code cannot know them). Empty when every word is visible in the code."""
        view = ctx.view
        out: List[Fact] = []
        for index, c in enumerate(commits):
            if view.suspicious_commit(c):
                continue
            groups = _term_groups(_subject_terms(c, set(ctx.name_terms) | view.visible_terms), skip)
            if not groups:
                continue
            fact = self.fact(qid, "first-commit-%d" % index, "an early commit: %s" % one_line(c.subject, 100),
                             groups, "history", [view.commit_ev(c.sha)],
                             "What did the very first version of %s do, before the rest was added?" % ctx.project,
                             history_only=True)
            if fact is not None:
                out.append(fact)
        return out

    # -- team --------------------------------------------------------------------------------------

    def team_part(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None or not view.repo.commits or not _is_team(view):
            return
        counts, total = view.authors()
        people = len(counts)
        n_authors = getattr(ctx.p.signals, "n_authors", None) if ctx.p.signals is not None else None
        if isinstance(n_authors, int) and n_authors >= 2:
            people = n_authors
        qid = self.qid(ctx, "team_part", "authors")
        cand = view.candidate()
        facts: List[Optional[Fact]] = []
        if cand:
            lines: Dict[str, int] = {}
            for c in view.repo.commits:
                if view.by_candidate(c):
                    for f in c.files:
                        if f.path in view.files and f.added > 0 and view.code_kind(f.path) in ("code", "test"):
                            lines[f.path] = lines.get(f.path, 0) + f.added
            for path in sorted(lines, key=lambda p: (-lines[p], p))[:3]:
                syms = [s for s in view.by_path.get(path, []) if not s.is_test and s.kind in ("class", "struct",
                                                                                                "interface")]
                facts.append(self.file_fact(view, qid, path, "Which classes or files in %s did you write the most "
                                                             "of?" % ctx.project,
                                            text="The candidate's commits added most lines to %s" % path,
                                            extra_groups=[identifier_group(s.name) for s in syms[:2]]))
        firsts: Dict[str, Commit] = {}
        for c in view.repo.commits:
            key = (c.author_name or c.author_email or "?").strip()
            firsts.setdefault(key, c)
        top = sorted(counts, key=lambda a: (-counts[a], a))[:3]
        items = [view.commit_ev(firsts[a].sha) for a in top if a in firsts]
        text = ("%s has commits from %d people. Which parts did you write yourself, and which did others write?"
                % (ctx.project, people))
        self.emit(ctx, "team_part", qid, text,
                  "Ownership: %d people committed to %s; the candidate's account of their own part can be checked "
                  "against the history." % (people, ctx.project),
                  "ownership", 2, facts, 1, items, _prio("team_part") * ctx.weight)

    # -- constants ---------------------------------------------------------------------------------

    def constant_why(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        bullets = " ".join(b for b in ctx.p.project.bullets if not sanitize.is_instruction_like(b))
        flat_bullets = re.sub(r"\s+", "", bullets)
        scored = []
        seen: Set[str] = set()
        for const in view.repo.constants:
            if const.name in seen or not _is_numeric(const.value) or not re.search(r"[A-Za-z]", const.name):
                continue
            if set(terms(const.name)) & _stems("port version") or _unit_conversion(const.value):
                continue
            users = [n for n in const.used_in if n in view.non_test_names]
            if not users or view.code_kind(const.path) != "code":
                continue
            seen.add(const.name)
            value = re.sub(r"\s+", "", const.value)
            mentioned = 1 if len(value) >= 2 and re.search(r"(?<![\d.])%s(?![\d.])" % re.escape(value),
                                                           flat_bullets) else 0
            origin = _origin_commit(view, const)
            scored.append(((-mentioned, 0 if origin else 1, -len(users), const.path, const.line), const, users,
                           origin))
        scored.sort(key=lambda s: s[0])
        built = []
        for order, const, users, origin in scored[:8]:
            qid = self.qid(ctx, "constant_why", const.name)
            value = one_line(const.value, 40)
            text = ("%s is set to %s in %s. Why that value, and what would change if it were much smaller or larger?"
                    % (const.name, value, const.path))
            facts: List[Optional[Fact]] = []
            if origin is not None:
                skip = textutil.term_set(text) | set(terms(const.name))
                groups = _term_groups([t for t in _subject_terms(origin, ctx.name_terms) if t != value], skip)
                if groups:
                    facts.append(self.fact(qid, "origin", "The value came with the change of %s: %s" % (
                        origin.date, one_line(origin.subject, 120)), groups, "history", [view.commit_ev(origin.sha)],
                        "What made you settle on that number when you introduced it?", history_only=True))
            first_user: Optional[Symbol] = None
            for name in sorted(users, key=lambda n: (-view.callers.get(n, 0), n))[:3]:
                sym = view.resolve(name, near=const.path)
                if sym is None:
                    continue
                first_user = first_user or sym
                facts.append(self.symbol_fact(view, qid, sym, "Which function uses %s, and what does it do with "
                                                              "it?" % const.name,
                                              text="%s uses %s" % (view.label(sym), const.name)))
            purpose = _comment_terms(view, const)
            if purpose:
                facts.append(self.fact(qid, "purpose", "What %s controls: %s" % (const.name, ", ".join(purpose)),
                                       [[t] for t in purpose], "concept", [view.code(const.path, const.line)],
                                       "What part of the program's behaviour does %s limit or control?" % const.name))
            items = [view.code(const.path, const.line)] + ([view.symbol_ev(first_user)] if first_user else [])
            kept = _drop_echo([f for f in facts if f is not None], text)
            built.append(((order[0], 0 if kept else 1) + order[1:], const, qid, text, kept, items))
        built.sort(key=lambda b: b[0])
        for _order, const, qid, text, kept, items in built[:3]:
            self.emit(ctx, "constant_why", qid, text,
                      "Design reasoning: the value of %s is a decision the author made; the reasons behind it are "
                      "hard to make up." % const.name,
                      "design_reasoning", 3, kept, 1, items, _prio("constant_why") * ctx.weight)

    # -- dependencies ------------------------------------------------------------------------------

    def dependency_why(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        repo = view.repo
        language = repo.primary_language or ""
        dep_names = {d.name.lower() for d in repo.dependencies}
        notable: List[Tuple[str, str, str, Optional[str], Any]] = []   # (display, purpose, category, alt, dep)
        external = []
        for dep in sorted(repo.dependencies, key=lambda d: d.name):
            sites = [(p, n) for p, n in dep.sites if view.code_kind(p) == "code"]
            if not sites:
                continue
            key = _notable_key(view, dep, sites, language)
            if key is not None:
                display, purpose, category = _NOTABLE_STD[key]
                alt = _alternative(category, language, {key, dep.name.lower()} | dep_names)
                if alt:
                    notable.append((display, purpose, category, alt, dep))
                continue
            if not dep.stdlib and not _TOOLING_DEPS.match(dep.name.lower()):
                external.append(dep)
        for dep in external:
            found = [(cat, canon) for cat in sorted(lexicon.TECH) for canon in sorted(lexicon.TECH[cat])
                     if dep.name.lower() in lexicon.TECH[cat][canon] and cat not in ("language", "deployment")]
            if found:
                category, canon = found[0]
                purpose = {"database": "storage", "web_framework": "the HTTP layer", "frontend": "the interface",
                           "test_framework": "the tests", "auth": "authentication", "queue": "background work"}.get(
                    category, "this part")
                alt = _alternative(category, language, {canon, dep.name.lower()} | dep_names)
                notable.append((dep.name, purpose, category, alt, dep))
            else:
                notable.append((dep.name, "", "", None, dep))
        for display, purpose, category, alt, dep in notable[:2]:
            qid = self.qid(ctx, "dependency_why", dep.name)
            if alt and purpose:
                text = "Why did you use %s for %s instead of %s?" % (display, purpose, _TECH_DISPLAY.get(alt, alt))
            else:
                text = "Why did you use %s in %s, and what would you have had to write yourself without it?" % (
                    display, ctx.project)
            facts, items = self.dependency_facts(view, qid, dep)
            self.emit(ctx, "dependency_why", qid, text,
                      "Design reasoning: choosing %s is a decision the author made; the reasons show whether they "
                      "made it." % display,
                      "design_reasoning", 3, facts, 1, items, _prio("dependency_why") * ctx.weight)
        code_files = [f for f in repo.files if f.kind == "code"]
        if not external and code_files:
            self.stdlib_only(ctx)

    def dependency_facts(self, view: _RepoView, qid: str, dep: Any) -> Tuple[List[Optional[Fact]], List[Any]]:
        sites = [(p, n) for p, n in dep.sites if view.code_kind(p) == "code"]
        facts: List[Optional[Fact]] = []
        items: List[Optional[Dict[str, Any]]] = [view.code(p, n) for p, n in sites[:3]]
        probe = "Which files or functions in the code rely on it, and what do they use it for?"
        for path in sorted({p for p, _n in sites})[:2]:
            facts.append(self.file_fact(view, qid, path, probe, text="%s imports %s" % (path, dep.name)))
            names = _imported_names(view, dep.name, [(p, n) for p, n in sites if p == path])
            users = []
            for sym in view.by_path.get(path, []):
                if sym.is_test or sym.kind not in ("function", "method"):
                    continue
                body = "\n".join(view.body(sym))
                if any(re.search(r"(?<![\w$])%s\b" % re.escape(n), body) for n in names):
                    users.append(sym)
            users.sort(key=lambda s: (-(s.end_line - s.start_line), s.start_line))
            for sym in users[:1]:
                facts.append(self.symbol_fact(view, qid, sym, probe, text="%s uses %s" % (view.label(sym), dep.name)))
        return facts, items

    def stdlib_only(self, ctx: _Ctx) -> None:
        view = ctx.view
        qid = self.qid(ctx, "dependency_why", "stdlib")
        infra = _stems("router route json parse parser runner server http cache queue pool serialize format "
                       "template render store storage log lexer tokenizer scheduler")
        cands = view.central(("function", "method", "class", "struct"))
        picked = [s for s in cands if set(terms(s.name)) & infra][:2]
        picked += [s for s in cands if s not in picked][:max(0, 3 - len(picked))]
        facts: List[Optional[Fact]] = []
        for sym in picked[:3]:
            facts.append(self.symbol_fact(view, qid, sym, "Which part of %s would a library have replaced, and "
                                                          "where is it in the code?" % ctx.project))
        items = [view.symbol_ev(s) for s in picked[:2]]
        if not any(items):
            items = [view.file_ev(f.path) for f in view.repo.files if f.kind == "code"][:1]
        self.emit(ctx, "dependency_why", qid,
                  "You built %s without external libraries. What was the hardest part to write yourself, and what "
                  "would a library have given you?" % ctx.project,
                  "Design reasoning: %s uses no external libraries, so the candidate wrote the infrastructure "
                  "themselves." % ctx.project,
                  "design_reasoning", 3, facts, 1, items, _prio("dependency_why") * ctx.weight * 0.9)

    # -- structure ---------------------------------------------------------------------------------

    def structure_why(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        parts = _parts(view)
        if len(parts) < 2:
            return
        top = parts[:3]
        names = [display for display, _paths, _lines, _syms in top]
        qid = self.qid(ctx, "structure_why", "parts")
        if len(parts) <= 3:
            text = "Why is %s split into %s? What does each part own?" % (ctx.project, _and(names))
        else:
            text = "Why is %s split into parts such as %s? What does each part own?" % (ctx.project, _and(names))
        facts: List[Optional[Fact]] = []
        items: List[Optional[Dict[str, Any]]] = []
        for display, paths, _lines, syms in top:
            groups = [identifier_group(s.name) for s in syms[:3]]
            items.append(view.symbol_ev(syms[0]) if syms else view.file_ev(paths[0]))
            facts.append(self.fact(qid, "part:" + display, "%s holds %s" % (display, ", ".join(view.label(s)
                                                                                           for s in syms[:3])),
                                   groups, "identifier", [view.symbol_ev(s) for s in syms[:2]],
                                   "What lives in %s, and which other part calls into it?" % display))
        self.emit(ctx, "structure_why", qid, text,
                  "Design reasoning: checks that the candidate can explain how %s is divided and why." % ctx.project,
                  "design_reasoning", 3, facts, 2, items, _prio("structure_why") * ctx.weight)

    # -- adapt (level 4) ---------------------------------------------------------------------------

    def adapt(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        kind = _project_type(view)
        constraint, component_words, technique_words = _ADAPT[kind]
        component, comp_ev, related = _component(view, component_words)
        if component is None:
            return
        qid = self.qid(ctx, "adapt", component)
        text = "How would you change %s if %s?" % (component, constraint)
        facts: List[Optional[Fact]] = []
        for sym in related[:3]:
            facts.append(self.symbol_fact(view, qid, sym, "Which parts of %s would you have to touch first, and "
                                                          "why?" % component))
        groups = [terms(w) for w in technique_words.split()] + _ADAPT_GROUPS_EXTRA.get(kind, [])
        facts.append(self.fact(qid, "technique", "a concrete technique for that constraint (for example %s)"
                               % ", ".join(technique_words.split()[:4]), groups, "concept", [comp_ev],
                               "What would break first under that constraint, and what exactly would you change in "
                               "%s to deal with it?" % component))
        self.emit(ctx, "adapt", qid, text,
                  "Level 4: asks how %s would change under a new constraint, which needs a real model of the code."
                  % component,
                  "design_reasoning", 4, facts, 1, [comp_ev], _prio("adapt") * ctx.weight)

    # -- claims ------------------------------------------------------------------------------------

    def claim_probes(self, ctx: _Ctx) -> None:
        view = ctx.view
        if view is None:
            return
        made = 0
        for index, check in enumerate(ctx.p.claims):
            if made >= 3:
                break
            if check.status != "verified" or sanitize.is_instruction_like(check.claim):
                continue
            code_items = [i for i in self.checker.clean(list(check.evidence)) if i.get("type") == "code"
                          and i.get("repo") == view.name]
            if not code_items:
                continue
            qid = self.qid(ctx, "claim_probe", "c%d" % index)
            excerpt = _excerpt(check.claim, 90)
            if set(terms(check.claim)) & _stems("test tests tested testing coverage"):
                text = "Your resume says: '%s'. Which of those tests matters most to you, and what does it check?" % (
                    excerpt)
            else:
                text = "Your resume says: '%s'. Where in the code does that happen, and how does it work?" % excerpt
            facts: List[Optional[Fact]] = []
            probe = "Which file or function implements that, and what does it do step by step?"
            seen_paths: Set[str] = set()
            for item in code_items[:3]:
                path = item["path"]
                if view.code_kind(path) not in ("code", "test"):
                    continue
                if path not in seen_paths:
                    seen_paths.add(path)
                    facts.append(self.file_fact(view, qid, path, probe, extra=[item]))
                inside = [s for s in view.by_path.get(path, []) if not s.is_test and s.kind in ("function", "method")
                          and s.start_line <= item["end_line"] and item["start_line"] <= s.end_line]
                inside.sort(key=lambda s: (-(min(s.end_line, item["end_line"]) - max(s.start_line,
                                                                                       item["start_line"])),
                                           s.start_line))
                for sym in inside[:1]:
                    facts.append(self.symbol_fact(view, qid, sym, probe))
            items = [ev.resume(check.claim)] + code_items[:3]
            if self.emit(ctx, "claim_probe", qid, text,
                         "Understanding: the repository backs this resume claim; checks that the candidate can show "
                         "and explain the code behind it.",
                         "understanding", 2, facts, 1, items, _prio("claim_probe") * ctx.weight):
                made += 1

    def contradiction_probes(self, ctx: _Ctx) -> None:
        if ctx.p.claims is None:
            return
        used = _repo_tech_names(ctx.repo) if ctx.repo is not None else set()
        for index, check in enumerate(ctx.p.claims):
            if check.status != "contradicted" or sanitize.is_instruction_like(check.claim):
                continue
            items = self.checker.clean(list(check.evidence))
            if not ev.has_repository(items):
                continue
            missing = []
            for _cat, canon in lexicon.tech_mentions(check.claim):
                if canon not in used and canon not in missing and _cat != "language":
                    missing.append(canon)
            claim_terms = set(terms(check.claim))
            excerpt = _excerpt(check.claim, 80)
            if missing:
                text = "Your resume mentions %s. Which files implement it, and how does it work?" % _and(
                    [_TECH_DISPLAY.get(m, m) for m in missing[:3]])
            elif "test" in claim_terms or "coverag" in claim_terms:
                text = "Your resume mentions '%s'. Where are those tests, and what do they cover?" % excerpt
            elif claim_terms & _stems("month months week weeks year years myself alone solo entire entirely scratch "
                                      "single handedly sole complete completely whole everything own"):
                text = ("Your resume says '%s'. How did the work on it go over time, and which parts did you write?"
                        % excerpt)
            else:
                text = "Your resume mentions '%s'. Which files implement it, and how does it work?" % excerpt
            forbidden: List[str] = []
            for canon in missing:
                for cat in sorted(lexicon.TECH):
                    for form in lexicon.TECH[cat].get(canon, []):
                        for t in terms(form):
                            if len(t) >= 3 and t not in forbidden:
                                forbidden.append(t)
            qid = self.qid(ctx, "contradiction_probe", "c%d" % index)
            self.emit(ctx, "contradiction_probe", qid, text,
                      "Ownership: the repository does not back this resume claim; a neutral question lets the "
                      "candidate explain it in their own words.",
                      "ownership", 2, [], 0, [ev.resume(check.claim)] + items,
                      _prio("contradiction_probe") * ctx.weight, forbidden=forbidden)

    # -- build -------------------------------------------------------------------------------------

    def build_failure(self, ctx: _Ctx) -> None:
        build = ctx.p.build
        view = ctx.view
        if build is None or view is None or build.status != "failure":
            return
        lines = [l for l in build.error_lines if l.strip() and not sanitize.is_instruction_like(l)]
        compiler = [l for l in lines if re.search(r"error", l, re.IGNORECASE) and not l.lstrip().startswith("make")]
        error = (compiler or lines or [None])[0]
        qid = self.qid(ctx, "build_failure", "build")
        items: List[Optional[Dict[str, Any]]] = [ev.build(view.name, error) if error else ev.build(view.name)]
        facts: List[Optional[Fact]] = []
        sites: List[Tuple[str, int]] = []
        loc = re.match(r"^\s*([^\s:]+):(\d+)", error or "")
        if loc and loc.group(1) in view.files:
            sites.append((loc.group(1), int(loc.group(2))))
        for missing in build.missing_files[:3]:
            for f in view.repo.files:
                if f.kind not in ("code", "test", "config") or f.binary:
                    continue
                for number, line in enumerate(view.lines(f.path), 1):
                    if missing in line and (f.path, number) not in sites:
                        sites.append((f.path, number))
                        break
        if sites:
            groups = [file_group(p) for p, _n in sites[:3]]
            facts.append(self.fact(qid, "includer", "Refers to the missing piece: %s" % ", ".join(
                "%s:%d" % s for s in sites[:3]), groups, "file", [view.code(p, n) for p, n in sites[:3]],
                "Which file in %s refers to the missing piece, and what does it need from it?" % view.name))
            items.extend(view.code(p, n) for p, n in sites[:3])
        for missing in build.missing_files[:1]:
            facts.append(self.fact(qid, "missing:" + missing, "The build cannot find %s" % missing,
                                   [file_group(missing)], "file", [view.code(p, n) for p, n in sites[:1]],
                                   "Which file does the build look for, and why is it not there?"))
        if error:
            short = one_line(_LOCATION.sub("", error), 110)
            text = "The build of %s fails with '%s'. What is wrong, and how would you fix it?" % (view.name, short)
        else:
            text = "The build of %s fails. What is wrong, and how would you fix it?" % view.name
        self.emit(ctx, "build_failure", qid, text,
                  "Understanding: the build of %s fails; the author should know why and how to fix it." % view.name,
                  "understanding", 2, facts, 1, items, _prio("build_failure") * ctx.weight)

    # -- job requirements --------------------------------------------------------------------------

    def requirements(self) -> None:
        reqs = list(self.prep.jd.requirements)
        ctxs = [_Ctx(self, p, i) for i, p in enumerate(self.prep.projects)]
        made = 0
        for req in sorted(reqs, key=lambda r: (r.kind != "must", _req_order(r.id))):
            if self.requirement(req, ctxs):
                made += 1
        if made == 0 and (self.prep.jd.vague or reqs or self.prep.jd.text.strip()):
            ctx = ctxs[0] if ctxs else None
            items = []
            if self.prep.jd.title and self.prep.jd.title.strip():
                items.append(ev.jd(self.prep.jd.title.strip()))
            self.emit(ctx, "requirement", self.qid(ctx, "requirement", "role"),
                      "The job description names no concrete skill. Which of your projects is closest to the work "
                      "you want to do in this role, and why?",
                      "Job fit: the job description gives no concrete requirement to check, so the candidate is "
                      "asked to make the link.",
                      "job_fit", 2, [], 0, items, _prio("requirement_nice") * (ctx.weight if ctx else 1.0))

    def requirement(self, req: Any, ctxs: List[_Ctx]) -> bool:
        concept = lexicon.concept_of(req.text, req.label)
        # A language or a query language ("SQL") is a skill area, not a library to look for.
        techs = [t for t in lexicon.tech_mentions(req.label) if t[0] not in ("language", "query_language")]
        if not techs and concept in (None, "programming", "design_reasoning"):
            return False
        label = _req_label(req)
        base = _prio("requirement_must") if req.kind == "must" else _prio("requirement_nice")
        jd_item = ev.jd(req.text)
        ordered = sorted(ctxs, key=lambda c: (req.id not in c.p.requirement_ids, c.index))
        for ctx in ordered:
            if ctx.view is None:
                continue
            found = bool(techs) and self.tech_anchor(ctx, req, techs, label, base, jd_item)
            if not found and concept not in (None, "programming", "design_reasoning"):
                found = self.concept_anchor(ctx, req, concept, label, base, jd_item)
            if found:
                return True
        ctx = ctxs[0] if ctxs else None
        qid = self.qid(ctx, "requirement", req.id)
        return self.emit(ctx, "requirement", qid,
                         "The job needs %s. Where in your projects have you used this, and what would you do differently "
                         "now?" % label,
                         "Job fit: no project shows %s in its code, so the candidate is asked where they used it." %
                         label, "job_fit", 2, [], 0, [jd_item], base * (ctx.weight if ctx else 1.0),
                         requirement_id=req.id) is not None

    def tech_anchor(self, ctx: _Ctx, req: Any, techs: List[Tuple[str, str]], label: str, base: float,
                    jd_item: Dict[str, Any]) -> bool:
        """A requirement that names a technology (Docker, Redis, ...): anchored only where the repository
        really uses it (a file such as a Dockerfile, or an import)."""
        view = ctx.view
        for _cat, canon in techs:
            forms = [f.lower() for cat in lexicon.TECH for f in lexicon.TECH[cat].get(canon, [])]
            cands = []
            for f in view.repo.files:
                if f.lines <= 0 or f.binary:
                    continue
                low = f.path.lower()
                base_name = low.rsplit("/", 1)[-1]
                hits = [form for form in forms if len(form) > 3 and form in low]
                if not hits:
                    continue
                ignore = base_name.endswith("ignore") or base_name.startswith(".")
                exact = any(base_name == form or base_name.startswith(form) for form in hits)
                cands.append((ignore, not exact, f.path.count("/"), f.path))
            cands.sort()
            path = cands[0][3] if cands else None
            items: List[Optional[Dict[str, Any]]] = []
            if path is None:
                for dep in sorted(view.repo.dependencies, key=lambda d: d.name):
                    if dep.name.lower() in forms or dep.name.lower().split("/")[-1] in forms:
                        sites = [(p, n) for p, n in dep.sites if view.code_kind(p) == "code"]
                        if sites:
                            path = sites[0][0]
                            items.append(view.code(*sites[0]))
                            break
            if path is None or ("file", view.name, path) in self._req_used:
                continue
            self._req_used.add(("file", view.name, path))
            qid = self.qid(ctx, "requirement", req.id)
            items.append(view.file_ev(path, 60))
            facts = [self.symbol_fact(view, qid, s, "Which part of that file matters most, and why?")
                     for s in view.by_path.get(path, []) if not s.is_test][:3]
            text = "The job needs %s. Walk me through %s: what does it do, and what would you improve?" % (label, path)
            return self.emit(ctx, "requirement", qid, text,
                             "Job fit: %s is used in %s (%s); checks hands-on knowledge of it." % (label, ctx.project,
                                                                                                  path),
                             "job_fit", 2, facts, 1, items + [jd_item], base * ctx.weight,
                             requirement_id=req.id) is not None
        return False

    def concept_anchor(self, ctx: _Ctx, req: Any, concept: Optional[str], label: str, base: float,
                       jd_item: Dict[str, Any]) -> bool:
        """A requirement anchored in the project's own code or history, by concept."""
        view = ctx.view
        qid = self.qid(ctx, "requirement", req.id)
        weight = base * ctx.weight
        reason_head = "Job fit (%s, %s):" % (label, "must-have" if req.kind == "must" else "nice-to-have")

        def done(text: str, why: str, level: int, facts: List[Optional[Fact]], items: List[Any],
                 anchor: Tuple[str, ...]) -> bool:
            if self.emit(ctx, "requirement", qid, text, "%s %s" % (reason_head, why), "job_fit", level, facts,
                         1, items + [jd_item], weight, requirement_id=req.id) is None:
                return False
            self._req_used.add(anchor)
            return True

        def free(anchor: Tuple[str, ...]) -> bool:
            return anchor not in self._req_used

        if concept == "testing":
            tests = sorted({s.path for s in view.repo.symbols if s.is_test})
            tests.sort(key=lambda p: (-sum(1 for s in view.by_path.get(p, []) if s.is_test), p))
            tests = [p for p in tests if free(("file", view.name, p))]
            if not tests:
                return False
            path = tests[0]
            counts: Dict[str, int] = {}
            for s in view.by_path.get(path, []):
                if s.is_test:
                    for name in s.calls:
                        if name in view.non_test_names:
                            counts[name] = counts.get(name, 0) + 1
            facts = []
            for name in sorted(counts, key=lambda n: (-counts[n], n))[:3]:
                target = view.resolve(name)
                if target is not None:
                    facts.append(self.symbol_fact(view, qid, target, "Which function do those tests exercise, and "
                                                                     "what could still go wrong in it?"))
            return done("Pick one test in %s: what does it check, and what does your test suite not cover?" % path,
                        "the tests in %s show how the candidate tests their own code." % path, 2, facts,
                        [view.file_ev(path, 60)], ("file", view.name, path))
        if concept == "version_control":
            commits = [c for c in view.repo.commits if c.parents == 1 and not view.suspicious_commit(c)
                       and view.touches_code(c)]
            if len(view.repo.commits) < 3 or not commits or not free(("history", view.name)):
                return False
            text = "How did you decide what goes into one commit in %s? Give an example from its history." % (
                ctx.project)
            groups = []
            skip = textutil.term_set(text)
            for c in commits[-12:]:
                found = [t for t in _subject_terms(c, ctx.name_terms) if textutil.fuzzy_member(t, skip) is None]
                if len(found) >= 2:
                    groups.append(found[:2])
            facts = [self.fact(qid, "commits", "a real change from the history of %s" % ctx.project, groups,
                               "history", [view.commit_ev(c.sha) for c in commits[-3:]],
                               "Which change in %s do you remember best, and what did that commit contain?" %
                               ctx.project, history_only=True)]
            return done(text, "the history of %s has %d commits to talk about." % (ctx.project,
                                                                                   len(view.repo.commits)),
                        2, facts, [view.commit_ev(c.sha) for c in commits[-2:]], ("history", view.name))
        if concept == "debugging":
            fixes = [(c, info) for c, info in self.fix_candidates(ctx) if free(("commit", view.name, c.sha))]
            if not fixes:
                return False
            c, info = fixes[0]
            files = _changed_code_files(view, c) or [f.path for f in c.files]
            date = _nice_date(c.date)
            text = ("The job needs debugging. Take the change of %s that fixed a problem in %s: how did you find the "
                    "cause, and which tools did you use?" % (date, _files_phrase(files[:2])))
            if not _safe_history_text(text, c, view, info["diff"]):
                return False
            facts = self.fix_facts(ctx, qid, c, info, textutil.term_set(text), info["own"] is not True)
            return done(text, "a real fix in the history is the best material for a debugging question.", 2, facts,
                        [view.commit_ev(c.sha)] + [view.symbol_ev(s) for s in info["changed"][:1]],
                        ("commit", view.name, c.sha))
        if concept == "data_structures":
            syms = [s for s in _structure_symbols(view) if free(("symbol", view.name, s.path, s.name))]
            if not syms:
                return False
            sym = syms[0]
            ops = view.methods_of(sym) if sym.kind in ("class", "struct", "interface") else []
            facts = [self.symbol_fact(view, qid, m, "Which operation of %s is the most expensive, and why?" %
                                      view.label(sym)) for m in ops[:4]]
            facts.append(self.fact(qid, "cost", "States the cost of the operations (O(1), O(n), O(log n), ...)",
                                   [["o", "1"], ["o", "n"], ["o", "log"], ["constant", "time"], ["linear"],
                                    ["logarithm"], ["amortiz"]], "concept", [view.symbol_ev(sym)],
                                   "What happens to the cost of %s when it holds a million items?" % view.label(sym)))
            return done("What does each operation of %s in %s cost, and why did you choose that structure?" % (
                view.label(sym), sym.path), "%s is the main data structure of %s." % (view.label(sym), ctx.project),
                3, facts, [view.symbol_ev(sym)], ("symbol", view.name, sym.path, sym.name))
        if concept == "http_api":
            syms = [s for s in _handler_symbols(view) if free(("symbol", view.name, s.path, s.name))]
            if not syms:
                return False
            sym = syms[0]
            label_h = view.label(sym)
            facts = self.body_facts(view, qid, sym, label_h, limit=3)
            body = "\n".join(view.body(sym))
            codes: List[str] = []
            for m in _HTTP_STATUS.finditer(body):
                if m.group(1) not in codes and 200 <= int(m.group(1)) <= 599:
                    codes.append(m.group(1))
            for code in codes[:3]:
                facts.append(self.fact(qid, "status:" + code, "%s can reply with status %s" % (label_h, code),
                                       [[code]], "value", [view.symbol_ev(sym)],
                                       "Which status codes can %s send back, and when?" % label_h))
            return done("Take %s in %s: which requests does it handle, what status codes can it return, and why?" % (
                label_h, sym.path), "%s handles requests in %s." % (label_h, ctx.project), 2, facts,
                [view.symbol_ev(sym)], ("symbol", view.name, sym.path, sym.name))
        if concept in ("sql", "database"):
            uses_db = bool(_repo_tech_names(view.repo) & set(lexicon.TECH.get("database", {})))
            anchor = _sql_anchor(view)
            if anchor is not None and free(("sql", view.name)):
                path, sym = anchor
                facts, items = self.sql_facts(view, qid, path)
                if not facts:   # no table found in the queries: fall back to the code around them
                    if sym is not None:
                        facts = self.body_facts(view, qid, sym, view.label(sym), limit=3)
                        items = [view.symbol_ev(sym)]
                    else:
                        items = [view.file_ev(path, 60)]
                        facts = [self.symbol_fact(view, qid, s, "Which function runs that query, and what does it do "
                                                                "with the rows?") for s in view.by_path.get(path, [])
                                 if not s.is_test][:3]
                return done("Show me one SQL query in %s: what does it return, and how would you make it faster on a "
                            "large table?" % path, "%s uses SQL in %s." % (ctx.project, path), 2, facts, items,
                            ("sql", view.name))
            if concept == "sql" or not uses_db:
                return False
        if concept in ("database", "storage"):
            component, comp_ev, related = _component(view, _ADAPT["storage"][1], require_match=True)
            if component is None or not free(("storage", view.name)):
                return False
            facts = [self.symbol_fact(view, qid, s, "Which function writes the data, and what happens if it stops "
                                                    "halfway?") for s in related[:3]]
            return done("How does %s store and read the data, and what happens if the program stops halfway through "
                        "a write?" % component, "%s holds the data of %s." % (component, ctx.project), 2, facts,
                        [comp_ev], ("storage", view.name))
        # Other concepts: a file the concept is known by (Makefile for Linux, .html for the front end), else,
        # when the matching step found the requirement in this project, the best code line for its words.
        hints = lexicon.CONCEPTS.get(concept or "", {})
        if concept in _FILE_HINT_CONCEPTS:
            for fragment in hints.get("files", []):
                if fragment in _WEAK_FRAGMENTS or (len(fragment) < 4 and not fragment.startswith(".")):
                    continue
                for f in view.repo.files:
                    low = f.path.lower()
                    if fragment not in low or f.kind not in ("code", "test", "config") or f.lines <= 0 \
                            or not free(("file", view.name, f.path)):
                        continue
                    if fragment.startswith(".") and not low.endswith(fragment):
                        continue
                    syms = [s for s in view.by_path.get(f.path, []) if not s.is_test]
                    facts = [self.symbol_fact(view, qid, s, "Which part of %s matters most for that, and why?" %
                                              f.path) for s in syms[:3]]
                    return done("The job needs %s. Walk me through %s: what does it do, and what would you improve?"
                                % (label, f.path), "%s in %s relates to it." % (f.path, ctx.project), 2, facts,
                                [view.file_ev(f.path, 60)], ("file", view.name, f.path))
        if req.id not in (ctx.p.requirement_ids or []):
            return False
        words = list(hints.get("terms", [])) + list(req.keywords)
        for word in words:
            query = [t for t in terms(word) if len(t) >= 4 and t not in textutil.GENERIC_TERMS
                     and t not in _GENERIC_NAMES and t not in _WEAK]
            if len(query) != 1:
                continue
            try:
                hits = repo_facts.find_sites(view.repo, query, limit=3, kinds=("code",))
            except Exception:  # noqa: BLE001
                hits = []
            for path, line, _text in hits:
                if view.suspicious_at(path, line) or _AUX_DIR.search(path):
                    continue
                sym = view.innermost(path, line)
                if sym is None or sym.is_test or identifier_group(view.label(sym).replace(".", "_")) is None \
                        or not free(("symbol", view.name, sym.path, sym.name)):
                    continue
                label_s = view.label(sym)
                facts = self.body_facts(view, qid, sym, label_s, limit=3)
                return done("The job needs %s. How does %s in %s handle that, and what would you improve?" % (
                    label, label_s, path), "%s in %s relates to it." % (label_s, ctx.project), 2, facts,
                    [view.symbol_ev(sym)], ("symbol", view.name, sym.path, sym.name))
        return False


# ======================================================================================= bank helpers


def _changed_code_files(view: _RepoView, c: Commit) -> List[str]:
    """Code files a commit changed, largest change first; one- or two-line touches (a version bump)
    are left out when the commit also made a real change elsewhere."""
    files = [f for f in c.files if view.code_kind(f.path) == "code"]
    churn = {f.path: max(0, f.added) + max(0, f.deleted) for f in files}
    files.sort(key=lambda f: (f.path not in view.files, -churn[f.path], f.path))
    if any(churn[f.path] >= 3 for f in files):
        files = [f for f in files if churn[f.path] >= 3]
    return [f.path for f in files]


_UNIT_FACTORS = frozenset(("7", "12", "24", "60", "100", "1000", "1024", "3600", "86400", "365", "1000000"))


def _unit_conversion(value: str) -> bool:
    """A product of standard unit factors (24 * 60 * 60 * 1000): a definition, not a design decision."""
    nums = re.findall(r"\d+(?:\.\d+)?", value or "")
    ops = set(re.sub(r"[\d.\s()]", "", value or ""))
    return len(nums) >= 2 and ops <= {"*"} and all(n in _UNIT_FACTORS for n in nums)


def _origin_commit(view: _RepoView, const: Constant) -> Optional[Commit]:
    """The first commit whose message names the constant's value (for example 'fsync every 64 records')."""
    value = textutil.normalize_space(const.value)
    if not re.fullmatch(r"\d{2,}(?:\.\d+)?", value):
        return None
    pattern = re.compile(r"(?<![\w.])%s(?![\w.])" % re.escape(value))
    for c in view.repo.commits:
        if c.parents <= 1 and pattern.search(c.subject) and not view.suspicious_commit(c):
            return c
    return None


def _fix_strength(subject: str) -> int:
    """2 for a clear bug-fix subject (fix, crash, hang, 'fixed the ...'), 1 for a weak one (wrong, broken), else 0."""
    if _FIX_STRONG.search(subject or "") or _FIXED_VERB.search(subject or ""):
        return 2
    return 1 if _FIX_WEAK.search(subject or "") else 0


def _is_fix_claim(bullet: str) -> bool:
    return bool(_FIX_CLAIM.search(bullet or "") or _FIXED_VERB.search(bullet or ""))


def _value_group(value: str) -> Optional[List[str]]:
    for m in _NUMBER.finditer(value or ""):
        if m.group(0) not in ("0", "1", "0.0", "1.0"):
            return [m.group(0)]
    return None


def _is_numeric(value: str) -> bool:
    flat = (value or "").strip()
    if not flat or not _NUMERIC_VALUE.match(flat) or not re.search(r"\d", flat):
        return False
    return re.sub(r"[uUlLfF]+$", "", flat) not in ("0", "1", "0.0", "1.0", "-1", "0x0", "0x1", "(0)", "(1)")


def _defines(text: str, name: str) -> bool:
    """True when `text` (added lines of a diff) contains a definition of `name`, not just a use."""
    n = re.escape(name)
    patterns = (
        r"\b(def|function|class|func|fn|struct|interface|enum|trait|type|module|object|record)\s+%s\b" % n,
        r"\b(const|let|var|val)\s+%s\s*=" % n,
        r"(^|[\s,{])%s\s*[:=]\s*(async\s+)?(function\b|\([^)]*\)\s*=>|\w+\s*=>)" % n,
        r"^\s*%s\s*\([^)]*\)\s*\{" % n,                                        # method in a JS/TS class
        r"^\s*[\w<>\[\],\s\*&:]+[\s\*&]%s\s*\([^;]*$" % n,                      # C, C++, Java, C# style
        r"(^|\s)#define\s+%s\b" % n,
        r"^\s*%s\s*=" % n,                                                      # module-level constant
    )
    return any(re.search(p, text, re.MULTILINE) for p in patterns)


def _subject_groups(c: Commit, name_terms: Set[str], visible: Set[str], skip: Set[str]) -> List[List[str]]:
    """OR-groups for the fact 'what this commit was about'.

    Two ways to meet it: (a) pairs of words that only the history shows (not in the final code's
    vocabulary); (b) three of the commit subject's own specific words together, whatever they are:
    someone who states the actual change ("wrong status when two events have the same time") knows
    it, while naming today's functions gives at most one or two of those words.
    """
    groups = _term_groups(_subject_terms(c, name_terms | visible), skip)
    own = [t for t in _subject_terms(c, name_terms, body=False) if textutil.fuzzy_member(t, skip) is None][:5]
    if len(own) >= 3:
        for combo in itertools.combinations(own, 3):
            if list(combo) not in groups:
                groups.append(list(combo))
    return groups


def _subject_fact_text(c: Commit, name_terms: Set[str], skip: Set[str], head: str) -> str:
    """'<head>: <subject>' normally; when the question itself already states the subject (a resume
    claim repeated in the question), the fact asks for what lies beyond it instead."""
    own = [t for t in _subject_terms(c, name_terms, body=False) if textutil.fuzzy_member(t, skip) is None]
    if len(own) >= 3:
        return "%s: %s" % (head, one_line(c.subject, 120))
    return "how the problem showed up and what was behind it (beyond what the question already says)"


def _subject_terms(c: Commit, exclude: Set[str], body: bool = True) -> List[str]:
    text = c.subject + (" " + (c.body or "")[:200] if body else "")
    out = []
    for t in unique(terms(text)):
        if t in exclude or t in _WEAK or t in _FIX_WORDS or t in _CHANGE_WORDS or t in textutil.GENERIC_TERMS \
                or t in _GENERIC_NAMES:
            continue
        if t.isdigit() and len(t) < 2:
            continue
        if not t[:1].isdigit() and len(t) < 3:
            continue
        out.append(t)
    return out


def _claim_topic(bullet: str, wanted: Set[str]) -> str:
    """The resume's own words about a fix: the shortest run of the bullet covering the shared terms."""
    words = list(re.finditer(r"\S+", bullet))
    marks = [i for i, m in enumerate(words) if set(terms(m.group(0))) & wanted]
    if not marks:
        return _excerpt(bullet, 80)
    first = marks[0]
    # Stay inside the clause of the first shared term.
    last = first
    for index in marks[1:]:
        if index - first > 11 or any(re.search(r"[,.;:)]$", words[k].group(0)) for k in range(last, index)):
            break
        last = index
    stop = set(textutil.STOPWORDS)
    extra = 0
    while last + 1 < len(words) and extra < 2 and not re.search(r"[,.;:)]$", words[last].group(0)):
        nxt = words[last + 1].group(0).lower().strip(",.;:()")
        if not nxt or nxt in stop or set(terms(nxt)) & _FIX_WORDS:
            break
        last += 1
        extra += 1
    # "found and fixed a bug where two events ..." -> start right after the fix verb when it is close.
    moved = False
    for k in range(first - 1, max(-1, first - 7), -1):
        word = words[k].group(0)
        if _FIX_VERB_AT.match(word):
            first, moved = k + 1, True
            break
        if re.search(r"[,.;:)]$", word):
            break
    if not moved and first > 0 and words[first - 1].group(0).lower() in ("a", "an", "the"):
        first -= 1
    topic = bullet[words[first].start():words[last].end()].strip(" ,.;:()")
    return one_line(topic, 80)


def _excerpt(text: str, limit: int) -> str:
    flat = textutil.normalize_space(text).strip()
    if len(flat) <= limit:
        return flat.rstrip(".")
    cut = textutil.clip_quote(flat, limit - 1).rstrip(" ,;:-")
    return cut + "…"


def _safe_history_text(text: str, c: Commit, view: _RepoView, diff: Optional[CommitDiff]) -> bool:
    """A history question never contains the commit subject or an identifier removed by the commit."""
    low = text.lower()
    subject = textutil.normalize_space(c.subject).lower()
    if len(subject) >= 8 and subject in low:
        return False
    removed = diff.identifiers_removed if diff is not None else []
    for name in removed:
        if len(name) >= 3 and re.search(r"(?<![\w$])%s(?![\w$])" % re.escape(name), text):
            return False
    return True


def _best_entry(view: _RepoView) -> Tuple[Optional[Any], List[Tuple[str, int]]]:
    best = None
    for span in view.repo.entry_points:
        info = view.files.get(span.path)
        if info is None or info.kind == "test" or info.lines <= 0:
            continue
        calls = view.calls_in(span.path, span.start_line, span.end_line)
        penalty = 2 if _AUX_DIR.search(span.path) else 0
        if info.kind != "code" or (info.language or "") in _NON_PROGRAM:
            penalty += 1
        key = (penalty, -len(calls), span.path, span.start_line)
        if best is None or key < best[0]:
            best = (key, span, calls)
    return (best[1], best[2]) if best is not None else (None, [])


def _purpose_terms(view: _RepoView, ctx: _Ctx) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    span = view.repo.readme_summary
    if span is None or not span.text.strip():
        return [], None
    if view.suspicious_at(span.path, span.start_line, span.end_line) or sanitize.is_instruction_like(span.text):
        return [], None
    code_terms: Set[str] = set()
    sym_terms: Set[str] = set()
    for sym in view.repo.symbols:
        if not sym.is_test:
            sym_terms.update(terms(sym.name))
    for f in view.repo.files:
        if f.kind == "code":
            code_terms.update(terms(f.path.rsplit("/", 1)[-1].split(".")[0]))
    code_terms |= sym_terms
    proper: Set[str] = set()
    raw = list(re.finditer(r"[A-Za-z][A-Za-z'-]*", span.text))
    for i, m in enumerate(raw):
        before = span.text[:m.start()].rstrip()
        if _PROPER.match(m.group(0)) and before and before[-1] not in ".!?:":
            proper.update(t for t in terms(m.group(0)) if t not in code_terms)
    cands = []
    for i, t in enumerate(unique(terms(span.text))):
        if len(t) < 4 or t[:1].isdigit() or t in textutil.GENERIC_TERMS or t in _GENERIC_NAMES or t in _WEAK \
                or t in _PURPOSE_SKIP:
            continue
        if t in ctx.name_terms or t in proper:
            continue
        score = (2 if t in sym_terms else 0) + (1 if t in code_terms else 0)
        cands.append((-score, i, t))
    cands.sort()
    return [t for _s, _i, t in cands[:3]], view.code(span.path, span.start_line, span.end_line)


def _comment_terms(view: _RepoView, const: Constant) -> List[str]:
    lines = view.lines(const.path)
    found: List[str] = []
    for number in (const.line, const.line - 1):
        if number < 1 or number > len(lines) or view.suspicious_at(const.path, number):
            continue
        line = lines[number - 1]
        if number == const.line - 1 and not re.match(r"^\s*(#|//|/\*|\*|--)", line):
            continue
        m = _COMMENT.search(line if number == const.line - 1 else line.split(const.value, 1)[-1])
        if not m or sanitize.is_instruction_like(m.group(1)):
            continue
        for t in terms(m.group(1)):
            if len(t) >= 3 and not t[:1].isdigit() and t not in textutil.GENERIC_TERMS and t not in _GENERIC_NAMES \
                    and t not in _WEAK and t not in found:
                found.append(t)
    name_terms = set(terms(const.name))
    return [t for t in found if t not in name_terms][:4]


def _imported_names(view: _RepoView, dep_name: str, sites: Sequence[Tuple[str, int]]) -> List[str]:
    names: List[str] = []
    for path, number in sites:
        lines = view.lines(path)
        if not 1 <= number <= len(lines):
            continue
        line = lines[number - 1].strip()
        m = re.match(r"from\s+[\w.]+\s+import\s+(.+)$", line)
        if m:
            names.extend(n.split(" as ")[-1].strip(" ()") for n in m.group(1).split(","))
            continue
        m = re.match(r"import\s+([\w.]+)(?:\s+as\s+(\w+))?", line)
        if m and not line.endswith(";"):
            names.append(m.group(2) or m.group(1).split(".")[0])
            continue
        m = re.match(r"(?:const|let|var)\s+(\{[^}]*\}|\w+)\s*=\s*require\(", line)
        if m:
            names.extend(n.split(":")[-1].strip() for n in m.group(1).strip("{} ").split(","))
            continue
        m = re.match(r"import\s+(?:\*\s+as\s+(\w+)|(\w+)|\{([^}]*)\})", line)
        if m and "from" in line:
            names.extend([m.group(1) or m.group(2)] if (m.group(1) or m.group(2)) else
                         [n.split(" as ")[-1].strip() for n in (m.group(3) or "").split(",")])
            continue
        m = re.match(r"import\s+(?:static\s+)?[\w.]+\.(\w+)\s*;", line)
        if m:
            names.append(m.group(1))
            continue
        m = re.match(r"#\s*include\s*<([\w./]+)>", line)
        if m:
            names.append(m.group(1).split("/")[-1].split(".")[0])
    base = dep_name.replace("node:", "").split("/")[-1].split(".")[0]
    names.append(base)
    return [n for n in unique(n for n in names if n and _IDENT.fullmatch(n))]


def _notable_key(view: _RepoView, dep: Any, sites: List[Tuple[str, int]], language: str) -> Optional[str]:
    name = dep.name.lower()
    if name == "sqlite3":
        return "sqlite3"
    if name == "threading":
        return "threading"
    if name == "com.sun.net.httpserver":
        return name
    if name == "net/http":
        return "net/http"
    if name in ("http", "node:http") and language in ("javascript", "typescript"):
        return "node http"
    if name in ("http", "http.server") and language == "python":
        for path, number in sites:
            lines = view.lines(path)
            if 1 <= number <= len(lines) and "http.server" in lines[number - 1]:
                return "http.server"
    return None


def _alternative(category: str, language: str, used: Set[str]) -> Optional[str]:
    table = _ALTERNATIVES.get(category, {})
    choices = table.get(language) or table.get("*") or []
    for choice in choices:
        if choice not in used:
            return choice
    return None


def _repo_tech_names(repo: RepoFacts) -> Set[str]:
    """Canonical technologies the repository really uses: dependency names and file paths only."""
    deps = set()
    for d in repo.dependencies:
        low = d.name.lower()
        deps.update((low, low.split("/")[-1], low.split(".")[0]))
    paths = [f.path.lower() for f in repo.files]
    out = set()
    for cat in lexicon.TECH:
        for canon, forms in lexicon.TECH[cat].items():
            if any(form in deps for form in forms) or \
                    any(form in path for form in forms if len(form) > 3 for path in paths):
                out.add(canon)
    return out


def _is_team(view: _RepoView) -> bool:
    counts, total = view.authors()
    if total <= 0 or len(counts) < 2:
        return False
    share = float(heuristics.value("team_author_share"))
    cand = view.candidate()
    if cand:
        others = [a for a in counts if a.lower() != cand.lower() and not cand.lower().startswith(a.lower())]
        return any(counts[a] / float(total) >= share for a in others)
    return sum(1 for a in counts if counts[a] / float(total) >= share) >= 2


def _looks_bulk(view: _RepoView, signals: Any) -> bool:
    if signals is not None and getattr(signals, "bulk_import", None) is not None:
        return bool(signals.bulk_import)
    commits = view.repo.commits
    total = sum(max(0, c.insertions) for c in commits)
    if not commits or total <= 0:
        return False
    largest = max(max(0, c.insertions) for c in commits)
    return len(commits) <= int(heuristics.value("bulk_max_commits")) and \
        largest / float(total) >= float(heuristics.value("bulk_commit_share"))


def _parts(view: _RepoView) -> List[Tuple[str, List[str], int, List[Symbol]]]:
    """Top-level parts of the code: (display, paths, lines, main symbols), largest first."""
    files = []
    for f in view.repo.files:
        if f.kind != "code" or f.lines <= 0 or (f.language or "") in _NON_PROGRAM or _AUX_DIR.search(f.path):
            continue
        stem = f.path.rsplit("/", 1)[-1].split(".")[0]
        if stem in ("__init__", "__main__"):
            continue
        files.append(f)
    if len(files) < 2:
        return []
    groups: Dict[str, Tuple[str, List[Any]]] = {}
    if all((f.language or "") in ("c", "cpp") for f in files):
        for f in files:
            base = f.path.rsplit("/", 1)[-1]
            stem = base.split(".")[0]
            display, members = groups.get(stem, (base, []))
            if _ext(base) in (".c", ".cc", ".cpp", ".cxx"):
                display = base
            members.append(f)
            groups[stem] = (display, members)
    else:
        dirs = [f.path.split("/")[:-1] for f in files]
        common: List[str] = []
        for parts in zip(*dirs):
            if len(set(parts)) != 1:
                break
            common.append(parts[0])
        for f in files:
            rest = f.path.split("/")[len(common):]
            key = rest[0]
            display = rest[0] + "/" if len(rest) > 1 else rest[0]
            groups.setdefault(key, (display, []))[1].append(f)
    out = []
    for key in sorted(groups):
        display, members = groups[key]
        paths = sorted(m.path for m in members)
        syms = [s for p in paths for s in view.by_path.get(p, []) if not s.is_test and identifier_group(s.name)
                and s.kind in ("function", "method", "class", "struct", "interface", "enum")]
        syms.sort(key=lambda s: (s.kind not in ("class", "struct", "interface"), -view.callers.get(s.name, 0),
                                 -(s.end_line - s.start_line), s.path, s.start_line))
        if syms:
            out.append((display, paths, sum(m.lines for m in members), syms))
    out.sort(key=lambda g: (-g[2], g[0]))
    return out


def _project_type(view: _RepoView) -> str:
    repo = view.repo
    deps = set()
    for d in repo.dependencies:
        low = d.name.lower()
        deps.update((low, low.split("/")[-1], low.split(".")[0], low.replace("node:", "")))
    names: Set[str] = set()
    for s in repo.symbols:
        if not s.is_test:
            names.update(terms(s.name))
    for f in repo.files:
        if f.kind == "code":
            names.update(terms(f.path.rsplit("/", 1)[-1].split(".")[0]))
    techs = lexicon.repo_techs(repo)
    if (deps & _HTTP_DEPS) and names & _stems("route router handler endpoint server api request dispatch"):
        return "http"
    langs = set(repo.languages)
    if "frontend" in techs or (langs & {"html", "css"} and names & _stems("canvas render draw game sprite frame scene "
                                                                         "player")):
        return "game"
    if "database" in techs or names & _stems("store storage db database persist wal kv repository"):
        return "storage"
    if names & _stems("cli read reader parse parser import load trace csv scan") or \
            deps & {"argparse", "csv", "fs", "fstream", "bufio", "java.io", "java.nio.file"}:
        return "file"
    if (repo.primary_language or "") in ("c", "cpp", "rust", "go") or names & _stems("hash tree heap bloom trie "
                                                                                     "queue stack graph"):
        return "systems"
    return "default"


def _component(view: _RepoView, words: str, require_match: bool = False
               ) -> Tuple[Optional[str], Optional[Dict[str, Any]], List[Symbol]]:
    """The part of the code a level-4 (or storage) question is about: (display, evidence, related symbols).

    Classes, modules (files) and functions are matched against the keyword list (a keyword also
    matches the start of a longer word: "clean" matches "cleaner"); the best keyword wins, then
    classes before modules before functions, then the larger one."""
    keys = [t for w in words.split() for t in terms(w)]

    def hit(text: str) -> Optional[int]:
        found = [i for i, k in enumerate(keys) for t in terms(text) if t == k or (len(k) >= 4 and t.startswith(k))]
        return min(found) if found else None

    cands = []
    for s in view.repo.symbols:
        if s.is_test or _AUX_DIR.search(s.path) or s.name.startswith("~") or s.name == s.container:
            continue
        if s.kind in ("class", "struct"):
            h = hit(s.name)
            if h is not None:
                cands.append((h, 0, -len(view.methods_of(s)), s.path, s.start_line, "class", s))
        elif s.kind in ("function", "method") and s.end_line - s.start_line + 1 >= 5 and s.name not in ("main",
                                                                                                      "Main"):
            h = hit(s.name)
            if h is not None:
                cands.append((h, 2, -(s.end_line - s.start_line), s.path, s.start_line, "function", s))
    for f in view.repo.files:
        if f.kind != "code" or f.lines <= 0 or _AUX_DIR.search(f.path) or (f.language or "") in _NON_PROGRAM:
            continue
        h = hit(f.path.rsplit("/", 1)[-1].split(".")[0])
        if h is not None:
            cands.append((h, 1, -f.lines, f.path, 0, "module", f.path))
    if cands:
        cands.sort(key=lambda c: c[:5])
        _h, _c, _size, path, _line, kind, target = cands[0]
        if kind == "class":
            related = [m for m in view.methods_of(target) if identifier_group(m.name)]
            related.sort(key=lambda m: (-view.callers.get(m.name, 0), -(m.end_line - m.start_line), m.start_line))
            return "%s in %s" % (target.name, target.path), view.symbol_ev(target), related
        if kind == "module":
            related = [s for s in view.by_path.get(path, []) if not s.is_test and identifier_group(s.name)
                       and s.kind in ("function", "method")]
            related.sort(key=lambda s: (-view.callers.get(s.name, 0), -(s.end_line - s.start_line), s.start_line))
            return path, view.file_ev(path, 60), related
        related = [t for t in (view.resolve(n, near=target.path) for n, _l in view.callees(target)) if t is not None]
        return "%s in %s" % (view.label(target), target.path), view.symbol_ev(target), related
    if require_match:
        return None, None, []
    central = view.central(("class", "struct")) or view.central()
    if not central:
        return None, None, []
    sym = central[0]
    if sym.kind in ("class", "struct"):
        related = [m for m in view.methods_of(sym) if identifier_group(m.name)]
    else:
        related = [t for t in (view.resolve(n, near=sym.path) for n, _l in view.callees(sym)) if t is not None]
    return "%s in %s" % (view.label(sym), sym.path), view.symbol_ev(sym), related


def _structure_symbols(view: _RepoView) -> List[Symbol]:
    """Data structures of the code, best first: classes named like a structure, then classes with
    several methods, then the most central functions."""
    words = _stems("table hash tree heap queue stack list graph trie bloom filter cache map set index ring buffer "
                   "matrix grid board bitmap bitset solver ledger")
    cands = []
    for s in view.repo.symbols:
        if s.is_test or s.kind not in ("class", "struct") or _AUX_DIR.search(s.path):
            continue
        methods = len(view.methods_of(s))
        match = 0 if set(terms(s.name)) & words else 1
        if match == 0 or methods >= 2:
            cands.append((match, -methods, s.path, s.start_line, s))
    cands.sort(key=lambda c: c[:4])
    out = [c[4] for c in cands]
    return out + [s for s in view.central() if s not in out][:3]


def _handler_symbols(view: _RepoView) -> List[Symbol]:
    """Functions that handle requests (handlers, routes, do_GET, ...), most work first."""
    words = _stems("handle handler route router dispatch controller endpoint")
    cands = []
    for s in view.repo.symbols:
        if s.is_test or s.kind not in ("function", "method") or s.end_line - s.start_line + 1 < 5:
            continue
        if _AUX_DIR.search(s.path):
            continue
        name_terms = set(terms(s.name)) | set(terms(s.container or ""))
        verbs = re.match(r"^do_(GET|POST|PUT|DELETE|PATCH)$", s.name)
        if name_terms & words or verbs:
            cands.append((-len(view.callees(s)), -(s.end_line - s.start_line), s.path, s.start_line, s))
    cands.sort(key=lambda c: c[:4])
    return [c[4] for c in cands]


def _sql_anchor(view: _RepoView) -> Optional[Tuple[str, Optional[Symbol]]]:
    sql_files = sorted(f.path for f in view.repo.files if f.path.lower().endswith(".sql") and f.lines > 0)
    pattern = re.compile(r"\b(SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|CREATE\s+TABLE)\b")
    best = None
    for f in view.repo.files:
        if f.kind != "code" or _AUX_DIR.search(f.path):
            continue
        for sym in view.by_path.get(f.path, []):
            if sym.is_test or sym.kind not in ("function", "method"):
                continue
            body = "\n".join(view.body(sym))
            found = len(pattern.findall(body))
            if found and identifier_group(sym.name):
                key = (-found, -(sym.end_line - sym.start_line), sym.path, sym.start_line)
                if best is None or key < best[0]:
                    best = (key, sym)
    if best is not None:
        return best[1].path, best[1]
    if sql_files:
        return sql_files[0], None
    return None


_DANGLING = frozenset("or and a an the with of to for in on such as like including e.g".split())

# Table names in SQL written in upper case (lower-case "from" would match Python and JS imports).
_SQL_TABLE = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE(?:\s+IF\s+NOT\s+EXISTS)?)\s+[`\"\[]?([A-Za-z_]\w*)")
_SQL_WORDS = frozenset("SELECT WHERE VALUES SET IF NOT EXISTS AS ON ONLY LATERAL DUAL".split())
_SQL_TECHNIQUE_WORDS = ("join", "subquery", "sub query", "nested query", "index", "indexes", "order by", "sorted",
                        "limit", "offset", "group by", "aggregate", "count", "explain", "query plan", "paging",
                        "pagination", "primary key", "foreign key", "transaction", "prepared statement")


def _req_label(req: Any) -> str:
    """Short name of a requirement for a question: its label, or the start of its text when the label
    was cut in the middle of a phrase ("Experience with scheduled jobs or")."""
    label = one_line(req.label or "", 60).strip()
    words = label.split()
    if not words or words[-1].lower().strip(",.;:") in _DANGLING:
        text = textutil.normalize_space(req.text or "")
        head = re.split(r"[.:;(]", text, 1)[0].strip() or text
        label = one_line(head, 70).rstrip("…").strip(" ,")
    return _sentence_case(label) if label else "this skill"


def _req_order(rid: str) -> Tuple[int, str]:
    m = re.match(r"^R(\d+)$", rid or "")
    return (int(m.group(1)), "") if m else (10 ** 6, rid or "")


# ============================================================================================ planning


def _missing_focus(prep: Prep, area: str) -> str:
    first = prep.projects[0].project.name if prep.projects else "the projects"
    if area == "ownership":
        return one_line("Ownership: ask which parts of %s the candidate wrote and how it grew over time." % first,
                        REASON_CHARS)
    if area == "understanding":
        return one_line("Understanding: ask how %s works step by step." % first, REASON_CHARS)
    if area == "design_reasoning":
        return one_line("Design reasoning: ask why %s is built the way it is and what they would change." % first,
                        REASON_CHARS)
    concrete = [r for r in prep.jd.requirements if lexicon.concept_of(r.text, r.label) not in (None,)
                or lexicon.tech_mentions(r.label)]
    if concrete and not prep.jd.vague:
        return one_line("Job fit: ask how %s was used in the projects." % _req_label(concrete[0]),
                        REASON_CHARS)
    return "Job fit: the job description names no concrete skill; ask which project best matches the role and why."


# =========================================================================================== follow-ups


def _lookup(prep: Prep, state: InterviewState, qid: str) -> Optional[Question]:
    pools: List[Question] = list(prep.bank or [])
    for q in (state.suggested, state.current):
        if q is not None:
            pools.append(q)
    pools.extend(j.question for j in state.judgements if j.question is not None)
    for q in pools:
        if q.id == qid:
            return q
    return None


def _root_id(prep: Prep, state: InterviewState, q: Question) -> str:
    seen: Set[str] = set()
    root = q
    while root.parent_id and root.parent_id not in seen:
        seen.add(root.parent_id)
        parent = _lookup(prep, state, root.parent_id)
        if parent is None:
            return root.parent_id
        root = parent
    return root.id


_NOT_CODE = re.compile(r"(\.(md|markdown|rst|txt|json|ya?ml|toml|ini|cfg|lock|csv|tsv|xml|html?|css|svg)$|"
                       r"(^|/)(dockerfile|makefile|license|readme|changelog)[^/]*$)", re.IGNORECASE)


def _main_path(q: Question) -> Optional[str]:
    """The first code file the question points to: never a README, document or config file, and a
    test file only when nothing else is cited."""
    items = list(q.evidence) + [item for fact in q.facts for item in fact.evidence]
    paths = [item.get("path") for item in items if item.get("type") == "code" and item.get("path")]
    paths = [p for p in paths if not _NOT_CODE.search(p)]
    for path in paths:
        if not re.search(r"(^|/)(tests?|spec|__tests__)(/|$)|(^|[/_.])test[s_.]|_test\.|\.test\.|\.spec\.|Test\.",
                         path):
            return path
    return paths[0] if paths else None


def _followup(prep: Prep, state: InterviewState, j: Judgement) -> Optional[Question]:
    if j is None or j.question is None or j.empty:
        return None
    if j.outcome not in ("partial", "weak", "contradicted"):
        return None
    q = j.question
    root = _root_id(prep, state, q)
    if state.followups.get(root, 0) >= int(heuristics.value("followup_max")):
        return None
    missed_ids = set(j.missed or [])
    missed = [f for f in q.facts if f.id in missed_ids]
    path = _main_path(q)
    if path:
        deeper = "Can you point to the exact function in %s that does that and describe it step by step?" % path
    else:
        deeper = ("Can you give one concrete example from %s: the exact file or function, and what it does step by "
                  "step?" % (q.project or "the project"))
    candidates: List[Tuple[str, str, List[Fact], List[Dict[str, Any]]]] = []
    if j.outcome == "contradicted":
        text, items = _contradiction_text(j)
        candidates.append(("contradiction-t%d" % j.turn, text, missed, items))
    elif j.vague or not missed:
        candidates.append(("deeper", deeper, missed, []))
    else:
        for index, fact in enumerate(missed):
            if fact.probe:
                candidates.append(("fact-" + fact.id.rsplit("#", 1)[-1], fact.probe, missed[index:] + missed[:index],
                                   []))
        # A generic "point to the function" probe does not help an ownership or a "why" question:
        # when every fact probe has been asked, the interview moves on instead.
        if _root_kind_of(prep, state, q) not in _HISTORY_KINDS + _WHY_KINDS:
            candidates.append(("deeper", deeper, missed, []))
    used = set(state.used or [])
    for anchor, text, facts, items in candidates:
        fid = "%s:followup:%s" % (root, _anchor(anchor))
        if fid in used:
            continue
        text = one_line(text, QUESTION_CHARS)
        if not text or sanitize.is_instruction_like(text):
            continue
        kept = _drop_echo(facts, text)
        evidence = list(items)
        for fact in kept:
            evidence.extend(fact.evidence)
        if not evidence:
            evidence = list(q.evidence)
        evidence = prep.checker.clean(evidence)
        reason = one_line("Follow-up: the last answer was %s; this asks for the specific point it %s." % (
            j.outcome, "contradicted" if j.outcome == "contradicted" else "missed"), REASON_CHARS)
        return Question(id=fid, text=text, reason=reason, area=q.area, level=q.level, project=q.project, repo=q.repo,
                        kind="followup", facts=kept, min_facts=min(1, len(kept)), evidence=evidence,
                        requirement_id=q.requirement_id, priority=q.priority, parent_id=root,
                        forbidden_terms=list(q.forbidden_terms))
    return None


def _root_kind_of(prep: Prep, state: InterviewState, q: Question) -> str:
    """The kind of the question a follow-up chain started from."""
    root = _root_id(prep, state, q)
    for candidate in (prep.bank or []):
        if candidate.id == root:
            return candidate.kind
    return q.kind


def _contradiction_text(j: Judgement) -> Tuple[str, List[Dict[str, Any]]]:
    statement, items = (j.contradictions[0] if j.contradictions else ("", []))
    items = list(items or [])
    quote = None
    for item in items + list(j.evidence or []):
        if item.get("type") == "answer" and item.get("turn") == j.turn and item.get("quote"):
            quote = item["quote"]
            break
    code = next((i for i in items if i.get("type") == "code"), None)
    where = "%s:%d" % (code["path"], code["start_line"]) if code else None
    fact = ""
    if statement and " but " in statement:
        fact = statement.rsplit(" but ", 1)[-1].strip().rstrip(".")
    fact = one_line(fact, 110) if fact and not sanitize.is_instruction_like(fact) else ""
    if fact and where:
        fact = "%s (%s)" % (fact, where)
    elif where:
        fact = "the code at %s shows something different" % where
    elif not fact:
        fact = "that does not match the repository"
    if quote and not sanitize.is_instruction_like(quote):
        short = textutil.clip_quote(textutil.normalize_space(quote), 60)
        if len(short) < len(textutil.normalize_space(quote)):
            short += "…"
        text = "You said '%s', but %s. Can you explain?" % (short, fact)
    else:
        text = "Your last answer does not match the code: %s. Can you explain?" % fact
    return text, [i for i in items if i.get("type") != "answer"]


# ======================================================================================= free questions

_FREE_L4 = re.compile(r"\b(how would you|what would you (do|change)|would you change|scal(e|ing|ability)|extend\w*|"
                      r"if you had to|what if|suppose|imagine|how could you|redesign\w*)\b", re.IGNORECASE)
_FREE_WHY = re.compile(r"\b(why|reasons?|trade[- ]?offs?|instead|choose|chose|chosen|choice|prefer\w*|decid\w*|"
                       r"alternatives?)\b", re.IGNORECASE)
_FREE_OWN = re.compile(r"\b(commits?|history|first|wrote|written|built|your part|who|bugs?|fix\w*|debug\w*|"
                       r"yourself)\b", re.IGNORECASE)
_FREE_HIST = re.compile(r"\b(commits?|history|bugs?|fix\w*|debug\w*)\b", re.IGNORECASE)
_FREE_WHAT = re.compile(r"^\W*(what\s+(does|is|was|did)|what's|describe|summari[sz]e|tell me what)\b", re.IGNORECASE)


def _free_id(text: str) -> str:
    """'q:free:' + the first 10 hex digits of the SHA-1 of the normalized question text."""
    normalized = textutil.normalize_space(textutil.nfkc((text or "")[:4000])).lower()
    return "q:free:" + hashlib.sha1(normalized.encode("utf-8", "replace")).hexdigest()[:10]


def _free(prep: Prep, text: Any) -> Question:
    raw = text if isinstance(text, str) else ("" if text is None else str(text))
    raw = raw[:4000]
    flat = one_line(raw, QUESTION_CHARS) or "(no question text)"
    qterms = set(terms(raw))
    tokens = set(_IDENT.findall(raw))
    filenames = set(re.findall(r"[\w./-]+\.[A-Za-z0-9]+", raw))
    if _FREE_L4.search(raw):
        area, level = "design_reasoning", 4
    elif _FREE_WHY.search(raw):
        area, level = "design_reasoning", 3
    elif _FREE_OWN.search(raw):
        area, level = "ownership", 3 if _FREE_HIST.search(raw) else 2
    elif _job_overlap(prep, qterms):
        area, level = "job_fit", 2
    else:
        area, level = "understanding", 1 if _FREE_WHAT.search(raw) else 2
    best = None
    for index, p in enumerate(prep.projects):
        score = 0
        low = raw.lower()
        if p.project.name and p.project.name.lower() in low:
            score += 10
        elif terms(p.project.name) and set(terms(p.project.name)) <= qterms:
            score += 6
        if p.repo is not None:
            if p.repo.name.lower() in low:
                score += 10
            vocab = set(p.repo.vocabulary)
            score += len({t for t in qterms if t in vocab and t not in textutil.GENERIC_TERMS
                          and t not in _GENERIC_NAMES and len(t) > 2})
            names = {s.name for s in p.repo.symbols} | {c.name for c in p.repo.constants}
            score += 3 * len({t for t in tokens if t in names and identifier_group(t)})
            score += 3 * len({f for f in filenames for x in p.repo.files if x.path == f or x.path.endswith("/" + f)})
        key = (-score, index)
        if best is None or key < best[0]:
            best = (key, p, index)
    bank = _Bank(prep)
    qid = _free_id(raw)
    if best is None:
        return Question(id=qid, text=flat, reason=_free_reason(area, level, ""), area=area, level=level, project="",
                        repo=None, kind="free", facts=[], min_facts=0, evidence=[])
    _key, p, index = best
    ctx = _Ctx(bank, p, index)
    facts: List[Optional[Fact]] = []
    items: List[Optional[Dict[str, Any]]] = []
    view = ctx.view
    if view is not None:
        named_syms = []
        for name in sorted(view.non_test_names, key=lambda n: (-len(n), n)):
            group = identifier_group(name)
            if group is None:
                continue
            if name in tokens or (len(group) >= 2 and set(group) <= qterms and len(name) >= 6):
                sym = view.resolve(name)
                if sym is not None:
                    named_syms.append(sym)
            if len(named_syms) >= 3:
                break
        for sym in named_syms:
            label = view.label(sym)
            items.append(view.symbol_ev(sym))
            facts.extend(bank.body_facts(view, qid, sym, label, limit=4))
            facts.append(bank.file_fact(view, qid, sym.path, "Which file is %s in, and what else lives there?" % label))
        for f in view.repo.files:
            if f.path in filenames or f.path.rsplit("/", 1)[-1] in filenames:
                items.append(view.file_ev(f.path))
                for sym in [s for s in view.by_path.get(f.path, []) if not s.is_test][:3]:
                    facts.append(bank.symbol_fact(view, qid, sym, "Which functions in %s matter most, and what do they "
                                                                  "do?" % f.path))
        for const in view.repo.constants:
            if const.name in tokens and identifier_group(const.name):
                items.append(view.code(const.path, const.line))
                for name in [n for n in const.used_in if n in view.non_test_names][:2]:
                    sym = view.resolve(name, near=const.path)
                    if sym is not None:
                        facts.append(bank.symbol_fact(view, qid, sym, "Which function uses %s, and how?" % const.name))
    kept = _drop_echo([f for f in facts if f is not None], flat)
    unique_facts: List[Fact] = []
    seen: Set[str] = set()
    for fact in kept:
        if fact.id not in seen:
            seen.add(fact.id)
            unique_facts.append(fact)
    unique_facts = unique_facts[:6]
    if not any(items) and view is not None:
        span = view.repo.readme_summary
        if span is not None and not view.suspicious_at(span.path, span.start_line, span.end_line):
            items.append(view.code(span.path, span.start_line, span.end_line))
        entry, _calls = _best_entry(view)
        if entry is not None:
            items.append(view.code(entry.path, entry.start_line, entry.end_line))
    need = 2 if level >= 2 and len(unique_facts) >= 2 and area == "understanding" else 1
    return Question(id=qid, text=flat, reason=_free_reason(area, level, ctx.project), area=area, level=level,
                    project=ctx.project, repo=ctx.repo.name if ctx.repo is not None else None, kind="free",
                    facts=unique_facts, min_facts=min(need, len(unique_facts)),
                    evidence=prep.checker.clean([i for i in items if i]))


def _free_reason(area: str, level: int, project: str) -> str:
    what = {"ownership": "ownership", "understanding": "understanding", "design_reasoning": "design reasoning",
            "job_fit": "job fit"}.get(area, area)
    about = (" about %s" % project) if project else ""
    return one_line("The interviewer's own question, read as %s (level %d)%s." % (what, level, about), REASON_CHARS)


def _job_overlap(prep: Prep, qterms: Set[str]) -> bool:
    for req in prep.jd.requirements:
        label_terms = [t for t in terms(req.label) if t not in textutil.GENERIC_TERMS]
        if label_terms and all(t in qterms for t in label_terms) and len(label_terms) <= 3:
            return True
        keys = {t for t in req.keywords if len(t) >= 3 and t not in textutil.GENERIC_TERMS and t not in _GENERIC_NAMES}
        if len(keys & qterms) >= 2:
            return True
    return False
