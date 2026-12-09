"""Shared vocabulary: technology categories and job-requirement concepts.

Used by claim checking (is a claimed technology in the repo?), relevance (which job
requirements does a repo show?), question generation and answer judging (does an
answer name a different technology than the code uses?). Plain data plus two small
helpers. Extend by adding entries; keep everything lower-case.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .textutil import stem, terms

# category -> {canonical tech name: [surface forms as written in text or code]}
TECH: Dict[str, Dict[str, List[str]]] = {
    "database": {
        "sqlite": ["sqlite", "sqlite3"],
        "postgresql": ["postgres", "postgresql", "psycopg", "psycopg2", "pg"],
        "mysql": ["mysql", "mariadb", "pymysql"],
        "mongodb": ["mongodb", "mongo", "mongoose", "pymongo"],
        "redis": ["redis", "ioredis"],
        "dynamodb": ["dynamodb"],
        "firebase": ["firebase", "firestore"],
    },
    "web_framework": {
        "flask": ["flask"],
        "django": ["django"],
        "fastapi": ["fastapi"],
        "express": ["express"],
        "spring": ["spring", "springboot", "spring boot"],
        "http.server": ["http.server", "basehttprequesthandler", "httpserver"],
        "node http": ["createserver", "node:http"],
        "koa": ["koa"],
        "nestjs": ["nestjs"],
    },
    "frontend": {
        "react": ["react", "jsx"],
        "vue": ["vue"],
        "angular": ["angular"],
        "svelte": ["svelte"],
        "jquery": ["jquery"],
    },
    "test_framework": {
        "unittest": ["unittest"],
        "pytest": ["pytest"],
        "jest": ["jest"],
        "mocha": ["mocha"],
        "node test runner": ["node:test", "node --test"],
        "junit": ["junit"],
        "googletest": ["gtest", "googletest"],
        "catch2": ["catch2"],
    },
    "auth": {
        "jwt": ["jwt", "jsonwebtoken", "pyjwt"],
        "oauth": ["oauth", "oauth2"],
        "session cookies": ["express-session", "session cookie"],
        "bcrypt": ["bcrypt"],
    },
    "deployment": {
        "docker": ["docker", "dockerfile"],
        "kubernetes": ["kubernetes", "k8s", "kubectl", "helm"],
        "github actions": ["github actions", ".github/workflows"],
        "aws": ["aws", "lambda", "ec2", "s3"],
    },
    "queue": {
        "kafka": ["kafka"],
        "rabbitmq": ["rabbitmq", "amqp"],
        "celery": ["celery"],
    },
    # One-member categories never conflict with each other: "SQL" next to SQLite is not a contradiction.
    "query_language": {
        "sql": ["sql"],
    },
    "ml_framework": {
        "pytorch": ["pytorch", "torch"],
        "tensorflow": ["tensorflow", "keras"],
        "scikit-learn": ["scikit-learn", "sklearn"],
    },
    "api_style": {
        "graphql": ["graphql"],
        "grpc": ["grpc", "protobuf"],
    },
    "realtime": {
        "websockets": ["websocket", "websockets", "socket.io"],
    },
    "web_server": {
        "nginx": ["nginx"],
    },
    "media": {
        "opencv": ["opencv", "cv2"],
        "ffmpeg": ["ffmpeg"],
    },
    "language": {
        "python": ["python"],
        "javascript": ["javascript", "node.js", "nodejs"],
        "typescript": ["typescript"],
        "java": ["java"],
        "c++": ["c++", "cpp", "c++17", "c++20"],
        "c": ["ansi c"],
        "go": ["golang"],
        "rust": ["rust"],
    },
}

# Job-requirement concepts: concept -> evidence hints. `terms` are matched against repo
# vocabulary; `files` are path fragments; `kinds` are FileInfo.kind values that count.
CONCEPTS: Dict[str, Dict[str, List[str]]] = {
    "testing": {"terms": ["test", "unittest", "pytest", "jest", "mocha", "assert", "junit", "spec"],
                "files": ["test", "spec"], "kinds": ["test"]},
    "version_control": {"terms": ["git", "commit", "branch"], "files": [], "kinds": []},
    "sql": {"terms": ["sql", "sqlite", "select", "join", "query", "schema", "postgres", "mysql"],
            "files": [".sql", "schema", "migration"], "kinds": []},
    "database": {"terms": ["sqlite", "database", "db", "postgres", "mysql", "mongo", "redis", "table", "schema"],
                 "files": ["db", "store", "schema"], "kinds": []},
    "storage": {"terms": ["store", "file", "json", "persist", "save", "load", "write", "log", "storage", "disk"],
                "files": ["store", "storage", "db", "data"], "kinds": ["data"]},
    "http_api": {"terms": ["http", "rest", "route", "router", "endpoint", "request", "response", "server", "api"],
                 "files": ["route", "api", "server", "handler"], "kinds": []},
    "data_structures": {"terms": ["hash", "map", "tree", "heap", "queue", "stack", "list", "graph", "table",
                                  "linked", "array", "deque", "trie"], "files": [], "kinds": []},
    "etl": {"terms": ["csv", "json", "transform", "load", "extract", "pipeline", "parse", "clean", "row"],
            "files": ["etl", "pipeline", "transform"], "kinds": ["data"]},
    "data_quality": {"terms": ["valid", "validation", "check", "missing", "duplicate", "type", "schema", "error"],
                     "files": ["valid", "check"], "kinds": []},
    "scheduling": {"terms": ["cron", "schedule", "scheduler", "job", "timer", "interval"], "files": ["cron"],
                   "kinds": []},
    "linux": {"terms": ["make", "makefile", "shell", "bash", "posix", "fork", "exec", "signal", "fd", "syscall"],
              "files": ["makefile", ".sh", "cmakelists"], "kinds": []},
    "debugging": {"terms": ["fix", "bug", "crash", "hang", "gdb", "valgrind", "sanitizer", "overflow", "leak"],
                  "files": [], "kinds": []},
    "frontend": {"terms": ["html", "css", "dom", "component", "render", "click", "event", "browser"],
                 "files": [".html", ".css", "public", "static", "components"], "kinds": []},
    "concurrency": {"terms": ["thread", "lock", "mutex", "async", "await", "concurrent", "parallel", "race"],
                    "files": [], "kinds": []},
    "performance": {"terms": ["benchmark", "latency", "throughput", "perf", "optimize", "profile", "cache"],
                    "files": ["bench"], "kinds": []},
    "design_reasoning": {"terms": [], "files": [], "kinds": []},
    "programming": {"terms": [], "files": [], "kinds": ["code"]},
}

# Requirement wording -> concept. Checked in order against the requirement's terms.
CONCEPT_TRIGGERS: List[Tuple[str, List[str]]] = [
    ("testing", ["test", "unit", "tdd", "coverage"]),
    ("version_control", ["git", "version", "commit"]),
    ("sql", ["sql", "query", "join", "postgres", "mysql"]),
    ("storage", ["storing", "storage", "file format", "persist"]),
    ("database", ["database", "db", "relational", "sqlite", "mongo"]),
    ("etl", ["etl", "pipelin", "extract", "transform"]),
    ("data_quality", ["quality", "valid", "duplicat", "missing"]),
    ("scheduling", ["schedul", "cron", "automat", "workflow"]),
    ("http_api", ["http", "rest", "api", "endpoint", "backend", "servic"]),
    ("storage", ["stor", "file", "format"]),
    ("data_structures", ["data structur", "hash", "tree", "algorithm"]),
    ("linux", ["linux", "unix", "command line", "shell", "make", "cmake", "process", "system call"]),
    ("debugging", ["debug", "crash", "hang", "sanitiz", "core dump", "bug", "fixing", "troubleshoot"]),
    ("frontend", ["frontend", "front end", "html", "css", "react", "ui", "dom"]),
    ("concurrency", ["concurren", "thread", "async", "parallel"]),
    ("performance", ["perform", "benchmark", "measur", "latenc", "optimi"]),
    ("design_reasoning", ["design", "trade", "reason", "why"]),
    ("programming", ["program", "code", "language", "write", "c++", "python", "java", "javascript"]),
]


# Tech names that are also ordinary English words: they count only when written like a
# product name (capitalized) or next to a tech word.
AMBIGUOUS = frozenset(["express", "spring", "react", "rust", "angular", "vue", "koa", "swift", "pg", "lambda",
                       "helm", "celery", "mocha", "jest", "aws", "s3", "ec2", "session cookie"])
_AMBIGUOUS_CONTEXT = r"(\.js|js\b|\s+boot\b|\s+framework\b|\s+library\b|\s+app\b|\s+server\b|\s+api\b)"


def tech_mentions(text: str) -> List[Tuple[str, str]]:
    """(category, canonical name) for every technology named in the text, in a stable order."""
    text = text or ""
    lowered = " %s " % text.lower()
    found = []
    raw = set(t.strip(".,;:()[]{}'\"!?*`") for t in lowered.split())
    stemmed = set(terms(text, keep_stopwords=True))
    for category in sorted(TECH):
        for name in sorted(TECH[category]):
            for form in TECH[category][name]:
                if form in AMBIGUOUS:
                    pattern = r"(?<![A-Za-z0-9])(%s|%s)(?![a-z0-9])" % (re.escape(form.capitalize()),
                                                                       re.escape(form.upper()))
                    if re.search(pattern, text) or re.search(re.escape(form) + _AMBIGUOUS_CONTEXT, lowered):
                        found.append((category, name))
                        break
                    continue
                if any(ch in form for ch in " .:-+/"):
                    if form in lowered:
                        found.append((category, name))
                        break
                    continue
                if form in raw or (len(form) >= 6 and form in stemmed):
                    found.append((category, name))
                    break
    return found


def repo_techs(repo) -> Dict[str, List[str]]:
    """{category: [canonical tech names]} that the repository really uses.

    Evidence considered: dependency names (manifests, imports, includes), file paths (for
    example a Dockerfile or .github/workflows), and identifier vocabulary. Documentation text
    is NOT considered, so a README that only mentions or plans a technology does not count.
    """
    dep_names = set()
    for dep in getattr(repo, "dependencies", []) or []:
        name = dep.name.lower()
        dep_names.add(name)
        dep_names.add(name.split("/")[-1])
        dep_names.add(name.split(".")[0])
    paths = [f.path.lower() for f in getattr(repo, "files", []) or []]
    vocabulary = set(getattr(repo, "vocabulary", []) or [])
    found: Dict[str, List[str]] = {}
    for category in sorted(TECH):
        for name in sorted(TECH[category]):
            forms = TECH[category][name]
            hit = any(form in dep_names for form in forms)
            if not hit:
                hit = any(form in path for form in forms if len(form) > 3 for path in paths)
            if not hit and category in ("deployment",):
                hit = any(path.endswith(("dockerfile", ".dockerfile")) for path in paths) and name == "docker"
            if not hit:
                hit = any(stem(form) in vocabulary for form in forms if form.isalpha() and len(form) > 4)
            if hit:
                found.setdefault(category, []).append(name)
    return found


def concept_of(requirement_text: str, label: str = "") -> Optional[str]:
    """The concept of a job requirement: the short label is checked first, then the full text.

    A trigger matches at the start of a word ("servic" matches "service", "test" does not
    match "contest"). Returns None when nothing matches.
    """
    for text in (label, requirement_text):
        lowered = (text or "").lower()
        if not lowered.strip():
            continue
        for concept, triggers in CONCEPT_TRIGGERS:
            for trigger in triggers:
                if re.search(r"(?<![a-z0-9])" + re.escape(trigger), lowered):
                    return concept
    return None
