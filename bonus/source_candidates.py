"""Candidate sourcing from a job description (the optional bonus feature; separate from the interviews).

    python3 -m bonus.source_candidates --job-description FILE --out DIR [--limit 10] [--per-query 15]
        [--token TOKEN] [--offline-fixtures DIR] [--since YYYY-MM-DD] [--max-queries 8] [--clone-timeout 180]

Pipeline:

1. Parse the job description (``copilot.ingest.jd``). A vague one is refused: ``DIR/refusal.json``
   holds the reason and the requirements found, the reason is printed, exit code 2.
2. Build GitHub repository-search queries from the must-have and nice-to-have requirements
   (``bonus.queries``) and run them through the official REST API (``bonus.github_api``), caching
   every response under ``DIR/cache``. Filters: not a fork, not archived, pushed since ``--since``
   (default: two years ago), under 20 MB, 1 to 500 stars, owner is a user account.
3. For the best search hits (one repository per owner), fetch the repository and the public profile
   (login, name, profile URL, bio, public repository count, account creation date; never an e-mail
   address), clone the repository into ``DIR/repos`` and verify it with the interview system's own
   analyzers (``bonus.verify``): owner's share of commits and lines, history shape, bulk import,
   tests, requirement coverage with evidence.
4. Write ``DIR/candidates.json`` (verified first, then must-have coverage, then stars ascending, then
   login) and ``DIR/report.md``, and print a short summary.

Exit codes: 0 done, 1 error, 2 job description refused as vague.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from copilot.textutil import one_line

from . import clone as clone_mod
from . import report as report_mod
from . import verify as verify_mod
from .github_api import GitHubClient, GitHubError, OfflineMiss
from .queries import DEFAULT_MAX_QUERIES, DEFAULT_MAX_SIZE_KB, Query, build_queries
from .requirements import Extraction, as_dict, extract

MIN_STARS, MAX_STARS = 1, 500
PUSHED_WITHIN_DAYS = 730
EXIT_OK, EXIT_ERROR, EXIT_VAGUE = 0, 1, 2


def log(message: str) -> None:
    print(message, file=sys.stderr)
    sys.stderr.flush()


def default_since(today: Optional[_dt.date] = None) -> str:
    today = today or _dt.date.today()
    return (today - _dt.timedelta(days=PUSHED_WITHIN_DAYS)).isoformat()


# ----------------------------------------------------------------------------------------- filters


def passes_filters(item: Dict[str, Any], since: str) -> Tuple[bool, str]:
    """Re-check every filter on a search item or repository record (the search qualifiers are
    not trusted blindly)."""
    if not isinstance(item, dict):
        return False, "not a repository record"
    if item.get("fork"):
        return False, "fork"
    if item.get("archived"):
        return False, "archived"
    if item.get("disabled"):
        return False, "disabled"
    if item.get("private") or item.get("visibility") not in (None, "public"):
        return False, "not public"
    stars = item.get("stargazers_count") or 0
    if not MIN_STARS <= stars <= MAX_STARS:
        return False, "%d stars (outside %d..%d)" % (stars, MIN_STARS, MAX_STARS)
    size = item.get("size") or 0
    if size >= DEFAULT_MAX_SIZE_KB:
        return False, "%d KB (at or above %d KB)" % (size, DEFAULT_MAX_SIZE_KB)
    pushed = str(item.get("pushed_at") or "")[:10]
    if not pushed or pushed < since:
        return False, "last push %s is before %s" % (pushed or "unknown", since)
    owner = item.get("owner") or {}
    if owner.get("type") != "User":
        return False, "owner is not a user account"
    if clone_mod.safe_name(owner.get("login"), item.get("name")) is None:
        return False, "unexpected owner or repository name"
    return True, ""


# ------------------------------------------------------------------------------------------ search


def run_searches(client: GitHubClient, queries: Sequence[Query], per_query: int, since: str
                 ) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Run every query; return the per-query rows and the repositories found, keyed by full name."""
    rows: List[Dict[str, Any]] = []
    found: Dict[str, Dict[str, Any]] = OrderedDict()
    for query in queries:
        row: Dict[str, Any] = OrderedDict([
            ("id", query.id), ("q", query.q), ("terms", list(query.terms)), ("language", query.language),
            ("requirement_ids", list(query.requirement_ids)), ("must", query.must), ("total_count", None),
            ("returned", 0), ("kept", 0), ("incomplete_results", False), ("error", None)])
        rows.append(row)
        try:
            body = client.search_repositories(query.q, per_query)
        except OfflineMiss:
            row["error"] = "not in the offline fixtures"
            continue
        except GitHubError as exc:
            row["error"] = one_line(str(exc), 300)
            log("query %s failed: %s" % (query.id, exc))
            continue
        items = body.get("items") or []
        row["total_count"] = body.get("total_count")
        row["returned"] = len(items)
        row["incomplete_results"] = bool(body.get("incomplete_results"))
        kept = 0
        for position, item in enumerate(items):
            ok, _why = passes_filters(item, since)
            if not ok:
                continue
            kept += 1
            full_name = item.get("full_name")
            record = found.get(full_name)
            if record is None:
                record = found[full_name] = {"item": item, "queries": [], "requirement_ids": set(),
                                             "best_position": position}
            record["queries"].append(query.id)
            record["requirement_ids"].update(query.requirement_ids)
            record["best_position"] = min(record["best_position"], position)
        row["kept"] = kept
    return rows, found


def preselect(found: Dict[str, Dict[str, Any]], must_ids: Set[str]) -> List[Dict[str, Any]]:
    """Repositories worth looking up, best first, one per owner: most must-have requirements served
    by the matching queries, then most matching queries, then best search position, then name."""
    def key(record: Dict[str, Any]):
        return (-len(record["requirement_ids"] & must_ids), -len(record["queries"]), record["best_position"],
                record["item"].get("full_name") or "")

    ordered = sorted(found.values(), key=key)
    out: List[Dict[str, Any]] = []
    owners: Set[str] = set()
    for record in ordered:
        login = (record["item"].get("owner") or {}).get("login") or ""
        if login.lower() in owners:
            continue
        owners.add(login.lower())
        out.append(record)
    return out


# ------------------------------------------------------------------------------------- verification


def _candidate_record(record: Dict[str, Any], repo: Dict[str, Any], user: Dict[str, Any],
                      result: verify_mod.Verification) -> Dict[str, Any]:
    must_total, must_covered = result.must_total, result.must_covered
    nice_total, nice_covered = result.nice_total, result.nice_covered
    return OrderedDict([
        ("rank", 0),
        ("login", user.get("login")),
        ("name", user.get("name")),
        ("profile_url", user.get("html_url")),
        ("bio", user.get("bio")),
        ("public_repos", user.get("public_repos")),
        ("profile_created_at", user.get("created_at")),
        ("repository", OrderedDict([
            ("full_name", repo.get("full_name")), ("name", repo.get("name")), ("url", repo.get("html_url")),
            ("description", repo.get("description")), ("language", repo.get("language")),
            ("stars", repo.get("stargazers_count")), ("topics", list(repo.get("topics") or [])),
            ("created_at", repo.get("created_at")), ("pushed_at", repo.get("pushed_at")),
            ("size_kb", repo.get("size")), ("default_branch", repo.get("default_branch"))])),
        ("matched_queries", list(record["queries"])),
        ("status", result.status),
        ("reasons", list(result.reasons)),
        ("checks", OrderedDict(result.checks)),
        ("must_have_coverage", OrderedDict([("covered", must_covered), ("total", must_total),
                                            ("ratio", round(must_covered / float(must_total), 4) if must_total
                                             else 0.0)])),
        ("nice_to_have_coverage", OrderedDict([("covered", nice_covered), ("total", nice_total),
                                               ("ratio", round(nice_covered / float(nice_total), 4) if nice_total
                                                else 0.0)])),
        ("coverage", OrderedDict(result.coverage)),
        ("signals", OrderedDict(result.signals)),
        ("could_not_verify", list(result.could_not_verify)),
    ])


def verify_candidates(client: GitHubClient, ordered: Sequence[Dict[str, Any]], extraction: Extraction, out: Path,
                      limit: int, since: str, clone_timeout: int, offline: bool
                      ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], int]:
    """Look up, clone and verify repositories in order until ``limit`` candidates are done."""
    candidates: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    attempts, max_attempts = 0, max(2 * limit, limit + 2)
    for record in ordered:
        if len(candidates) >= limit or attempts >= max_attempts:
            break
        attempts += 1
        item = record["item"]
        login, name, full_name = item["owner"]["login"], item["name"], item.get("full_name")

        def skip(reason: str) -> None:
            skipped.append(OrderedDict([("repository", full_name), ("login", login), ("reason", reason)]))
            log("skip %s: %s" % (full_name, reason))

        try:
            repo = client.repository(login, name)
        except OfflineMiss:
            skip("repository details are not in the offline fixtures")
            continue
        except GitHubError as exc:
            skip("repository lookup failed: %s" % one_line(str(exc), 200))
            continue
        if repo is None:
            skip("repository is no longer available")
            continue
        ok, why = passes_filters(repo, since)
        if not ok:
            skip("no longer passes the filters: %s" % why)
            continue
        try:
            user = client.user(login)
        except OfflineMiss:
            skip("profile is not in the offline fixtures")
            continue
        except GitHubError as exc:
            skip("profile lookup failed: %s" % one_line(str(exc), 200))
            continue
        if user is None or user.get("type") != "User":
            skip("profile is not a user account")
            continue
        folder = clone_mod.safe_name(login, name)
        dest = out / "repos" / folder
        clone_url = "%s.git" % repo.get("html_url")
        ok, note = clone_mod.clone_repo(clone_url, repo.get("default_branch") or "main", str(dest),
                                        timeout=clone_timeout, offline=offline)
        if not ok:
            skip("clone: %s" % note)
            continue
        log("verifying %s (%s)" % (full_name, note))
        try:
            result = verify_mod.verify(repo, user, str(dest), extraction)
        except Exception as exc:  # one broken repository must not end the run
            skip("analysis failed: %s" % one_line("%s: %s" % (type(exc).__name__, exc), 200))
            continue
        candidates.append(_candidate_record(record, repo, user, result))
    return candidates, skipped, len(ordered) - attempts


# -------------------------------------------------------------------------------------------- main


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python3 -m bonus.source_candidates",
                                     description="Source and verify candidates for a job description "
                                                 "from public GitHub data (shortlist for human review).")
    parser.add_argument("--job-description", required=True, help="Markdown job description file")
    parser.add_argument("--out", required=True, help="output folder (cache/, repos/, candidates.json, report.md)")
    parser.add_argument("--limit", type=int, default=10, help="candidates to verify (default 10)")
    parser.add_argument("--per-query", type=int, default=15, help="search results per query, 1-100 (default 15)")
    parser.add_argument("--token", default=None, help="GitHub token (else GITHUB_TOKEN; optional)")
    parser.add_argument("--offline-fixtures", default=None, metavar="DIR",
                        help="read recorded API responses from DIR and never use the network")
    parser.add_argument("--since", default=None, metavar="YYYY-MM-DD",
                        help="repositories pushed on or after this date (default: %d days ago)" % PUSHED_WITHIN_DAYS)
    parser.add_argument("--max-queries", type=int, default=DEFAULT_MAX_QUERIES,
                        help="at most this many search queries (default %d)" % DEFAULT_MAX_QUERIES)
    parser.add_argument("--clone-timeout", type=int, default=clone_mod.DEFAULT_TIMEOUT,
                        help="seconds allowed per git clone (default %d)" % clone_mod.DEFAULT_TIMEOUT)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    out = Path(args.out)
    try:
        out.mkdir(parents=True, exist_ok=True)
        with open(args.job_description, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        log("error: %s" % exc)
        return EXIT_ERROR
    jd_file = os.path.basename(args.job_description)
    extraction = extract(text)
    if extraction.vague:
        refusal = OrderedDict([("vague", True), ("reason", extraction.reason),
                               ("requirements_found", [r.text for r in extraction.requirements]),
                               ("job_description", jd_file)])
        (out / "refusal.json").write_text(json.dumps(refusal, indent=2, ensure_ascii=False) + "\n",
                                          encoding="utf-8")
        print("Refused: %s" % extraction.reason)
        print("Requirements found: %d (see %s)" % (len(extraction.requirements), out / "refusal.json"))
        return EXIT_VAGUE

    if args.since:
        try:
            _dt.date.fromisoformat(args.since)
        except ValueError:
            log("error: --since must be YYYY-MM-DD")
            return EXIT_ERROR
    since = args.since or default_since()
    per_query = max(1, min(100, int(args.per_query)))
    limit = max(1, int(args.limit))
    offline = bool(args.offline_fixtures)
    token = args.token or os.environ.get("GITHUB_TOKEN") or None
    queries = build_queries(extraction.requirements, since, max_queries=args.max_queries)
    print("Requirements: %d must-have, %d nice-to-have. Queries: %d." % (len(extraction.must), len(extraction.nice),
                                                                        len(queries)))
    client = GitHubClient(cache_dir=None if offline else str(out / "cache"), token=token,
                          offline_dir=args.offline_fixtures, log=log)
    rows, found = run_searches(client, queries, per_query, since)
    must_ids = {r.id for r in extraction.must}
    ordered = preselect(found, must_ids)
    candidates, skipped, not_looked_up = verify_candidates(
        client, ordered, extraction, out, limit, since, int(args.clone_timeout), offline)
    candidates = report_mod.order_candidates(candidates)

    payload: Dict[str, Any] = OrderedDict([
        ("tool", "bonus.source_candidates"),
        ("job_description", OrderedDict([("file", jd_file), ("title", extraction.jd.title), ("vague", False),
                                         ("requirements", [as_dict(r) for r in extraction.requirements])])),
        ("parameters", OrderedDict([("since", since), ("per_query", per_query), ("limit", limit),
                                    ("max_queries", int(args.max_queries)), ("stars", "%d..%d" % (MIN_STARS, MAX_STARS)),
                                    ("max_size_kb", DEFAULT_MAX_SIZE_KB), ("offline", offline),
                                    ("token_used", bool(token))])),
        ("thresholds", verify_mod.thresholds_as_dict()),
        ("queries", rows),
        ("repositories_found", len(found)),
        ("owners_found", len(ordered)),
        ("candidates", candidates),
        ("skipped", skipped),
        ("not_looked_up", not_looked_up),
    ])
    report_mod.write_json(out / "candidates.json", payload)
    report_mod.write_markdown(out / "report.md", payload)
    if not offline:
        manifest = OrderedDict([("job_description", jd_file), ("since", since), ("per_query", per_query),
                                ("limit", limit), ("max_queries", int(args.max_queries)),
                                ("requests", client.manifest)])
        (out / "cache").mkdir(parents=True, exist_ok=True)
        (out / "cache" / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n",
                                                     encoding="utf-8")

    counts = {status: sum(1 for c in candidates if c["status"] == status) for status in verify_mod.STATUSES}
    returned = sum(r["returned"] for r in rows)
    kept = sum(r["kept"] for r in rows)
    print("Search: %d results, %d kept after filters, %d repositories from %d owners." % (
        returned, kept, len(found), len(ordered)))
    print("Candidates: %d (%s); skipped %d; not looked up %d." % (
        len(candidates), ", ".join("%s %d" % (s, counts[s]) for s in verify_mod.STATUSES), len(skipped),
        not_looked_up))
    print("API requests: %d, cached or fixture replies: %d.%s" % (
        client.requests_made, client.cache_hits,
        " Offline misses: %d." % len(client.misses) if client.misses else ""))
    print("Wrote %s and %s. The shortlist is for human review; nobody was contacted." % (
        out / "candidates.json", out / "report.md"))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
