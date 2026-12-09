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
define("build_failure_claim", "Failed build while the resume claims results that need a working build "
       "(test counts, coverage, benchmark numbers)", "build status failure and at least one such claim")

# ----------------------------------------------------------------------------------------- resume claims
define("test_count_verified", "Measured tests / claimed tests at or above which a test-count claim is verified",
       0.9)
define("test_count_contradicted", "Measured tests / claimed tests below which a test-count claim is contradicted",
       0.5)
define("claim_term_coverage", "Share of a claim's specific terms found in the repository for 'verified'", 0.6)

# ------------------------------------------------------------------------------------------- relevance
define("relevance_order", "Projects are ordered by the share of job requirement terms found in the repository "
       "(ordering only; every project is still verified)", "none (ordering only)")
define("project_name_jaccard", "Word overlap (Jaccard) of a resume project name and a repository name from which "
       "they are matched when no link matches", 0.5)
define("relevance_must_weight", "Weight of a must-have requirement in a project's relevance score", 2)
define("relevance_nice_weight", "Weight of a nice-to-have requirement in a project's relevance score", 1)
define("relevance_min_commits", "Commits from which a repository shows a version-control requirement", 5)
define("relevance_min_code_files", "Code files (in the named language) from which a repository shows a "
       "programming requirement", 2)
define("relevance_min_term_hits", "Concept or keyword terms of a requirement that must appear in a repository "
       "(or in the project's claims) to show that requirement", 2)

# --------------------------------------------------------------------------------------- answer judging
define("fact_typo_tolerance", "Typos tolerated per matched term (edit distance)", "0 under 5 letters, 1 from 5, "
       "2 from 9; numbers exact")
define("answer_meets_facts", "Answer-key facts an answer must contain to fully meet a question",
       "the question's min_facts (1-3)")
define("answer_vague_specificity", "Project-specific terms below which an answer counts as vague", 2)
define("partial_level_drop", "Levels subtracted when an answer only partly meets its question", 1)
define("answer_rich_specificity", "Project-specific terms that let a paraphrased answer meet a code or design "
       "question: with at least one answer-key fact, or with reasons for a 'why' question (never for history or "
       "ownership questions)", 6,
       "Human-written answer test (tests/personas/): correct answers that explained in words instead of function "
       "names matched 1 of 2-3 key facts while using 10 or more project terms; vague answers use under 4.")

# ---------------------------------------------------------------------------------------- interview flow
define("followup_max", "Follow-up questions allowed on one topic", 2)
define("ai_only_min_questions", "Questions asked in AI-only mode before the interview may end", 4)
define("ai_only_ownership_turns", "Ownership-relevant turns needed before an AI-only interview may end", 2)
define("empty_streak_stop", "Consecutive empty or 'don't know' answers that end an AI-only interview", 3)
define("area_well_covered_turns", "Strong turns after which an area's planned questions wait while another area "
       "has no turn yet", 2)
define("question_priority_contradiction_probe", "Question bank priority of a neutral question about a contradicted "
       "resume claim", 0.95, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_team_part", "Question bank priority of the question about the candidate's own part of a "
       "team repository", 0.9, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_history_fix", "Question bank priority of a question about a bug-fix commit", 0.9,
       "Set by hand from doc/PLAN.md section 6 (history is the most AI-resistant); orders questions only")
define("question_priority_history_fix_claim", "Question bank priority of a bug-fix question that matches a resume "
       "bug-fix claim", 1.0, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_history_change", "Question bank priority of a question about a commit that moved away "
       "from an earlier approach", 0.85, "Set by hand from doc/PLAN.md section 6; orders questions only")
define("question_priority_history_order", "Question bank priority of the question about what was written first",
       0.4, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_history_order_bulk", "Question bank priority of the question about what was written first "
       "when the history is too short to show it (bulk import)", 0.9,
       "Set by hand from doc/PLAN.md section 5 (a bulk import must be probed in the interview); orders questions only")
define("question_priority_walkthrough", "Question bank priority of a walkthrough of a central function", 0.8,
       "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_overview", "Question bank priority of the opening overview question", 0.75,
       "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_requirement_must", "Question bank priority of a question about a must-have job "
       "requirement", 0.75, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_requirement_nice", "Question bank priority of a question about a nice-to-have job "
       "requirement", 0.5, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_adapt", "Question bank priority of a level-4 question (change a component under a new "
       "constraint)", 0.7, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_constant_why", "Question bank priority of a question about the value of a named constant",
       0.7, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_dependency_why", "Question bank priority of a question about the choice of a library",
       0.65, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_structure_why", "Question bank priority of a question about how a project is split into "
       "parts", 0.6, "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_claim_probe", "Question bank priority of a question about a verified resume claim", 0.6,
       "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_priority_build_failure", "Question bank priority of a question about a failed build", 0.6,
       "Set by hand from doc/PLAN.md section 6; orders questions only, never a verdict")
define("question_project_weight_first", "Question bank priority multiplier for the most relevant project", 1.0,
       "Set by hand: the most relevant project is asked about first (doc/PLAN.md section 6)")
define("question_project_weight_second", "Question bank priority multiplier for the second most relevant project",
       0.85, "Set by hand: the most relevant project is asked about first (doc/PLAN.md section 6)")
define("question_project_weight_later", "Question bank priority multiplier for the third and later projects", 0.7,
       "Set by hand: the most relevant project is asked about first (doc/PLAN.md section 6)")
define("question_other_author_weight", "Question bank priority multiplier for a history question about a commit "
       "made by another author", 0.7, "Set by hand: the candidate's own commits are the fairest history questions")
define("question_fix_claim_overlap", "Specific terms a resume bug-fix claim must share with a fix commit (message, "
       "changed files and functions) for the commit to count as that fix", 2, INITIAL)
define("question_change_removed_identifiers", "Identifiers removed from main (gone from the final code) from which "
       "a commit counts as a change of approach", 2, INITIAL)
define("question_history_early_share", "Share of the earliest commits whose new code files count as written first",
       0.25, INITIAL)

# -------------------------------------------------------------------------------------------- verdicts
define("author_min_positive", "Turns with correct project-specific knowledge needed for an Author verdict", 2)
define("not_author_min_negative", "Independent strong negative signals needed for a Not Author verdict", 2)
define("author_history_proof", "Strong answers to history or team questions an Author verdict needs whenever the "
       "repository history allows such questions", 1,
       "Design rule: code understanding alone can come from reading the final code or asking an AI; only the "
       "history shows authorship (PLAN.md section 6). Persona simulation: a code-reader persona reached Author "
       "without this rule (tools/simulate.py).")
define("history_fact_required", "Facts only the history shows (what a commit fixed or replaced, its message, "
       "removed code) a strong answer to a history question must contain", 1,
       "Design rule: today's function names are visible in the final code, so they cannot prove a history answer "
       "(PLAN.md section 6).")
define("report_failed_ownership_min", "Weak or empty answers to ownership questions (history, team part, claim or "
       "contradiction probes) that count as one negative signal and block an Author verdict", 2)
define("report_author_history_min", "Strong history or team-part answers an Author verdict needs when the "
       "repository has a static negative signal (bulk import, timeline, team, build or contradicted claim)", 1)
define("report_design_understanding_level", "Understanding level credited by a strong design-reasoning answer", 2)
define("report_job_keyword_overlap", "Requirement keywords a turn's matched facts or answer must share to count "
       "toward that job requirement (keyword rule)", 2)
define("report_evidence_rule", "Evidence a decided verdict or level needs after validation, otherwise it is "
       "withdrawn (verdict Inconclusive, level lowered or null)",
       "1 code, commit or build item and, once an answer was recorded, 1 answer quote",
       "Harness rule: every verdict and level cites the code and the conversation (starter-kit/docs/REPORT_FORMAT.md)")
define("rank_must_level", "Job-fit level at or above which a must-have requirement counts as met when ranking", 2)
