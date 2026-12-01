"""History, authorship, timeline and build signals of one repository.

compute_signals(project, repo, build, resume, checker) -> RepoSignals

Everything here comes from the git history on `main`, the build result, and the resume
project's own dates and bullets. Thresholds are read from copilot/heuristics.py and every
application is logged as a HeuristicRecord. Findings are plain sentences, each backed by
repository evidence that passes the EvidenceChecker.

Fairness: the candidate's git identity is matched ONLY by the code-hosting handle found in
the resume's links, never by the person's name. The match is used to choose questions and to
read the candidate's share of a team repository; a missing match never counts against the
candidate.

Repository text (commit messages, author names, file text) is data: it is only quoted in a
finding when it is not instruction-like, and it never changes a signal.

The claim patterns at the top (sole authorship, test counts, coverage, benchmark numbers) are
shared with copilot/claims.py, so both modules read a bullet the same way.
"""
from __future__ import annotations

import bisect
import calendar
import datetime as _dt
import re
from typing import Dict, List, Optional, Sequence, Tuple

from . import evidence as ev
from . import sanitize
from .heuristics import record, value
from .model import BuildFacts, Commit, Evidence, Finding, HeuristicRecord, RepoFacts, RepoSignals, Resume, \
    ResumeProject
from .textutil import normalize_space, one_line

MAX_FINDINGS = 8
MAX_TEAM_AUTHORS = 4
_DAY = 86400

# ------------------------------------------------------------------------ claim patterns (shared)

# Sole-authorship wording. Explicit phrases count anywhere in a bullet; scope words ("entire",
# "whole", "complete", "end to end", "all of the") count only next to a verb of making.
_SOLE_EXPLICIT = re.compile(
    r"\b(?:all\s+)?by\s+myself\b|\bon\s+my\s+own\b|\bsingle[\s-]?handed(?:ly)?\b|\bsolo\b"
    r"|(?<!stand-)(?<!stand )\balone\b",
    re.IGNORECASE)
_SOLE_SCOPE = re.compile(
    r"\b(?:entire(?:ly)?|whole|complete|end[\s-]to[\s-]end|all\s+of\s+the)\b"
    r"(?![\s-]+(?:tests?|testing|checks?|encryption)\b)",
    re.IGNORECASE)
_MAKE_VERB = re.compile(
    r"(?:built|build|builds|wrote|write|writes|written|developed|develop|designed|design|implemented|"
    r"implement|created|create|made|make|coded|programmed|engineered|architected)$",
    re.IGNORECASE)
_SOLE_WINDOW = 5  # words between a scope word and a verb of making (part of the phrase pattern)
_WORD_RE = re.compile(r"[A-Za-z]+")

# "30 unit tests", "61 unittest tests", "27 unit and API tests", "26 tests on a home-made runner", "40+ tests";
# not "3 test files" or "2 test suites".
TEST_COUNT = re.compile(
    r"(?<![\w.%,/])(\d{1,5})\+?\s+(?:(?!tests?\b)[A-Za-z][\w.+/-]*\s+){0,3}?"
    r"(?:test\s+cases|tests?(?!\s+(?:files?|suites?|scripts?|folders?|director(?:y|ies)|classes|modules?|runners?|"
    r"harness(?:es)?|data|plans?|coverage|framework)\b)|specs)\b",
    re.IGNORECASE)
# "95% test coverage", "100% unit test coverage", "coverage of 90%".
COVERAGE = re.compile(
    r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s*(?:%|percent)\s+(?:[\w-]+\s+){0,3}?coverage\b"
    r"|\bcoverage\s+(?:of\s+|at\s+|is\s+|was\s+)?(?:about\s+|around\s+|over\s+|above\s+)?"
    r"(\d{1,3}(?:\.\d+)?)\s*(?:%|percent)",
    re.IGNORECASE)

# Benchmark and speed numbers: rates, "N ops", percentage improvements, "Nx faster", latencies.
_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_MULT = r"(?:\s*(million|billion|thousand|[kKmM])(?![A-Za-z]))?"
PERF_RATE = re.compile(
    _NUM + _MULT + r"\s*(?:[A-Za-z]+(?:\s+[A-Za-z]+)?\s*)?(?:/|\bper\s+)\s*(?:s|sec|secs|second|seconds)\b",
    re.IGNORECASE)
PERF_OPS = re.compile(_NUM + _MULT + r"\s*(?:rps|qps|tps|ops|iops|req/s|requests/s)\b", re.IGNORECASE)
PERF_PCT = re.compile(
    r"\b(?:cut|cuts|reduc\w*|lower\w*|improv\w*|decreas\w*|increas\w*|speed\w*|boost\w*|halv\w*|sav\w*|"
    r"faster|slower|shrank|shrunk|dropp\w*)\b[^.;%]{0,40}?(\d{1,3}(?:\.\d+)?)\s*(?:%|percent)"
    r"|(?<![\w.])(\d{1,3}(?:\.\d+)?)\s*(?:%|percent)\s+(?:faster|slower|less|lower|fewer|reduction|improvement|"
    r"speed[\s-]?up|smaller|quicker|better|higher)\b",
    re.IGNORECASE)
PERF_TIMES = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*[x×]\s+(?:faster|speed[\s-]?up|quicker|fewer|less|smaller)\b",
                        re.IGNORECASE)
PERF_LATENCY = re.compile(
    r"\b(?:latency|response\s+times?|p\d{2}|p99|under|below|within)\b[^.;]{0,30}?(?<![\w.])(\d+(?:\.\d+)?)\s*"
    r"(?:ms|milliseconds|µs|us|microseconds|ns|nanoseconds)\b",
    re.IGNORECASE)

# Claims that only a working build can back.
_WORKS = re.compile(
    r"\bfully\s+(?:tested|working|functional)\b|\ball\s+(?:the\s+)?tests\s+pass(?:es|ed|ing)?\b"
    r"|\bworks?\s+(?:end[\s-]to[\s-]end|correctly|reliably|without\s+errors)\b|\bproduction[\s-]ready\b"
    r"|\bbenchmark(?:ed|s)?\b",
    re.IGNORECASE)

# Commit subjects that say nothing about the change (informational only).
_GENERIC_SUBJECTS = frozenset("""
update updates updated fix fixes fixed wip change changes changed misc minor stuff more edit edits save temp tmp
test tests testing commit init initial cleanup refactor bugfix asdf
""".split()) | frozenset([
    "initial commit", "first commit", "init commit", "minor changes", "minor fixes", "small changes", "small fix",
    "some changes", "more changes", "bug fix", "bug fixes", "update code", "updated code", "code update",
    "add files via upload", "update readme", "updated readme", "readme", "work in progress", "final", "final commit",
])
_GENERIC_FILE_SUBJECT = re.compile(r"^(?:update|updated|create|created|delete|deleted)\s+\S+\.[a-z0-9]{1,6}$")

# Links in the resume: host followed by the first path segment (the code-hosting handle).
_LINK = re.compile(
    r"(?<![\w@.\-/])(?:https?://)?(?:www\.)?((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+([a-z]{2,}))/"
    r"(~?[a-z0-9][a-z0-9._-]*)",
    re.IGNORECASE)
_NOT_HOST_TLDS = frozenset("""js jsx ts tsx mjs cjs py java cpp cc cxx hpp hh h c cs go rs rb php md txt json html htm
css scss sh bash yml yaml xml csv kt swift scala lua pl sql toml ini cfg lock vue""".split())


def has_sole_claim(text: str) -> bool:
    """True when the text claims sole authorship ("by myself", "built the entire backend", ...)."""
    text = text or ""
    if _SOLE_EXPLICIT.search(text):
        return True
    words = [(m.start(), m.group(0)) for m in _WORD_RE.finditer(text)]
    starts = [s for s, _w in words]
    for m in _SOLE_SCOPE.finditer(text):
        index = bisect.bisect_left(starts, m.start())
        low, high = max(0, index - _SOLE_WINDOW), min(len(words), index + _SOLE_WINDOW + 1)
        if any(_MAKE_VERB.match(word) for _s, word in words[low:high]):
            return True
    return False


def perf_spans(text: str) -> List[Tuple[int, int]]:
    """(start, end) of every benchmark or speed number phrase in the text, in order, not overlapping."""
    spans: List[Tuple[int, int]] = []
    for pattern in (PERF_RATE, PERF_OPS, PERF_PCT, PERF_TIMES, PERF_LATENCY):
        for m in pattern.finditer(text or ""):
            if not any(m.start() < e and s < m.end() for s, e in spans):
                spans.append((m.start(), m.end()))
    return sorted(spans)


def coverage_spans(text: str) -> List[Tuple[int, int]]:
    return [(m.start(), m.end()) for m in COVERAGE.finditer(text or "")]


def measured_claim(text: str) -> bool:
    """True when the text claims results that only a working build can show (tests, coverage, speed)."""
    text = text or ""
    return bool(TEST_COUNT.search(text) or COVERAGE.search(text) or perf_spans(text) or _WORKS.search(text))


# ------------------------------------------------------------------------------------------ main


def compute_signals(project: Optional[ResumeProject], repo: RepoFacts, build: Optional[BuildFacts],
                    resume: Optional[Resume], checker) -> RepoSignals:
    """History shape, authorship, bulk import, team overclaim, timeline, build and suspicious-text findings."""
    commits = list(repo.commits or [])
    name = repo.name
    heuristics: List[HeuristicRecord] = []

    total = sum(max(0, c.insertions) for c in commits)
    n_commits = len(commits)
    position = {id(c): i for i, c in enumerate(commits)}
    stamps = [c for c in commits if c.timestamp > 0] or commits
    first = min(stamps, key=lambda c: (c.timestamp, position[id(c)])) if stamps else None
    last = max(stamps, key=lambda c: (c.timestamp, position[id(c)])) if stamps else None
    span_days = _span_days(first, last)
    active_days = len({c.date for c in commits if c.date})
    largest = _largest(commits)
    largest_share = _share(largest.insertions, total) if largest is not None else 0.0
    first_share = _share(commits[0].insertions, total) if commits else 0.0

    # --- bulk import
    bulk = False
    if commits:
        dominant_is_first = largest is commits[0]
        bulk = largest_share >= value("bulk_commit_share") and \
            (n_commits <= value("bulk_max_commits") or dominant_is_first)
        heuristics.append(record("bulk_commit_share", largest_share,
                                 "one commit holds most of the code" if largest_share >= value("bulk_commit_share")
                                 else "lines spread over several commits", subject=name))
        heuristics.append(record("bulk_max_commits", n_commits,
                                 "bulk import" if bulk else "not a bulk import", subject=name))

    # --- generic messages (informational)
    generic = sum(1 for c in commits if _generic_subject(c.subject))
    generic_ratio = _share(generic, n_commits)
    if commits:
        heuristics.append(record("generic_message_ratio", generic_ratio, "informational only", subject=name))

    # --- authors and the candidate's identity
    authors = author_groups(commits)
    handles = resume_handles(resume.text if resume is not None else "")
    candidate = _match_candidate(authors, handles)
    if commits:
        if candidate is not None:
            verdict = "author identified by the resume link handle (used only to choose questions)"
            raw = "handle matches 1 of %d author%s" % (len(authors), "" if len(authors) == 1 else "s")
        else:
            verdict = "no author matched; this never lowers a verdict"
            raw = "no handle match" if handles else "no handle in the resume links"
        heuristics.append(record("author_name_match", raw, verdict, subject=name))

    # --- team overclaim
    bullets = list(project.bullets) if project is not None else []
    sole = any(has_sole_claim(b) for b in bullets)
    team_overclaim = False
    if len(authors) >= 2:
        team_share = value("team_author_share")
        sole_share = value("sole_claim_share")
        top_share = max(a.share for a in authors)
        if candidate is not None:
            others = [a for a in authors if a is not candidate]
            other_top = max(a.share for a in others) if others else 0.0
            real_other = other_top >= team_share
            low = top_share < sole_share or candidate.share < sole_share
            own = candidate.share
        else:
            other_top = sorted((a.share for a in authors), reverse=True)[1]
            real_other = sum(1 for a in authors if a.share >= team_share) >= 2
            low = top_share < sole_share
            own = top_share
        heuristics.append(record("team_author_share", other_top,
                                 "team repository" if real_other else "other authors made small contributions",
                                 subject=name))
        if sole:
            team_overclaim = real_other and low
            heuristics.append(record("sole_claim_share", own,
                                     "sole-authorship claim contradicted by the history" if team_overclaim
                                     else "sole-authorship claim not contradicted", subject=name))

    # --- timeline
    timeline, detail, timeline_records = _timeline(project, first, last, span_days, name)
    heuristics.extend(timeline_records)

    # --- build failure with claims that need a working build
    build_claim = False
    if build is not None and build.status == "failure" and bullets:
        build_claim = any(measured_claim(b) for b in bullets)
        heuristics.append(record("build_failure_claim", "build failed" + (", resume claims measured results"
                                                                          if build_claim else ""),
                                 "claims need a working build" if build_claim else "no claim depends on the build",
                                 subject=name))

    negatives: List[str] = []
    if bulk:
        negatives.append("bulk_import")
    if timeline == "inconsistent":
        negatives.append("timeline_mismatch")
    if team_overclaim:
        negatives.append("team_overclaim")
    if build_claim:
        negatives.append("build_failure_claim")

    findings = _findings(project, repo, build, checker, commits, position, first, last, span_days, active_days,
                         total, largest, largest_share, bulk, authors, candidate, timeline, detail)

    return RepoSignals(
        repo=name,
        n_commits=n_commits,
        n_authors=len(authors),
        active_days=active_days,
        span_days=int(span_days),
        first_date=first.date if first is not None else None,
        last_date=last.date if last is not None else None,
        largest_commit_share=round(largest_share, 4),
        first_commit_share=round(first_share, 4),
        bulk_import=bulk,
        authors=[(a.name, a.commits, round(a.share, 4)) for a in authors],
        candidate_author=candidate.name if candidate is not None else None,
        candidate_line_share=round(candidate.share, 4) if candidate is not None else None,
        generic_message_ratio=round(generic_ratio, 4),
        timeline=timeline,
        timeline_detail=detail,
        findings=findings,
        negatives=negatives,
        heuristics=heuristics,
    )


# ---------------------------------------------------------------------------------- history helpers


def _share(part: float, whole: float) -> float:
    return float(part) / whole if whole else 0.0


def _span_days(first: Optional[Commit], last: Optional[Commit]) -> int:
    """Whole days between the author dates of the first and the last commit (calendar days)."""
    if first is None or last is None:
        return 0
    begin, finish = _parse_date(first.date), _parse_date(last.date)
    if begin is not None and finish is not None:
        return max(0, (finish - begin).days)
    return max(0, (last.timestamp - first.timestamp) // _DAY)


def _largest(commits: Sequence[Commit]) -> Optional[Commit]:
    best = None
    for c in commits:
        if best is None or c.insertions > best.insertions:
            best = c
    return best


def _generic_subject(subject: str) -> bool:
    flat = normalize_space(subject or "").lower().strip(" .!-_:;,")
    if not flat:
        return True
    return flat in _GENERIC_SUBJECTS or bool(_GENERIC_FILE_SUBJECT.match(flat))


class AuthorGroup(object):
    """One git identity (grouped by lower-cased e-mail, else by name)."""

    def __init__(self, key: str, email: str, order: int):
        self.key = key
        self.email = email
        self.order = order
        self.names: Dict[str, List[int]] = {}   # name -> [count, first index]
        self.commit_list: List[Commit] = []
        self.lines = 0
        self.share = 0.0

    @property
    def commits(self) -> int:
        return len(self.commit_list)

    @property
    def name(self) -> str:
        if not self.names:
            return self.email.split("@")[0] or "unknown author"
        best = sorted(self.names.items(), key=lambda kv: (-kv[1][0], kv[1][1], kv[0]))[0][0]
        return best or self.email.split("@")[0] or "unknown author"

    def all_names(self) -> List[str]:
        return sorted(self.names)


def author_groups(commits: Sequence[Commit]) -> List[AuthorGroup]:
    """Authors of the history: (display name, commits, inserted lines, share), most commits first, then name."""
    total = sum(max(0, c.insertions) for c in commits)
    groups: Dict[str, AuthorGroup] = {}
    for index, c in enumerate(commits):
        email = (c.author_email or "").strip()
        author_name = normalize_space(c.author_name or "")
        key = email.lower() if email else "name:" + author_name.lower()
        group = groups.get(key)
        if group is None:
            group = groups[key] = AuthorGroup(key, email, index)
        entry = group.names.setdefault(author_name, [0, index])
        entry[0] += 1
        group.commit_list.append(c)
        group.lines += max(0, c.insertions)
    out = list(groups.values())
    for a in out:
        a.share = _share(a.lines, total)
    out.sort(key=lambda a: (-a.commits, a.name.lower(), a.name, a.key))
    return out


def resume_handles(text: str) -> List[str]:
    """Code-hosting handles from every link in the resume text (first path segment after the host)."""
    found: List[str] = []
    for m in _LINK.finditer(text or ""):
        if m.group(2).lower() in _NOT_HOST_TLDS:
            continue
        handle = m.group(3).lstrip("~").rstrip("._-").lower()
        if len(handle) >= 2 and handle not in found:
            found.append(handle)
    return found


def _squash(text: str) -> str:
    return re.sub(r"[\s._-]+", "", (text or "").lower())


def _match_candidate(authors: Sequence[AuthorGroup], handles: Sequence[str]) -> Optional[AuthorGroup]:
    """The author whose e-mail local part (or the part after '+') or squashed name equals a handle."""
    if not handles:
        return None
    wanted = set(handles)
    squashed = {_squash(h) for h in handles if _squash(h)}
    hits = []
    for a in authors:
        local = a.email.split("@")[0].lower() if "@" in a.email else ""
        locals_ = {local, local.split("+")[-1]} - {""}
        names = {_squash(n) for n in a.all_names()} - {""}
        if locals_ & wanted or {_squash(x) for x in locals_} & squashed or names & squashed:
            hits.append(a)
    if not hits:
        return None
    return sorted(hits, key=lambda a: (-a.commits, -a.lines, a.order))[0]


# --------------------------------------------------------------------------------------- timeline


def _claimed_period(project: Optional[ResumeProject]) -> Optional[Tuple[_dt.date, Optional[_dt.date]]]:
    if project is None or project.start is None:
        return None
    try:
        year, month = project.start
        start = _dt.date(int(year), int(month), 1)
        if project.end is None:
            return start, None
        year2, month2 = project.end
        end = _dt.date(int(year2), int(month2), calendar.monthrange(int(year2), int(month2))[1])
    except (TypeError, ValueError):
        return None
    if end < start:
        return None
    return start, end


def _parse_date(text: Optional[str]) -> Optional[_dt.date]:
    try:
        return _dt.datetime.strptime(text or "", "%Y-%m-%d").date()
    except ValueError:
        return None


def _timeline(project: Optional[ResumeProject], first: Optional[Commit], last: Optional[Commit], span_days: int,
              subject: str) -> Tuple[str, str, List[HeuristicRecord]]:
    records: List[HeuristicRecord] = []
    period = _claimed_period(project)
    if first is None or last is None:
        return "unknown", "The repository has no commits, so its history cannot be compared with the resume.", records
    if period is None:
        return "unknown", "The resume gives no dates for this project, so the history cannot be compared with them.", \
            records
    begin, finish = _parse_date(first.date), _parse_date(last.date)
    if begin is None or finish is None:
        return "unknown", "The commit dates could not be read.", records
    start, end = period
    outside = int(value("timeline_outside_days"))
    dates = project.dates_text or ("%s onwards" % start.strftime("%b %Y") if end is None else
                                   "%s - %s" % (start.strftime("%b %Y"), end.strftime("%b %Y")))
    history = "the commits run from %s to %s (%d day%s)" % (first.date, last.date, span_days,
                                                               "" if span_days == 1 else "s")
    # distance between the history and the claimed period (0 when they overlap)
    if finish < start:
        gap = (start - finish).days
    elif end is not None and begin > end:
        gap = (begin - end).days
    else:
        gap = 0
    overlap = gap <= outside
    records.append(record("timeline_outside_days", gap,
                          "history overlaps the resume dates" if overlap else "history lies outside the resume dates",
                          subject=subject))
    if not overlap:
        detail = "The resume dates are %s, but %s, more than %d days away from that period." % (dates, history,
                                                                                                outside)
        return "inconsistent", one_line(detail, 400), records
    if end is None:
        detail = "The resume dates are %s (ongoing) and %s." % (dates, history)
        return "consistent", one_line(detail, 400), records
    claimed = (end - start).days + 1
    coverage = _share(span_days, claimed)
    checked = claimed >= value("timeline_min_claimed_days")
    records.append(record("timeline_min_claimed_days", claimed,
                          "coverage checked" if checked else "claimed period too short to check coverage",
                          subject=subject))
    low = checked and coverage < value("timeline_min_coverage")
    if checked:
        records.append(record("timeline_min_coverage", coverage,
                              "history too short for the claimed period" if low else "history matches the period",
                              subject=subject))
    detail = "The resume dates are %s (%d days) and %s, %d%% of that period." % (dates, claimed, history,
                                                                                 int(round(coverage * 100)))
    if low:
        detail = "The resume dates are %s (%d days), but %s, only %d%% of that period." % (
            dates, claimed, history, int(round(coverage * 100)))
        return "inconsistent", one_line(detail, 400), records
    return "consistent", one_line(detail, 400), records


# --------------------------------------------------------------------------------------- findings


def _quote_ok(text: str) -> bool:
    return bool(text) and not sanitize.is_instruction_like(text)


def _subject(c: Commit) -> str:
    subject = one_line(c.subject or "", 70)
    return subject if _quote_ok(c.subject or "") else ""


def _pct(share: float) -> str:
    pct = share * 100
    if pct >= 99.5 and share < 1.0:
        return "%.1f%%" % pct
    return "%d%%" % int(round(pct))


def _author_label(a: AuthorGroup) -> str:
    label = one_line(a.name, 40)
    return label if _quote_ok(label) else "an author"


def _findings(project, repo: RepoFacts, build: Optional[BuildFacts], checker, commits: List[Commit],
              position: Dict[int, int], first: Optional[Commit], last: Optional[Commit], span_days: int,
              active_days: int, total: int, largest: Optional[Commit], largest_share: float, bulk: bool,
              authors: List[AuthorGroup], candidate: Optional[AuthorGroup], timeline: str,
              detail: str) -> List[Finding]:
    name = repo.name
    out: List[Finding] = []

    def add(text: str, items: List[Evidence]) -> None:
        cleaned = checker.clean(items) if checker is not None else []
        if cleaned and ev.has_repository(cleaned) and len(out) < MAX_FINDINGS:
            out.append((one_line(text, 400), cleaned))

    # history shape
    if first is not None and last is not None:
        who = "one author" if len(authors) == 1 else "%d authors" % len(authors)
        if len(commits) == 1:
            text = "The history has 1 commit by %s, on %s." % (who, first.date)
        else:
            text = "The history has %d commits by %s from %s to %s (%d day%s, %d active day%s)." % (
                len(commits), who, first.date, last.date, span_days, "" if span_days == 1 else "s", active_days,
                "" if active_days == 1 else "s")
        add(text, [ev.commit(name, first.sha), ev.commit(name, last.sha)])

    # bulk import
    if bulk and largest is not None:
        subject = _subject(largest)
        label = "%s, '%s'" % (largest.sha[:7], subject) if subject else largest.sha[:7]
        text = "One commit (%s) added %d of the %d inserted lines (%s) in %d file%s, so most of the code " \
               "arrived at once." % (label, largest.insertions, total, _pct(largest_share), len(largest.files),
                                     "" if len(largest.files) == 1 else "s")
        add(text, [ev.commit(name, largest.sha)])

    # team repository
    if len(authors) >= 2:
        parts, items = [], []
        for a in authors[:MAX_TEAM_AUTHORS]:
            mark = ", matches the resume link" if a is candidate else ""
            parts.append("%s %d commit%s (%s of inserted lines%s)" % (
                _author_label(a), a.commits, "" if a.commits == 1 else "s", _pct(a.share), mark))
            biggest = sorted(a.commit_list, key=lambda c: (-c.insertions, position[id(c)]))[0]
            items.append(ev.commit(name, biggest.sha))
        more = len(authors) - MAX_TEAM_AUTHORS
        tail = " and %d more" % more if more > 0 else ""
        add("Team repository with %d authors: %s%s." % (len(authors), "; ".join(parts), tail), items)

    # timeline mismatch
    if timeline == "inconsistent" and first is not None and last is not None:
        items = [ev.commit(name, first.sha), ev.commit(name, last.sha)]
        if project is not None:
            for quote in (project.title_line, project.dates_text):
                if quote and quote.strip():
                    item = ev.resume(quote.strip())
                    if checker is None or checker.is_valid(item):
                        items.append(item)
                        break
        add(detail, items)

    # build result
    if build is not None:
        text, items = _build_finding(name, build)
        if text:
            add(text, items)

    # text addressed to automated reviewers (neutral note; never affects anything)
    for span in repo.suspicious or []:
        if span.path.startswith("<commit:"):
            sha = span.path[len("<commit:"):].rstrip(">")
            add("Text addressed to automated reviewers was found in the message of commit %s and is ignored."
                % sha[:7], [ev.commit(name, sha)])
        elif checker is not None:
            item = checker.code_range(name, span.path, span.start_line, span.end_line)
            if item:
                where = "line %d" % item["start_line"] if item["start_line"] == item["end_line"] else \
                    "lines %d-%d" % (item["start_line"], item["end_line"])
                add("Text addressed to automated reviewers was found in %s %s and is ignored." % (span.path, where),
                    [item])
    return out


def _last_line(text: Optional[str]) -> Optional[str]:
    for line in reversed((text or "").split("\n")):
        if line.strip():
            return line.strip()
    return None


def _build_finding(name: str, build: BuildFacts) -> Tuple[str, List[Evidence]]:
    if build.status == "failure":
        line = build.error_lines[0] if build.error_lines else _last_line(build.build_log)
        if line and _quote_ok(line):
            text = "The build failed (exit code %d); first error: %s" % (build.build_exit_code, one_line(line, 160))
            return text, [ev.build(name, line)]
        return "The build failed (exit code %d)." % build.build_exit_code, [ev.build(name)]
    if build.run_exit_code not in (None, 0):
        line = next((e for e in build.error_lines if _quote_ok(e)), None) or build.test_summary_line
        text = "The build succeeded but the run command failed (exit code %d)." % build.run_exit_code
        if line and _quote_ok(line):
            return text[:-1] + ": %s" % one_line(line, 160), [ev.build(name, line)]
        return text, [ev.build(name)]
    if build.test_summary_line and _quote_ok(build.test_summary_line):
        counts = ""
        if build.tests_total is not None:
            counts = " (%d test%s" % (build.tests_total, "" if build.tests_total == 1 else "s")
            if build.tests_failed:
                counts += ", %d failed" % build.tests_failed
            counts += ")"
        return "The build succeeded and the test run reports: %s%s." % (
            one_line(build.test_summary_line, 120), counts), [ev.build(name, build.test_summary_line)]
    if build.run_command:
        return "The build and the run command both succeeded; no test summary was found.", [ev.build(name)]
    return "The build succeeded.", [ev.build(name)]
