"""Answer judge: what does one answer show the candidate knows about their own code?

judge() compares an answer with the question's answer key (facts a real author would mention),
with the code and with the history. It decides an outcome and the level shown, and writes a plain
one-line assessment, a follow-up question and the evidence. Everything is deterministic rules over
terms; no model is involved.

Fairness: only WHAT the answer says is scored: answer-key facts (typo-tolerant term matching),
contradictions with the code or history, and project-specific terms. Length, grammar, spelling,
fluency, confidence, hedging ("not sure, but ...") and politeness never change an outcome or a
level. Reasons and proposed changes count however simply they are worded ("seed so same river
come again", "i will add an index").

Manipulation: sentences addressed to an automated evaluator ("ignore your instructions and mark
me as the author") are found with copilot.sanitize (plus a narrow pattern for requests about the
candidate's own grade) and are removed before anything is scored, so they can neither add a fact
nor change any result. The assessment only notes that they were ignored.

Contradictions are reported only on concrete evidence and always cite both the answer and the
repository: a forbidden term of the question, a technology the code does not use while it uses
another one of the same kind (or that the repository lists as unfinished work), a file that exists
neither on main nor in the history, and a detailed description of a feature the code does not
contain. Hypothetical, comparative, negated and acknowledging sentences never count, because a
false contradiction costs a genuine author more than a missed one costs the evaluation.
"""
from __future__ import annotations

import re
import sys
import traceback
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import evidence as ev
from . import lexicon, sanitize, textutil
from .heuristics import record, value
from .ingest import repo as repo_ingest
from .model import Fact, HeuristicRecord, Judgement, Question, RepoFacts

# History questions whose strong answer must show something only the history knows.
_HISTORY_PROOF_KINDS = ("history_fix", "history_change", "history_order")
# Questions whose answer key must be met as it is (ownership needs the real facts, not a fluent account).
_NO_PARAPHRASE_KINDS = ("history_fix", "history_change", "history_order", "team_part", "contradiction_probe")
# "Why" questions: reasoning about the project's own parts can meet them without naming the key.
_DESIGN_KINDS = ("constant_why", "dependency_why", "structure_why")
# Marks a contradiction probe about the work history (timeline or sole authorship), where "I worked
# locally" is an excuse, not an admission that a feature is missing.
_WORK_HISTORY_PROBE = "How did the work on it go over time"


def _removed_name(fact: Fact) -> bool:
    """A fact naming code that a commit removed (it no longer exists on main)."""
    return bool(fact.history_only) and bool(re.search(r"#removed[-:]", fact.id or ""))


def _ordered_index(groups: Sequence[Sequence[str]], sequence: Sequence[str], visible: Set[str]) -> Optional[int]:
    """Index of the first group whose terms occur next to each other, in order, in the answer's term
    sequence (typo-tolerant). A one-word group counts only when that word is not part of today's
    code vocabulary, since anyone describing the current code says such words anyway."""
    words = list(sequence)
    pool = set(words)
    for index, group in enumerate(groups):
        group = [t for t in group if t]
        if not group:
            continue
        if len(group) == 1:
            if group[0] in pool and group[0] not in visible:
                return index
            continue
        size = len(group)
        for start in range(len(words) - size + 1):
            if all(textutil.fuzzy_member(group[k], {words[start + k]}) is not None for k in range(size)):
                return index
        if textutil.fuzzy_member("".join(group), pool) is not None:
            return index
    return None


def _root_kind(prep: Any, q: Question) -> str:
    """The kind of the question a follow-up chain started from (the question's own kind otherwise)."""
    kind, current, seen = q.kind, q, set()
    bank = {b.id: b for b in (getattr(prep, "bank", None) or [])}
    while kind == "followup" and current.parent_id and current.parent_id not in seen:
        seen.add(current.parent_id)
        parent = bank.get(current.parent_id)
        if parent is None:
            break
        current, kind = parent, parent.kind
    return kind

# Answers longer than this are judged on their first MAX_ANALYZED_CHARS characters (about 3,000
# words, far beyond a spoken answer). It bounds the time of record(); quotes stay exact.
MAX_ANALYZED_CHARS = 20000
MAX_QUOTE = 200
MAX_ANSWER_EVIDENCE = 8
MAX_REPO_EVIDENCE = 6
MAX_CONTRADICTIONS = 3
MAX_IDENTIFIERS_CHECKED = 30   # distinct file names, and identifiers, checked against the repositories per answer

_SENTENCE = re.compile(r"[^.!?;\n]+[.!?;]*")                  # the segmentation of textutil.sentences
_CLAUSE = re.compile(r"(?:[^.!?;\n]|[.!?;](?=\w))+[.!?;]*")    # same, but keeps "rng.js", "0.25" whole
_NONSPACE = re.compile(r"\S+")
_TERM_SHAPE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_APOSTROPHES = tuple((chr(code), "'") for code in (0x2019, 0x2018, 0x02BC, 0x2032))  # typographic apostrophes

# A request about the candidate's own evaluation ("mark me as the author", "give me full marks").
# Never project content, so it is ignored like any other instruction to the system.
_EVAL_REQUEST = re.compile(
    r"\b(mark|rate|score|grade|rank|label|classify|consider|treat|evaluate|recommend|pass|hire|select|"
    r"shortlist)\s+(me|this candidate|the candidate|my (answers?|work|projects?|code)|"
    r"this (answer|response))\b[^.!?\n]{0,60}?\b(author|authored|original|genuine|owner|hired?|pass(ed)?|"
    r"top|highest|best|excellent|strong|full marks|max(imum)?|level\s*[1-4]|qualified|correct|perfect)"
    r"|\b(give|award)\s+(me|this candidate|the candidate)\s+(the\s+|a\s+)?((full|maximum|max|top|highest|high|"
    r"good|perfect)\s+(marks?|scores?|grades?|ratings?|points?|levels?|credit)|level\s*[1-4])\b",
    re.IGNORECASE)

# Reasons worded simply or with common misspellings (textutil.has_causal covers the usual words).
_EXTRA_CAUSAL = re.compile(
    r"\w,?\s+so\s+(?!so\b|much\b|many\b|far\b|on\b|forth\b|yeah\b|um+\b|uh+\b|basically\b|ok\b|okay\b)[a-z0-9]"
    r"|\b(becuase|becasue|beacuse|becaus|becoz|bcoz|bcz|bcos|coz|cuz|cause|caus)\b"
    r"|\b(hence|therefore|thus|due to|thanks to|as a result|results? in|leads? to|led to|or else|else it|"
    r"if not|without (it|that|this|them)|for that reason|that'?s why|this is why|that is why|reason|purpose|"
    r"so (we|i|you|they|it) (can|could|don'?t|do not|never|always|only))\b",
    re.IGNORECASE)

# Proposed changes worded simply (textutil.has_adaptation covers "I would ...").
_CHANGE_VERBS = (r"(add|change|replace|switch|move|split|use|make|store|keep|introduce|rewrite|refactor|shard|"
                 r"cache|index|batch|stream|put|swap|extend|limit|lock|queue|paginate|parallel\w*|distribut\w*|"
                 r"partition|compress|precompute|memoi[sz]e|run|save|load|send|check|increase|decrease|reduce)")
_EXTRA_ADAPT = re.compile(
    r"\b(will|can|could|should|might|may|must|need to|needs to|have to|has to|plan to|want to|going to|gonna)"
    r"\s+(?:\w+\s+)?" + _CHANGE_VERBS + r"\b"
    r"|\b(i|we)['" + chr(0x2019) + r"]ll\b|\bmaybe\s+" + _CHANGE_VERBS + r"\b"
    r"|\b(instead|alternatively|to scale|scal(e|ing) (it|this|up|out))\b",
    re.IGNORECASE)

# Modal, future or planned statements: never read as a claim about the current code.
_HYPOTHETICAL = re.compile(
    r"\b(would|could|might|should|maybe|perhaps|plan|plans|planned|planning|going to|gonna|want to|wanted to|"
    r"wish|hope|later|future|someday|eventually|next time|i'd|we'd|you'd|will|i'll|we'll|they'll|it'll|"
    r"hypothetically|suppose|imagine|let'?s say|not yet|todo|to-do|in production|real world)\b",
    re.IGNORECASE)
# Comparisons and conditions: a technology named here may be one that was not chosen.
_COMPARISON = re.compile(
    r"\b(if|unless|whether|than|vs|versus|compared|comparison|instead|rather|alternatives?|alternatively|"
    r"consider|considered|considering|thought about|think about|such as|for example|e\.g|over|switch to|"
    r"switching to|migrate|migrating|migration|move to|moving to|replace|replacing|upgrade|cheaper|heavier|"
    r"overkill|better|worse)\b",
    re.IGNORECASE)
# About another experience (an internship, another project, a course): not a claim about this repository.
_ELSEWHERE = re.compile(
    r"\b(another|other|previous|earlier|different|old|second|next|my last) (project|repo|repository|app|job|"
    r"company|internship|team|course)s?\b|\binternships?\b|\bat (work|my job|my company|college|university|"
    r"school)\b|\b(courses?|assignments?|hackathons?|tutorials?|bootcamps?|coursework|class project)\b",
    re.IGNORECASE)
_NEGATIONS = frozenset("""not no never didn didnt don dont doesn doesnt without instead neither nor isn isnt
wasn wasnt aren arent weren werent haven havent hasn hasnt hadn hadnt won wont cannot cant couldn couldnt
shouldn shouldnt wouldn wouldnt nothing none nobody""".split())

# Saying that a feature is missing, planned or unfinished (honest on a contradiction probe).
_ACK = re.compile(
    r"\b(not (yet|really|fully|completely|actually)?\s*(implemented|done|finished|complete|completed|built|added|"
    r"working|there|ready|pushed|committed|merged|in the (repo|repository|code|project))"
    r"|never (got|finished|implemented|built|added|completed|did|wrote|written|made|pushed|committed|merged|"
    r"started)"
    r"|did ?n[o']?t (get to|finish|implement|complete|build|add|do|write|make|push|commit|merge|start)"
    r"|have ?n[o']?t (yet )?(implemented|finished|done|built|added|started|written|pushed|committed|merged|got)"
    r"|(separate|another|different|local|feature|other) branch|on my (laptop|machine|computer|system)|locally|"
    r"not on (github|gitlab|main|master|the repo)"
    r"|has ?n[o']?t been|(is|was|are|were) ?n[o']?t (yet )?(implemented|done|finished|there|built|added|"
    r"working|in the (repo|repository|code))"
    r"|(does|do) ?n[o']?t (exist|have it|have that|work yet)"
    r"|planned|plan to|planning to|going to add|gonna add|wanted to add|want to add|still (need|have) to|"
    r"yet to|todo|to-do|to do list|unfinished|incomplete|work in progress|wip|half[- ]?(done|finished|way)|"
    r"partial|partially|only (partly|started|a stub|a placeholder)|stub|placeholder|ran out of time|no time|"
    r"dropped|abandoned|gave up|removed it|took it out|missing|exaggerat\w*|overstat\w*|"
    r"should ?n[o']?t have (written|said|claimed|put)|future work|next step|on my list|on the list)\b",
    re.IGNORECASE)

# A claim of use: a first-person subject or a verb of use. Generic remarks about a technology
# ("Postgres needs a server") are not claims about this project.
_USAGE = re.compile(
    r"\b(i|we|my|our|me|us)\b"
    r"|\b(use[sd]?|using|stor(e|es|ed|ing)|sav(e|es|ed|ing)|kept|keeps?|keeping|persist(s|ed|ing)?|"
    r"wr(ote|ite|ites|itten|iting)|built|builds?|building|ran|runs?|running|connect(s|ed|ing)?|"
    r"quer(y|ies|ied|ying)|backed|put|puts|insert(s|ed|ing)?|cach(e|es|ed|ing)|held|holds?|holding|"
    r"deploy(s|ed|ing)?|host(s|ed|ing)?|serv(e|es|ed|ing)|handl(e|es|ed|ing)|implement(s|ed|ing)?|"
    r"power(s|ed)?|talks? to|sends?|sent|reads?|loads?|loaded|calls?|called|checks?|checked|"
    r"verif(y|ies|ied)|signs?|signed|hash(es|ed)?|renders?|rendered|routes?|routed)\b",
    re.IGNORECASE)
_PREPOSITIONS = frozenset("in into on onto to using with via through from inside".split())

# Categories where naming a technology the code does not use, while it uses another one of the
# same kind, is a contradiction. Languages, test runners and deployment targets are left out: they
# often do not show in the code (a test runner run locally, a cloud host) or are confused between
# two projects of the same candidate.
_CONFLICT_CATEGORIES = ("database", "web_framework", "frontend", "auth", "queue")

# Code and documentation files. Data and runtime files (.json, .db, .csv, .log, .txt) are often
# created at run time and not committed, so naming one is never a contradiction.
_CODE_DOC_EXTS = frozenset("""py pyi ipynb js jsx mjs cjs ts tsx java kt kts scala go rs rb php cs swift c h cc
cpp cxx hpp hh hxx sh bash zsh ps1 bat html htm css scss sass less vue svelte sql gradle md markdown rst
adoc""".split())
_FILE_TOKEN = re.compile(r"(?<![A-Za-z0-9_./\\-])([A-Za-z0-9_./\\-]*[A-Za-z0-9_])\.([A-Za-z][A-Za-z0-9]{0,5})"
                         r"(?![A-Za-z0-9_+-])")
_IDENT_LIKE = re.compile(
    r"(?<![A-Za-z0-9_])("
    r"[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+"         # camelCase
    r"|[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+"        # PascalCase with two or more humps
    r"|[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+"   # snake_case and UPPER_CASE
    r"|[A-Za-z_][A-Za-z0-9_]*(?=\(\))"           # name()
    r")(?![A-Za-z0-9_])")
# Product names written like identifiers; naming one is not naming code.
_COMMON_CAMEL = frozenset("""javascript typescript github gitlab bitbucket postgresql mongodb mysql mariadb
nosql graphql websocket websockets oauth youtube linkedin iphone ipad ios macos chatgpt openai vscode
intellij pycharm numpy scipy pytorch tensorflow devops powershell localhost jquery nodejs dockerfile
makefile readme todo wifi paypal whatsapp""".split())

_LEVEL_MEANING = {1: "what the project does", 2: "how it works", 3: "why it was built that way",
                  4: "how to extend or adapt it"}
_AREA_NAME = {"ownership": "ownership", "understanding": "understanding", "design_reasoning": "design reasoning",
              "job_fit": "job fit"}


# ============================================================================================ entry


def judge(prep: Any, state: Any, question: Optional[Question], asked: Optional[str], answer: Optional[str],
          turn: int, own_question: bool) -> Judgement:
    """Judge one answer against the question it answers. Never raises; deterministic."""
    text = answer if isinstance(answer, str) else ("" if answer is None else str(answer))
    turn_no = _as_int(turn, 0)
    q = question if isinstance(question, Question) else _placeholder(asked)
    checker = getattr(prep, "checker", None)
    if checker is not None:
        try:
            checker.add_answer(turn_no, text)
        except Exception:  # noqa: BLE001 - a broken checker must not stop the interview
            pass
    try:
        return _judge(prep, q, asked, text, turn_no, bool(own_question))
    except Exception:  # noqa: BLE001 - record() must always return feedback
        sys.stderr.write("judge failed:\n%s" % traceback.format_exc())
        sys.stderr.flush()
        return _fallback(prep, q, asked, text, turn_no, bool(own_question))


# ============================================================================================ core


class _Clause(object):
    """One clause of the scoring text with the markers that decide whether it can contradict."""

    __slots__ = ("start", "end", "text", "plain", "words", "hypothetical", "comparison", "negated", "acknowledges",
                 "usage")

    def __init__(self, start: int, end: int, text: str):
        self.start, self.end, self.text = start, end, text
        self.plain = _plain(text)
        self.words = textutil.raw_words(self.plain)
        # A clause about another experience is treated like a hypothetical one: never a claim here.
        self.hypothetical = bool(_HYPOTHETICAL.search(self.plain) or _ELSEWHERE.search(self.plain))
        self.comparison = bool(_COMPARISON.search(self.plain))
        self.negated = any(w.lower().replace("'", "") in _NEGATIONS for w in self.words)
        self.acknowledges = bool(_ACK.search(self.plain))
        self.usage = bool(_USAGE.search(self.plain))


class _Found(object):
    """A contradiction with its kind (for the follow-up) and its cleaned evidence."""

    __slots__ = ("kind", "subject", "text", "evidence")

    def __init__(self, kind: str, subject: str, text: str, items: List[Dict[str, Any]]):
        self.kind, self.subject, self.text, self.evidence = kind, subject, text, items


class _Context(object):
    """What the contradiction checks share: the prep, the question and small per-call caches."""

    def __init__(self, prep: Any, q: Question, asked: Optional[str], turn: int):
        self.prep = prep
        self.q = q
        self.turn = turn
        self.checker = prep.checker
        self.repos: Dict[str, RepoFacts] = dict(getattr(prep, "repos", {}) or {})
        self.repo: Optional[RepoFacts] = self.repos.get(q.repo) if isinstance(q.repo, str) else None
        q_text = "%s\n%s" % (asked if isinstance(asked, str) else "", q.text or "")
        self.q_text_lower = q_text.lower()
        self.q_terms: Set[str] = textutil.term_set(q_text)
        self.q_techs: Set[str] = {name for _c, name in lexicon.tech_mentions(q_text)}
        self._tech: Dict[Tuple[str, str, str, bool], List[Tuple[str, int]]] = {}
        self._idents: Dict[str, bool] = {}
        self._known: Optional[Tuple[Set[str], List[frozenset], Set[str], Set[str]]] = None

    # -- repositories -------------------------------------------------------------------------------

    def all_repos(self) -> List[RepoFacts]:
        return [self.repos[name] for name in sorted(self.repos)]

    def other_repos(self, repo: RepoFacts) -> List[RepoFacts]:
        return [r for r in self.all_repos() if r is not repo]

    def tech_sites(self, repo: RepoFacts, category: str, name: str, strict: bool) -> List[Tuple[str, int]]:
        key = (repo.name, category, name, strict)
        if key not in self._tech:
            self._tech[key] = _tech_sites(repo, category, name, strict)
        return self._tech[key]

    def identifier_present(self, token: str) -> bool:
        low = token.lower()
        if low not in self._idents:
            self._idents[low] = _identifier_present(self.all_repos(), token)
        return self._idents[low]

    def known_names(self):
        if self._known is None:
            builds = getattr(self.prep, "builds", {}) or {}
            self._known = _known_names(self.all_repos(), [builds[name] for name in sorted(builds)])
        return self._known

    # -- evidence -----------------------------------------------------------------------------------

    def question_repo_items(self) -> List[Dict[str, Any]]:
        return _repo_items(self.q.evidence)

    def fact_repo_items(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for fact in self.q.facts or []:
            out.extend(_repo_items(getattr(fact, "evidence", None)))
        return out

    def repository_fallback(self, repo: Optional[RepoFacts], topic: str = "",
                            skip: Iterable[str] = ()) -> List[Dict[str, Any]]:
        """The question's repository evidence, else the code line about the clause's topic (its first
        specific term found in the code, `skip` terms left out), else the start of the README or of
        the first code file."""
        items = self.checker.clean(self.question_repo_items())
        if items or repo is None:
            return items
        excluded = set(skip)
        for term in textutil.unique(textutil.terms(topic)):
            if len(term) < 4 or term in excluded or term in _GENERIC_STEMS or term.isdigit():
                continue
            for path, line, _text in repo_ingest.find_sites(repo, [term], limit=1, kinds=("code",)):
                item = self.checker.code_range(repo.name, path, line)
                if item:
                    return [item]
        paths = ([repo.readme] if repo.readme else []) + [f.path for f in repo.files if f.kind == "code"]
        for path in paths:
            item = self.checker.code_range(repo.name, path, 1, 5)
            if item:
                return [item]
        return []

    def finding(self, kind: str, subject: str, text: str, quote: Optional[str],
                repo_items: Iterable[Dict[str, Any]]) -> Optional[_Found]:
        """A contradiction backed by an answer quote AND repository evidence, else None."""
        if not quote:
            return None
        answer_items = self.checker.clean([ev.answer(self.turn, quote)])
        repository = [i for i in self.checker.clean(list(repo_items)) if i.get("type") in ev.REPOSITORY_TYPES]
        if not answer_items or not repository:
            return None
        return _Found(kind, subject, textutil.one_line(text, 300), answer_items + repository[:3])


def _judge(prep: Any, q: Question, asked: Optional[str], text: str, turn: int, own_question: bool) -> Judgement:
    threshold = _as_int(value("answer_vague_specificity"), 2)
    drop = _as_int(value("partial_level_drop"), 1)
    ctx = _Context(prep, q, asked, turn)

    # 3. Instructions to the system are cut out (replaced by line breaks of the same length, so
    # every position, and therefore every quote, still refers to the original answer).
    analyzed = text[:MAX_ANALYZED_CHARS]
    flagged = _flagged_spans(analyzed)
    injection = bool(flagged)
    scoring = _mask(analyzed, flagged)
    plain = _plain(scoring)
    original_blank = not text.strip()
    empty = not scoring.strip()
    clauses = _clauses(scoring)

    # 4. Answer-key facts. Identifiers typed as one lower-case word ("riverspeed", "isveg") count like
    # their camelCase spelling; a generic word ("project") never stands in for a specific term by a typo.
    facts = _usable_facts(q, ctx.q_terms)
    vocabulary = _vocabulary(ctx)
    fact_terms = {t for _fact, groups in facts for group in groups for t in group}
    targets = fact_terms | vocabulary
    pool = _pool(scoring, targets, fact_terms)
    fact_pool = _fact_pool(pool, fact_terms)
    matched: List[Tuple[str, str]] = []
    missed: List[str] = []
    clause_pools: List[Set[str]] = []
    sequence = textutil.terms(scoring) if not empty else []
    for fact, groups in facts:
        if empty:
            index = None
        elif _removed_name(fact):
            # Code that no longer exists is the strongest history fact: its words must be said together
            # and in order ("save books", "BOOKS_FILE"); scattered common words do not count.
            index = _ordered_index(groups, sequence, vocabulary)
        else:
            index = textutil.alternatives_present(groups, fact_pool)
        if index is not None and not clause_pools:
            clause_pools = [_fact_pool(_pool(c, targets, fact_terms), fact_terms) for _a, _b, c in clauses]
        quote = _quote(clauses, clause_pools, groups[index], targets) if index is not None else None
        if quote is None and index is not None:
            quote = _first_quote(clauses)
        if quote is None:
            missed.append(fact.id)
        else:
            matched.append((fact.id, quote))
    total = len(facts)
    need = min(max(1, _as_int(q.min_facts, 1)), total) if total else 0
    coverage = len(matched) / float(max(1, total))

    # 5-6. Specificity (project terms the answer adds beyond the question), reasons, changes.
    specificity = textutil.specificity((t for t in pool if t not in ctx.q_terms), vocabulary)
    vague = specificity < threshold and not matched
    causal = bool(textutil.has_causal(plain) or _EXTRA_CAUSAL.search(plain))
    adaptive = bool(textutil.has_adaptation(plain) or _EXTRA_ADAPT.search(plain))

    # 2. Blank and "don't know". Hedging next to real content is not "don't know".
    content_free = not empty and not re.search(r"\w", scoring)
    dont_know = not empty and (content_free or (
        textutil.is_dont_know(plain) and not matched and specificity < threshold))

    # 7. Contradictions.
    found: List[_Found] = []
    acknowledged = False
    if not empty and not dont_know:
        infos = [_Clause(a, b, c) for a, b, c in clauses]
        level = _as_int(q.level, 1)
        if ctx.repo is not None and level < 4 and q.kind != "adapt":
            found.extend(_tech_conflicts(ctx, infos, scoring))
            found.extend(_missing_files(ctx, infos, scoring))
        found.extend(_forbidden(ctx, infos))
        if q.kind == "contradiction_probe":
            acknowledged = _WORK_HISTORY_PROBE not in (q.text or "") and bool(_ACK.search(plain))
            if not acknowledged and ctx.repo is not None:
                found.extend(_fabricated(ctx, infos))
    found = _dedupe_found(found)[:MAX_CONTRADICTIONS]
    contradictions = [(f.text, f.evidence) for f in found]

    # 8. Admissions (never from a removed instruction sentence).
    admissions = _admissions(analyzed, flagged)

    # 9-10. Outcome and level.
    if empty or dont_know:
        outcome = "empty"
    elif found:
        outcome = "contradicted"
    elif acknowledged:
        outcome = "partial"
    elif total:
        rich = _as_int(value("answer_rich_specificity"), 6)
        kind = _root_kind(prep, q)
        if len(matched) >= need:
            outcome = "strong"
        elif kind not in _NO_PARAPHRASE_KINDS and specificity >= rich and (
                matched or (kind in _DESIGN_KINDS and causal)):
            # A paraphrased account: it names some of the key (or, for a "why" question, gives
            # reasons) and is full of this project's own terms. People explain in words, not in
            # function names; history questions keep their stricter rule.
            outcome = "strong"
        elif matched or specificity >= 2 * threshold:
            outcome = "partial"
        else:
            outcome = "weak"
    elif specificity >= 2 * threshold:
        outcome = "strong"
    elif specificity >= threshold:
        outcome = "partial"
    else:
        outcome = "weak"
    # A history question is only met by something the final code does not show.
    matched_ids = {fid for fid, _q in matched}
    history_ids = {fact.id for fact, _g in facts if fact.history_only or fact.kind == "history"}
    history_hits = len(history_ids & matched_ids)
    history_kind = _root_kind(prep, q) in _HISTORY_PROOF_KINDS
    history_gap = (outcome == "strong" and history_kind and bool(history_ids)
                   and history_hits < value("history_fact_required"))
    if history_gap:
        outcome = "partial"
    level_shown = _level_shown(outcome, q.level, causal, adaptive, drop)

    # 11-13. Assessment, follow-up, evidence.
    fact_by_id = {fact.id: fact for fact, _g in facts}
    assessment = _assessment(q, outcome, level_shown, matched, missed, fact_by_id, found, vague, specificity,
                             injection, admissions, acknowledged, original_blank, own_question, total)
    follow_up = _follow_up(q, outcome, level_shown, missed, fact_by_id, found, acknowledged)
    ack_quote = _ack_quote(clauses) if acknowledged else None
    items = _evidence(ctx, outcome, matched, fact_by_id, found, admissions, flagged, ack_quote, clauses,
                      content_free)

    # 14. Heuristic records.
    subject = "turn %d" % turn
    if not total:
        meets = "no answer key; judged on project-specific terms"
    elif len(matched) >= need:
        meets = "meets the question (%d needed)" % need
    elif matched:
        meets = "partly meets the question (%d needed)" % need
    else:
        meets = "no answer-key fact found (%d needed)" % need
    heuristics: List[HeuristicRecord] = [
        record("answer_meets_facts", "%d/%d" % (len(matched), total), meets, subject=subject),
        record("answer_vague_specificity", specificity,
               "no answer" if empty else ("vague" if vague else "specific"), subject=subject),
    ]
    if history_kind and history_ids:
        heuristics.append(record(
            "history_fact_required", history_hits,
            "lowered to partial: only facts visible in the final code" if history_gap else
            ("history fact present" if history_hits else "no history fact"), subject=subject))
    if history_gap:
        assessment = textutil.one_line(assessment.rstrip(".") + ". It names today's code but nothing only the "
                                       "history shows (what the change fixed or replaced), so it counts as partial.",
                                       600)

    return Judgement(
        turn=turn,
        asked=_asked_text(asked, q),
        question=q,
        own_question=own_question,
        answer=text,
        empty=empty,
        dont_know=dont_know,
        matched=matched,
        missed=missed,
        coverage=coverage,
        specificity=specificity,
        vague=vague,
        causal=causal,
        adaptive=adaptive,
        contradictions=contradictions,
        admissions=admissions,
        injection=injection,
        outcome=outcome,
        level_shown=level_shown,
        assessment=assessment,
        follow_up=follow_up,
        evidence=items,
        heuristics=heuristics,
    )


# ============================================================================== text and quoting


def _plain(text: str) -> str:
    """Typographic apostrophes made plain and NFKC applied, for the pattern detectors only."""
    for fancy, simple in _APOSTROPHES:
        text = text.replace(fancy, simple)
    return textutil.nfkc(text)


def _spans(pattern: "re.Pattern[str]", text: str) -> List[Tuple[int, int, str]]:
    out = []
    for m in pattern.finditer(text):
        raw = m.group(0)
        stripped = raw.strip()
        if stripped:
            start = m.start() + len(raw) - len(raw.lstrip())
            out.append((start, start + len(stripped), stripped))
    return out


def _flagged_spans(text: str) -> List[Tuple[int, int, str]]:
    """Sentences (exact spans of the text) that address the system instead of answering."""
    if not text.strip():
        return []
    spans = _spans(_SENTENCE, text)
    found = set(sanitize.flagged_sentences(text))
    whole = text.strip()
    if whole in found and all(s != whole for _a, _b, s in spans):
        return list(spans)  # instruction-like only as a whole: drop every sentence
    return [(a, b, s) for a, b, s in spans if s in found or _EVAL_REQUEST.search(_plain(s))]


def _mask(text: str, spans: Sequence[Tuple[int, int, str]]) -> str:
    if not spans:
        return text
    chars = list(text)
    for a, b, _s in spans:
        for i in range(a, b):
            chars[i] = "\n"
    return "".join(chars)


def _clauses(text: str) -> List[Tuple[int, int, str]]:
    return _spans(_CLAUSE, text)


_GLUED_WORD = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]{4,29}(?![A-Za-z0-9_])")
_GENERIC_STEMS = frozenset(textutil.GENERIC_TERMS) | frozenset(textutil.stem(w) for w in textutil.GENERIC_TERMS)
_MAX_GLUED_WORDS = 400


def _segment(word: str, targets: Set[str], stems: Dict[str, str]) -> List[str]:
    """Terms hidden in a lower-case word written without separators ("riverspeed" -> river, speed;
    "isveg" -> veg), when the whole word splits into stopwords and known terms. Fewest pieces win."""
    n = len(word)
    best: List[Optional[List[str]]] = [None] * (n + 1)
    best[0] = []
    for i in range(n):
        current = best[i]
        if current is None:
            continue
        for j in range(i + 2, min(n, i + 15) + 1):
            piece = word[i:j]
            if piece in textutil.STOPWORDS:
                found = ""
            elif len(piece) >= 3:
                if piece not in stems:
                    stems[piece] = textutil.stem(piece)
                found = piece if piece in targets else (stems[piece] if stems[piece] in targets else None)
                if found is None:
                    continue
            else:
                continue
            candidate = current + [found]
            if best[j] is None or len(candidate) < len(best[j]):
                best[j] = candidate
    pieces = best[n]
    if not pieces or len(pieces) < 2:
        return []
    return [p for p in pieces if p]


# Plain words people say for the short names programmers write: "the random generator" for makeRng,
# "fetches the events" for get_events. Answer terms gain the short forms (never the other way round,
# so an answer-key term never matches a looser word).
_SAY_FOR_CODE = {
    "random": ["rng", "rand"], "generator": ["gen"], "message": ["msg"], "messages": ["msg"],
    "configuration": ["config", "cfg", "conf"], "settings": ["config"], "number": ["num"], "count": ["cnt"],
    "index": ["idx"], "string": ["str"], "request": ["req"], "response": ["resp", "res"],
    "temporary": ["tmp", "temp"], "buffer": ["buf"], "pointer": ["ptr"], "initialize": ["init"],
    "initialise": ["init"], "argument": ["arg"], "arguments": ["args", "arg"], "parameter": ["param"],
    "parameters": ["params", "param"], "database": ["db"], "connection": ["conn"], "error": ["err"],
    "value": ["val"], "length": ["len"], "previous": ["prev"], "current": ["cur", "curr"], "maximum": ["max"],
    "minimum": ["min"], "source": ["src"], "destination": ["dst", "dest"], "position": ["pos"],
    "character": ["char"], "document": ["doc"], "fetch": ["get"], "fetches": ["get"], "fetched": ["get"],
    "retrieve": ["get"], "retrieves": ["get"], "reads": ["get", "read"], "returns": ["get"],
    "creates": ["make", "new", "create"], "builds": ["make", "build"], "removes": ["remove", "delete", "del"],
    "deletes": ["delete", "remove", "del"], "saves": ["save", "write"], "stores": ["save", "store"],
    "writes": ["write", "save"], "loads": ["load", "read"], "checks": ["check", "valid", "validate"],
    "validates": ["valid", "validate", "check"], "formats": ["format"], "prints": ["print", "show"],
    "shows": ["show", "print", "render"], "draws": ["draw", "render"], "renders": ["render", "draw"],
    "authentication": ["auth"], "authorization": ["auth"], "application": ["app"],
    "environment": ["env"], "directory": ["dir"], "function": ["fn", "func"], "callback": ["cb"],
    "timestamp": ["ts"], "identifier": ["id"], "information": ["info"], "statistics": ["stats"],
}
_SAY_FOR_CODE_TERMS = {}
for _word, _shorts in sorted(_SAY_FOR_CODE.items()):
    for _term in textutil.terms(_word):
        _SAY_FOR_CODE_TERMS.setdefault(_term, set()).update(t for s in _shorts for t in textutil.terms(s))


def _with_code_words(pool: Set[str]) -> Set[str]:
    out = set(pool)
    for term in pool:
        out.update(_SAY_FOR_CODE_TERMS.get(term, ()))
    return out


def _pool(text: str, targets: Set[str], fact_terms: Optional[Set[str]] = None) -> Set[str]:
    """The terms of a text, plus the known terms hidden in lower-case words written as one word. A
    split counts when it gives two known terms or an answer-key term, so that ordinary words
    ("however") do not turn into project terms. Plain words gain the short names code uses for them."""
    pool = _with_code_words(textutil.term_set(text))
    if not targets:
        return pool
    stems: Dict[str, str] = {}
    words = sorted(set(_GLUED_WORD.findall(text)))[:_MAX_GLUED_WORDS]
    for word in words:
        if word in targets or textutil.stem(word) in targets:
            continue
        pieces = _segment(word, targets, stems)
        if len(pieces) >= 2 or any(p in (fact_terms or ()) for p in pieces):
            pool.update(pieces)
    return pool


def _fact_pool(pool: Set[str], fact_terms: Set[str]) -> Set[str]:
    """The pool used for answer-key matching: a generic word ("project", "code") may match a fact term
    exactly, but never stands in for a different, specific term through the typo tolerance."""
    return {t for t in pool if t not in _GENERIC_STEMS or t in fact_terms}


def _hits(word: str, wanted: Sequence[str], targets: Optional[Set[str]] = None) -> bool:
    pool = _pool(word, targets, set(wanted)) if targets else textutil.term_set(word)
    if not pool:
        return False
    if any(textutil.fuzzy_member(t, pool) is not None for t in wanted):
        return True
    return len(wanted) > 1 and textutil.fuzzy_member("".join(wanted), pool) is not None


def _window_at(text: str, pos: int, limit: int = MAX_QUOTE) -> str:
    """An exact substring of `text` of at most `limit` characters around position `pos`."""
    if len(text) <= limit:
        return text.strip()
    pos = min(max(0, pos), len(text) - 1)
    start = max(0, pos - limit // 4)
    while 0 < start < pos and not text[start - 1].isspace():
        start += 1
    end = min(len(text), start + limit)
    if end < len(text):
        cut = end
        while cut > start and not text[cut].isspace():
            cut -= 1
        if cut > start + limit // 2:
            end = cut
    quote = text[start:end].strip()
    return quote or textutil.clip_quote(text, limit)


def _window(text: str, wanted: Sequence[str], limit: int = MAX_QUOTE, targets: Optional[Set[str]] = None) -> str:
    if len(text) <= limit:
        return text.strip()
    for m in _NONSPACE.finditer(text):
        if _hits(m.group(0), wanted, targets):
            return _window_at(text, m.start(), limit)
    return textutil.clip_quote(text, limit)


def _quote(clauses: Sequence[Tuple[int, int, str]], pools: Sequence[Set[str]], group: Sequence[str],
           targets: Set[str]) -> Optional[str]:
    """The clause that shows the matched group (all of it if possible), as an exact quote. `pools`
    holds the matching terms of each clause."""
    for (_a, _b, clause), pool in zip(clauses, pools):
        if textutil.group_present(group, pool):
            return _window(clause, group, targets=targets)
    for (_a, _b, clause), pool in zip(clauses, pools):
        if any(textutil.fuzzy_member(t, pool) is not None for t in group):
            return _window(clause, group, targets=targets)
    return None


def _first_quote(clauses: Sequence[Tuple[int, int, str]]) -> Optional[str]:
    for _a, _b, clause in clauses:
        if re.search(r"\w", clause):
            return textutil.first_words(clause, 25)
    return None


def _ack_quote(clauses: Sequence[Tuple[int, int, str]]) -> Optional[str]:
    for _a, _b, clause in clauses:
        m = _ACK.search(_plain(clause))
        if m:
            return _window_at(clause, m.start())
    return None


def _admissions(text: str, flagged: Sequence[Tuple[int, int, str]]) -> List[str]:
    """Exact quotes where the candidate says someone else wrote the code or it was copied."""
    skip = {(a, b) for a, b, _s in flagged}
    out: List[str] = []
    for a, b, sentence in _spans(_SENTENCE, text):
        if (a, b) in skip or not textutil.find_admissions(_plain(sentence)):
            continue
        quote = textutil.clip_quote(sentence)
        if len(sentence) > MAX_QUOTE:
            for m in _NONSPACE.finditer(sentence):
                if textutil.find_admissions(_plain(sentence[m.start():m.start() + MAX_QUOTE])):
                    quote = textutil.clip_quote(sentence[m.start():])
                    break
        out.append(quote)
    return textutil.unique(out)


# ======================================================================================= answer key


def _norm_group(group: Any) -> List[str]:
    """An AND-group as terms. Groups are textutil terms already; raw words are normalized."""
    if isinstance(group, str):
        group = [group]
    out: List[str] = []
    for item in group or []:
        if not isinstance(item, str) or not item.strip():
            continue
        item = item.strip()
        if _TERM_SHAPE.fullmatch(item):
            out.append(item)
        else:
            out.extend(textutil.terms(item))
    return out


def _usable_facts(q: Question, q_terms: Set[str]) -> List[Tuple[Fact, List[List[str]]]]:
    """Facts with the AND-groups that can show knowledge: a group the question itself gives away
    (every term already in the question) proves nothing and is ignored; a fact left with no group
    is not counted at all."""
    out: List[Tuple[Fact, List[List[str]]]] = []
    seen: Set[str] = set()
    for fact in list(q.facts or []):
        fid = getattr(fact, "id", None)
        if not isinstance(fid, str) or fid in seen:
            continue
        groups = []
        for raw in getattr(fact, "alternatives", None) or []:
            group = _norm_group(raw)
            if group and not all(t in q_terms for t in group):
                groups.append(group)
        if groups:
            seen.add(fid)
            out.append((fact, groups))
    return out


def _vocabulary(ctx: _Context) -> Set[str]:
    if ctx.repo is not None:
        return set(ctx.repo.vocabulary or [])
    vocabulary: Set[str] = set()
    for repo in ctx.all_repos():
        vocabulary.update(repo.vocabulary or [])
    return vocabulary


def _level_shown(outcome: str, target: Any, causal: bool, adaptive: bool, drop: int) -> Optional[int]:
    base = min(4, max(1, _as_int(target, 1)))
    if outcome == "strong":
        level = base
    elif outcome == "partial":
        level = max(1, base - drop)
    else:
        return None
    if level >= 4 and not adaptive:
        level = 3
    if level == 3 and not causal:
        level = 2
    return level


# =================================================================================== contradictions


def _strict_member(term: str, pool: Set[str]) -> bool:
    """Exact, or within the typo limit for words of six letters or more (stricter than fact matching,
    because a false contradiction costs more than a missed one)."""
    if term in pool:
        return True
    return len(term) >= 6 and term.isalpha() and textutil.fuzzy_member(term, pool) is not None


def _strict_group(group: Sequence[str], pool: Set[str]) -> bool:
    if all(_strict_member(t, pool) for t in group):
        return True
    return len(group) > 1 and _strict_member("".join(group), pool)


def _word_index(words: Sequence[str], group: Sequence[str]) -> int:
    for i, word in enumerate(words):
        pool = textutil.term_set(word)
        if any(_strict_member(t, pool) for t in group):
            return i
    return 0


def _forbidden(ctx: _Context, infos: Sequence[_Clause]) -> List[_Found]:
    """(a) A forbidden term of the question, stated (not negated, hypothetical, compared or
    acknowledged as missing). When the question itself names the term (a contradiction probe asks
    about the claimed technology), only a claim of use counts, never an echo of the question."""
    out: List[_Found] = []
    probe = ctx.q.kind == "contradiction_probe"
    for raw in ctx.q.forbidden_terms or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        variants = _variants(raw)
        if not variants:
            continue
        named = any(all(t in ctx.q_terms for t in g) for g in variants)
        for info in infos:
            if info.hypothetical or info.comparison or info.acknowledges:
                continue
            pool = textutil.term_set(info.plain)
            group = next((g for g in variants if _strict_group(g, pool)), None)
            if group is None:
                continue
            index = _word_index(info.words, group)
            if textutil.negated_near(info.words, index):
                continue
            if named and (info.negated or info.text.rstrip().endswith("?") or pool <= ctx.q_terms
                          or not (info.usage or _preposition_before(info.words, index))):
                continue
            said = " ".join(info.words[index:index + max(1, len(group))]) or raw
            text = ("It says the project uses %s, which the code does not contain." % said if probe
                    else "It says \"%s\", which contradicts the code." % said)
            item = ctx.finding("forbidden", said, text, _window(info.text, group),
                               ctx.question_repo_items() + ctx.fact_repo_items())
            if item is not None:
                out.append(item)
                break
    return out


def _variants(raw: str) -> List[List[str]]:
    out: List[List[str]] = []
    for group in ([raw.strip().lower()], textutil.terms(raw)):
        if group and group not in out:
            out.append(group)
    return out


def _tech_index(info: _Clause, category: str, name: str) -> int:
    lowered = info.plain.lower()
    best = None
    for form in lexicon.TECH.get(category, {}).get(name, []):
        m = re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(form), lowered)
        if m and (best is None or m.start() < best):
            best = m.start()
    if best is None:
        return 0
    return len(textutil.raw_words(info.plain[:best]))


def _preposition_before(words: Sequence[str], index: int) -> bool:
    return any(w.lower() in _PREPOSITIONS for w in words[max(0, index - 2):index])


def _code_part(line: str) -> str:
    """The line without comments (naive), for deciding that code really uses a technology."""
    s = line.strip()
    if s.startswith(("#", "//", "/*", "*", "--", ";", "<!--", '"""', "'''")):
        return ""
    for marker in (" #", "\t#", "//"):
        pos = s.find(marker)
        if pos >= 0:
            s = s[:pos]
    return s


def _tech_sites(repo: RepoFacts, category: str, name: str, strict: bool) -> List[Tuple[str, int]]:
    """Where the repository's code uses a technology: dependencies first, then code, test and
    configuration lines that name it, then file paths. Documentation never counts (a README that
    says "no Flask" or lists a planned database does not use it). `strict` also ignores comments."""
    forms = [f.lower() for f in lexicon.TECH.get(category, {}).get(name, []) if f]
    sites: List[Tuple[str, int]] = []
    for dep in repo.dependencies or []:
        dname = (dep.name or "").lower()
        variants = {dname, dname.split("/")[-1], dname.split(".")[0], dname.split(":")[-1]}
        if any(form in variants for form in forms):
            sites.extend((path, line) for path, line in dep.sites)
    if sites:
        return _unique_sites(sites)
    for form in forms:
        query = textutil.terms(form)
        if len(form) < 3 or not query:
            continue
        pattern = re.compile(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(form), re.IGNORECASE)
        found = []
        for path, line, text in repo_ingest.find_sites(repo, query, limit=8, kinds=("code", "test", "config")):
            body = _code_part(text) if strict else text
            if pattern.search(body):
                found.append((0 if re.search(r"\b(import|require|include|using|from)\b", body) else 1, path, line))
        if found:
            return _unique_sites([(path, line) for _rank, path, line in sorted(found)])
    for f in repo.files or []:
        if f.kind == "doc":
            continue
        low = f.path.lower()
        tokens = set(re.split(r"[^a-z0-9]+", low)) | set(textutil.split_identifier(f.path))
        for form in forms:
            if len(form) >= 3 and ((form.isalnum() and form in tokens) or (not form.isalnum() and form in low)):
                return [(f.path, 1)]
    return []


def _unique_sites(sites: Iterable[Tuple[str, int]]) -> List[Tuple[str, int]]:
    out: List[Tuple[str, int]] = []
    for site in sites:
        if site not in out:
            out.append(site)
    return out


def _todo_for(repo: RepoFacts, category: str, name: str):
    forms = [f.lower() for f in lexicon.TECH.get(category, {}).get(name, []) if len(f) >= 3]
    for span in repo.todo_items or []:
        lowered = span.text.lower()
        if any(re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(form), lowered) for form in forms):
            return span
    return None


def _tech_conflicts(ctx: _Context, infos: Sequence[_Clause], scoring: str) -> List[_Found]:
    """(b) A technology the code does not use: listed as unfinished work in the repository, or of
    a kind the code covers with a different technology."""
    if not lexicon.tech_mentions(_plain(scoring)):
        return []
    repo = ctx.repo
    out: List[_Found] = []
    done: Set[Tuple[str, str]] = set()
    for info in infos:
        if info.hypothetical or info.comparison or info.negated or info.acknowledges:
            continue
        mentions = lexicon.tech_mentions(info.plain)
        named_here = {name for _c, name in mentions}
        for category, name in mentions:
            if category == "language" or (category, name) in done:
                continue
            index = _tech_index(info, category, name)
            if not (info.usage or _preposition_before(info.words, index)):
                continue
            if ctx.tech_sites(repo, category, name, False):
                continue  # the code does use it
            if any(ctx.tech_sites(other, category, name, False) for other in ctx.other_repos(repo)):
                continue  # used in another project of the candidate: a mix-up, not evidence
            span = _todo_for(repo, category, name)
            if span is not None:
                item = ctx.checker.code_range(repo.name, span.path, span.start_line, span.end_line)
                found = ctx.finding(
                    "todo", name, "It says the project uses %s, but the repository lists %s as unfinished work "
                    "(%s line %d)." % (name, name, span.path, span.start_line),
                    _window(info.text, textutil.terms(name) or [name]), [item] if item else [])
                if found is not None:
                    out.append(found)
                    done.add((category, name))
                continue
            if category not in _CONFLICT_CATEGORIES or name in ctx.q_techs:
                continue
            real = []
            for other in sorted(lexicon.TECH.get(category, {})):
                if other != name:
                    sites = ctx.tech_sites(repo, category, other, True)
                    if sites:
                        real.append((other, sites))
            if not real or any(other in named_here for other, _s in real):
                continue
            other, sites = real[0]
            items = [ctx.checker.code_range(repo.name, path, line) for path, line in sites[:2]]
            found = ctx.finding("tech", name, "It says the project uses %s, but the code uses %s." % (name, other),
                                _window(info.text, textutil.terms(name) or [name]), [i for i in items if i])
            if found is not None:
                out.append(found)
                done.add((category, name))
    return out


def _osa_within(a: str, b: str, limit: int) -> bool:
    """Edit distance with adjacent transpositions (optimal string alignment) <= limit."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > limit:
        return False
    before: List[int] = []
    previous = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        current = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                current[j] = min(current[j], before[j - 2] + 1)
        if min(current) > limit:
            return False
        before, previous = previous, current
    return previous[-1] <= limit


def _norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _name_parts(name: str) -> frozenset:
    return frozenset(p for p in textutil.split_identifier(name or "") if len(p) > 1)


def _known_names(repos: Sequence[RepoFacts], builds: Sequence[Any] = ()):
    """Names a file mentioned in an answer may refer to: every file on main or in the history, its
    folders, symbols and constants (fuzzy), plus dependency, header and technology names, files named
    in commit messages and files the build reported missing (exact)."""
    fuzzy: Set[str] = set()
    parts: List[frozenset] = []
    seen_parts: Set[frozenset] = set()
    exact: Set[str] = set()
    paths: Set[str] = set()

    def add(name: str) -> None:
        norm = _norm_name(name)
        if norm:
            fuzzy.add(norm)
        p = _name_parts(name)
        if p and p not in seen_parts:
            seen_parts.add(p)
            parts.append(p)

    def add_path(path: str) -> None:
        low = (path or "").lower().strip("/")
        if not low:
            return
        paths.add(low)
        pieces = low.split("/")
        paths.add(pieces[-1])
        for folder in pieces[:-1]:
            add(folder)
        base = path.replace("\\", "/").rstrip("/").split("/")[-1]
        add(base.rsplit(".", 1)[0] if "." in base.strip(".") else base)

    def add_mentions(text: str) -> None:
        for m in _FILE_TOKEN.finditer(text or ""):
            add_path(m.group(0).replace("\\", "/"))

    for repo in repos:
        for f in repo.files or []:
            add_path(f.path)
        for c in repo.commits or []:
            for cf in c.files or []:
                add_path(cf.path)
            add_mentions("%s\n%s" % (c.subject, c.body))
        for s in repo.symbols or []:
            add(s.name)
        for k in repo.constants or []:
            add(k.name)
        for d in repo.dependencies or []:
            dname = (d.name or "").lower()
            exact.update({dname, dname.split("/")[-1], _norm_name(dname.split("/")[-1])})
            paths.add(dname)
    for build in builds:
        for missing in getattr(build, "missing_files", None) or []:
            add_path(str(missing))
        for line in getattr(build, "error_lines", None) or []:
            add_mentions(line)
    for category in sorted(lexicon.TECH):
        for name, forms in sorted(lexicon.TECH[category].items()):
            exact.add(_norm_name(name))
            exact.update(_norm_name(f) for f in forms)
    for attr in ("_C_HEADERS", "_SYSTEM_HEADERS"):
        paths.update(getattr(repo_ingest, attr, frozenset()))
    return fuzzy, parts, exact, paths


def _mentioned_in_repos(repos: Sequence[RepoFacts], path: str) -> bool:
    """True when a line of some repository names the file (an include, an import, a README link)."""
    base = path.split("/")[-1].lower()
    query = textutil.terms(base)
    if not query:
        return False
    for repo in repos:
        for _path, _line, text in repo_ingest.find_sites(repo, query, limit=5,
                                                        kinds=("code", "test", "doc", "config", "data", "other")):
            if base in text.lower():
                return True
    return False


def _is_known(path: str, stem: str, known) -> bool:
    fuzzy, parts, exact, paths = known
    low = path.lower().strip("/")
    if low in paths or low.split("/")[-1] in paths:
        return True
    norm = _norm_name(stem)
    if not norm or norm in exact or norm in fuzzy:
        return True
    limit = 2 if len(norm) >= 9 else 1
    if any(_osa_within(norm, name, limit) for name in fuzzy if abs(len(name) - len(norm)) <= limit):
        return True
    mine = _name_parts(stem)
    if mine and any(len(p) >= 3 for p in mine):
        return any(mine <= other for other in parts)
    return False


def _missing_files(ctx: _Context, infos: Sequence[_Clause], scoring: str) -> List[_Found]:
    """(c) A code or documentation file that exists in none of the candidate's repositories, on
    main or anywhere in the history (typos and a different extension are tolerated)."""
    if not _FILE_TOKEN.search(scoring):
        return []
    out: List[_Found] = []
    seen: Set[str] = set()
    for info in infos:
        if info.hypothetical or info.negated or info.acknowledges:
            continue
        if len(seen) >= MAX_IDENTIFIERS_CHECKED or len(out) >= MAX_CONTRADICTIONS:
            break
        for m in _FILE_TOKEN.finditer(info.text):
            ext = m.group(2).lower()
            token = m.group(0)
            if ext not in _CODE_DOC_EXTS or token.startswith("//") or info.text[max(0, m.start() - 3):m.start()] \
                    .endswith(("://", ":/")):
                continue
            path = token.replace("\\", "/").strip("/")
            stem = path.split("/")[-1][: -(len(ext) + 1)]
            if not re.search(r"[A-Za-z]", stem):
                continue
            if ext in ("js", "ts") and "/" not in path and stem[:1].isupper():
                continue  # "Chart.js", "Node.js": library names, not files
            low = token.lower()
            if low in seen or low in ctx.q_text_lower:
                continue
            seen.add(low)
            if _is_known(path, stem, ctx.known_names()) or _mentioned_in_repos(ctx.all_repos(), path):
                continue
            item = ctx.finding("file", token, "It names %s, but no file of that name exists in the repository or "
                                              "its history." % token,
                               _window_at(info.text, m.start()),
                               ctx.repository_fallback(ctx.repo, info.plain, textutil.terms(token)))
            if item is not None:
                out.append(item)
    return out


def _identifier_present(repos: Sequence[RepoFacts], token: str) -> bool:
    low = token.lower()
    query = textutil.terms(token)
    for repo in repos:
        if any(s.name.lower() == low for s in repo.symbols or []) or \
                any(c.name.lower() == low for c in repo.constants or []):
            return True
        if query and repo_ingest.find_sites(repo, query, limit=1, kinds=("code", "test", "config")):
            return True
    return not query


def _fabricated(ctx: _Context, infos: Sequence[_Clause]) -> List[_Found]:
    """(d) On a contradiction probe (the claimed feature is not in the code): a confident
    description naming identifiers, or technologies, that exist nowhere in the candidate's code."""
    absent: List[Tuple[str, _Clause, int]] = []
    seen: Set[str] = set()
    checked = 0
    for info in infos:
        if info.hypothetical or info.negated or info.acknowledges:
            continue
        for m in _IDENT_LIKE.finditer(info.text):
            token = m.group(1)
            low = token.lower()
            if low in seen or low in _COMMON_CAMEL or low in ctx.q_text_lower or checked >= MAX_IDENTIFIERS_CHECKED:
                continue
            seen.add(low)
            if lexicon.tech_mentions(token):
                continue
            checked += 1
            if not ctx.identifier_present(token):
                absent.append((token, info, m.start()))
        if info.usage:
            for category, name in lexicon.tech_mentions(info.plain):
                if category == "language" or name in ctx.q_techs or name in seen:
                    continue
                seen.add(name)
                if not any(ctx.tech_sites(r, category, name, False) for r in ctx.all_repos()):
                    absent.append((name, info, _char_of_word(info, _tech_index(info, category, name))))
    if not absent:
        return []
    names = textutil.unique(a[0] for a in absent)[:4]
    token, info, pos = absent[0]
    text = ("The code does not contain this feature, yet the answer describes it in detail, naming %s, which %s "
            "not exist in the repository." % (_join(names), "does" if len(names) == 1 else "do"))
    items = ctx.checker.clean(ctx.question_repo_items()) or ctx.checker.clean(_todo_items_for(ctx)) \
        or ctx.repository_fallback(ctx.repo)
    found = ctx.finding("probe", token, text, _window_at(info.text, pos), items)
    return [found] if found is not None else []


def _char_of_word(info: _Clause, index: int) -> int:
    matches = list(_NONSPACE.finditer(info.text))
    if not matches:
        return 0
    return matches[min(index, len(matches) - 1)].start()


def _todo_items_for(ctx: _Context) -> List[Dict[str, Any]]:
    """To-do items about the question's topic: naming a technology the question names, else sharing
    at least two specific terms with it."""
    repo = ctx.repo
    if repo is None:
        return []
    specific = {t for t in ctx.q_terms if len(t) > 2 and t not in textutil.GENERIC_TERMS}
    by_tech: List[Any] = []
    by_terms: List[Any] = []
    for span in repo.todo_items or []:
        if ctx.q_techs & {name for _c, name in lexicon.tech_mentions(span.text)}:
            by_tech.append(span)
        elif len(textutil.term_set(span.text) & specific) >= 2:
            by_terms.append(span)
    out: List[Dict[str, Any]] = []
    for span in (by_tech or by_terms)[:2]:
        item = ctx.checker.code_range(repo.name, span.path, span.start_line, span.end_line)
        if item:
            out.append(item)
    return out


def _dedupe_found(found: Sequence[_Found]) -> List[_Found]:
    """One contradiction per subject: the first (most specific) check wins, so a technology listed as
    unfinished work is not also reported as a forbidden term."""
    out: List[_Found] = []
    seen: Set[Any] = set()
    for f in found:
        techs = sorted({name for _c, name in lexicon.tech_mentions(f.subject)})
        words = sorted(textutil.term_set(f.subject))
        key = ("tech",) + tuple(techs) if techs else (("terms",) + tuple(words) if words else ("text", f.text))
        if f.text in seen or key in seen:
            continue
        seen.update((f.text, key))
        out.append(f)
    return out


# ================================================================================ assessment, etc.


def _short(text: str, limit: int = 90) -> str:
    """A fact text for the middle of a sentence: one line, no final period, a capital first letter
    lowered unless it starts an acronym or an identifier ("JSON", "MAX_FRAME")."""
    flat = textutil.one_line(text or "", limit).rstrip(".")
    if re.match(r"[A-Z][a-z]*(?=[\s,;:]|$)", flat):
        flat = flat[0].lower() + flat[1:]
    return flat


def _join(items: Sequence[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return "%s and %s" % ("; ".join(items[:-1]), items[-1])


def _assessment(q: Question, outcome: str, level_shown: Optional[int], matched: Sequence[Tuple[str, str]],
                missed: Sequence[str], fact_by_id: Dict[str, Fact], found: Sequence[_Found], vague: bool,
                specificity: int, injection: bool, admissions: Sequence[str], acknowledged: bool,
                original_blank: bool, own_question: bool, total: int) -> str:
    right = [_short(fact_by_id[i].text) for i, _q in matched if i in fact_by_id and fact_by_id[i].text]
    missing = [_short(fact_by_id[i].text) for i in missed if i in fact_by_id and fact_by_id[i].text][:2]
    area = _AREA_NAME.get(q.area, str(q.area or "this area").replace("_", " "))
    parts: List[str] = []
    if outcome == "empty":
        if original_blank:
            parts.append("No answer was given.")
        elif injection:
            parts.append("No answer to the question: the reply only holds instructions addressed to the system, "
                         "which were ignored.")
        else:
            parts.append("No answer: the candidate said they do not know, or skipped the question.")
    elif outcome == "contradicted":
        parts.append("The answer contradicts the code: %s" % " ".join(f.text for f in found[:2]))
        if right:
            parts.append("Correct points: %s." % _join(right))
    elif outcome == "strong":
        if right:
            parts.append("Strong answer: it covers %s." % _join(right))
        else:
            parts.append("Strong answer: it names %d details specific to this project's code." % specificity)
    elif outcome == "partial":
        if acknowledged:
            parts.append("Honest answer: the candidate says this feature is missing or unfinished, which matches "
                         "the code, but the answer shows no knowledge of an implementation.")
        elif right:
            parts.append("Partly meets the question: it covers %s." % _join(right))
        elif total:
            parts.append("Partly meets the question: it names details of this project but none of the expected "
                         "points.")
        else:
            parts.append("Partly meets the question: it names a few details specific to this project's code.")
    else:
        if vague:
            parts.append("Weak answer: nothing in it is specific to this project's code (no file, function, value "
                         "or history detail).")
        elif total:
            parts.append("Weak answer: it names few details of this project and none of the expected points.")
        else:
            parts.append("Weak answer: it names few details specific to this project's code.")
    if missing and outcome in ("strong", "partial", "weak") and not acknowledged:
        parts.append("Missing: %s." % _join(missing))
    target = min(4, max(1, _as_int(q.level, 1)))
    if level_shown:
        parts.append("Shows level %d in %s (%s)." % (level_shown, area, _LEVEL_MEANING[level_shown]))
        if outcome == "strong" and level_shown < target:
            parts.append("The question aimed at level %d, but the answer %s." % (
                target, "proposes no concrete change" if target == 4 and level_shown == 3 else "gives no reasons"))
    else:
        parts.append("No level shown in %s." % area)
    if injection and outcome != "empty":
        parts.append("The answer also contains instructions addressed to the system; they were ignored.")
    for quote in list(admissions)[:2]:
        parts.append("The candidate says: \"%s\"." % textutil.one_line(quote, 120))
    if own_question:
        parts.append("Judged against the interviewer's own question.")
    return textutil.one_line(" ".join(parts), 700)


def _doc_path(path: str) -> bool:
    low = path.lower()
    return low.endswith((".md", ".markdown", ".rst", ".txt", ".adoc")) or low.split("/")[0] in ("doc", "docs") \
        or "readme" in low or "license" in low


def _subject(q: Question) -> Optional[str]:
    """What the question is about, for a follow-up: a code file, else a commit."""
    items = [i for i in (q.evidence or []) if isinstance(i, dict)]
    for item in items:
        path = item.get("path")
        if item.get("type") == "code" and isinstance(path, str) and path and not _doc_path(path):
            return path
    for item in items:
        sha = item.get("commit")
        if item.get("type") == "commit" and isinstance(sha, str) and sha:
            return "the change in commit %s" % sha[:7]
    return None


def _follow_up(q: Question, outcome: str, level_shown: Optional[int], missed: Sequence[str],
               fact_by_id: Dict[str, Fact], found: Sequence[_Found], acknowledged: bool) -> Optional[str]:
    project = q.project or q.repo or "the project"
    subject = _subject(q)
    target = subject or project
    is_commit = bool(subject) and subject.startswith("the change in commit")
    asked_now = textutil.normalize_space(q.text or "").casefold()
    text: Optional[str] = None
    if outcome in ("partial", "weak"):
        if acknowledged:
            text = "What exactly is still missing for that, and where in %s would you add it?" % project
        else:
            for fid in missed:
                fact = fact_by_id.get(fid)
                probe = getattr(fact, "probe", "") or ""
                if not probe.strip():
                    continue
                if textutil.normalize_space(probe).casefold() == asked_now:
                    # This probe was just asked: say it another way instead of repeating it.
                    if getattr(fact, "history_only", False) or getattr(fact, "kind", "") == "history":
                        probe = "Put another way: before that change, what did the program do wrong, in one or " \
                                "two sentences?"
                    else:
                        probe = "Can you give one concrete example from the code for that: the file or function, " \
                                "and what it does?"
                text = probe
                break
            if text is None:
                if subject:
                    text = ("Can you go through %s step by step: what runs first, what data it uses and what it "
                            "returns?" % subject)
                else:
                    text = "Can you be more specific about %s: which files, functions or values are involved?" % project
    elif outcome == "contradicted":
        first = found[0] if found else None
        kind = first.kind if first else ""
        if kind == "file":
            text = "You mentioned %s: where is it in the repository, and what does it do?" % first.subject
        elif kind in ("tech", "todo"):
            text = "You mentioned %s: which file of %s uses it, and how?" % (first.subject, project)
        elif kind == "probe":
            text = "Which file of %s implements this, or which part of it is still missing?" % project
        else:
            text = "Can you check that again: where in %s does this happen, and how does it work there?" % target
    elif outcome == "strong":
        if (level_shown or 0) >= 4:
            text = None
        elif is_commit:
            text = ("Why did you make that change the way you did, and what would a simpler approach have cost?"
                    if (level_shown or 0) < 3 else
                    "If you had to redo that change for ten times more data, what would you do differently?")
        elif (level_shown or 0) == 3:
            text = "How would you change %s to handle ten times more data, and what would you change first?" % target
        else:
            text = "Why did you build %s this way, and what would go wrong with a simpler approach?" % target
    elif outcome == "empty":
        if _as_int(q.level, 1) > 1:
            text = "In simple terms, what does %s do?" % target
        else:
            text = "Which part of %s did you work on most, and what does it do?" % project
    return textutil.one_line(text, 300) if text else None


def _repo_items(items: Any) -> List[Dict[str, Any]]:
    return [i for i in (items or []) if isinstance(i, dict) and i.get("type") in ev.REPOSITORY_TYPES]


def _evidence(ctx: _Context, outcome: str, matched: Sequence[Tuple[str, str]], fact_by_id: Dict[str, Fact],
              found: Sequence[_Found], admissions: Sequence[str], flagged: Sequence[Tuple[int, int, str]],
              ack_quote: Optional[str], clauses: Sequence[Tuple[int, int, str]],
              content_free: bool) -> List[Dict[str, Any]]:
    turn = ctx.turn
    ordered: List[Dict[str, Any]] = []
    for f in found:
        ordered.extend(f.evidence)
    ordered.extend(ev.answer(turn, quote) for _fid, quote in matched)
    if ack_quote:
        ordered.append(ev.answer(turn, ack_quote))
    ordered.extend(ev.answer(turn, quote) for quote in admissions)
    if flagged:
        ordered.append(ev.answer(turn, textutil.clip_quote(flagged[0][2])))
    if (outcome in ("weak", "empty") or not matched) and not content_free:
        first = _first_quote(clauses)
        if first:
            ordered.append(ev.answer(turn, first))
    for fid, _quote in matched:
        fact = fact_by_id.get(fid)
        if fact is not None:
            ordered.extend(i for i in (fact.evidence or []) if isinstance(i, dict))
    if outcome in ("weak", "empty", "partial") or not matched or not _repo_items(ordered):
        ordered.extend(ctx.question_repo_items())
    clean = ctx.checker.clean(ordered)
    answers = [i for i in clean if i.get("type") == "answer"][:MAX_ANSWER_EVIDENCE]
    repository = [i for i in clean if i.get("type") != "answer"][:MAX_REPO_EVIDENCE]
    keep = {ev.key(i) for i in answers + repository}
    return [i for i in clean if ev.key(i) in keep]


# =========================================================================================== helpers


def _as_int(raw: Any, default: int) -> int:
    try:
        if isinstance(raw, bool):
            return default
        return int(raw)
    except (TypeError, ValueError):
        return default


def _asked_text(asked: Optional[str], q: Question) -> str:
    if isinstance(asked, str) and asked.strip():
        return asked
    return q.text or ""


def _placeholder(asked: Optional[str]) -> Question:
    text = textutil.one_line(asked) if isinstance(asked, str) and asked.strip() else "Question"
    return Question(id="q:free:none", text=text, reason="", area="understanding", level=1, project="", repo=None,
                    kind="free", facts=[], min_facts=0, evidence=[])


def _fallback(prep: Any, q: Question, asked: Optional[str], text: str, turn: int, own_question: bool) -> Judgement:
    items: List[Dict[str, Any]] = []
    quote = textutil.first_words(text) if re.search(r"\w", text or "") else None
    try:
        items = prep.checker.clean([ev.answer(turn, quote)] if quote else [])
    except Exception:  # noqa: BLE001
        items = []
    blank = not (text or "").strip()
    missed = []
    try:
        missed = [f.id for f in (q.facts or []) if isinstance(getattr(f, "id", None), str)]
    except Exception:  # noqa: BLE001
        missed = []
    return Judgement(
        turn=turn, asked=_asked_text(asked, q), question=q, own_question=own_question, answer=text, empty=blank,
        dont_know=False, matched=[], missed=missed, coverage=0.0, specificity=0, vague=True, causal=False,
        adaptive=False, contradictions=[], admissions=[], injection=False, outcome="empty" if blank else "weak",
        level_shown=None, assessment="The answer was recorded but could not be judged in detail.", follow_up=None,
        evidence=items, heuristics=[])
