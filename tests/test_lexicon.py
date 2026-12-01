"""Tests for copilot.lexicon."""
from __future__ import annotations

from copilot import lexicon


def names(text):
    return [name for _cat, name in lexicon.tech_mentions(text)]


def test_tech_mentions_basic_and_punctuation():
    found = names("Added a Redis caching layer, JWT auth and PostgreSQL. Deployed on Kubernetes; Docker images.")
    for expected in ("redis", "jwt", "postgresql", "kubernetes", "docker"):
        assert expected in found


def test_sql_is_its_own_category_so_it_never_conflicts_with_sqlite():
    found = lexicon.tech_mentions("Wrote SQL queries against SQLite")
    assert ("query_language", "sql") in found and ("database", "sqlite") in found


def test_tech_mentions_ignores_plain_english_words():
    found = names("I wanted to express the order lifecycle; the UI reacts to clicks in spring 2026.")
    assert "express" not in found and "react" not in found and "spring" not in found


def test_tech_mentions_accepts_product_style_names():
    assert "express" in names("Built the API with Express and Node.js")
    assert "react" in names("Front end in React")
    assert "spring" in names("Backend on Spring Boot")
    assert "aws" in names("Hosted on AWS")


def test_concept_of_uses_label_first_and_word_starts():
    assert lexicon.concept_of("you have written a complete program or service on your own", "Programming") \
        == "programming"
    assert lexicon.concept_of("you write automated tests for your own code", "Testing") == "testing"
    assert lexicon.concept_of("you use Git with small, meaningful commits", "Version control") == "version_control"
    assert lexicon.concept_of("Experience with an HTTP API, as its author or as its user.") == "http_api"
    assert lexicon.concept_of("Experience with storing data: files, a database, or a storage format") == "storage"
    assert lexicon.concept_of("won the regional contest", "") != "testing"


def test_repo_techs_ignores_readme_only_mentions(samples):
    from copilot.ingest.repo import analyze_repo

    repo = [r for r in samples["candidate_04"]["repos"] if r["name"] == "jotter-api"][0]
    facts = analyze_repo(repo["name"], repo["path"], repo["url"])
    techs = lexicon.repo_techs(facts)
    used = {name for names_ in techs.values() for name in names_}
    assert "docker" in used
    assert "redis" not in used and "jwt" not in used and "kubernetes" not in used
