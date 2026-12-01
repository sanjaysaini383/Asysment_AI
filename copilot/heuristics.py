"""Every heuristic number the system uses, in one place.

The challenge rules require each heuristic to be declared with the raw signal value,
the threshold, the verdict and where the threshold came from. Modules never hard-code
a threshold: they read it from DEFS here and log each application with `record()`;
the report lists those records in `heuristics`.

Sources must stay honest. "Initial value" means the number was set by hand and is
waiting for calibration on the sample and synthetic candidates (doc/TESTING.md).
When a value is calibrated, update both the number and its source.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List

from .model import HeuristicRecord

INITIAL = "Initial value set by hand from the challenge rules; pending calibration (doc/TESTING.md)."


@dataclass(frozen=True)
class HeuristicDef:
    key: str
    name: str          # what it measures
    threshold: Any     # number or text
    source: str


DEFS: Dict[str, HeuristicDef] = {}


def define(key: str, name: str, threshold: Any, source: str = INITIAL) -> HeuristicDef:
    if key in DEFS:
        raise ValueError("heuristic %r defined twice" % key)
    DEFS[key] = HeuristicDef(key=key, name=name, threshold=threshold, source=source)
    return DEFS[key]


def value(key: str) -> Any:
    """The threshold of a heuristic."""
    return DEFS[key].threshold


def record(key: str, raw_value: Any, verdict: str, subject: str = "") -> HeuristicRecord:
    """One application of a heuristic, for the report. `subject` names what it was applied to."""
    d = DEFS[key]
    name = d.name if not subject else "%s (%s)" % (d.name, subject)
    if isinstance(raw_value, float):
        raw_value = round(raw_value, 3)
    return HeuristicRecord(name=name, raw_value=raw_value, threshold=d.threshold, verdict=verdict,
                           source=d.source)


def as_dicts(records: Iterable[HeuristicRecord]) -> List[Dict[str, Any]]:
    out = []
    seen = set()
    for r in records:
        item = {"name": r.name, "raw_value": r.raw_value, "threshold": r.threshold, "verdict": r.verdict,
                "source": r.source}
        k = (r.name, str(r.raw_value), r.verdict)
        if k not in seen:
            seen.add(k)
            out.append(item)
    return out


# --------------------------------------------------------------------------- repository history signals
define("bulk_commit_share", "Largest single commit's share of all inserted lines", 0.8)
define("bulk_max_commits", "Commit count at or below which a dominant commit counts as a bulk import", 3)
define("team_author_share", "Inserted-line share from which another author counts as a real contributor", 0.2)
define("sole_claim_share", "Candidate's inserted-line share below which a sole-authorship claim is contradicted",
       0.5)
define("timeline_min_coverage", "Share of the resume's claimed period that the commit history must span", 0.25)
define("timeline_min_claimed_days", "Claimed project duration (days) from which timeline coverage is checked", 30)
define("timeline_outside_days", "Days the commit history may lie outside the resume's claimed period", 62)
define("generic_message_ratio", "Share of commits with a generic message (update, fix, wip, ...); informational",
       "none (informational only)")
define("author_name_match", "Author identity matched to the resume by name tokens or e-mail handle "
       "(used only to choose questions; a mismatch never lowers a verdict)", "all name tokens or the handle")

# ----------------------------------------------------------------------------------------- resume claims
define("test_count_verified", "Measured tests / claimed tests at or above which a test-count claim is verified",
       0.9)
define("test_count_contradicted", "Measured tests / claimed tests below which a test-count claim is contradicted",
       0.5)
define("claim_term_coverage", "Share of a claim's specific terms found in the repository for 'verified'", 0.6)

# ------------------------------------------------------------------------------------------- relevance
define("relevance_order", "Projects are ordered by the share of job requirement terms found in the repository "
       "(ordering only; every project is still verified)", "none (ordering only)")

# --------------------------------------------------------------------------------------- answer judging
define("fact_typo_tolerance", "Typos tolerated per matched term (edit distance)", "0 under 5 letters, 1 from 5, "
       "2 from 9; numbers exact")
define("answer_meets_facts", "Answer-key facts an answer must contain to fully meet a question",
       "the question's min_facts (1-3)")
define("answer_vague_specificity", "Project-specific terms below which an answer counts as vague", 2)
define("partial_level_drop", "Levels subtracted when an answer only partly meets its question", 1)

# ---------------------------------------------------------------------------------------- interview flow
define("followup_max", "Follow-up questions allowed on one topic", 2)
define("ai_only_min_questions", "Questions asked in AI-only mode before the interview may end", 4)
define("ai_only_ownership_turns", "Ownership-relevant turns needed before an AI-only interview may end", 2)
define("empty_streak_stop", "Consecutive empty or 'don't know' answers that end an AI-only interview", 3)

# -------------------------------------------------------------------------------------------- verdicts
define("author_min_positive", "Turns with correct project-specific knowledge needed for an Author verdict", 2)
define("not_author_min_negative", "Independent strong negative signals needed for a Not Author verdict", 2)
