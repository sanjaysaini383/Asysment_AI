"""Shared data model. Every module exchanges these types.

Plain dataclasses with no behaviour beyond small helpers. Python 3.9 compatible.
Evidence objects are plain dicts in exactly the harness format (see copilot/evidence.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

AREAS = ("ownership", "understanding", "design_reasoning", "job_fit")
SKILL_AREAS = ("ownership", "understanding", "design_reasoning")
VERDICTS = ("Author", "Not Author", "Inconclusive")
CLAIM_STATUSES = ("verified", "contradicted", "unverifiable")
OUTCOMES = ("strong", "partial", "weak", "empty", "contradicted")

Evidence = Dict[str, Any]
Finding = Tuple[str, List[Evidence]]  # (plain-language statement, evidence)


# --------------------------------------------------------------------------------------------- resume


@dataclass
class ResumeProject:
    name: str                          # project name as written, e.g. "Tlawng Raft"
    title_line: str                    # the full title line exactly as in resume.txt
    tagline: str                       # rest of the title line without name and dates, e.g. "browser game"
    dates_text: Optional[str]          # e.g. "Jan 2026 - Mar 2026", exactly as written, or None
    start: Optional[Tuple[int, int]]   # (year, month), month 1-12
    end: Optional[Tuple[int, int]]     # (year, month); same as start for a single month
    url: Optional[str]                 # link exactly as written (may lack https://)
    bullets: List[str]                 # bullet texts exactly as written, without the leading "- "
    line_no: int                       # 0-based index of title_line in the resume text


@dataclass
class Resume:
    text: str                          # full resume text, raw
    projects: List[ResumeProject]
    skills: List[str]                  # items of a SKILLS-like section, exact substrings
    section_titles: List[str]
    scrubbed_text: str                 # SKILLS + PROJECTS (+ EXPERIENCE) only: no name, contact, education,
                                       # location. The only resume text a scorer or an LLM may see.


# ------------------------------------------------------------------------------------ job description


@dataclass
class Requirement:
    id: str                            # "R1", "R2", ... in document order
    text: str                          # the bullet text exactly as written, without "- "
    label: str                         # short name, e.g. "SQL" (text before the first ":" when short)
    kind: str                          # "must" | "nice"
    keywords: List[str]                # textutil.terms() of the label and text, most specific first


@dataclass
class JobDescription:
    text: str
    title: Optional[str]
    requirements: List[Requirement]
    vague: bool
    vague_reason: Optional[str]


# ------------------------------------------------------------------------------------------- build


@dataclass
class BuildFacts:
    repo: str
    status: str                        # "success" | "failure" (copied from the build result)
    environment: str
    build_command: str
    build_exit_code: int
    run_command: Optional[str]
    run_exit_code: Optional[int]
    build_log: str                     # full text, "" if unreadable
    run_output: Optional[str]          # full text, None when there was no run
    tests_total: Optional[int]
    tests_passed: Optional[int]
    tests_failed: Optional[int]
    test_summary_line: Optional[str]   # exact line (from build_log or run_output) the counts came from
    error_lines: List[str]             # exact lines showing errors (compiler errors, failing tests), max 10
    missing_files: List[str]           # files the build could not find, e.g. "core.hpp"


# -------------------------------------------------------------------------------------- repository


@dataclass
class FileInfo:
    path: str                          # relative to the repo root, "/" separated
    lines: int                         # exactly as the harness counts: split on \n, drop one trailing ""
    language: Optional[str]            # "python", "javascript", "typescript", "java", "cpp", "c", "go", ...
    kind: str                          # "code" | "test" | "doc" | "config" | "data" | "other"
    binary: bool


@dataclass
class Symbol:
    name: str
    kind: str                          # "function" | "method" | "class" | "struct" | "interface" | "enum"
    path: str
    start_line: int                    # 1-based line of the definition
    end_line: int                      # 1-based last line of the body (best effort, within the file)
    signature: str                     # the definition line, whitespace-normalized
    container: Optional[str]           # enclosing class or struct, if any
    is_test: bool
    calls: List[str]                   # names of other repo symbols referenced in the body, sorted unique


@dataclass
class Constant:
    name: str                          # e.g. "TICK_MS"
    value: str                         # literal as written, e.g. "16" or "1 / 60"
    path: str
    line: int
    used_in: List[str]                 # names of symbols that reference it, sorted unique


@dataclass
class Dependency:
    name: str                          # e.g. "sqlite3", "express", "redis"
    source: str                        # "manifest" | "import" | "include"
    stdlib: bool                       # standard library of its language (best effort)
    sites: List[Tuple[str, int]]       # (path, 1-based line) where declared or imported, max 5


@dataclass
class CommitFile:
    path: str
    added: int                         # -1 when binary
    deleted: int


@dataclass
class Commit:
    sha: str                           # full 40-character id
    author_name: str
    author_email: str
    timestamp: int                     # author time, unix seconds
    date: str                          # author date, "YYYY-MM-DD"
    subject: str
    body: str
    files: List[CommitFile]
    insertions: int
    deletions: int
    parents: int


@dataclass
class CommitDiff:
    sha: str
    added: Dict[str, List[Tuple[int, str]]]     # path -> [(new 1-based line number, line text)]
    removed: Dict[str, List[Tuple[int, str]]]   # path -> [(old 1-based line number, line text)]
    identifiers_added: List[str]                # identifiers in added lines that are not in removed lines
    identifiers_removed: List[str]              # identifiers in removed lines that no longer exist on main


@dataclass
class TextSpan:
    path: str                          # file path, or "<commit:SHA>" for a commit message
    start_line: int
    end_line: int
    text: str


@dataclass
class RepoFacts:
    name: str
    path: str                          # absolute path of the clone; never put it in a reply
    url: str
    files: List[FileInfo]              # tracked regular files on main, sorted by path
    languages: Dict[str, int]          # language -> lines of code files
    primary_language: Optional[str]
    readme: Optional[str]              # path of the main README
    readme_summary: Optional[TextSpan] # first descriptive paragraph; never an instruction-like block
    readme_headings: List[TextSpan]
    todo_items: List[TextSpan]         # unchecked "- [ ]" items and TODO/FIXME comments
    manifests: List[str]               # package.json, requirements.txt, pom.xml, Makefile, ...
    dependencies: List[Dependency]
    entry_points: List[TextSpan]       # where the program starts (main function, server start, CLI)
    symbols: List[Symbol]              # sorted by (path, start_line)
    constants: List[Constant]
    test_files: List[str]
    test_count_static: int             # test functions or cases found in the code
    commits: List[Commit]              # main, oldest first
    suspicious: List[TextSpan]         # instruction-like text in files or commit messages
    vocabulary: List[str]              # sorted unique textutil.terms of identifiers, file names, README
    cache: Dict[str, str] = field(default_factory=dict, repr=False)  # path -> file text (filled lazily)


# ----------------------------------------------------------------------------------------- signals


@dataclass
class HeuristicRecord:
    name: str                          # what the heuristic measures, made specific (repo, turn)
    raw_value: Any                     # number or text
    threshold: Any                     # number or text
    verdict: str                       # free text, e.g. "single bulk commit" (not a verdict word)
    source: str                        # where the threshold came from


@dataclass
class RepoSignals:
    repo: str
    n_commits: int
    n_authors: int
    active_days: int
    span_days: int
    first_date: Optional[str]
    last_date: Optional[str]
    largest_commit_share: float        # largest commit's share of all inserted lines
    first_commit_share: float          # first commit's share of all inserted lines
    bulk_import: bool
    authors: List[Tuple[str, int, float]]   # (author name, commits, share of inserted lines)
    candidate_author: Optional[str]    # author identity matched to the candidate, or None
    candidate_line_share: Optional[float]
    generic_message_ratio: float
    timeline: str                      # "consistent" | "inconsistent" | "unknown"
    timeline_detail: str
    findings: List[Finding]            # plain-language facts with evidence (brief statements, notes)
    negatives: List[str]               # static negative signals that fired: "bulk_import",
                                       # "timeline_mismatch", "team_overclaim", "build_failure_claim"
    heuristics: List[HeuristicRecord]


# ------------------------------------------------------------------------------------------ claims


@dataclass
class ClaimCheck:
    claim: str                         # the resume bullet exactly as written
    status: str                        # "verified" | "contradicted" | "unverifiable"
    evidence: List[Evidence]
    explanation: str                   # one plain sentence: why this status
    topics: List[str]                  # key terms of the claim, for question generation


# --------------------------------------------------------------------------------------- interview


@dataclass
class Fact:
    id: str
    text: str                          # what a real author would mention, in plain words
    alternatives: List[List[str]]      # OR of AND-groups of textutil.terms; matched if any group is present
    kind: str                          # "identifier" | "file" | "value" | "library" | "behavior" |
                                       # "history" | "concept"
    history_only: bool                 # only visible in the history, not in the final code
    evidence: List[Evidence]
    probe: str = ""                    # one-line follow-up question aimed at this fact without revealing it


@dataclass
class Question:
    id: str                            # stable, e.g. "q:tlawng-raft:history_fix:3f2a1b0"
    text: str                          # one line
    reason: str                        # one line
    area: str                          # one of AREAS
    level: int                         # target level 1-4
    project: str                       # project name
    repo: Optional[str]
    kind: str                          # see copilot/questions.py
    facts: List[Fact]                  # the answer key
    min_facts: int                     # facts needed to fully meet the question
    evidence: List[Evidence]           # what the question is based on
    requirement_id: Optional[str] = None
    priority: float = 0.0
    parent_id: Optional[str] = None    # set on follow-ups
    forbidden_terms: List[str] = field(default_factory=list)  # answer terms that contradict the code


@dataclass
class Judgement:
    turn: int
    asked: str                         # the question actually asked
    question: Question                 # what the answer is judged against
    own_question: bool                 # the interviewer asked something other than the suggestion
    answer: str
    empty: bool
    dont_know: bool
    matched: List[Tuple[str, str]]     # (fact id, exact quote from the answer)
    missed: List[str]                  # fact ids
    coverage: float                    # len(matched) / max(1, len(facts))
    specificity: int                   # project-specific terms in the answer
    vague: bool
    causal: bool
    adaptive: bool
    contradictions: List[Finding]      # (plain text, evidence: answer quote + code)
    admissions: List[str]              # exact answer quotes saying someone else wrote it / copied it
    injection: bool                    # instruction-like text in the answer (ignored for scoring)
    outcome: str                       # one of OUTCOMES
    level_shown: Optional[int]         # level demonstrated in question.area
    assessment: str
    follow_up: Optional[str]
    evidence: List[Evidence]
    heuristics: List[HeuristicRecord]


@dataclass
class ProjectPrep:
    project: ResumeProject
    repo: Optional[RepoFacts]
    build: Optional[BuildFacts]
    signals: Optional[RepoSignals]
    claims: List[ClaimCheck]
    relevance: float
    relevance_text: str
    requirement_ids: List[str]         # JD requirements this project gives evidence for
    overview: str
    statements: List[Finding]


@dataclass
class Prep:
    mode: str                          # "copilot" | "ai_only"
    resume: Resume
    jd: JobDescription
    projects: List[ProjectPrep]        # most relevant first
    repos: Dict[str, RepoFacts]
    builds: Dict[str, BuildFacts]
    bank: List[Question]
    checker: Any                       # copilot.evidence.EvidenceChecker
    heuristics: List[HeuristicRecord]


@dataclass
class InterviewState:
    mode: str
    turn: int = 0                                  # questions asked so far
    suggested: Optional[Question] = None           # last suggestion
    current: Optional[Question] = None             # question being answered (set by asked)
    current_asked: Optional[str] = None
    judgements: List[Judgement] = field(default_factory=list)
    used: List[str] = field(default_factory=list)  # question ids asked, in order
    followups: Dict[str, int] = field(default_factory=dict)  # root question id -> follow-ups asked
    ended: bool = False
