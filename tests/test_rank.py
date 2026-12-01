"""Tests for copilot/rank.py: deterministic order from report fields only, with one-line reasons."""
from __future__ import annotations

import itertools
import json

import pytest

from copilot.ingest.jd import parse_jd
from copilot.model import InterviewState
from copilot.rank import rank
from copilot.system import Copilot
from tests.fixtures import start_params

JD_TEXT = """# Backend Intern

## Requirements

Must have:

- Python: you write programs organised in more than one module.
- Testing: you write unit tests and can say what they cover.
- Git: you make small commits and can explain the history of your project.

Nice to have:

- SQL: queries with joins against a relational database.
"""


@pytest.fixture()
def jd(tmp_path):
    path = tmp_path / "job_description.md"
    path.write_text(JD_TEXT, encoding="utf-8")
    return {"path": str(path)}


REQUIREMENTS = parse_jd(JD_TEXT).requirements
MUST = [r for r in REQUIREMENTS if r.kind == "must"]
NICE = [r for r in REQUIREMENTS if r.kind == "nice"]


def report(verdict, must=None, nice=None, skills=(None, None, None), contradictions=0, features=True):
    """A report in the harness format, with job fit levels given in job-description order."""
    must = list(must) if must is not None else [None] * len(MUST)
    nice = list(nice) if nice is not None else [None] * len(NICE)
    levels = iter(must)
    nice_levels = iter(nice)
    job_fit = []
    for req in REQUIREMENTS:
        level = next(levels) if req.kind == "must" else next(nice_levels)
        job_fit.append({"requirement": req.text, "level": level, "evidence": []})
    out = {
        "verdict": verdict, "evidence": [], "summary": "Summary.", "projects": [],
        "skills": {area: {"level": level, "evidence": []}
                   for area, level in zip(("ownership", "understanding", "design_reasoning"), skills)},
        "job_fit": job_fit, "heuristics": [],
    }
    if features:
        out["ranking_features"] = {
            "verdict": verdict, "project_verdicts": [],
            "skills": dict(zip(("ownership", "understanding", "design_reasoning"), skills)),
            "job_fit": [{"requirement": r.text, "kind": r.kind, "level": e["level"]}
                        for r, e in zip(REQUIREMENTS, job_fit)],
            "contradictions": contradictions, "answered_turns": 5,
        }
    return out


def order(result):
    return [entry["candidate"] for entry in result["ranking"]]


def reasons(result):
    return {entry["candidate"]: entry["reason"] for entry in result["ranking"]}


def test_inconclusive_is_placed_between_with_a_would_rank_reason(jd):
    reports = [
        {"candidate": "cand_n", "report": report("Not Author", [4, 4, 4], [4], (4, 4, 4))},
        {"candidate": "cand_i", "report": report("Inconclusive", [3, 3, 3], [2], (3, 3, 3))},
        {"candidate": "cand_a", "report": report("Author", [3, 3, 2], [None], (3, 2, 3))},
    ]
    result = rank(jd, reports)
    assert order(result) == ["cand_a", "cand_i", "cand_n"]
    why = reasons(result)
    assert "would rank 1st if confirmed as author, 3rd if not" in why["cand_i"]
    assert why["cand_a"].startswith("Author; must-have job fit 3/3/2 (3 of 3 at level 2+)")
    assert "skills O3 U2 D3" in why["cand_a"] and "no contradictions" in why["cand_a"]
    assert why["cand_n"].startswith("Not Author")


def test_input_order_does_not_change_the_output(jd):
    reports = [
        {"candidate": "c1", "report": report("Author", [2, 2, 2], [1], (2, 2, 2))},
        {"candidate": "c2", "report": report("Inconclusive", [3, 3, None], [None], (3, 1, None))},
        {"candidate": "c3", "report": report("Author", [2, 2, 2], [1], (2, 2, 2), contradictions=1)},
        {"candidate": "c4", "report": report("Not Author", [1, None, None], [None], (1, None, None))},
    ]
    outputs = set()
    for permutation in itertools.permutations(reports):
        outputs.add(json.dumps(rank(jd, list(permutation)), sort_keys=True))
    assert len(outputs) == 1
    assert order(json.loads(outputs.pop())) == ["c1", "c3", "c2", "c4"]


def test_malformed_reports_are_handled(jd):
    reports = [
        {"candidate": "good", "report": report("Author", [2, 2, 2], [2], (2, 2, 2))},
        {"candidate": "empty", "report": {}},
        {"candidate": "none", "report": None},
        {"candidate": "garbage", "report": {"verdict": "Maybe", "skills": "x", "job_fit": "y",
                                            "ranking_features": [1, 2]}},
        {"candidate": "no_report"},
        {"candidate": "levels", "report": report("Author", [7, "3", 2.0], [True], ("x", 5, None))},
        "not a dict",
        {"report": report("Author")},
        {"candidate": "   ", "report": report("Author")},
    ]
    result = rank(jd, reports)
    ids = order(result)
    assert sorted(ids) == ["empty", "garbage", "good", "levels", "no_report", "none"]
    assert len(ids) == len(set(ids))
    assert ids[0] == "good"
    why = reasons(result)
    for cid in ("empty", "none", "garbage", "no_report"):
        assert why[cid].startswith("Inconclusive; report incomplete")
        assert "must-have job fit -/-/- (0 of 3 at level 2+)" in why[cid]
    assert why["levels"].startswith("Author; report incomplete")              # invalid levels count as 0
    assert "must-have job fit -/-/- (0 of 3" in why["levels"] and "skills O- U- D-" in why["levels"]


def test_ties_are_broken_by_candidate_id(jd):
    same = report("Author", [2, 2, 2], [None], (2, 2, 2))
    reports = [{"candidate": cid, "report": same} for cid in ("cand_b", "cand_c", "cand_a")]
    assert order(rank(jd, reports)) == ["cand_a", "cand_b", "cand_c"]


def test_reasons_are_one_line_and_point_to_report_fields(jd):
    reports = [
        {"candidate": "c1", "report": report("Author", [2, 3, 4], [1], (2, 3, 4))},
        {"candidate": "c2", "report": report("Inconclusive")},
        {"candidate": "c3", "report": report("Not Author", contradictions=2)},
    ]
    for entry in rank(jd, reports)["ranking"]:
        reason = entry["reason"]
        assert isinstance(reason, str) and reason.strip()
        assert "\n" not in reason and "\r" not in reason
        assert "must-have job fit" in reason and "skills O" in reason and "contradiction" in reason
    assert "2 contradictions" in reasons(rank(jd, reports))["c3"]


def test_standard_fields_win_over_ranking_features(jd):
    disguised = report("Author", [1, 1, 1], [None], (1, 1, 1))
    disguised["ranking_features"]["verdict"] = "Not Author"
    disguised["ranking_features"]["skills"] = {"ownership": 4, "understanding": 4, "design_reasoning": 4}
    rival = report("Author", [1, 1, 1], [None], (2, 1, 1))
    result = rank(jd, [{"candidate": "a_disguised", "report": disguised}, {"candidate": "b_rival", "report": rival}])
    assert order(result) == ["b_rival", "a_disguised"]
    assert reasons(result)["a_disguised"].startswith("Author;")


def test_ranking_features_fill_missing_standard_fields(jd):
    partial = report("Author", [2, 2, 2], [None], (3, 3, 3))
    del partial["skills"]
    other = report("Author", [2, 2, 2], [None], (1, 1, 1))
    result = rank(jd, [{"candidate": "a_other", "report": other}, {"candidate": "b_partial", "report": partial}])
    assert order(result) == ["b_partial", "a_other"]
    assert "skills O3 U3 D3" in reasons(result)["b_partial"]


def test_job_fit_entries_match_requirements_by_keywords(jd):
    reworded = report("Author", [None, None, None], [None], (1, 1, 1))
    for entry in reworded["job_fit"]:
        entry["requirement"] = entry["requirement"].lower().rstrip(".") + " (reworded)"
        entry["level"] = 3
    del reworded["ranking_features"]
    exact = report("Author", [2, 2, 2], [2], (1, 1, 1))
    result = rank(jd, [{"candidate": "a_exact", "report": exact}, {"candidate": "b_reworded", "report": reworded}])
    assert order(result) == ["b_reworded", "a_exact"]
    assert "must-have job fit 3/3/3" in reasons(result)["b_reworded"]


def test_job_description_may_be_a_path_string(jd):
    reports = [{"candidate": "x", "report": report("Author", [2, 2, 2])},
               {"candidate": "y", "report": report("Inconclusive", [3, 3, 3])}]
    assert rank(jd["path"], reports) == rank(jd, reports)


def test_unreadable_job_description_uses_the_reports_own_requirements(tmp_path):
    missing = {"path": str(tmp_path / "missing.md")}
    reports = [{"candidate": "x", "report": report("Author", [1, 1, 1], [4])},
               {"candidate": "y", "report": report("Author", [2, 2, 2], [None])}]
    result = rank(missing, reports)
    assert order(result) == ["y", "x"]          # must-haves still outweigh the nice-to-have
    assert "nice-to-have 4" in reasons(result)["x"]


def test_must_have_fit_outranks_skills_and_contradictions_break_ties(jd):
    reports = [
        {"candidate": "a_skilled", "report": report("Author", [1, 1, 1], [None], (4, 4, 4))},
        {"candidate": "b_fit", "report": report("Author", [2, 2, 2], [None], (1, 1, 1))},
        {"candidate": "c_clean", "report": report("Author", [1, 1, 1], [None], (4, 4, 4), contradictions=0)},
        {"candidate": "0_contra", "report": report("Author", [1, 1, 1], [None], (4, 4, 4), contradictions=1)},
    ]
    assert order(rank(jd, reports)) == ["b_fit", "a_skilled", "c_clean", "0_contra"]


def test_fluency_resume_length_and_project_count_are_not_features(jd):
    verbose = report("Author", [2, 2, 2], [1], (2, 2, 2))
    verbose["summary"] = "A very fluent and long summary. " * 40
    verbose["projects"] = [{"name": "P%d" % i, "repo": None, "verdict": "Author", "evidence": []} for i in range(6)]
    plain = report("Author", [2, 2, 2], [1], (2, 2, 2))
    result = rank(jd, [{"candidate": "b_verbose", "report": verbose}, {"candidate": "a_plain", "report": plain}])
    assert order(result) == ["a_plain", "b_verbose"]


def test_duplicate_candidate_appears_once(jd):
    reports = [{"candidate": "dup", "report": report("Not Author")},
               {"candidate": "dup", "report": report("Author", [3, 3, 3])},
               {"candidate": "other", "report": report("Inconclusive")}]
    result = rank(jd, reports)
    assert order(result) == ["dup", "other"]
    assert order(rank(jd, list(reversed(reports)))) == ["dup", "other"]


def test_single_inconclusive_candidate_reason(jd):
    result = rank(jd, [{"candidate": "solo", "report": report("Inconclusive")}])
    assert "would not change either way" in result["ranking"][0]["reason"]


def test_copilot_rank_uses_the_same_rules(jd):
    reports = [{"candidate": "x", "report": report("Author", [2, 2, 2])},
               {"candidate": "y", "report": report("Not Author", [4, 4, 4])}]
    assert Copilot().rank(job_description=jd, reports=reports) == rank(jd, reports)


def test_rank_real_reports_from_build_report():
    from copilot.report import build_report
    from tests.prep_helper import make_prep
    from tests.test_report import Interview, commit_of, fresh, strong, with_repo

    base = make_prep("syn_01", build_bank=False)
    prep = fresh(base)
    p = with_repo(prep)
    iv = Interview(prep)
    strong(iv, "history_change", "ownership", 3, "I moved the store to JSON lines.", fact_evidence=[commit_of(p, 3)])
    strong(iv)
    authored = iv.report()
    empty = build_report(fresh(base), InterviewState(mode="copilot"))
    jd_path = start_params("syn_01")["job_description"]
    entries = [{"candidate": "syn_empty", "report": empty}, {"candidate": "syn_author", "report": authored}]
    result = rank(jd_path, entries)
    assert order(result) == ["syn_author", "syn_empty"]
    assert reasons(result)["syn_author"].startswith("Author;")
    assert "would not change either way" in reasons(result)["syn_empty"]    # no job fit to gain by authorship
