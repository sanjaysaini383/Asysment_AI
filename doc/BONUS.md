# Bonus: candidate sourcing from a job description

The optional bonus feature of the problem statement: given a job description, refuse it as too
vague (with the reason) or extract its must-have and good-to-have requirements, search the internet
for candidates worth reaching out to, and verify each one. It is a separate tool (`bonus/`), run
by hand, never during an interview; `copilot/` does not import it (a test checks this). It is
judged as a pipeline idea, so this document describes the pipeline, what it looks up, what it keeps,
how it verifies, where it is weak, and what GitHub's policies say.

The tool produces a **shortlist for a human to review**. It never contacts anyone, never collects
e-mail addresses, and only reads public data through GitHub's official REST API.

## Running it

```bash
# inside WSL, from the repo root, venv active; standard library only, Python 3.9+
python3 -m bonus.source_candidates --job-description starter-kit/ranking/job_description.md --out runs/bonus \
    [--limit 10] [--per-query 15] [--token TOKEN] [--since YYYY-MM-DD] [--max-queries 8] \
    [--clone-timeout 180] [--offline-fixtures DIR]
```

| Option | Meaning |
| --- | --- |
| `--limit` | candidates to verify (default 10); the tool stops after at most twice that many look-ups |
| `--per-query` | search results per query, 1-100 (default 15) |
| `--token` | a GitHub token (else `GITHUB_TOKEN`); optional, it only raises the rate limits |
| `--since` | only repositories pushed on or after this date (default: 730 days before today) |
| `--max-queries` | at most this many search queries (default 8; each is one search request) |
| `--offline-fixtures DIR` | read recorded API replies from `DIR`, never open the network (used by the tests) |

Exit codes: `0` done, `1` error (unreadable file, bad date), `2` the job description was refused
as vague. Outputs in `--out`:

| File | Content |
| --- | --- |
| `refusal.json` | only when refused: `{"vague": true, "reason": ..., "requirements_found": [...]}` |
| `candidates.json` | requirements, parameters, thresholds, queries with counts, the ranked candidates, skipped repositories |
| `report.md` | the same for people: requirements, queries, ranked list with a one-line reason each, what could not be verified |
| `cache/` | every API reply, trimmed, keyed by request URL, plus `manifest.json` (parameters and request list) |
| `repos/` | the clones (`<login>__<repo>`, no working tree); delete after review if not needed |

A re-run with the same `--out` folder reads the cache and the existing clones, so it repeats the
first run without network access (give the same `--since`; the default moves with the date).

## The pipeline

1. **Parse the job description** with the interview system's own parser (`copilot.ingest.jd.parse_jd`),
   so the bonus tool and the interviews read a job description the same way. A description with
   fewer than two requirements, or whose requirements name no concrete skill or technology (only
   "passionate", "rockstar", "team player"), is **refused**: `refusal.json` holds the reason and the
   requirements that were found, the reason is printed, exit code 2. Otherwise every requirement
   gets its kind (`must` / `nice`), its concept (`copilot.lexicon.concept_of`: testing, HTTP API,
   storage, SQL, ...), the technologies it names (`copilot.lexicon.tech_mentions`), the programming
   languages it names, and a few extra skill keywords (SQL, HTML, REST, Linux, Docker, ...).
   (`bonus/requirements.py`)
2. **Build search queries** (`bonus/queries.py`), deterministically: one search term per technology,
   concept or keyword of each requirement (must-haves first), looked for in the repository name,
   description, topics and README; a `language:` qualifier for each language a must-have names (one
   query per language); the first query pairs the first two terms of different requirements. Every
   query carries the filters `fork:false archived:false is:public stars:1..500 size:<20000
   pushed:>=SINCE`. For the sample job description (programming in any language, tests, design
   reasoning, version control; nice to have: data storage, an HTTP API) the queries are
   `"unit tests" sqlite`, `"unit tests"`, `sqlite`, `"file storage"`, `"rest api"`, `"http api"`.
3. **Search and look up** (`bonus/github_api.py`, `bonus/source_candidates.py`): run the queries, re-check
   every filter on each result (the qualifiers are not trusted blindly) and keep only repositories
   whose owner is a user account, not an organization. Rank the hits by the number of must-have
   requirements their queries serve, then by the number of matching queries, then by search
   position, one repository per owner. For the best hits, fetch the repository record and the
   owner's public profile, in order, until `--limit` candidates are verified.
4. **Clone and verify with our own analyzers** (`bonus/clone.py`, `bonus/verify.py`): `git clone
   --no-checkout --single-branch` of the default branch with its full history (renamed to `main`,
   which the analyzers read), then `copilot.ingest.repo.analyze_repo`, `copilot.signals.compute_signals`
   and `copilot.matching.relevance` / `requirement_evidence` against the parsed job description, exactly
   as in an interview. See "Verification" below.
5. **Write the outputs** (`bonus/report.py`): `candidates.json` and `report.md`, candidates ordered
   verified first, then by must-have coverage, then by stars ascending (so small genuine projects are
   not buried), then by login. Both files are deterministic (sorted keys, no timestamps, no absolute
   paths) and pass through an e-mail scrubber. A short summary is printed.

## Exactly which endpoints are used

Only these three, on `https://api.github.com`, with the headers `Accept: application/vnd.github+json`,
`X-GitHub-Api-Version: 2022-11-28`, a descriptive `User-Agent`
(`asysment-bonus-candidate-sourcing/0.1 (research prototype; official REST API only)`) and, when a
token is given, `Authorization: Bearer <token>`:

| Request | Why | Count per run |
| --- | --- | --- |
| `GET /search/repositories?q=<query>&per_page=<n>` | find public repositories matching the requirements | at most `--max-queries` (8) |
| `GET /repos/{owner}/{repo}` | fresh repository record (filters re-checked, default branch, clone URL) | one per look-up |
| `GET /users/{login}` | the owner's public profile | one per look-up |

With `--limit 10` a run makes at most 8 search requests and at most 40 other requests (two per
look-up, at most 20 look-ups). Nothing else: no HTML page is fetched or scraped, no user search, no
commits or e-mail endpoint, no endpoint that needs a scope beyond public data. Commit history comes
from our own `git clone` of the public repository, read with the same `copilot.gitrepo` code the
interview system uses.

## Rate limits and how the client behaves

GitHub documents (see the links in the policy section) a primary limit of **60 requests per hour**
without a token and **5,000 per hour** with a personal token, and a separate search limit of **10
requests per minute** unauthenticated and **30 per minute** authenticated. The client
(`bonus/github_api.py`) reads `x-ratelimit-limit`, `x-ratelimit-remaining` and `x-ratelimit-reset`
from every reply; when `remaining` reaches 0 it sleeps until the reset time before the next
request to that resource. A `403` or `429` is retried after the `retry-after` header's number of
seconds, else after the reset time, else after one minute (GitHub's documented advice), at most
three attempts; a wait longer than 180 s fails the request instead. Network errors and `5xx`
replies are retried with a short back-off. Every reply is cached, so a repeated run makes no
request at all. Measured: the recorded run below made 12 requests in 77 s without a token and
never had to wait.

## What is collected, and what is not

Collected (and kept in `cache/` and `candidates.json`), all from public records:

- repository: `id, name, full_name, html_url, description, fork, archived, disabled, private, visibility,
  created_at, updated_at, pushed_at, size, stargazers_count, forks_count, language, default_branch, topics`
  and the owner's `login, id, type, html_url`;
- profile: `login, id, type, name (may be null), html_url, bio, public_repos, created_at`;
- from the clone: commit ids, dates, file paths and line ranges, author *shares* (never author
  identities), test file paths, languages, dependency names.

Never collected: the `email` field of a profile (GitHub returns it only when the user made it public;
the client drops the key before anything is cached) and any e-mail-like string anywhere (replaced
by `[e-mail removed]` in every stored text field, in `candidates.json` and in `report.md`). Author
names and e-mail addresses from the git history stay inside the clone's git objects, which are the
public repository itself; they are used only to compute the owner's share and never written to the
outputs. The tests assert that no e-mail appears in any output or fixture. Repository descriptions
and bios are untrusted text: they are shown on one line, and text that addresses automated reviewers
is replaced by a note (`copilot.sanitize`), exactly as in the interviews.

## Verification

Each shortlisted repository is verified by the interview system's own code, not by the search result:

1. `analyze_repo` reads files, tests, dependencies and the full commit history from the clone.
2. A **minimal resume** is built from the public record (`bonus.verify.make_resume`): one project
   named after the repository, with its URL, the description as its only bullet, dates from the
   repository's creation and last push, and the profile URL under a `LINKS` heading. This is what the
   interview system would see on a resume, so `compute_signals` matches the author the same way it
   does in an interview: the login is a code-hosting handle, matched to a git author whose e-mail
   local part (GitHub's `12345+login@users.noreply.github.com` addresses carry the login) or squashed
   name equals it. Only the resulting shares are reported.
3. `relevance` and `requirement_evidence` say which requirements the code shows and cite the evidence
   (file paths with line ranges, commit ids), validated by `EvidenceChecker` against the clone.

Signals per candidate: commits, authors, active days, span, first and last commit id, largest
commit's share (bulk import), generic-message ratio, owner's commit and line share, code files, test
files and test count, languages, dependencies, relevance score, timeline consistency.

Status rules, with the thresholds declared in `bonus/verify.py` (`THRESHOLDS`, also written into
`candidates.json`):

| Check | Rule |
| --- | --- |
| owner identified | the login matches a git author |
| owner wrote most | owner's line share >= 0.6 and commit share >= 0.5 |
| steady history | >= 5 commits (the interview's version-control threshold), >= 3 active days, not a bulk import (one commit holding >= 80 % of inserted lines, as in `copilot/heuristics.py`) |
| covers half of the must-haves | >= 50 % of the checkable must-haves have cited evidence (design-reasoning requirements are not checkable from code and are listed under "could not verify") |

`verified` = all three of owner-wrote-most, steady and coverage; `partially verified` = the owner is
identified and at least one holds; `not verified` otherwise. Every candidate carries the reasons as
one-line sentences citing real commit ids and paths, the requirement coverage with evidence, the
signals, and a list of what could not be verified.

### The recorded run (2026-12-09, no token)

`--job-description starter-kit/ranking/job_description.md --limit 3 --per-query 15`: 6 queries, 90
results, 36 kept after the filters (36 owners), 3 look-ups, 12 API requests, 77 s wall time, 108 KB
of cache, 2.6 MB of clones. Result: 1 `verified` (owner wrote 99 % of 441 commits over 146 active
days, 22 test files, 3 of 3 checkable must-haves shown), 1 `partially verified` (the login matched a
git identity with 3 of 44 commits and 0 % of inserted lines: the code is under other identities,
possibly the same person with another e-mail), 1 `not verified` (a 32-author repository in a language
the analyzers do not parse, no identity match). An anonymized copy of this run's API replies is the
offline fixture of the tests (see "Tests"); the clones and the real outputs stay in the git-ignored
`runs/` folder and are not part of the repository.

### Limits (honest)

- **Identity**: a person who commits under an e-mail whose local part is not their login, and under
  a name that is not their login, is not matched and ends `not verified`; a person with several
  e-mails is counted under one of them only. This is the same rule as the interviews use, and a
  non-match never claims the person is *not* the author, only that the tool could not link them.
- **Languages**: `analyze_repo` parses Python, JavaScript/TypeScript, Java, C and C++ well and a few
  others on a best-effort basis; other languages still get history and file-level signals, but
  "programming" and "testing" requirements may show nothing for them.
- **Search quality**: `in:readme` matches any README mention, so terms like "unit tests" pull in
  tutorials and libraries as well as personal projects; the 1-500 stars and user-owner filters
  remove organizations and famous projects but not course repositories. The combined first query
  and the must-have-first ranking help; the human reviewer decides.
- **Evidence strength**: concept evidence inherits the interview system's rules; a "storage"
  requirement can be shown by a data file, which is weak. The report shows the exact evidence so the
  reviewer can judge it.
- **Scope**: the tool says nothing about a person's availability, interest, or anything outside the
  repository. Popularity is not a criterion (stars only filter and break ties, ascending).
- **Size and time**: repositories of 20 MB and more are never cloned; a clone has a timeout; one
  broken repository is skipped with the reason, never the whole run.

## Terms of use: what GitHub's policies say

Quoted from GitHub's public policy pages as fetched on 2026-12-09 (Terms of Service and Privacy
Statement effective April 27, 2026). The pages can change; check them before citing. This is not
legal advice, and the uncertainties are stated.

**GitHub Acceptable Use Policies** —
<https://docs.github.com/en/site-policy/acceptable-use-policies/github-acceptable-use-policies>

- Section 7, *Information Usage Restrictions*: "You may use information from our Service for the
  following reasons, regardless of whether the information was scraped, collected through our API,
  or obtained otherwise: Researchers may use public, non-personal information from the Service for
  research purposes, only if any publications resulting from that research are open access.
  Archivists may use public information from the Service for archival purposes." Then: "Scraping
  refers to extracting information from our Service via an automated process, such as a bot or
  webcrawler. Scraping does not refer to the collection of information through our API." And: "You
  may not use information from the Service (whether scraped, collected through our API, or obtained
  otherwise) for spamming purposes, including for the purposes of sending unsolicited emails to users
  or selling personal information, such as to recruiters, headhunters, and job boards. Your use of
  information from the Service must comply with the GitHub Privacy Statement."
- Section 8, *Privacy*: "Misuse of personal information is prohibited. If you collect any personal
  information from the Service, you agree that you will only use that personal information for the
  purpose for which that User has authorized it."
- Section 4, *Spam and Inauthentic Activity*, forbids "using our servers for any form of excessive
  automated bulk activity, to place undue burden on our servers through automated means"; Section 9,
  *Excessive Service Use*: "If we determine your Service usage to be significantly excessive in
  relation to other users of similar features, we reserve the right to suspend your Account, throttle
  your file hosting, or otherwise limit your activity until you can reduce your Service consumption."

**GitHub Terms of Service** —
<https://docs.github.com/en/site-policy/github-terms/github-terms-of-service>

- Section H, *API Terms*: "Abuse or excessively frequent requests to GitHub via the API may result in
  the temporary or permanent suspension of your Account's access to the API. GitHub, in our sole
  discretion, will determine abuse or excessive usage of the API. We will make a reasonable attempt to
  warn you via email prior to suspension." "You may not share API tokens to exceed GitHub's rate
  limitations." "You may not use the API to download data or Content from GitHub for spamming
  purposes, including for the purposes of selling GitHub users' personal information, such as to
  recruiters, headhunters, and job boards."
- Section D.8, *Public Repositories and Lawful Access*: "Unless specifically set forth herein, these
  Terms do not restrict lawful access to or use of the contents of public repositories by third
  parties, or by GitHub or its Affiliates."

**REST API documentation** —
<https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api>,
<https://docs.github.com/en/rest/search/search>, <https://docs.github.com/en/rest/users/users>

- "The primary rate limit for unauthenticated requests is 60 requests per hour." Authenticated
  requests "count towards your personal rate limit of 5,000 requests per hour."
- Search: "For unauthenticated requests, the rate limit allows you to make up to 10 requests per
  minute"; "For authenticated requests, you can make up to 30 requests per minute for all search
  endpoints except for the Search code endpoint."
- Exceeding a limit: "If you exceed your primary rate limit, you will receive a 403 or 429 response"
  and "You should not retry your request until after the time specified by the x-ratelimit-reset
  header." For secondary limits: "If the retry-after response header is present, you should not
  retry your request until after that many seconds has elapsed. If the x-ratelimit-remaining header is
  0, you should not retry your request until after the time, in UTC epoch seconds, specified by the
  x-ratelimit-reset header. Otherwise, wait for at least one minute before retrying." These secondary
  limits "are subject to change without notice."
- `GET /users/{username}`: "The email key in the following response is the publicly visible email
  address from your GitHub profile page. ... If you do not set a public email address for email, then
  it will have a value of null. You only see publicly visible email addresses when authenticated with
  GitHub."

**GitHub General Privacy Statement** —
<https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement>: under
*Sharing of Personal Data*: "Other Users and the Public: Depending on your account settings, we may
share Personal Data with other users of the Services and the public. You control what information is
made public."

### How the tool is designed against these clauses

- It uses the API only (which the AUP says is not "scraping"), sends a descriptive User-Agent, honors
  the rate-limit headers, makes at most a few dozen requests per run and caches every reply, so it is
  neither "excessive" nor "abuse" in the sense of ToS section H and AUP sections 4 and 9.
- It never sends anything to anyone, keeps no e-mail address, and sells or exports nothing: the
  prohibited uses in AUP section 7 and ToS section H are "spamming", "unsolicited emails" and "selling
  personal information ... to recruiters, headhunters, and job boards". Its output is a ranked
  shortlist of public repositories and public profile links for a human to read.
- It reads only what the user made public (public repositories, public profile fields) and judges the
  code, not the person.

### What is not certain

- GitHub's policies restrict using information from the service for unsolicited recruiting contact;
  whether *looking at* public profiles to prepare a recruiting shortlist is a "purpose for which that
  User has authorized it" (AUP section 8) is not spelled out on the pages. The tool stays on the safe
  side (no contact, no e-mail, no storage of personal data beyond login, display name, bio and public
  links), but any outreach is a human decision outside this tool and should follow the user's own
  reading of the policy and local law.
- The "Researchers may use public, non-personal information ... only if any publications resulting
  from that research are open access" clause covers research; a hackathon prototype that is published
  under an open license fits that reading, but the page does not define "researchers".
- The Terms were read in sections A to L; sections M to S were not quoted here.

## Separation from the interview system and determinism

- `copilot/` never imports `bonus/` (`tests/test_bonus.py::test_copilot_never_imports_bonus`), and
  the Kaggle notebook, the Docker image and the harness never run it. It is the only part of the
  project allowed to use the network, from its own entry point.
- Same inputs give byte-identical `candidates.json` and `report.md`: sorted keys, fixed candidate
  order, no timestamps, no absolute paths, cached replies, deterministic analyzers. The default
  `--since` depends on the date; pass it explicitly to repeat a run later.

## Tests

`tests/test_bonus.py` runs fully offline:

- the vague job description (`test_candidates/syn_08`) is refused with exit code 2, a reason and the
  requirements found;
- a concrete job description gives deterministic, filtered queries, must-haves first; languages
  qualify queries only from must-haves;
- the recorded replies in `tests/fixtures_bonus/` (the `--limit 3` run above, trimmed and
  **anonymized**: every login, repository name, URL path, description, topic list and id was replaced
  by a fictional value such as `dev-golf/golf-notes`, times were truncated to the day, names and bios
  nulled; the replacement preserves the sort order of the originals so the pipeline's tie-breaks
  select the same records, and every file is keyed by the sha1 of its new URL) drive the whole
  pipeline with cloning replaced by a fake that builds a small synthetic repository whose author
  carries the login (so it is `verified`) and, for one candidate, clones a sample bundle whose author
  is someone else (`not verified`); the pipeline writes `candidates.json` and `report.md`, two runs
  are byte-identical, verified candidates come first, no e-mail appears in any output or fixture, and
  every cited commit id, path and line range exists in the clone;
- the filters are re-checked on every record; the scrubber drops `email` keys and addresses; the API
  client waits for `Retry-After` and for the reset time, caches replies, and sends the User-Agent;
- `copilot/` never imports `bonus/`.

To re-record the fixtures (network needed, in WSL): run the tool against
`starter-kit/ranking/job_description.md` with `--limit 3 --per-query 15 --since <date>`, copy
`<out>/cache/*.json` (including `manifest.json`; the tests read `since` and `per_query` from it) into
`tests/fixtures_bonus/`, then anonymize them before anything is committed: replace every login,
repository name, `html_url`, `full_name`, description, topic and id consistently with fictional
values, assigning the new names in the sorted order of the original full names (the pipeline breaks
ties on `full_name` and `login`), truncate times to the day, null `name` and `bio`, rename each file to
`<kind>-<sha1(new url)[:16]>.json`, and rewrite the `url`/`file` entries of the manifest. Keep the
list of originals outside the repository and grep the repository for them before committing.
