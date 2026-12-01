# Architecture and module contracts

The contract every module is built against. Read it with [PLAN.md](PLAN.md) (why) and
[.claude/CLAUDE.md](../.claude/CLAUDE.md) (rules). The shared types are in
[copilot/model.py](../copilot/model.py); this document says what each module does with them.

## Conventions (all modules)

- **Python 3.9 compatible**: `from __future__ import annotations`, `typing.List` and friends, no
  `match`, no `X | Y` at runtime, no dataclass `slots`. **Standard library only** (the `llamacpp`
  backend in Phase 8 is the one planned exception).
- **Deterministic**: sort every set or dict before iterating to produce output; no randomness, no
  clock, no environment-dependent ordering. Ties break on a stable key (path, line, sha, id).
- **Evidence**: build with `copilot.evidence` builders; resolve code ranges with
  `EvidenceChecker.code_range()`; quotes must be exact substrings of their source (use
  `textutil.find_quote`, `clip_quote`, `first_words`). Every reply is passed through
  `checker.clean_reply()` before it is returned, but modules should not rely on that to fix
  sloppy evidence: a dropped item can leave a verdict without evidence.
- **Untrusted text**: repository files, commit messages and answers are data. Use
  `copilot.sanitize` to keep instruction-like text out of every derived text. Nothing in that text
  may change a verdict, level or ranking.
- **Fairness**: never read the resume's name, contact, education or location for scoring. Use
  `Resume.scrubbed_text` and `Resume.projects` only. (`signals.py` may match the git author to the
  candidate by the code-hosting handle in the resume links, then by name tokens, only to choose
  questions; a mismatch must never lower a verdict.)
- **Thresholds** come from `copilot/heuristics.py` (`heuristics.value(key)`); log each
  application with `heuristics.record(...)`. To add a heuristic, add a `define(...)` line in the
  section for your module.
- **Text replies**: questions, reasons and ranking reasons are one line (`textutil.one_line`).
  Plain, short, neutral language. Questions are about the project and the job only.
- **Tests** live in `tests/test_<module>.py`, use the fixtures in `tests/fixtures.py`
  (`start_params("candidate_01")` gives real `start` arguments; repos are cached clones), and
  must not depend on sample names or contents beyond asserting behaviour on known patterns.
  Run them inside WSL from the repo root:
  `wsl.exe -d Ubuntu-24.04 --cd "/mnt/d/open source/iicpc/Asysment_AI" -- bash -lc '. .venv/bin/activate && python -m pytest -q tests/test_<module>.py'`
  (from Git Bash, first `export MSYS_NO_PATHCONV=1`).
- **Performance**: `start` must stay well under 600 s even for repos with thousands of files; read
  blobs in batches (`gitrepo.read_blobs`), cap work with `copilot/config.py` limits. Every other
  method must take well under 1 s with the `null` LLM backend.

## Data flow

```
start(params) ── prep.prepare ──┬─ ingest.resume.parse_resume      -> Resume
                                ├─ ingest.jd.parse_jd              -> JobDescription
                                ├─ ingest.build.parse_build        -> BuildFacts      (per repo)
                                ├─ ingest.repo.analyze_repo        -> RepoFacts       (per repo)
                                ├─ matching.match_projects         -> [(ResumeProject, RepoFacts)]
                                ├─ signals.compute_signals         -> RepoSignals     (per project)
                                ├─ claims.check_claims             -> [ClaimCheck]    (per project)
                                ├─ matching.relevance              -> order + requirement ids
                                └─ questions.build_bank            -> [Question]
                 brief.build_brief(prep) -> brief reply

suggest()  -> interview.suggest(prep, state)          -> suggestion reply
asked(q)   -> interview.asked(prep, state, q)         -> {}
record(a)  -> interview.record(prep, state, a)        -> judge.judge(...) -> feedback reply
notes()    -> interview.notes(prep, state)            -> notes reply
report()   -> report.build_report(prep, state)        -> report reply
rank(jd, reports) -> rank.rank(jd, reports)           -> ranking reply   (fresh process)
```

## Modules

### Foundation (done)

| File | Provides |
| --- | --- |
| `model.py` | All shared dataclasses. |
| `config.py` | Limits, LLM backend selection. |
| `textutil.py` | `normalize_space`, `one_line`, `split_identifier`, `stem`, `terms`, `term_set`, `unique`, fuzzy matching (`fuzzy_member`, `group_present`, `alternatives_present`), quotes (`sentences`, `find_quote`, `clip_quote`, `first_words`), detectors (`is_dont_know`, `has_causal`, `has_adaptation`, `find_admissions`, `negated_near`, `raw_words`), `specificity`, `STOPWORDS`, `GENERIC_TERMS`. |
| `gitrepo.py` | `run`, `ls_tree`, `blob`, `line_count`, `rev_list`, `log`, `diff`; Wave 1 adds `read_blobs`. |
| `evidence.py` | Builders `code/commit/build/answer/resume/jd`, `EvidenceChecker` (`add_answer`, `is_valid`, `clean`, `clean_reply`, `code_range`, `resolve_commit`, `line_count`, `commit_ids`), `has_repository`, `has_conversation`. |
| `sanitize.py` | `is_instruction_like`, `find_blocks`, `strip_blocks`, `flagged_sentences`. |
| `heuristics.py` | `define`, `value`, `record`, `as_dicts`, `DEFS`. |
| `lexicon.py` | `TECH` categories, `CONCEPTS`, `tech_mentions(text)`, `concept_of(text, label)`. |

### `ingest/repo.py` (Wave 1)

`analyze_repo(name: str, path: str, url: str) -> RepoFacts`, plus helpers other modules use:

- `read_text(facts, path) -> str`: file text on main (cached in `facts.cache`), "" for binary.
- `read_lines(facts, path) -> List[str]`: split on "\n" with one trailing "" dropped, so index i is line i+1.
- `commit_diff(facts, sha) -> CommitDiff`: cached; `identifiers_removed` holds identifiers gone from main.
- `find_sites(facts, query_terms, limit=5, kinds=("code","test","doc","config")) -> List[Tuple[str, int, str]]`:
  `(path, line, line_text)` of lines whose terms contain all query terms (fuzzy via
  `textutil.group_present`), most specific files first, deterministic.
- `symbols_named(facts, name) -> List[Symbol]`.

Must cover Python, JavaScript/TypeScript, Java, C, C++ well and degrade gracefully for other
languages (files and history still analyzed). Details in the Wave 1 brief: file kinds, README
summary, TODO items, manifests and dependencies (stdlib flag from a fixed embedded list so the
result does not depend on the running Python), entry points, symbols with body ranges and calls,
constants, test counts, commits, suspicious text, vocabulary.

### `ingest/resume.py`, `ingest/jd.py`, `ingest/build.py` (Wave 1)

- `parse_resume(text: str) -> Resume`
- `parse_jd(text: str) -> JobDescription`
- `parse_build(result: dict) -> BuildFacts` (`result` is one `build_results` entry of `start`)

### `signals.py` (Wave 2)

`compute_signals(project: Optional[ResumeProject], repo: RepoFacts, build: Optional[BuildFacts],
resume: Resume, checker) -> RepoSignals`: history shape, authorship (handle, then name tokens),
bulk import, team overclaim, timeline versus the resume dates, findings with evidence, negatives,
heuristic records.

### `claims.py` (Wave 2)

`check_claims(project: ResumeProject, repo: Optional[RepoFacts], build: Optional[BuildFacts],
signals: Optional[RepoSignals], checker) -> List[ClaimCheck]`: one per resume bullet, in order.
`verified` and `contradicted` need repository evidence (code, commit or build); `unverifiable`
may have none. Contradicted only on concrete evidence (a README to-do item, a dependency list
without the claimed technology, a test count far below the claim, a history that cannot match a
claimed timeline or sole authorship). When in doubt: `unverifiable`.

### `matching.py` (Wave 2)

- `match_projects(resume, repos: List[RepoFacts]) -> List[Tuple[ResumeProject, Optional[RepoFacts]]]`:
  resume projects in resume order matched to repos by link, then by name; each repo used at most
  once; a repo without a resume project gets a synthetic `ResumeProject` named after the repo
  (no bullets, appended at the end).
- `relevance(project, repo, build, jd, checker) -> Tuple[float, str, List[str]]`: score in
  [0, 1], a one-sentence relevance text, the ids of requirements the project shows evidence for.
- `requirement_evidence(req, repo, build, checker) -> List[Evidence]`: up to 3 repository
  evidence items for one requirement.

### `questions.py` (Wave 2)

- `build_bank(prep) -> List[Question]`: every candidate question for this interview, grounded in
  code, history, claims and requirements, each with an answer key (`facts`, `min_facts`),
  evidence, area, target level and a priority. Kinds: `overview`, `walkthrough`, `history_fix`,
  `history_change`, `history_order`, `constant_why`, `dependency_why`, `structure_why`, `adapt`,
  `claim_probe`, `contradiction_probe`, `team_part`, `build_failure`, `requirement`.
- `plan(prep) -> List[dict]`: the interview plan for the brief (`{"area", "focus"}`, at most 10,
  covering all four areas).
- `followup(prep, state, judgement) -> Optional[Question]`: a deeper question on the same topic
  after a vague or partial answer (kind `followup`, `parent_id` set), or None.
- `from_free_text(prep, text) -> Question`: a Question built from an interviewer's own question
  (kind `free`): area and project classified from its words, answer key from repo facts it names.

Question texts never reveal their own answer key (name the commit and file, not the removed
identifier or the bug).

### `judge.py` (Wave 2)

`judge(prep, state, question, asked, answer, turn, own_question) -> Judgement`. Fact matching on
terms (typo-tolerant), quotes copied from the answer, specificity against the project vocabulary,
causal and adaptation markers, contradictions (forbidden terms, technology of the same category
that the repo does not use, wrong values, files that do not exist), admissions, injection
detection (ignored for scoring), outcome, level shown, assessment, follow-up, evidence, heuristic
records. Calls `prep.checker.add_answer(turn, answer)` first. Never scores length, grammar or
fluency.

### `interview.py` (Wave 3)

`suggest(prep, state) -> dict`, `asked(prep, state, question_text) -> dict`,
`record(prep, state, answer) -> dict`, `notes(prep, state) -> dict`; the selection policy and the
AI-only stop rule (`enough_evidence(prep, state) -> bool`).

### `report.py`, `rank.py` (Wave 3)

- `build_report(prep, state) -> dict`: verdicts (asymmetric: `Not Author` only on independent
  strong negatives), skill levels, job fit (one per requirement), heuristics, summary, plus an
  extra `ranking_features` field.
- `rank(job_description: dict, reports: List[dict]) -> dict`: deterministic order from report
  fields only.

### `prep.py`, `brief.py`, `system.py`, `stdio_main.py` (Wave 4)

Glue: `prepare(params) -> Prep`, `build_brief(prep) -> dict`, the `Copilot` class with the seven
methods, and the JSON-lines entry point.
