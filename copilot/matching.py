"""Resume projects matched to repositories, and how each project relates to the job description.

- match_projects(resume, repos): resume projects in resume order, each with its repository or None.
  Links are compared first (normalized), then the link's last segment with the repository name,
  then the project name with the repository name. Each repository is used at most once; a
  repository no project claims gets a synthetic project named after it, appended at the end.
- relevance(project, repo, build, jd, checker): (score in [0, 1], one-sentence text, ids of the
  requirements the project shows). Used to order the projects; every project is still verified.
- requirement_evidence(req, repo, build, checker): up to 3 repository evidence items for one
  requirement.
"""
from __future__ import annotations

import dataclasses
import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import evidence as ev
from .claims import FIX_COMMIT, code_kinds_site, dep_keys, main_code_files, path_tokens, tech_site
from .heuristics import value
from .ingest.repo import find_sites
from .lexicon import CONCEPTS, TECH, concept_of, tech_mentions
from .model import BuildFacts, Evidence, JobDescription, RepoFacts, Requirement, Resume, ResumeProject
from .textutil import GENERIC_TERMS, STOPWORDS, one_line, split_identifier, stem, terms

_MAX_EVIDENCE = 3
_LANG_KEYS = {"python": ("python",), "javascript": ("javascript", "typescript"), "typescript": ("typescript",),
              "java": ("java",), "c++": ("cpp",), "c": ("c", "cpp"), "go": ("go",), "rust": ("rust",)}
_SHORT_LANGUAGE = re.compile(r"(?<![\w#+])(C|Go|C#|R)(?![\w#+])")
_SHORT_KEYS = {"C": ("c", "cpp"), "Go": ("go",), "C#": ("csharp", "c#"), "R": ("r",)}
_GENERIC_STEMS = frozenset(GENERIC_TERMS) | frozenset(stem(w) for w in GENERIC_TERMS)
_SOFT = frozenset(stem(w) for w in """experience experienced comfortable able ability understand understanding
knowledge familiar familiarity good strong solid clear explain basic basics own small project projects team
communication written plus nice must have least one two three such example examples including include etc can
know how what when why who decide design designing""".split())
# Concept hints that almost every program contains; they do not show a requirement on their own.
_COMMON = frozenset(t for w in """json check error row log valid make event render click request response server
job timer interval signal exec clean parse join query select key read print""".split() for t in terms(w))


# ------------------------------------------------------------------------------------------ matching


def normalize_link(url: Optional[str]) -> str:
    """Lower-case link without scheme, 'www.', query, fragment, trailing '/' or '.git'."""
    u = (url or "").strip().lower()
    u = re.sub(r"^git@([^:/]+):", r"\1/", u)
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", u)
    u = re.sub(r"^[^@/]+@", "", u)
    u = re.sub(r"^www\.", "", u)
    u = u.split("#", 1)[0].split("?", 1)[0]
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    return u.rstrip("/")


def _last_segment(url: Optional[str]) -> str:
    link = normalize_link(url)
    return link.rsplit("/", 1)[-1] if "/" in link else ""


def _name_tokens(name: str) -> Tuple[str, Set[str]]:
    pieces = split_identifier(name or "")
    joined = "".join(pieces)
    tokens = {stem(p) for p in pieces if p not in STOPWORDS}
    return joined, tokens


def name_similarity(project_name: str, repo_name: str) -> float:
    """1.0 when the names are the same words (any spelling style), else the Jaccard index of their terms."""
    a_joined, a_tokens = _name_tokens(project_name)
    b_joined, b_tokens = _name_tokens(repo_name)
    if a_joined and a_joined == b_joined:
        return 1.0
    a_plain = "".join(p for p in split_identifier(project_name or "") if p not in STOPWORDS)
    b_plain = "".join(p for p in split_identifier(repo_name or "") if p not in STOPWORDS)
    if a_plain and a_plain == b_plain:
        return 1.0
    if not a_tokens or not b_tokens:
        return 0.0
    return len(a_tokens & b_tokens) / float(len(a_tokens | b_tokens))


def match_projects(resume: Resume, repos: Sequence[RepoFacts]) -> List[Tuple[ResumeProject, Optional[RepoFacts]]]:
    """Resume projects in resume order with their repositories, then synthetic projects for unclaimed repos."""
    projects = list(resume.projects) if resume is not None else []
    repos = [r for r in repos if r is not None]
    assigned: Dict[int, int] = {}          # project index -> repo index
    used: Set[int] = set()

    def claim(pi: int, ri: int) -> None:
        assigned[pi] = ri
        used.add(ri)

    # 1. the same link
    for pi, project in enumerate(projects):
        link = normalize_link(project.url)
        if not link:
            continue
        for ri, repo in enumerate(repos):
            if ri not in used and normalize_link(repo.url) == link:
                claim(pi, ri)
                break
    # 2. the link's last segment is the repository name
    for pi, project in enumerate(projects):
        if pi in assigned:
            continue
        segment = _last_segment(project.url)
        if not segment:
            continue
        for ri, repo in enumerate(repos):
            if ri not in used and segment == (repo.name or "").strip().lower().rstrip("/").replace(".git", ""):
                claim(pi, ri)
                break
    # 3. the project name and the repository name
    for pi, project in enumerate(projects):
        if pi in assigned:
            continue
        best, best_score = None, 0.0
        for ri, repo in enumerate(repos):
            if ri in used:
                continue
            score = name_similarity(project.name, repo.name)
            if score >= value("project_name_jaccard") and score > best_score:
                best, best_score = ri, score
        if best is not None:
            claim(pi, best)

    out: List[Tuple[ResumeProject, Optional[RepoFacts]]] = []
    names: Set[str] = set()
    for pi, project in enumerate(projects):
        unique_name = _unique(project.name or "Project %d" % (pi + 1), names)
        if unique_name != project.name:
            project = dataclasses.replace(project, name=unique_name)
        out.append((project, repos[assigned[pi]] if pi in assigned else None))
    for ri, repo in enumerate(repos):
        if ri in used:
            continue
        synthetic = ResumeProject(name=_unique(repo.name, names), title_line="", tagline="", dates_text=None,
                                  start=None, end=None, url=repo.url or None, bullets=[], line_no=-1)
        out.append((synthetic, repo))
    return out


def _unique(name: str, taken: Set[str]) -> str:
    base = one_line(name, 120) or "Project"
    candidate, n = base, 2
    while candidate in taken:
        candidate = "%s (%d)" % (base, n)
        n += 1
    taken.add(candidate)
    return candidate


# ----------------------------------------------------------------------------------------- relevance


def _languages_named(req: Requirement) -> List[Tuple[str, ...]]:
    """Repository language keys of every programming language the requirement names."""
    found: List[Tuple[str, ...]] = []
    text = "%s %s" % (req.label, req.text)
    for category, name in tech_mentions(text):
        if category == "language":
            found.append(_LANG_KEYS.get(name, (name,)))
    for m in _SHORT_LANGUAGE.finditer(text):
        found.append(_SHORT_KEYS[m.group(1)])
    return found


def _code_files(repo: RepoFacts, keys: Optional[Sequence[str]] = None):
    return [f for f in repo.files if f.kind == "code" and (keys is None or f.language in keys)]


def _specific(words: Sequence[str]) -> List[str]:
    return [t for t in words if len(t) >= 3 and not t.isdigit() and t not in _GENERIC_STEMS and t not in _SOFT
            and t not in _COMMON]


def _concept_stems(concept: str) -> List[str]:
    out: List[str] = []
    for word in CONCEPTS.get(concept, {}).get("terms", []):
        out.extend(t for t in terms(word) if t not in _COMMON and t not in _GENERIC_STEMS)
    return sorted(set(out))


def _concept_files(concept: str) -> List[str]:
    return [f for f in CONCEPTS.get(concept, {}).get("files", []) if f.strip(".") not in _COMMON]


def _concept_techs(concept: Optional[str]) -> List[Tuple[str, str]]:
    """Technologies whose use shows a concept by itself (SQLite shows SQL, Flask shows an HTTP API)."""
    if concept == "sql":
        return [("database", n) for n in ("mysql", "postgresql", "sqlite")]
    category = {"database": "database", "http_api": "web_framework", "frontend": "frontend"}.get(concept or "")
    if category is None:
        return []
    return [(category, n) for n in sorted(TECH.get(category, {}))]


def _fix_commits(repo: RepoFacts) -> List:
    """Commits whose message says they fix something (the history shows debugging)."""
    return [c for c in repo.commits or [] if c.parents <= 1 and FIX_COMMIT.search("%s\n%s" % (c.subject, c.body))
            and not (c.subject or "").lower().startswith(("revert", "merge"))]


def _fragment_in(fragment: str, path: str) -> bool:
    """A concept file hint in a path: ".sql" or "a/b" anywhere, a plain word as a whole path part."""
    if not fragment:
        return False
    if "." in fragment or "/" in fragment:
        return fragment in path.lower()
    return fragment in path_tokens(path)


def _pool(repo: RepoFacts) -> Set[str]:
    pool = set(repo.vocabulary or [])
    for dep in repo.dependencies or []:
        for key in dep_keys(dep.name):
            pool.update(terms(key))
    return pool


def _shown(req: Requirement, concept: Optional[str], repo: RepoFacts, build: Optional[BuildFacts],
           claim_text: str, claim_terms: Set[str], checker) -> Tuple[bool, str]:
    """(shown, source) for one requirement; source is "code" or "claims"."""
    if concept == "testing":
        if repo.test_files or (build is not None and build.tests_total):
            return True, "code"
        return False, ""
    if concept == "version_control":
        return len(repo.commits) >= value("relevance_min_commits"), "code"
    if concept == "programming":
        named = _languages_named(req)
        if named:
            count = max(len(_code_files(repo, keys)) for keys in named)
        else:
            count = len(_code_files(repo))
        return count >= value("relevance_min_code_files"), "code"
    if concept == "debugging" and _fix_commits(repo):
        return True, "code"
    # every other concept, or none: technologies, concept hints and requirement keywords
    hits = value("relevance_min_term_hits")
    techs = [(c, n) for c, n in tech_mentions(req.text) if c != "language"]
    if any(tech_site(repo, c, n, checker) is not None for c, n in techs):
        return True, "code"
    if techs:
        # a requirement that names technologies is shown only by one of them
        if any(c_n in tech_mentions(claim_text) for c_n in techs):
            return True, "claims"
        return False, ""
    pool = _pool(repo)
    keywords = _specific(req.keywords or terms("%s %s" % (req.label, req.text)))
    if concept:
        hint = CONCEPTS.get(concept, {})
        if any(tech_site(repo, c, n, checker) is not None for c, n in _concept_techs(concept)):
            return True, "code"
        if any(_fragment_in(fragment, f.path) for fragment in _concept_files(concept) for f in repo.files
               if f.kind != "doc"):
            return True, "code"
        if hint.get("kinds") and any(f.kind in hint["kinds"] for f in repo.files):
            return True, "code"
        if len([t for t in _concept_stems(concept) if t in pool]) >= hits:
            return True, "code"
    if len([t for t in keywords if t in pool]) >= hits:
        return True, "code"
    # the project's own claim text
    if concept and len([t for t in _concept_stems(concept) if t in claim_terms]) >= hits:
        return True, "claims"
    if len([t for t in keywords if t in claim_terms]) >= hits:
        return True, "claims"
    return False, ""


def relevance(project: Optional[ResumeProject], repo: Optional[RepoFacts], build: Optional[BuildFacts],
              jd: Optional[JobDescription], checker) -> Tuple[float, str, List[str]]:
    """(score, text, requirement ids) for one project against the job description."""
    requirements = list(jd.requirements) if jd is not None else []
    if repo is None:
        return 0.0, "No repository is linked to this project, so it cannot be checked against the job " \
                    "requirements.", []
    if not requirements:
        return 0.0, "The job description lists no concrete requirements to compare this project with.", []
    if jd.vague:
        return 0.0, "The job description names no concrete skill or technology, so this project cannot be " \
                    "compared with it.", []
    claim_text = ""
    if project is not None:
        claim_text = " ".join([project.tagline or ""] + list(project.bullets))
    claim_terms = set(terms(claim_text))
    must_w, nice_w = value("relevance_must_weight"), value("relevance_nice_weight")
    total = hit = 0.0
    ids: List[str] = []
    in_code: List[str] = []
    in_claims: List[str] = []
    missing: List[str] = []
    for req in requirements:
        concept = concept_of(req.text, req.label)
        if concept == "design_reasoning":
            continue  # shown only in the interview
        weight = must_w if req.kind == "must" else nice_w
        total += weight
        shown, source = _shown(req, concept, repo, build, claim_text, claim_terms, checker)
        label = one_line(req.label or req.text, 60)
        if shown:
            hit += weight
            ids.append(req.id)
            (in_code if source == "code" else in_claims).append(label)
        elif req.kind == "must" or len(missing) < 2:
            missing.append(label)
    score = round(hit / total, 4) if total else 0.0
    return score, _relevance_text(in_code, in_claims, missing), ids


def _join(labels: Sequence[str]) -> str:
    labels = list(labels)
    if len(labels) <= 1:
        return "".join(labels)
    return "%s and %s" % (", ".join(labels[:-1]), labels[-1])


def _relevance_text(in_code: List[str], in_claims: List[str], missing: List[str]) -> str:
    parts = []
    if in_code:
        parts.append("the repository shows %s" % _join(in_code))
    if in_claims:
        parts.append("the resume claims %s, which the code does not show" % _join(in_claims))
    if missing:
        parts.append("nothing was found for %s" % _join(missing[:4]))
    if not parts:
        return "Only interview questions can show how this project relates to the job requirements."
    text = "; ".join(parts)
    return one_line(text[0].upper() + text[1:] + ".", 400)


# ------------------------------------------------------------------------------- requirement evidence


def requirement_evidence(req: Requirement, repo: Optional[RepoFacts], build: Optional[BuildFacts],
                         checker) -> List[Evidence]:
    """Up to 3 repository evidence items showing one requirement in this repository."""
    if repo is None or req is None or checker is None:
        return []
    concept = concept_of(req.text, req.label)
    items: List[Optional[Evidence]] = []
    name = repo.name
    if concept == "design_reasoning":
        return []
    if concept == "testing":
        if build is not None and build.test_summary_line:
            items.append(ev.build(name, build.test_summary_line))
        for path in repo.test_files[:2]:
            count = checker.line_count(name, path)
            if count:
                items.append(checker.code_range(name, path, 1, min(count, 40)))
    elif concept == "version_control":
        commits = repo.commits
        if commits:
            picks = [commits[0], commits[len(commits) // 2], commits[-1]]
            items.extend(ev.commit(name, c.sha) for c in picks)
    elif concept == "programming":
        named = _languages_named(req)
        keys = [k for group in named for k in group] or None
        items.extend(main_code_files(repo, checker, keys, limit=3))
    elif concept == "debugging" and _fix_commits(repo):
        items.extend(ev.commit(name, c.sha) for c in _fix_commits(repo)[:_MAX_EVIDENCE])
    else:
        named = [(c, t) for c, t in tech_mentions(req.text) if c != "language"]
        for category, tech in named or _concept_techs(concept):
            site = tech_site(repo, category, tech, checker)
            if site is not None:
                items.append(site[0])
        if named:
            return checker.clean([i for i in items if i])[:_MAX_EVIDENCE]
        for fragment in _concept_files(concept or ""):
            for f in repo.files:
                if _fragment_in(fragment, f.path) and f.kind in ("code", "test", "config", "data") and f.lines:
                    items.append(checker.code_range(name, f.path, 1, min(f.lines, 30)))
                    break
        pool = _pool(repo)
        wanted = [t for t in _concept_stems(concept or "") if t in pool]
        if not concept:
            wanted += [t for t in _specific(req.keywords or []) if t in pool and t not in wanted]
        for term in wanted:
            site = code_kinds_site(repo, [term], checker)
            if site is not None:
                items.append(site)
            if len([i for i in items if i]) >= _MAX_EVIDENCE * 2:
                break
    return checker.clean([i for i in items if i])[:_MAX_EVIDENCE]
