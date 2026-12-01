"""Tests for copilot.ingest.resume: projects, links, dates, bullets, skills, sections, scrubbing."""
from __future__ import annotations

import pytest

from copilot.ingest.resume import parse_dates, parse_resume
from copilot.textutil import normalize_space
from tests.fixtures import read, sample_ids, start_params

# Hand-checked against starter-kit/candidates/*/resume.txt:
# (name, tagline, dates_text, start, end, number of bullets, repository name at the end of the url)
SAMPLE_PROJECTS = {
    "candidate_01": [
        ("Tlawng Raft", "browser game", "Jan 2026 - Mar 2026", (2026, 1), (2026, 3), 4, "tlawng-raft"),
        ("selfchat", "command-line notes tool", "Aug 2026 - Sep 2026", (2026, 8), (2026, 9), 3, "selfchat"),
    ],
    "candidate_02": [
        ("Campus Eats", "canteen food ordering backend (Java)", "Feb 2026 - Mar 2026", (2026, 2), (2026, 3), 4,
         "campus-eats"),
        ("Splitkar", "trip expense splitter (Java, command line)", "Jun 2026", (2026, 6), (2026, 6), 3, "splitkar"),
    ],
    "candidate_03": [
        ("Parcel Tracker", "REST API for tracking parcels", "February 2026 - April 2026", (2026, 2), (2026, 4), 4,
         "parcel-tracker"),
        ("Roomsplit", "command-line tool for splitting room expenses", "September 2025 - October 2025",
         (2025, 9), (2025, 10), 3, "roomsplit"),
    ],
    "candidate_04": [
        ("Jotter API", "REST API for personal notes", "Jun 2026 - Jul 2026", (2026, 6), (2026, 7), 4, "jotter-api"),
        ("logtally", "Summary tool for web server access logs", "Feb 2026 - Mar 2026", (2026, 2), (2026, 3), 3,
         "logtally"),
    ],
    "candidate_05": [
        ("SprintBoard", "task board web app", "Jan 2026 - Mar 2026", (2026, 1), (2026, 3), 4, "sprint-board"),
        ("timetable-ics", "class timetable to calendar file", "Aug 2026", (2026, 8), (2026, 8), 3, "timetable-ics"),
    ],
    "candidate_06": [
        ("emberkv", "persistent key-value store in C++17", "Feb 2026 - Apr 2026", (2026, 2), (2026, 4), 4, "emberkv"),
        ("pagesim", "page replacement simulator in C++", "Oct 2025 - Nov 2025", (2025, 10), (2025, 11), 3, "pagesim"),
    ],
}


def _resume(cid):
    return read(start_params(cid)["resume"]["text_path"])


def _names(resume):
    return [p.name for p in resume.projects]


def _in_text(fragment, text):
    return normalize_space(fragment) in normalize_space(text)


# ------------------------------------------------------------------------------------------ samples


@pytest.mark.parametrize("cid", sorted(SAMPLE_PROJECTS))
def test_sample_projects(cid):
    text = _resume(cid)
    resume = parse_resume(text)
    lines = text.split("\n")
    assert len(resume.projects) == len(SAMPLE_PROJECTS[cid])
    for project, expected in zip(resume.projects, SAMPLE_PROJECTS[cid]):
        name, tagline, dates_text, start, end, n_bullets, repo = expected
        assert (project.name, project.tagline, project.dates_text) == (name, tagline, dates_text)
        assert (project.start, project.end) == (start, end)
        assert len(project.bullets) == n_bullets
        assert project.url and project.url.startswith("https://") and project.url.endswith("/" + repo)
        assert project.title_line == lines[project.line_no].strip()
        assert project.title_line.startswith(name)
        assert project.url in text and project.dates_text in project.title_line
        for bullet in project.bullets:
            assert bullet in text and not bullet.startswith("- ")


def test_sample_quotes_pass_the_evidence_checker():
    from copilot import evidence
    for cid in sample_ids():
        text = _resume(cid)
        checker = evidence.EvidenceChecker(text, "", {}, {})
        for project in parse_resume(text).projects:
            for quote in [project.title_line, project.dates_text, project.url] + project.bullets:
                assert checker.is_valid(evidence.resume(quote)), (cid, quote)


def test_sample_urls_match_the_repositories():
    for cid in sample_ids():
        params = start_params(cid)
        resume = parse_resume(read(params["resume"]["text_path"]))
        assert sorted(p.url for p in resume.projects) == sorted(r["url"] for r in params["repos"]), cid


def test_sample_sections_and_skills():
    resume = parse_resume(_resume("candidate_01"))
    assert resume.section_titles == ["EDUCATION", "SKILLS", "PROJECTS", "ACTIVITIES"]
    for skill in ("JavaScript", "Python", "C", "Canvas API", "Node.js", "Linux command line"):
        assert skill in resume.skills
    assert "Languages" not in resume.skills
    assert parse_resume(_resume("candidate_03")).section_titles == [
        "EDUCATION", "SKILLS", "PROJECTS", "EXPERIENCE", "ACHIEVEMENTS"]
    assert "C++ (C++17)" in parse_resume(_resume("candidate_06")).skills
    for cid in sample_ids():
        text = _resume(cid)
        resume = parse_resume(text)
        assert resume.skills and all(skill in text for skill in resume.skills), cid


@pytest.mark.parametrize("cid", sorted(SAMPLE_PROJECTS))
def test_sample_scrubbed_text_has_no_identity(cid):
    text = _resume(cid)
    resume = parse_resume(text)
    lines = text.split("\n")
    scrubbed = resume.scrubbed_text
    assert lines[0].strip() not in scrubbed                       # the name
    assert "@" not in scrubbed and "mailbox.example" not in scrubbed
    education = lines.index("EDUCATION")
    for line in lines[education:]:
        if line.strip() == "SKILLS":
            break
        if line.strip():
            assert line.strip() not in scrubbed                    # nothing of the education section
    assert "ACHIEVEMENTS" not in scrubbed and "ACTIVITIES" not in scrubbed
    for project in resume.projects:
        assert project.url not in scrubbed                         # links carry the user's handle
        for bullet in project.bullets:
            assert bullet in scrubbed
    for line in scrubbed.split("\n"):
        assert _in_text(line, text)                                # every kept line is copied from the resume


def test_experience_header_line_is_scrubbed_but_its_bullets_kept():
    text = _resume("candidate_03")
    scrubbed = parse_resume(text).scrubbed_text
    assert "Student volunteer, Programming Lab" not in scrubbed
    assert "Helped first-year students find and fix errors" in scrubbed


# ------------------------------------------------------------------------------------ crafted resumes

MARKDOWN = """# Jane Roe
jane.roe@mail.example | +91 98765 43210 | github.com/janeroe

## Education
B.Tech, Some Institute of Technology (2022 - 2026)

## Skills
- **Languages:** Python, Go, TypeScript
- **Tools:** Docker, Git

## Projects

### Kitebox — kite flight simulator (Jan 2025 – Mar 2025)
[GitHub](https://github.com/janeroe/kitebox)
- Wrote a physics step with a fixed 120 Hz tick.
- Added replay files so every flight can be shown again.

### Ledgerline | double-entry bookkeeping CLI | 2024
- Built a command-line ledger in Go.
- Wrote 40 table-driven tests.

## Achievements
- Won a college hackathon.
"""


def test_markdown_headings_and_links():
    resume = parse_resume(MARKDOWN)
    assert resume.section_titles == ["Education", "Skills", "Projects", "Achievements"]
    kite, ledger = resume.projects
    assert (kite.name, kite.tagline, kite.dates_text) == ("Kitebox", "kite flight simulator", "Jan 2025 – Mar 2025")
    assert (kite.start, kite.end, kite.url) == ((2025, 1), (2025, 3), "https://github.com/janeroe/kitebox")
    assert kite.bullets == ["Wrote a physics step with a fixed 120 Hz tick.",
                            "Added replay files so every flight can be shown again."]
    assert (ledger.name, ledger.tagline, ledger.dates_text) == ("Ledgerline", "double-entry bookkeeping CLI", "2024")
    assert (ledger.start, ledger.end, ledger.url) == ((2024, 1), (2024, 12), None)
    assert resume.skills == ["Python", "Go", "TypeScript", "Docker", "Git"]
    for secret in ("Jane Roe", "jane.roe", "98765", "Some Institute", "hackathon"):
        assert secret not in resume.scrubbed_text
    assert "Wrote 40 table-driven tests." in resume.scrubbed_text


PLAIN = """ARJUN MEHTA
Pune | arjun@mail.example

Education
B.E. Computer Engineering, Pune (2021 - 2025)

Technical Skills:
Python, Flask, SQLite

Personal Projects:
Quizzer - quiz app for classrooms | github.com/arjunm/quizzer | Aug 2024 - present
• Built a Flask app with SQLite storage, used by two classes at my
  school for weekly quizzes.
• Added a timer and a leaderboard.
Pathfinder: maze solver
GitHub: https://github.com/arjunm/pathfinder
1. Implemented A* search with a binary heap and Manhattan distance, which
expands far fewer cells than BFS on open mazes.
2. Wrote unit tests for the heap.
NoteSync
- Wrote a sync tool.

Work Experience
Backend Intern, Acme Corp, Mumbai (May 2024 - Jul 2024)
- Wrote REST endpoints for invoices.

Certifications
- AWS Cloud Practitioner
"""


def test_title_case_headings_wrapped_bullets_and_link_forms():
    text = PLAIN
    resume = parse_resume(text)
    assert resume.section_titles == ["Education", "Technical Skills", "Personal Projects", "Work Experience",
                                     "Certifications"]
    assert _names(resume) == ["Quizzer", "Pathfinder", "NoteSync"]
    quiz, path, note = resume.projects
    # URL on the title line, kept exactly as written (no scheme); an open end date
    assert quiz.url == "github.com/arjunm/quizzer"
    assert (quiz.tagline, quiz.dates_text, quiz.start, quiz.end) == (
        "quiz app for classrooms", "Aug 2024 - present", (2024, 8), None)
    # "•" bullets, an indented wrapped line joined with one space
    assert quiz.bullets == ["Built a Flask app with SQLite storage, used by two classes at my school for weekly "
                            "quizzes.", "Added a timer and a leaderboard."]
    # "Name: tagline" right after a bullet (no blank line), "GitHub:" link line, numbered bullets,
    # a non-indented wrapped line
    assert (path.tagline, path.url, path.dates_text) == ("maze solver", "https://github.com/arjunm/pathfinder", None)
    assert path.bullets == ["Implemented A* search with a binary heap and Manhattan distance, which expands far "
                            "fewer cells than BFS on open mazes.", "Wrote unit tests for the heap."]
    # a bare name, no link, no dates
    assert (note.tagline, note.url, note.start, note.end, note.bullets) == ("", None, None, None,
                                                                            ["Wrote a sync tool."])
    assert resume.skills == ["Python", "Flask", "SQLite"]
    for bullet in quiz.bullets + path.bullets:
        assert _in_text(bullet, text)
    scrubbed = resume.scrubbed_text
    for secret in ("ARJUN", "arjun@", "Pune", "Acme", "arjunm", "AWS"):
        assert secret not in scrubbed
    assert "Wrote REST endpoints for invoices." in scrubbed
    assert "Quizzer - quiz app for classrooms" in scrubbed


ACADEMIC = """Priya Sharma
priya@mail.example

ACADEMIC PROJECTS
Orbit — satellite pass predictor
https://gitlab.example/priya/orbit
- Computes passes from TLE data.

Tiler – image tiling tool (Sept 2025)
- Splits images into tiles.

Cachet | LRU cache library | 2025 - 2026
- Implemented an LRU cache.

Beacon (January 2026)
- Sends heartbeats.

Glyph: font viewer
- Renders glyphs.

ZEPHYR
- Weather station logger.

EDUCATION
M.Sc. Computer Science
"""


def test_academic_projects_section_and_title_forms():
    resume = parse_resume(ACADEMIC)
    assert resume.section_titles == ["ACADEMIC PROJECTS", "EDUCATION"]
    got = [(p.name, p.tagline, p.dates_text, p.start, p.end) for p in resume.projects]
    assert got == [
        ("Orbit", "satellite pass predictor", None, None, None),
        ("Tiler", "image tiling tool", "Sept 2025", (2025, 9), (2025, 9)),
        ("Cachet", "LRU cache library", "2025 - 2026", (2025, 1), (2026, 12)),
        ("Beacon", "", "January 2026", (2026, 1), (2026, 1)),
        ("Glyph", "font viewer", None, None, None),
        ("ZEPHYR", "", None, None, None),
    ]
    assert resume.projects[0].url == "https://gitlab.example/priya/orbit"
    assert [len(p.bullets) for p in resume.projects] == [1, 1, 1, 1, 1, 1]
    assert "Priya" not in resume.scrubbed_text and "M.Sc." not in resume.scrubbed_text


def test_two_projects_without_blank_lines():
    text = ("PROJECTS\n"
            "Alpha - first tool (2024)\n"
            "- Did one thing.\n"
            "- Did another thing.\n"
            "Beta - second tool (2025)\n"
            "- Did a third thing.\n")
    resume = parse_resume(text)
    assert [(p.name, p.dates_text, len(p.bullets)) for p in resume.projects] == [
        ("Alpha", "2024", 2), ("Beta", "2025", 1)]
    assert [p.line_no for p in resume.projects] == [1, 4]


def _projects(text):
    return [(p.name, p.tagline, p.dates_text, p.url, p.bullets) for p in parse_resume(text).projects]


def test_every_title_form_after_bullets_without_a_full_stop():
    # review finding: with no blank line, a title under a bullet without "." was joined to the bullet
    assert _projects("X\nPROJECTS\nFoo - a thing\n- did a\n- did more\nBar - other thing\n- did b\n") == [
        ("Foo", "a thing", None, None, ["did a", "did more"]), ("Bar", "other thing", None, None, ["did b"])]
    assert _projects("X\nPROJECTS\nFoo: a thing\n- did a\nBar: other thing\n- did b\n") == [
        ("Foo", "a thing", None, None, ["did a"]), ("Bar", "other thing", None, None, ["did b"])]
    assert _projects("X\nPROJECTS\nFOO\n- did a\nBAR\n- did b\n") == [
        ("FOO", "", None, None, ["did a"]), ("BAR", "", None, None, ["did b"])]
    assert _projects("X\nPROJECTS\nLedger | money app | Mar 2025\n- x\nSolo (Sept 2025)\n- y\n") == [
        ("Ledger", "money app", "Mar 2025", None, ["x"]), ("Solo", "", "Sept 2025", None, ["y"])]
    # the second project keeps its own link: the first one does not take it
    assert _projects("X\nPROJECTS\nFoo - a thing (2024)\n1. first claim\n2) second claim\nBar\n"
                     "GitHub: https://github.com/x/bar\n* star bullet\n") == [
        ("Foo", "a thing", "2024", None, ["first claim", "second claim"]),
        ("Bar", "", None, "https://github.com/x/bar", ["star bullet"])]
    assert _projects(u"## Projects\n**Foo** | Python, Flask | [GitHub](https://github.com/x/foo)\n- did a\n"
                     u"**Bar** — CLI tool\n- did b\n") == [
        ("Foo", "Python, Flask", None, "https://github.com/x/foo", ["did a"]), ("Bar", "CLI tool", None, None, ["did b"])]
    assert _projects("X\nPROJECTS\nTlawng Raft - browser game\n- Built a canvas game\nselfchat - notes tool\n"
                     "- Wrote a CLI\n") == [("Tlawng Raft", "browser game", None, None, ["Built a canvas game"]),
                                            ("selfchat", "notes tool", None, None, ["Wrote a CLI"])]
    assert _projects("X\nPROJECTS\nWeather App\n- Shows forecasts\nNotes Hub\n- Syncs notes\n") == [
        ("Weather App", "", None, None, ["Shows forecasts"]), ("Notes Hub", "", None, None, ["Syncs notes"])]


def test_wrapped_bullets_are_still_joined_when_titles_have_no_blank_line():
    text = ("PROJECTS\n"
            "Ledger - expense tracker (2024)\n"
            "- Built a REST API with Node.js and\n"
            "Express that stores every expense in PostgreSQL\n"
            "- Deployed the service and the database to a managed cluster on\n"
            "Kubernetes\n"
            "- Designed and built the board from scratch over three months, with a Node.js\n"
            "REST API and a plain JavaScript front end, using\n"
            "no frameworks\n"
            "Notes - markdown notes tool (2025)\n"
            "- Wrote a sync tool\n")
    ledger, notes = parse_resume(text).projects
    assert ledger.bullets == [
        "Built a REST API with Node.js and Express that stores every expense in PostgreSQL",
        "Deployed the service and the database to a managed cluster on Kubernetes",
        "Designed and built the board from scratch over three months, with a Node.js REST API and a plain "
        "JavaScript front end, using no frameworks"]
    assert (notes.name, notes.bullets) == ("Notes", ["Wrote a sync tool"])
    for bullet in ledger.bullets:
        assert _in_text(bullet, text)
    # an ALL CAPS word under a full line is a wrapped acronym; under a short line it is a title
    caps = ("PROJECTS\n"
            "QUIZZER\n"
            "- Syncs Markdown notes between a laptop, a phone and a tablet through plain\n"
            "SSH\n"
            "- Detects edit conflicts\n"
            "NOTESYNC\n"
            "- Runs from cron\n")
    assert [(p.name, p.bullets) for p in parse_resume(caps).projects] == [
        ("QUIZZER", ["Syncs Markdown notes between a laptop, a phone and a tablet through plain SSH",
                     "Detects edit conflicts"]),
        ("NOTESYNC", ["Runs from cron"])]


def test_all_caps_title_under_a_full_bullet_line():
    # review finding ("NAME" alone was swallowed), long-bullet variant: under a full line only an
    # acronym-like ALL CAPS line (short words or technology names) continues the bullet
    long_bullet = "- Wrote 40 unit tests with pytest for scoring and the timer logic\n"
    assert _projects("PROJECTS\nQUIZZER\n" + long_bullet + "PATHFINDER\n- Implemented A* search on grid mazes\n") == [
        ("QUIZZER", "", None, None, ["Wrote 40 unit tests with pytest for scoring and the timer logic"]),
        ("PATHFINDER", "", None, None, ["Implemented A* search on grid mazes"])]
    assert [p.name for p in parse_resume("PROJECTS\nQUIZZER\n" + long_bullet + "CHAT SERVER\n- Socket server\n")
            .projects] == ["QUIZZER", "CHAT SERVER"]
    for tail in ("through the GitHub\nREST API", "in plain\nPOSTGRESQL"):
        bullet = "- Stores every quiz, every answer and every score of a class and reads them " + tail
        resume = parse_resume("PROJECTS\nQUIZZER\n" + bullet + "\n- Caches results\n")
        assert [(p.name, p.bullets) for p in resume.projects] == [
            ("QUIZZER", [bullet[2:].replace("\n", " "), "Caches results"])]


def test_section_words_as_project_titles():
    # review finding: "RESEARCH TOOL" became a section, its project was lost and the rest went to skills
    resume = parse_resume("JANE DOE\nPROJECTS\nRESEARCH TOOL\nhttps://github.com/jd/rt\n- Indexes papers.\n"
                          "CHAT SERVER (Jan 2025)\n- Socket server.\nSKILLS\nLanguages: Python\n")
    assert resume.section_titles == ["PROJECTS", "SKILLS"]
    assert [(p.name, p.url, p.dates_text, p.bullets) for p in resume.projects] == [
        ("RESEARCH TOOL", "https://github.com/jd/rt", None, ["Indexes papers."]),
        ("CHAT SERVER", None, "Jan 2025", ["Socket server."])]
    assert resume.skills == ["Python"]
    title_case = parse_resume("Jane Doe\njane@x.com\n\nEducation\nB.Tech (2022 - 2026)\n\nProjects\n"
                              "Hackathon Platform\ngithub.com/jd/hack\n- Built registration.\n"
                              "Weather App - forecast viewer (2024)\n- Uses an API.\n\nSkills\nPython, Go\n")
    assert title_case.section_titles == ["Education", "Projects", "Skills"]
    assert [(p.name, p.url) for p in title_case.projects] == [("Hackathon Platform", "github.com/jd/hack"),
                                                               ("Weather App", None)]
    # a later project title made of section words, followed by its repository link
    later = parse_resume("PROJECTS\nChat Server - sockets (2024)\n- Rooms.\n\nRESEARCH TOOL\n"
                         "https://github.com/jd/rt\n- Indexes papers.\n\nACHIEVEMENTS\n- First place.\n")
    assert later.section_titles == ["PROJECTS", "ACHIEVEMENTS"]
    assert [p.name for p in later.projects] == ["Chat Server", "RESEARCH TOOL"]
    # a deeper Markdown heading inside "## Projects" is a project title
    md = parse_resume("## Projects\n### Research Tool\n- Indexes papers.\n### Chat Server\n- Rooms.\n"
                      "## Skills\n- Python\n")
    assert md.section_titles == ["Projects", "Skills"] and [p.name for p in md.projects] == [
        "Research Tool", "Chat Server"]
    # real headings after the projects stay headings, also when a profile or credential link follows
    linked = parse_resume("PROJECTS\nChat Server - sockets (2024)\n- Rooms.\n\nLINKS\nhttps://github.com/jane/dotfiles\n"
                          "\nCERTIFICATIONS\nhttps://coursera.example/verify/AB12\n")
    assert linked.section_titles == ["PROJECTS", "LINKS", "CERTIFICATIONS"]
    assert [p.name for p in linked.projects] == ["Chat Server"]


def test_technology_names_with_a_dot_and_a_slash_are_not_links():
    # review finding: "Socket.io/Redis" and "ASP.NET/C#" became the project url and cut the tagline
    text = ("X\nPROJECTS\nChatApp - real-time chat with Socket.io/Redis (2024)\n- Built rooms.\n\n"
            "ShopAPI - e-commerce backend in ASP.NET/C# (2023)\n- Built cart.\n\n"
            "Notes - notes app (2025)\nGitHub.com/jane/notes\n- Synced notes.\n\n"
            "SKILLS\nWeb: Node.js/Express, Socket.io/Redis, React\n")
    resume = parse_resume(text)
    assert [(p.name, p.tagline, p.url) for p in resume.projects] == [
        ("ChatApp", "real-time chat with Socket.io/Redis", None),
        ("ShopAPI", "e-commerce backend in ASP.NET/C#", None),
        ("Notes", "notes app", "GitHub.com/jane/notes")]
    assert "ChatApp - real-time chat with Socket.io/Redis (2024)" in resume.scrubbed_text
    assert "ShopAPI - e-commerce backend in ASP.NET/C# (2023)" in resume.scrubbed_text
    assert resume.skills == ["Node.js/Express", "Socket.io/Redis", "React"]
    # a bare non-repository link inside a title is not the project's link; a repository link line is
    demo = parse_resume("PROJECTS\nRaft - browser game | raft.example.app/play | 2026\n"
                        "Code: https://github.com/x/raft\n- Built it.\n")
    assert [(p.tagline, p.url) for p in demo.projects] == [("browser game", "https://github.com/x/raft")]


def test_season_dates_and_short_academic_years():
    # review finding: "(Fall 2024)" left "(Fall" in the tagline; "2023-24" was not a date
    resume = parse_resume("PROJECTS\nCompiler - toy compiler (Fall 2024)\n- Parses C.\n\n"
                          "Mentor Bot - discord bot (2023-24)\n- Answers questions.\n\n"
                          "Intern Tool - dashboard (Summer Internship 2024)\n- Shows charts.\n")
    assert [(p.name, p.tagline, p.dates_text, p.start, p.end) for p in resume.projects] == [
        ("Compiler", "toy compiler", "Fall 2024", (2024, 1), (2024, 12)),
        ("Mentor Bot", "discord bot", "2023-24", (2023, 1), (2024, 12)),
        ("Intern Tool", "dashboard (Summer Internship)", "2024", (2024, 1), (2024, 12))]


def test_numbered_titles_and_nested_bullets():
    nested = ("PROJECTS\n"
              "1. Driftwood - ocean drift simulator (2024)\n"
              "   github.com/x/driftwood\n"
              "   - Simulates particles.\n"
              "   - Uses RK4.\n"
              "2. Mosaic - photo mosaic maker\n"
              "   - Builds mosaics.\n")
    resume = parse_resume(nested)
    assert [(p.name, p.url, p.bullets) for p in resume.projects] == [
        ("Driftwood", "github.com/x/driftwood", ["Simulates particles.", "Uses RK4."]),
        ("Mosaic", None, ["Builds mosaics."])]
    flat = ("PROJECTS\n"
            "1. Driftwood - ocean drift simulator (2024)\n"
            "- Simulates particles.\n"
            "2. Mosaic - photo mosaic maker\n"
            "- Builds mosaics.\n")
    assert [(p.name, len(p.bullets)) for p in parse_resume(flat).projects] == [("Driftwood", 1), ("Mosaic", 1)]


def test_every_bullet_a_project():
    text = ("PROJECTS\n"
            "- Kite Lab: a kite physics toy (github.com/x/kitelab)\n"
            "- Tide Clock: tide predictions on an e-ink screen (github.com/x/tideclock)\n")
    resume = parse_resume(text)
    assert [(p.name, p.tagline, p.url) for p in resume.projects] == [
        ("Kite Lab", "a kite physics toy", "github.com/x/kitelab"),
        ("Tide Clock", "tide predictions on an e-ink screen", "github.com/x/tideclock")]


def test_tagline_and_date_lines_under_a_bare_title_and_detail_lines():
    text = ("PROJECTS\n"
            "Driftwood\n"
            "Ocean drift simulator\n"
            "Mar 2024 - May 2024\n"
            "https://github.com/x/driftwood\n"
            "Tech: Python, NumPy\n"
            "- Simulates particles.\n")
    (project,) = parse_resume(text).projects
    assert (project.name, project.tagline, project.dates_text) == ("Driftwood", "Ocean drift simulator",
                                                                   "Mar 2024 - May 2024")
    assert (project.start, project.end, project.url) == ((2024, 3), (2024, 5), "https://github.com/x/driftwood")
    assert project.bullets == ["Tech: Python, NumPy", "Simulates particles."]


def test_description_sentences_without_bullets():
    text = ("PROJECTS\n"
            "Tlawng Clone\n"
            "A small browser game written with the canvas API.\n"
            "It uses a fixed timestep.\n"
            "Notes Tool\n"
            "A command line notes tool.\n")
    resume = parse_resume(text)
    assert [(p.name, p.bullets) for p in resume.projects] == [
        ("Tlawng Clone", ["A small browser game written with the canvas API.", "It uses a fixed timestep."]),
        ("Notes Tool", ["A command line notes tool."])]


def test_title_case_project_names_do_not_split_an_all_caps_projects_section():
    text = ("PROJECTS\n"
            "Personal Portfolio\n"
            "https://github.com/x/portfolio\n"
            "- A static site.\n"
            "\n"
            "Hackathon Project\n"
            "- A prototype.\n"
            "\n"
            "ACHIEVEMENTS\n"
            "- First place.\n")
    resume = parse_resume(text)
    assert resume.section_titles == ["PROJECTS", "ACHIEVEMENTS"]
    assert _names(resume) == ["Personal Portfolio", "Hackathon Project"]


def test_more_title_and_detail_forms():
    text = ("PROJECTS\n"
            "Selected projects from my coursework:\n"
            "\n"
            "Tlawng Raft (JavaScript, Canvas) - browser game | Jan 2026\n"
            "Live: https://raft.example.app | Code: https://github.com/x/tlawng-raft\n"
            "Key features:\n"
            "- Seeded rivers.\n"
            "\n"
            "River Log | GitHub | 2025\n"
            "- Logs rivers.\n"
            "\n"
            "Project: Kite Lab - kite toy\n"
            "Duration: Mar 2024 - May 2024\n"
            "- Flies kites.\n"
            "\n"
            "Tide Clock, an e-ink tide display\n"
            "- Shows tides.\n")
    resume = parse_resume(text)
    got = [(p.name, p.tagline, p.dates_text, p.url, p.bullets) for p in resume.projects]
    assert got == [
        ("Tlawng Raft", "browser game (JavaScript, Canvas)", "Jan 2026", "https://github.com/x/tlawng-raft",
         ["Seeded rivers."]),
        ("River Log", "", "2025", None, ["Logs rivers."]),
        ("Kite Lab", "kite toy", "Mar 2024 - May 2024", None, ["Flies kites."]),
        ("Tide Clock", "an e-ink tide display", None, None, ["Shows tides."]),
    ]
    assert resume.projects[2].start == (2024, 3) and resume.projects[2].end == (2024, 5)


def test_link_line_forms():
    text = ("PROJECTS\n"
            "Alpha - first tool (2024)\n"
            "Repository: https://github.com/x/alpha (private)\n"
            "- Did one thing.\n"
            "\n"
            "Beta - second tool (2025)\n"
            u"[Demo](https://beta.example.app) · [Code](https://github.com/x/beta)\n"
            "- Did another thing.\n"
            "\n"
            "Gamma | github.com/x/gamma\n"
            "- Did a third thing.\n")
    resume = parse_resume(text)
    assert [(p.name, p.url, len(p.bullets)) for p in resume.projects] == [
        ("Alpha", "https://github.com/x/alpha", 1), ("Beta", "https://github.com/x/beta", 1),
        ("Gamma", "github.com/x/gamma", 1)]


def test_crlf_line_endings_and_bullet_glyphs():
    text = "PROJECTS\r\nRiver - raft game (Jan 2026)\r\nhttps://h.example/u/river\r\n● Built it.\r\n* Tested it.\r\n"
    (project,) = parse_resume(text).projects
    assert (project.name, project.url, project.bullets) == ("River", "https://h.example/u/river",
                                                            ["Built it.", "Tested it."])
    assert project.title_line == "River - raft game (Jan 2026)"


def test_projects_without_a_projects_heading_are_found_by_their_links():
    text = ("Ravi Kumar\n"
            "ravi@mail.example\n"
            "\n"
            "EXPERIENCE\n"
            "Open-source contributor\n"
            "- Fixed bugs.\n"
            "\n"
            "WHAT I BUILT\n"
            "Tracklet - GPS track cleaner (2025)\n"
            "https://github.com/ravik/tracklet\n"
            "- Removes GPS spikes.\n")
    resume = parse_resume(text)
    assert [(p.name, p.url, p.bullets) for p in resume.projects] == [
        ("Tracklet", "https://github.com/ravik/tracklet", ["Removes GPS spikes."])]


def test_empty_and_garbage_input():
    for text in ("", "   \n\n", "just one line", "@@@\n---\n###", "\x00\x01 binary"):
        resume = parse_resume(text)
        assert resume.projects == [] and resume.skills == [] and resume.scrubbed_text == ""
    assert parse_resume(None).text == ""


def test_deterministic():
    assert parse_resume(PLAIN) == parse_resume(PLAIN)
    assert parse_resume(MARKDOWN) == parse_resume(MARKDOWN)


# ---------------------------------------------------------------------------------------------- dates


@pytest.mark.parametrize("text, start, end", [
    ("Jan 2026 - Mar 2026", (2026, 1), (2026, 3)),
    ("January 2026", (2026, 1), (2026, 1)),
    ("Sept 2025", (2025, 9), (2025, 9)),
    ("2025", (2025, 1), (2025, 12)),
    ("Jun 2026", (2026, 6), (2026, 6)),
    ("2024 - present", (2024, 1), None),
    ("Aug 2024 – Present", (2024, 8), None),
    ("2023 - 2025", (2023, 1), (2025, 12)),
    ("Jan - Mar 2026", (2026, 1), (2026, 3)),
    ("Nov - Feb 2026", (2025, 11), (2026, 2)),
    ("03/2025 - 06/2025", (2025, 3), (2025, 6)),
    ("2025-03", (2025, 3), (2025, 3)),
    ("Jan '26", (2026, 1), (2026, 1)),
    ("Dec. 2025 to Jan. 2026", (2025, 12), (2026, 1)),
    ("Fall 2024", (2024, 1), (2024, 12)),
    ("Summer 2023 - Spring 2024", (2023, 1), (2024, 12)),
    ("2023-24", (2023, 1), (2024, 12)),
    ("2023 - 24", (2023, 1), (2024, 12)),
    (u"2023–24", (2023, 1), (2024, 12)),
    ("1999-00", (1999, 1), (2000, 12)),
    ("2023-05", (2023, 5), (2023, 5)),
    ("Present", None, None),
    ("soon", None, None),
    (None, None, None),
])
def test_parse_dates(text, start, end):
    assert parse_dates(text) == (start, end)
