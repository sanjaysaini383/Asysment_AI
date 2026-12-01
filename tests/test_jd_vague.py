"""Vague job descriptions: soft qualities are not skills; named skills and products are."""
from __future__ import annotations

from copilot.ingest.jd import parse_jd


def test_soft_requirements_with_ordinary_words_are_vague():
    jd = parse_jd("# Rockstar Developer\n\n## Requirements\n\n"
                  "- Passion for technology and a love of building cool stuff.\n"
                  "- A rockstar attitude: you hit the ground running from day one.\n"
                  "- A team player who thrives in a fast-paced environment.\n"
                  "- Great communication skills and a hunger to learn.\n")
    assert jd.vague and jd.vague_reason


def test_named_skills_and_products_are_concrete():
    jd = parse_jd("# Designer\n\n## Requirements\n\n- Experience with Figma and user research.\n"
                  "- You write tests for your own code.\n")
    assert not jd.vague


def test_brief_reports_a_vague_job_description():
    from copilot.brief import build_brief
    from tests.prep_helper import make_prep

    prep = make_prep("syn_08")
    assert prep.jd.vague
    assert "job fit cannot be judged" in build_brief(prep)["summary"].lower()
