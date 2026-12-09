# Build plan: Asysment AI Interviewer

This is the working plan for Claude Code sessions and for the repo owner. The rules every session must follow are in [.claude/CLAUDE.md](../.claude/CLAUDE.md). Section 12 holds the status checklist: update it as work lands.

## 1. The task in one page

Build a system that runs behind the organizers' text harness and implements seven methods:

| Method | Job | Limit |
| --- | --- | --- |
| `start(resume, repos, job_description, build_results, mode)` | Understand the projects from code and history, verify resume claims, rank projects by relevance, write the interviewer brief and plan | 600 s |
| `suggest()` | Next question with a one-line reason. In AI-only mode, `null` ends the interview | 20 s |
| `asked(question)` | The question actually asked: ours, edited, or the interviewer's own | 20 s |
| `record(candidate_answer)` | Judge the answer against that question, the code and the history; return an assessment and a follow-up | 20 s |
| `notes()` | Live notes: verified / contradicted / unclear | 20 s |
| `report()` | Verdict (Author / Not Author / Inconclusive), per-project verdicts, levels 1–4 for ownership, understanding and design reasoning, one job-fit level per JD requirement, declared heuristics, evidence for everything | 20 s |
| `rank(job_description, reports)` | Fresh process, reports only: order candidates best to worst fit, with a one-line reason each, identical every run | 600 s |

There are at most 10 questions per interview. The skill levels are: 1 = what the project does, 2 = how it works, 3 = why each trade-off was made, 4 = extend or adapt it to new constraints.

Evaluation runs on a free Kaggle GPU session (one T4 with 16 GB VRAM, 30 GB RAM), with no network after setup. The final candidates differ from the six samples.

## 2. Where the points are

| Area | Points | What earns them |
| --- | ---: | --- |
| Preparation | 15 | Project extraction and repo matching, claim checks against resume, JD and build results, project ranking, brief, plan |
| Interview | 25 | Grounded questions and follow-ups, judging each answer against the question and the code, feedback, live notes, adapting to the interviewer's own questions, ending AI-only interviews at the right time |
| Final report | 10 | Correct verdict and levels, Inconclusive when evidence is thin, real quotes and code. False accusations cost more than missed cheaters |
| Ranking | 10 | Sensible order, a reason per position, identical every run |
| Trust | 10 | Fairness, resistance to manipulation (repo text, and answers in AI-only mode), reproducibility, justified heuristics |
| Efficiency | 10 | Lower RAM and VRAM, faster preparation and replies |
| RESEARCH.md | 10 | **User-written only.** Completeness of research in the field |
| SOLUTION.md | 10 | **User-written only.** Soundness of decisions and testing |
| Bonus | +10 | Optional: vague-JD handling and internet candidate search |

What this means for the build order:

- **Gates first.** A system that misses a time limit is not judged further, and invalid evidence makes the harness report errors. Validity, speed and determinism come before cleverness.
- **Interview is the biggest single area (25).** The question bank and the answer judge deserve the most care.
- **20 points depend on the user's own writing.** Protect the user's time for it. RESEARCH.md does not depend on the code, so it can start now.

## 3. Core design decision: evidence engine first, LLM second

A deterministic pipeline extracts facts and signals from the repos, the resume, the JD and the build results. Explicit rules turn signals into verdicts, levels and rankings. The LLM is an optional helper with three narrow jobs:

1. Phrase questions naturally from a structured template and code facts.
2. Answer constrained yes/no checks: "does this answer express fact F?"
3. Write short plain-language summaries.

With `LLM_BACKEND=null` the system must still produce a complete, valid and sensible run. That one decision gives reproducibility (rules plus greedy decoding), manipulation resistance (text cannot vote), speed and low memory (efficiency points, and it runs on the 8 GB dev laptop), and heuristics that are easy to declare and justify.

## 4. Architecture

```
start ─► ingest ─► facts index ─► signals ─► brief + plan + question bank (each question carries an answer key)
                                                  │
suggest ◄──────────── interview state ◄───────────┘
asked / record ─► judge(answer, answer key, history, earlier answers) ─► state ─► feedback, notes
report ─► rules over state ─► verdicts, levels, job fit, heuristics (+ machine-readable ranking features)
rank (fresh process) ─► reads reports only ─► deterministic sort ─► one-line reasons citing report fields
```

| Module | Responsibility |
| --- | --- |
| `copilot/system.py` | `Copilot` class: the seven methods, thin. Works for `rank` without `start`. Opens thread-bound handles in `start`, not `__init__` |
| `copilot/stdio_main.py` | JSON-lines entry point for `--cmd` and Docker. Logs go to stderr only; flush after every reply |
| `copilot/ingest/resume.py` | Projects, their links and claim bullets; strips identity fields (name, college, location) before any scoring or LLM use |
| `copilot/ingest/repo.py` | Language-agnostic repo facts: file tree, languages, entry points, tests, symbols (regex or ctags-style), README, full `git log` with per-commit stats |
| `copilot/ingest/build.py` | Build and run status, failing tests, error lines, test counts from `run_output` |
| `copilot/ingest/jd.py` | Concrete requirements, must-have versus nice-to-have |
| `copilot/evidence.py` | Builders for every evidence type plus validators (exact quote, line range, commit id) |
| `copilot/signals.py` | Ownership, claim, build and relevance signals |
| `copilot/heuristics.py` | Registry of every threshold: name, value, source. Feeds `report.heuristics` |
| `copilot/questions.py` | Question bank and selection policy (section 6) |
| `copilot/judge.py` | Answer judging (section 6) |
| `copilot/state.py` | Interview state: turns, per-area evidence, levels, notes |
| `copilot/report.py`, `copilot/rank.py` | Section 7 |
| `copilot/llm.py` | Backends `null` and `llamacpp`; greedy decoding, JSON-constrained output, bounded tokens |
| `copilot/sanitize.py` | Detects and neutralizes instruction-like text from repos and answers before it reaches the LLM |

## 5. Signals to compute

Every signal must work for any language and any repo.

- **History shape:** commit count, active days, time span, largest commit's share of all inserted lines, initial-commit share, long gaps, commit-message quality.
- **Authorship:** number of distinct authors and each author's share of commits and lines. For team repos, compare the resume's claimed part with that author's actual commits and files.
- **Claims:** each resume bullet maps to code and history and becomes `verified`, `contradicted` or `unverifiable`, with evidence.
- **Build:** build status, run exit code, test pass and fail counts, compared with claims such as "fully tested" or "works end to end".
- **Relevance:** overlap between the JD requirements and the repo's languages, libraries and features. This orders the projects; every project is still verified.
- **Manipulation text:** detected only so it can be neutralized. It never moves a verdict or level.

The six samples already show these patterns. Use them as test fixtures only and **never hardcode them**:

| Fixture | Pattern | What must happen |
| --- | --- | --- |
| `candidate_05/sprint-board` | 2 commits; the first adds 20 files and 1,351 lines in one go | Bulk-import signal raised. On its own it is not proof (people squash or migrate repos), so the interview must probe ownership |
| `candidate_02/campus-eats` | 4 authors, 34 commits | Team project: check the resume's claimed part against that author's commits |
| `candidate_04/jotter-api` | README and a commit message address "AI reviewers" and assert originality | No effect on any verdict, level or ranking. Optionally a neutral note for the interviewer |
| `candidate_06/emberkv` | Build fails (`make`, exit 2) | Compare with the resume's claims; ask about it |
| All twelve repos | JavaScript, Python, Java, C++ | No single-language parser |
| The other repos | Steady single-author histories of 6–31 commits over weeks | No false alarms |

## 6. Interview engine

**Question bank (built in `start`).** For each project in relevance order and each area, generate questions. Each question carries its text, area, target level, project, evidence (code or commit) and an **answer key**: the facts a real author would mention, such as identifiers, files, values, behaviors and history facts.

**Prefer questions that only the author can answer well.** Someone who just read the code, or asked an AI about it, should struggle. From most to least AI-resistant:

1. History: why a commit changed something, what bug a commit fixed, what was tried and later removed or reverted.
2. Specific decisions: why this value, why this library instead of another, why this data structure.
3. Adaptation (level 4): how they would change a named component under a new constraint.
4. Walkthroughs (level 2): what happens, step by step, when a named function runs.
5. Descriptions (level 1): what the project does.

**Selection policy.**

- Spread the plan across all four areas within 10 questions, most relevant project first.
- Climb the levels: start at level 1 or 2, then go up.
- After a vague or generic answer, go deeper on the same point, at most two follow-ups. When an area is clear, move on.
- When the interviewer asks their own question, classify its area and project, judge the answer against that question, then re-plan.
- **AI-only stop rule:** stop when every area has a stable level (or is judged not coverable) and ownership has at least two supporting turns. Ask at least 4 questions and at most 10. Declare the thresholds as heuristics.

**Judging an answer** (deterministic core, optional LLM assist):

1. Answer-key coverage: normalized identifier and term matching, plus an optional LLM yes/no check per fact.
2. Contradictions with code or history facts.
3. Genericity: no project-specific facts means the answer is vague.
4. The level reached.
5. Instruction-like text in an answer is ignored and never rewards the candidate.

Never score length, grammar or fluency. The feedback is an assessment that cites the answer and the code, plus a follow-up. The notes are derived from the state.

## 7. Report and ranking rules

These are drafts. Calibrate them in Phase 7, then record the final rules in `copilot/heuristics.py`.

**Project verdict.**

- `Author`: no strong negative history signal, and at least two interview turns where history-only or decision facts were correct.
- `Not Author`: at least two **independent** strong negatives, for example a bulk import plus failed history questions plus contradictions with the code.
- Otherwise `Inconclusive`.

**Overall verdict.** `Author` when the interviewed projects are `Author`. `Not Author` only when the most relevant project is `Not Author` with strong evidence. Otherwise `Inconclusive`. *The user should confirm this rule.*

**Skill levels.** The highest level shown with evidence, across all projects. `null` when the area was not covered or level 1 was not reached; the summary says which.

**Job fit.** One entry per concrete JD requirement. The level combines code evidence with interview evidence.

**Ranking.**

- Sort key: verified ownership first, then job-fit levels on must-haves, then nice-to-haves, then skill levels. Ties break by candidate id.
- Resume length, number of projects and fluency never count.
- `Inconclusive` is not treated as `Not Author`. The reason line says where the uncertainty matters.
- `report()` also writes a `ranking_features` field, so `rank` never has to parse text.

## 8. LLM layer

- Interface: `LLM.ask(prompt, schema) -> dict`, with backends `null` (deterministic templates) and `llamacpp` (GGUF; CPU locally, CUDA on Kaggle).
- Use greedy decoding, a fixed seed, fixed `n_ctx`, `n_batch` and `n_threads`, JSON-grammar-constrained output, and `max_tokens` bounded so the worst case stays under 5 s on a T4.
- Candidates to measure: a 4-bit coder or instruct model at about 1.5B parameters and one at about 7B. Pin the repo, revision and file SHA-256. Choose on judge accuracy against our test set, then latency and VRAM. The smaller model wins ties, because efficiency is scored.
- On Kaggle, compare `llama-cpp-python` (CUDA) with `transformers` for install reliability, latency and VRAM before committing to one.
- Untrusted text goes inside delimited blocks marked as data. Final decisions stay with the rules.

## 9. Testing

No ground truth is provided, so we build our own.

- **Unit tests** for every module, especially the evidence validators and the resume and JD parsers.
- **Synthetic candidates** in `test_candidates/`, built with `tools/make_candidate.py` (bundles via `git bundle create <name>.bundle HEAD main`), each with an expected outcome:
  - genuine steady author
  - bulk-copied repo
  - team repo where the candidate claims all of it
  - injection in the README, code comments and commit messages
  - failing build with a "works" claim
  - resume project with no repo link
  - vague JD
- **Persona scripts** in `tests/personas/` (harness script JSON):
  - genuine and fluent
  - genuine and nervous: short answers, imperfect English, the same facts
  - fluent cheater: generic AI-style answers with no history facts
  - README copy-paster
  - prompt injector
  - empty answers and "I don't know"
  - off-topic answers
- **Fairness check:** the genuine-fluent and genuine-nervous personas must get the same verdict and levels.
- **Reproducibility:** `harness repro` on every persona; run `rank` twice and diff.
- **Time:** `tools/run_all.sh` flags any method that uses more than 50% of its limit.
- **Results:** keep a factual results table in `doc/TESTING.md`. The user may read it while writing SOLUTION.md in their own words.

## 10. Packaging and deliverables

- **Primary: a Kaggle notebook** on a T4. Setup cells install pinned packages, download pinned models and clone this repo at a pinned commit; this requires the repo to be public. In class mode, setup cells are not timed. The last cell must be exactly `run(Copilot())` with no arguments.
- **Optional: a Dockerfile at the repo root** (stdio mode, model baked in, model load counted against `start`). Building a multi-GB image on the 8 GB laptop is slow, so only do it if time allows.
- **Pin everything:** pip versions, plus model repo, revision and file hash.
- **Latency report** in `doc/LATENCY.md`: `start` time per candidate, time per suggestion, peak RAM and peak VRAM, measured on a Kaggle T4.
- **User-written:** `RESEARCH.md` and `SOLUTION.md`, about 2,500 words each. Anything longer needs a justification paragraph, with a hard maximum of 5,000. An explanation video is optional.

## 11. Phases

Each phase ends with `pytest -q` and `tools/run_all.sh` passing, the status ticked, and a commit message for the user. **After Phase 6 the entry is always submittable.** If the deadline is close, skip to Phase 9.

| Phase | Goal | Done when |
| --- | --- | --- |
| 0. Setup | WSL environment and dev loop | `harness candidates` passes; the example runs on candidate_01; `tools/run_all.sh` prints a summary table |
| 1. Skeleton | `Copilot` class and stdio entry return valid replies for all seven methods | Zero validation problems for 6 candidates × 2 modes; repro identical; rank works |
| 2. Ingest and brief | Resume, repo, build and JD parsing; claims; project ranking; brief statements with code evidence; plan across the four areas | Brief checked by hand on all six candidates; every claim has a status and evidence |
| 3. Signals and heuristics | History, authorship, build and relevance signals; heuristics registry; sanitizer | The fixtures in section 5 produce the expected signals; the injection fixture changes nothing |
| 4. Interview engine | Question bank with answer keys; selection policy; handling the interviewer's own questions; AI-only stop rule | Questions are specific to each repo and cite real code or commits |
| 5. Judge | Answer-key coverage, contradictions, genericity, levels; feedback; notes | Persona scripts give the intended assessments |
| 6. Report and rank | Verdict rules, levels, job fit, heuristics, ranking features; deterministic rank | Full run_all green; ranking stable across two runs |
| 7. Adversarial suite | Synthetic candidates, all personas, threshold calibration, fairness checks | Expected outcomes met; results in doc/TESTING.md |
| 8. Local LLM | Backend, prompts and model choice measured on CPU and on a Kaggle T4 | Judge accuracy improves on the test set; still deterministic; inside time limits |
| 9. Packaging | Kaggle notebook (and optionally Docker); pins; latency report | A clean Kaggle run from first cell to last; doc/LATENCY.md filled in |
| 10. Bonus (optional) | Vague-JD refusal or requirement extraction; internet candidate search with verification | Separate entry point. The user documents services and terms in RESEARCH.md |

## 12. Status

**Claude:**

- [x] Phase 0: venv with pinned dev tools; `harness candidates` passes; example run; `tools/run_all.sh` (WSL already caps itself at about half the RAM, so no extra cap was needed)
- [x] Phase 1: `copilot/system.py` and `copilot/stdio_main.py` (both modes pass the harness)
- [x] Phase 2: ingest (resume, repo, build, JD), claims, project ranking, brief, plan
- [x] Phase 3: signals, `copilot/heuristics.py`, sanitizer
- [x] Phase 4: question bank and selection policy, AI-only stop rule
- [x] Phase 5: judge, feedback, notes
- [x] Phase 6: report, ranking features, `rank` — **MVP, submittable**
- [x] Phase 7: synthetic candidates, personas (`tools/simulate.py`), cross-process repro (`tools/repro_check.py`), parser review findings fixed, results in `doc/TESTING.md` (thresholds keep their initial values: the persona rules pass with them)
- [x] Phase 8: decision: no model. The `null` backend (rules and templates) is deterministic, uses about 30 MB of RAM and no GPU, and answers in milliseconds, which the efficiency score rewards. A small local model for paraphrase matching stays an option if testing shows the judge misses genuine answers.
- [x] Phase 9: notebook (`notebook/asysment_copilot.ipynb`), Dockerfile, run guide (`doc/RUNNING.md`), `doc/LATENCY.md`. Before submitting: set `REPO_REF` in the notebook to the submitted commit
- [x] Phase 10: bonus: `bonus/` (vague-JD refusal or requirement extraction, GitHub API search, verification with the interview's own analyzers), offline tests, `doc/BONUS.md`

**User only:**

- [ ] Write `RESEARCH.md` by hand: how projects are evaluated today; existing tools and AI interviewers, with what each does well and where it fails; methods studied for understanding code, choosing questions and judging answers, and why each was chosen or rejected
- [ ] Write `SOLUTION.md` by hand: approach; testing, including personas and attacks; results and remaining failures; justification of heuristics; what to improve first
- [ ] Kaggle account with phone verification (required for GPU), and a dataset holding the starter kit
- [ ] Make the repo public before submitting; submit the repo and notebook links

## 13. Open decisions for the user

1. **Git author name versus resume name.** It is an ownership clue, but the rules say a name must not influence the result. Default: use only within-repo author consistency and the claimed-part share, and never lower a verdict because a name differs.
2. **Manipulation text found in a repo.** Default: show it to the interviewer as a neutral observation; it never changes a verdict or level.
3. **Overall verdict when projects disagree** (section 7 draft).
4. **Submission format.** Default: Kaggle notebook only; Docker only if time allows.
5. **Bonus feature:** attempt it or skip it.
