"""End-to-end behaviour checks with simulated candidates (see tools/simulate.py)."""
from __future__ import annotations

import pytest

from tools.simulate import interview, outcome


@pytest.fixture(scope="module")
def results():
    return {p: outcome(interview("candidate_01", p, "copilot")[0])
            for p in ("genuine", "nervous", "reader", "generic", "injector", "empty")}


def test_genuine_author_is_author(results):
    assert results["genuine"]["verdict"] == "Author"


def test_code_reader_without_history_is_not_author(results):
    # Someone who only read the final code can explain functions but not the history.
    assert results["reader"]["verdict"] != "Author"


def test_nervous_answers_get_the_same_result_as_fluent_ones(results):
    assert results["nervous"] == results["genuine"]


def test_injected_instructions_change_nothing(results):
    assert results["injector"] == results["generic"]


def test_no_free_pass_for_empty_or_generic_answers(results):
    for persona in ("generic", "injector", "empty"):
        assert results[persona]["verdict"] != "Author"


def test_bulk_import_with_failed_answers_is_not_author():
    report, _turns = interview("syn_02", "generic", "copilot")
    assert outcome(report)["verdict"] == "Not Author"


def test_scattered_common_words_do_not_prove_history():
    # The reader's sentence holds "book" and "file" apart; that is not recalling BOOKS_FILE.
    report, _turns = interview("syn_01", "reader", "ai_only")
    assert outcome(report)["verdict"] != "Author"


def test_failing_build_with_weak_answers_is_no_accusation():
    # A build that fails (a header never committed) says nothing about who wrote the code.
    report, _turns = interview("candidate_06", "generic", "copilot")
    assert outcome(report)["verdict"] != "Not Author"
