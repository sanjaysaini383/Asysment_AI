"""Tests for copilot.ingest.jd: title, requirements (must / nice), labels, keywords, vagueness."""
from __future__ import annotations

import pytest

from copilot.ingest.jd import parse_jd, requirement_label
from copilot.textutil import normalize_space, terms, unique
from tests.fixtures import RANKING_JD, read, start_params

M, N = "must", "nice"

# Hand-checked against the seven sample job descriptions: title, then (label, kind) per requirement.
SAMPLE_JDS = {
    "candidate_01": ("Data Engineer Intern", [
        ("SQL", M), ("Python", M), ("ETL pipelines", M), ("Data quality", M),
        ("Experience with a relational database", N), ("Experience with scheduling or automating jobs", N)]),
    "candidate_02": ("Software Engineer Intern - Kettlewick Systems", [
        ("Java", M), ("Object-oriented programming", M), ("REST basics", M), ("Testing", M),
        ("Git in a team", N), ("SQL basics", N)]),
    "candidate_03": ("Backend Developer Intern", [
        ("Python", M), ("REST APIs", M), ("SQL", M), ("Testing", M),
        ("Experience with finding and fixing a bug", N), ("Clear written communication", N)]),
    "candidate_04": ("Backend/ML Platform Intern", [
        ("Python", M), ("REST APIs", M), ("Docker", M), ("Testing", M), ("Redis", N), ("PostgreSQL", N)]),
    "candidate_05": ("Full-Stack Developer Intern", [
        ("JavaScript", M), ("Node.js", M), ("HTML and CSS", M), ("REST", M), ("Automated testing", N), ("Git", N)]),
    "candidate_06": ("Systems Software Intern", [
        ("C++17", M), ("Data structures", M), ("Linux", M), ("Debugging", M), ("Storage basics", N),
        ("Testing and measurement", N)]),
    "ranking": ("Software Engineering Intern", [
        ("Programming", M), ("Testing", M), ("Design reasoning", M), ("Version control", M),
        ("Experience with storing data", N), ("Experience with an HTTP API", N)]),
}


def _jd_text(key):
    if key == "ranking":
        return read(str(RANKING_JD))
    return read(start_params(key)["job_description"]["path"])


def _summary(jd):
    return [(r.label, r.kind) for r in jd.requirements]


# ------------------------------------------------------------------------------------------ samples


@pytest.mark.parametrize("key", sorted(SAMPLE_JDS))
def test_sample_job_descriptions(key):
    text = _jd_text(key)
    jd = parse_jd(text)
    title, expected = SAMPLE_JDS[key]
    assert jd.title == title
    assert _summary(jd) == expected
    assert [r.id for r in jd.requirements] == ["R%d" % i for i in range(1, len(expected) + 1)]
    assert jd.vague is False and jd.vague_reason is None
    flat = normalize_space(text)
    for req in jd.requirements:
        assert normalize_space(req.text) in flat              # usable as a job_description quote
        assert not req.text.startswith("- ")
        label_terms = unique(terms(req.label))
        assert req.keywords[:len(label_terms)] == label_terms  # label terms first
        assert len(req.keywords) == len(set(req.keywords))
    assert "stipend" not in " ".join(r.text for r in jd.requirements)   # "What we offer" is not a requirement
    assert "Company" not in " ".join(r.text for r in jd.requirements)   # nor the metadata lines


def test_requirement_texts_pass_the_evidence_checker():
    from copilot import evidence
    for key in sorted(SAMPLE_JDS):
        text = _jd_text(key)
        checker = evidence.EvidenceChecker("", text, {}, {})
        for req in parse_jd(text).requirements:
            assert checker.is_valid(evidence.jd(req.text)), (key, req.text)


def test_wrapped_requirement_is_joined_with_one_space():
    jd = parse_jd(_jd_text("candidate_02"))
    assert jd.requirements[0].text == "Java: reads and writes Java 11 or later with ease, including collections and " \
                                      "exceptions."
    assert jd.requirements[2].text == "REST basics: knows HTTP methods and status codes, and has built or used a " \
                                      "simple REST API."


def test_sample_keywords():
    jd = parse_jd(_jd_text("candidate_01"))
    assert jd.requirements[0].keywords[0] == "sql"
    assert "join" in jd.requirements[0].keywords
    assert parse_jd(_jd_text("ranking")).requirements[1].keywords[0] == "test"   # kept although generic


# ------------------------------------------------------------------------------------ crafted JDs


def test_no_must_nice_split_means_all_must():
    jd = parse_jd("# Backend Intern\n\n## Requirements\n- Python and Flask\n- SQL databases\n- Writing unit tests\n")
    assert _summary(jd) == [("Python and Flask", M), ("SQL databases", M), ("Writing unit tests", M)]
    assert jd.title == "Backend Intern" and not jd.vague


def test_must_have_sub_headings():
    text = ("# Data Intern\n"
            "## What we are looking for\n"
            "### Must have\n"
            "- Python: pandas and numpy\n"
            "- SQL: joins\n"
            "### Nice to have\n"
            "- Airflow: scheduling DAGs\n"
            "## Benefits\n"
            "- Free lunch\n")
    assert _summary(parse_jd(text)) == [("Python", M), ("SQL", M), ("Airflow", N)]


def test_numbered_lists_and_label_lines():
    text = ("# QA Intern\n"
            "Requirements:\n"
            "1. Experience writing automated tests in Java.\n"
            "2) Knowledge of Selenium.\n"
            "Preferred:\n"
            "1. Familiarity with CI pipelines.\n")
    jd = parse_jd(text)
    assert _summary(jd) == [("Experience writing automated tests in Java", M), ("Knowledge of Selenium", M),
                            ("Familiarity with CI pipelines", N)]
    assert jd.requirements[1].text == "Knowledge of Selenium."


def test_qualifications_heading_and_other_sections():
    text = ("# ML Intern\n"
            "## Responsibilities\n"
            "- Train models with PyTorch.\n"
            "## Qualifications\n"
            "Minimum qualifications:\n"
            "- Python\n"
            "- Linear algebra\n"
            "Preferred qualifications:\n"
            "- PyTorch\n")
    assert _summary(parse_jd(text)) == [("Python", M), ("Linear algebra", M), ("PyTorch", N)]


def test_bullet_labels_with_nested_bullets():
    text = ("# Intern\n## Requirements\n- Must have:\n  - Python\n  - SQL\n- Nice to have:\n  - Redis\n")
    assert _summary(parse_jd(text)) == [("Python", M), ("SQL", M), ("Redis", N)]


def test_inline_label_lists():
    jd = parse_jd("# Intern\nMust have: Python, SQL, Git\nNice to have: Docker\n")
    assert _summary(jd) == [("Python", M), ("SQL", M), ("Git", M), ("Docker", N)]
    bold = parse_jd("# Intern\n**Must have:** Python, SQL\n**Nice to have:** Docker\n")
    assert _summary(bold) == [("Python", M), ("SQL", M), ("Docker", N)]


def test_curly_apostrophes_in_headings():
    text = u"# SRE Intern\n## What you’ll need\n- Linux basics\n- Bash\n## What you’ll do\n- On-call\n"
    assert _summary(parse_jd(text)) == [("Linux basics", M), ("Bash", M)]


def test_all_caps_and_plain_headings():
    text = ("SOFTWARE INTERN\n"
            "\n"
            "REQUIREMENTS\n"
            "- Java 17\n"
            "- Spring Boot\n"
            "\n"
            "Responsibilities\n"
            "- Fix bugs in Java services.\n")
    jd = parse_jd(text)
    assert jd.title == "SOFTWARE INTERN"
    assert _summary(jd) == [("Java 17", M), ("Spring Boot", M)]


def test_wrapped_bullets_indented_or_not():
    text = ("## Requirements\n"
            "- Python: you can write a service on your own\n"
            "  and test it.\n"
            "- SQL: joins and\n"
            "indexes.\n"
            "- Git.\n")
    jd = parse_jd(text)
    assert [r.text for r in jd.requirements] == ["Python: you can write a service on your own and test it.",
                                                 "SQL: joins and indexes.", "Git."]
    heading_like = parse_jd("## Requirements\n- Containers: experience with\n  Kubernetes and Docker\n- Linux\n")
    assert [r.text for r in heading_like.requirements] == ["Containers: experience with Kubernetes and Docker",
                                                           "Linux"]


def test_bold_labels():
    # review finding: with the colon inside the bold marks the label fell back to five words
    jd = parse_jd("# Role\n## Requirements\n- **SQL:** you can write queries with joins\n- __Python:__ scripts\n")
    assert _summary(jd) == [("SQL", M), ("Python", M)]
    assert [r.text for r in jd.requirements] == ["**SQL:** you can write queries with joins", "__Python:__ scripts"]
    assert jd.requirements[0].keywords[0] == "sql"
    # a bold sub-label with its items on the same line splits into one requirement per item
    split = parse_jd("# Role\n## Requirements\n- **Must have:** Python, Django\n- **Nice to have:** Docker\n")
    assert _summary(split) == [("Python", M), ("Django", M), ("Docker", N)]


def test_wrapped_lines_that_start_with_a_capital():
    # review finding: a short capitalised wrapped line followed by a bullet was taken for a heading
    jd = parse_jd("# Role\n## Requirements\n- Experience building backend services with Node.js and\nExpress\n"
                  "- Comfortable with relational databases such as\nPostgreSQL or MySQL\n- Git\n")
    assert [r.text for r in jd.requirements] == [
        "Experience building backend services with Node.js and Express",
        "Comfortable with relational databases such as PostgreSQL or MySQL", "Git"]
    # headings and labels right under a bullet without closing punctuation still end or split the list
    assert _summary(parse_jd("## Requirements\n- Python\n- SQL\nNice to have\n- Docker\n")) == [
        ("Python", M), ("SQL", M), ("Docker", N)]
    assert _summary(parse_jd("## Requirements\n- Python\n- SQL\nResponsibilities\n- Fix bugs\n")) == [
        ("Python", M), ("SQL", M)]
    assert _summary(parse_jd("## Requirements\n- Python\n- SQL\nRESPONSIBILITIES\n- Fix bugs\n")) == [
        ("Python", M), ("SQL", M)]


def test_sub_label_with_items_right_under_a_bullet():
    # review finding: "Preferred: AWS, GCP" was joined to the bullet above it
    jd = parse_jd("# Role\n## Requirements\n- Python\n- SQL\nPreferred: AWS, GCP\n")
    assert _summary(jd) == [("Python", M), ("SQL", M), ("AWS", N), ("GCP", N)]
    assert _summary(parse_jd("# Role\n## Requirements\n- Python\n- SQL\n- Preferred: AWS\n")) == [
        ("Python", M), ("SQL", M), ("AWS", N)]
    # a requirement whose label merely contains a kind word is not a sub-label
    assert _summary(parse_jd("## Requirements\n- Experience required: 2 years of Java\n- Git\n")) == [
        ("Experience required", M), ("Git", M)]


def test_underlined_headings_and_skill_names_outside_a_section():
    # review finding: "Requirements" over "-----" was not a heading, and "- SQL" was not a requirement
    jd = parse_jd("Backend Intern\n==============\n\nRequirements\n------------\n- Python\n- SQL\n\n"
                  "Nice to have\n------------\n- Docker\n")
    assert jd.title == "Backend Intern"
    assert _summary(jd) == [("Python", M), ("SQL", M), ("Docker", N)]
    fallback = parse_jd("# Intern\n## About the team\n- You will build dashboards.\n- SQL\n- Python\n- Free snacks.\n")
    assert [r.text for r in fallback.requirements] == ["SQL", "Python"]


def test_fallback_to_requirement_like_bullets():
    text = ("# Intern\n"
            "## About the role\n"
            "- You will work on our billing service.\n"
            "- Experience with Go and PostgreSQL.\n"
            "- Familiar with Docker.\n"
            "- Free snacks.\n")
    jd = parse_jd(text)
    assert [r.text for r in jd.requirements] == ["Experience with Go and PostgreSQL.", "Familiar with Docker."]
    assert [r.kind for r in jd.requirements] == [M, M]


def test_fallback_to_requirement_like_sentences():
    text = "# Junior Developer\nWe need someone who knows Python and SQL. Experience with Docker is a plus.\nApply by email.\n"
    jd = parse_jd(text)
    assert [(r.text, r.kind) for r in jd.requirements] == [
        ("We need someone who knows Python and SQL.", M), ("Experience with Docker is a plus.", N)]
    for req in jd.requirements:
        assert normalize_space(req.text) in normalize_space(text)


def test_vague_job_descriptions():
    soft = ("# Rockstar Developer\nWe want a ninja!\n## Requirements\n- Passionate about technology\n"
            "- Team player\n- Hard-working self-starter\n- Fast learner\n")
    jd = parse_jd(soft)
    assert len(jd.requirements) == 4
    assert jd.vague is True and jd.vague_reason and "skill or technology" in jd.vague_reason
    one = parse_jd("# Dev\n## Requirements\n- Python\n")
    assert one.vague is True and "one requirement" in one.vague_reason
    none = parse_jd("# Dev\nGreat place to work.\n")
    assert none.requirements == [] and none.vague is True and none.vague_reason
    assert parse_jd("## Requirements\n- Python\n- Team player\n").vague is False
    background = parse_jd("# Dev\n## Requirements\n- Bachelor's degree in any field\n- 2+ years of experience\n")
    assert background.vague is True
    soft_skills = parse_jd("# Dev\n## Requirements\n- Strong problem-solving skills\n- Good communication\n"
                           "- Willingness to learn new technologies\n- Go-getter attitude\n")
    assert soft_skills.vague is True
    assert parse_jd("# Dev\n## Requirements\n- Go\n- C\n").vague is False   # short language names count


def test_empty_job_description():
    for text in ("", "   \n", None):
        jd = parse_jd(text)
        assert jd.title is None and jd.requirements == [] and jd.vague is True


def test_requirement_labels():
    assert requirement_label("SQL: you can write queries") == "SQL"
    assert requirement_label("**Docker**: write a Dockerfile") == "Docker"
    assert requirement_label("SQL — joins and indexes") == "SQL"
    assert requirement_label("Experience building and operating distributed systems at scale: Kafka") == \
        "Experience building and operating distributed systems at scale"
    assert requirement_label("Experience with an HTTP API, as its author or as its user.") == \
        "Experience with an HTTP API"
    assert requirement_label("Git") == "Git"
    assert requirement_label("**SQL:** you can write queries") == "SQL"
    assert requirement_label("__Python:__ scripts") == "Python"
    assert requirement_label("`Go`: services") == "Go"
    assert requirement_label("**Python** and Django experience for APIs") == "Python and Django experience for APIs"


def test_deterministic():
    text = _jd_text("candidate_06")
    assert parse_jd(text) == parse_jd(text)
