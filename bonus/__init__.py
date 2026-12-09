"""Bonus feature: candidate sourcing from a job description (separate from the interviews).

Entry point: ``python3 -m bonus.source_candidates --job-description FILE --out DIR``.

The package reads the job description with the interview system's own parser, refuses a vague
one with the reason, builds GitHub repository-search queries from the must-have and nice-to-have
requirements, looks up public repositories and profiles through the official GitHub REST API
only, clones each shortlisted repository and verifies it with the interview system's own
analyzers (``copilot.ingest.repo``, ``copilot.signals``, ``copilot.matching``). It writes a
shortlist for a human to review. It never contacts anyone and never stores e-mail addresses.

``copilot`` never imports this package, and nothing here runs during an interview.
"""
