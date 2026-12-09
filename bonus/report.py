"""Output of the sourcing run: ``candidates.json`` and ``report.md``.

Both files are deterministic for the same inputs (sorted keys, a fixed candidate order, no
timestamps, no absolute paths) and both pass through ``scrub`` so no e-mail address can appear.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from copilot import sanitize
from copilot.textutil import one_line

from .github_api import scrub

STATUS_RANK = {"verified": 0, "partially verified": 1, "not verified": 2}


def sort_key(candidate: Dict[str, Any]):
    """Verified first, then must-have coverage, then stars ascending (small genuine projects are
    not buried), then login."""
    coverage = candidate.get("must_have_coverage") or {}
    ratio = coverage.get("ratio") or 0.0
    return (STATUS_RANK.get(candidate.get("status"), 9), -ratio, -(coverage.get("covered") or 0),
            candidate.get("repository", {}).get("stars") or 0, (candidate.get("login") or "").lower(),
            candidate.get("login") or "")


def order_candidates(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ordered = sorted(candidates, key=sort_key)
    for rank, candidate in enumerate(ordered, 1):
        candidate["rank"] = rank
    return ordered


def write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.write_text(json.dumps(scrub(payload), indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def _safe_text(text: Any, limit: int = 160) -> str:
    """One line of untrusted text for the report; instruction-like text is replaced by a note."""
    flat = one_line(str(text or ""), limit)
    if not flat:
        return ""
    if sanitize.is_instruction_like(flat):
        return "[text addressed to automated reviewers omitted]"
    return flat.replace("|", "\\|")


def one_line_reason(candidate: Dict[str, Any]) -> str:
    checks = candidate.get("checks") or {}
    signals = candidate.get("signals") or {}
    must = candidate.get("must_have_coverage") or {}
    parts = []
    if checks.get("owner_identified"):
        parts.append("owner wrote %d%% of lines in %d commits" % (
            int(round((signals.get("owner_line_share") or 0) * 100)), signals.get("n_commits") or 0))
    else:
        parts.append("login not matched to a git author")
    if signals.get("bulk_import"):
        parts.append("bulk import")
    elif checks.get("steady_history"):
        parts.append("%d active days" % (signals.get("active_days") or 0))
    else:
        parts.append("short history")
    parts.append("%d of %d must-haves shown" % (must.get("covered") or 0, must.get("total") or 0))
    parts.append("tests present" if checks.get("tests_present") else "no tests")
    return "; ".join(parts)


def render_markdown(payload: Dict[str, Any]) -> str:
    jd = payload.get("job_description") or {}
    params = payload.get("parameters") or {}
    lines: List[str] = []
    lines.append("# Candidate sourcing report")
    lines.append("")
    lines.append("Job: %s (%s)" % (_safe_text(jd.get("title") or "untitled", 100), jd.get("file") or ""))
    lines.append("")
    lines.append("A shortlist for a human to review. The tool looked up public GitHub data through the official "
                 "REST API, cloned each shortlisted repository and verified it with the interview system's own "
                 "analyzers. Nobody was contacted and no e-mail address was collected.")
    lines.append("")
    lines.append("## Requirements extracted")
    lines.append("")
    lines.append("| id | kind | requirement | concept | technologies / languages |")
    lines.append("| --- | --- | --- | --- | --- |")
    for req in jd.get("requirements") or []:
        techs = [t["name"] for t in req.get("technologies") or []] + list(req.get("languages") or []) + \
            list(req.get("keywords") or [])
        lines.append("| %s | %s | %s | %s | %s |" % (req["id"], req["kind"], _safe_text(req["text"], 200),
                                                      req.get("concept") or "-", ", ".join(techs) or "-"))
    lines.append("")
    lines.append("## Queries (GitHub repository search, pushed since %s)" % params.get("since"))
    lines.append("")
    lines.append("| id | query | results | returned | kept after filters |")
    lines.append("| --- | --- | --- | --- | --- |")
    for q in payload.get("queries") or []:
        result = "error: %s" % _safe_text(q["error"], 80) if q.get("error") else str(q.get("total_count"))
        lines.append("| %s | `%s` | %s | %s | %s |" % (q["id"], q["q"].replace("|", "\\|"), result,
                                                       q.get("returned", 0), q.get("kept", 0)))
    lines.append("")
    candidates = payload.get("candidates") or []
    lines.append("## Ranked shortlist (%d candidate%s)" % (len(candidates), "" if len(candidates) == 1 else "s"))
    lines.append("")
    if candidates:
        lines.append("| # | login | repository | stars | status | must-haves | one-line reason |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for c in candidates:
            repo = c.get("repository") or {}
            must = c.get("must_have_coverage") or {}
            lines.append("| %d | [%s](%s) | [%s](%s) | %s | %s | %d/%d | %s |" % (
                c["rank"], c["login"], c["profile_url"], repo.get("full_name"), repo.get("url"), repo.get("stars"),
                c["status"], must.get("covered", 0), must.get("total", 0), one_line_reason(c)))
        lines.append("")
        for c in candidates:
            repo = c.get("repository") or {}
            lines.append("### %d. %s — %s (%s)" % (c["rank"], c["login"], repo.get("full_name"), c["status"]))
            lines.append("")
            if repo.get("description"):
                lines.append("Repository description: %s" % _safe_text(repo.get("description"), 200))
            if c.get("bio"):
                lines.append("Profile bio: %s" % _safe_text(c.get("bio"), 200))
            lines.append("Matched queries: %s. Primary language: %s. Pushed: %s." % (
                ", ".join(c.get("matched_queries") or []) or "-", (c.get("signals") or {}).get("primary_language")
                or "-", (repo.get("pushed_at") or "")[:10]))
            lines.append("")
            for reason in c.get("reasons") or []:
                lines.append("- %s" % reason)
            coverage = c.get("coverage") or {}
            if coverage:
                lines.append("- Evidence per requirement:")
                for rid in sorted(coverage, key=lambda r: int(r[1:]) if r[1:].isdigit() else 0):
                    lines.append("  - %s: %s" % (rid, ", ".join(_evidence_text(e) for e in coverage[rid])))
            if c.get("could_not_verify"):
                lines.append("- Could not verify: %s" % "; ".join(c["could_not_verify"]))
            lines.append("")
    else:
        lines.append("No candidate could be verified.")
        lines.append("")
    skipped = payload.get("skipped") or []
    lines.append("## Not verified")
    lines.append("")
    if skipped:
        for s in skipped:
            lines.append("- %s: %s" % (s.get("repository"), _safe_text(s.get("reason"), 200)))
    else:
        lines.append("- Every looked-up repository was cloned and analyzed.")
    not_looked = payload.get("not_looked_up") or 0
    if not_looked:
        lines.append("- %d further search result%s not looked up (candidate limit reached)." % (
            not_looked, " was" if not_looked == 1 else "s were"))
    for q in payload.get("queries") or []:
        if q.get("error"):
            lines.append("- Query %s failed: %s" % (q["id"], _safe_text(q["error"], 160)))
        elif q.get("incomplete_results"):
            lines.append("- Query %s: GitHub reported incomplete results (search timed out server-side)." % q["id"])
    lines.append("")
    lines.append("## Thresholds")
    lines.append("")
    for key, item in (payload.get("thresholds") or {}).items():
        lines.append("- `%s` = %s: %s" % (key, item.get("value"), item.get("description")))
    lines.append("")
    return "\n".join(lines)


def _evidence_text(item: Dict[str, Any]) -> str:
    kind = item.get("type")
    if kind == "code":
        return "%s lines %s-%s" % (item.get("path"), item.get("start_line"), item.get("end_line"))
    if kind == "commit":
        return "commit %s" % item.get("commit")
    return str(kind)


def write_markdown(path: Path, payload: Dict[str, Any]) -> None:
    path.write_text(scrub(render_markdown(scrub(payload))), encoding="utf-8")
