"""Text helpers shared by every module. Pure, deterministic, standard library only.

Matching is done on *terms*: lower-cased word pieces with identifiers split
(camelCase, snake_case, kebab-case), light stemming and stopwords removed.
The same function turns code, resume bullets, job requirements and candidate
answers into terms, so they can be compared regardless of spelling style,
grammar or fluency.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, List, Optional, Sequence, Set

_SPACE_RUN = re.compile(r"[ \t\r\n]+")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_']*|\d+(?:\.\d+)?")
# A plural acronym ("APIs", "URLs") stays one piece; otherwise camelCase and digit runs split.
_CAMEL = re.compile(r"[A-Z]{2,}s(?![a-z])|[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_CHUNK_SPLIT = re.compile(r"[^A-Za-z0-9]+")
_SENTENCE = re.compile(r"[^.!?;\n]+[.!?;]*")

STOPWORDS = frozenset(
    """
    a about above after again against all am an and any are aren as at be because been before being below
    between both but by can cannot could couldn did didn do does doesn doing don down during each few for from
    further had hadn has hasn have haven having he her here hers herself him himself his how i if in into is
    isn it its itself just let me more most my myself no nor not now of off on once only or other ought our
    ours ourselves out over own same shan she should shouldn so some such than that the their theirs them
    themselves then there these they this those through to too under until up very was wasn we were weren
    what when where which while who whom why will with won would wouldn you your yours yourself yourselves
    also yes yeah ok okay um uh hmm like basically actually really just well sir maam ll ve re d s t m
    """.split()
)

# Words that carry no project-specific information. Used only when measuring how
# specific an answer is; never used to match facts.
GENERIC_TERMS = frozenset(
    """
    code function method class file data program project app application system test tests testing api use
    used using make made work worked thing things part write wrote written build built value variable loop
    list string number input output user simple easy good better best logic feature features module library
    framework language time way lot problem issue bug fix fixed implement implemented create created handle
    handled store stored save load run running call called return returned step first then next also get set
    new old change changed many much some kind type types structure design approach idea basic main core
    help helped need needed want wanted try tried think know mean say said do done because so that which
    project's thing's everything something anything nothing important different same small big large
    """.split()
)

# Phrases that signal an answer gives no information.
_DONT_KNOW = re.compile(
    r"\b(i\s*(do\s*n[o']?t|dont|don't|didn't|did not)\s*(know|remember|recall)|not\s+sure|no\s+idea|"
    r"can'?t\s+(remember|recall|say)|cannot\s+(remember|recall|say)|i\s+forgot|forgot\s+(it|that|now)|"
    r"no comment|idk|dunno)\b",
    re.IGNORECASE,
)
# Answers that consist only of a skip word.
_SKIP_ONLY = re.compile(r"^\W*(pass|skip|next|next question|no|nothing|none|na|n/a|-+|\.+)\W*$", re.IGNORECASE)

# Markers of reasoning about trade-offs (level 3: why).
_CAUSAL = re.compile(
    r"\b(because|since|so that|so it|so the|in order to|otherwise|trade[- ]?offs?|instead of|rather than|"
    r"the reason|reason (is|was)|to avoid|to keep|to make sure|to prevent|to save|cost|costs|cheaper|faster|"
    r"slower|simpler|easier|harder|safer|memory|latency|overhead|complexity|o\(\s*[a-z0-9 ]+\s*\)|"
    r"downside|upside|drawback|benefit|advantage|disadvantage|why i|that way|which means|that means)\b",
    re.IGNORECASE,
)

# Markers of proposing a change under a new constraint (level 4: extend or adapt).
_ADAPT = re.compile(
    r"\b(i\s*would|i'd|we\s*would|we'd|would\s+(change|add|replace|switch|move|split|use|need|have|make|"
    r"store|keep|introduce|rewrite|refactor|shard|cache|index|batch|stream)|could\s+(change|add|replace|"
    r"switch|move|split|use)|switch(ing)? to|replace (it|that|the)|change (it|that|the)|add (a|an)|"
    r"migrate|scale (it|out|up)|first i would|the first thing)\b",
    re.IGNORECASE,
)

# Statements that someone else wrote the code, or that it was copied or generated.
_ADMISSION = re.compile(
    r"\b(my\s+(friend|teammate|team\s*mate|senior|brother|sister|cousin|partner|classmate)s?\s+"
    r"(wrote|did|built|made|coded|handled|implemented)|"
    r"(someone|somebody)\s+else\s+(wrote|did|built|made)|"
    r"i\s+(copied|cloned|forked|downloaded)\s+(it|this|that|the\s+(code|project|repo))|"
    r"(copied|taken|got)\s+(it\s+)?from\s+(github|a\s+tutorial|youtube|stack\s*overflow|online|the\s+internet)|"
    r"(chatgpt|gpt|copilot|claude|gemini|an?\s+ai)\s+(wrote|generated|made|built)\s+(it|this|that|the|most|all)|"
    r"i\s+did\s*n[o']?t\s+(write|build|make|code)\s+(it|this|that|the))\b",
    re.IGNORECASE,
)

_NEGATION = frozenset("not no never didn didnt don dont doesn doesnt without instead neither nor isn wasn".split())


# --------------------------------------------------------------------------------------------- basics


def normalize_space(text: str) -> str:
    """Collapse runs of spaces, tabs and line breaks into one space and strip. Same rule as the harness."""
    return _SPACE_RUN.sub(" ", text or "").strip(" ")


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


def one_line(text: str, limit: int = 300) -> str:
    """Single line, at most `limit` characters, cut at a word boundary."""
    flat = normalize_space(nfkc(text))
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def split_identifier(name: str) -> List[str]:
    """'parseHTTPRequest_v2' -> ['parse', 'http', 'request', 'v', '2']."""
    parts: List[str] = []
    for chunk in _CHUNK_SPLIT.split(name):
        if chunk:
            for piece in _CAMEL.findall(chunk):
                if len(piece) > 2 and piece[-1] == "s" and piece[:-1].isupper():
                    piece = piece[:-1]  # plural acronym: "APIs" -> "API"
                parts.append(piece.lower())
    return parts


def stem(word: str) -> str:
    """Light, deterministic suffix stripping so that 'parsed', 'parsing', 'parse' agree."""
    w = word.lower()
    if len(w) <= 3 or not w.isalpha():
        return w
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("es") and len(w) > 4 and (w[-3] in "sxz" or w[-4:-2] in ("ch", "sh")):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        w = w[:-1]
    if w.endswith("ing") and len(w) > 5:
        w = w[:-3]
        if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "lsz":
            w = w[:-1]
    elif w.endswith("ed") and len(w) > 4:
        w = w[:-2]
        if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "lsz":
            w = w[:-1]
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    return w


def terms(text: str, keep_stopwords: bool = False) -> List[str]:
    """Normalized terms in order of appearance (duplicates kept)."""
    out: List[str] = []
    for match in _WORD.finditer(nfkc(text)):
        token = match.group(0).replace("'", "")
        if not token:
            continue
        if token[0].isdigit():
            out.append(token)
            continue
        for part in split_identifier(token):
            if part.isdigit():
                out.append(part)
            elif keep_stopwords or part not in STOPWORDS:
                out.append(stem(part))
    return out


def term_set(text: str) -> Set[str]:
    return set(terms(text))


def unique(items: Iterable[str]) -> List[str]:
    """Order-preserving de-duplication."""
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


# --------------------------------------------------------------------------------------------- fuzzy


def within_distance(a: str, b: str, limit: int) -> bool:
    """Edit distance <= limit, where swapping two neighbouring letters counts as one edit.

    (Optimal string alignment distance.) "becuase" is one edit from "because": swapped letters
    are the most common typo, and a nervous or fast typist must not lose a match for them.
    """
    if a == b:
        return True
    if abs(len(a) - len(b)) > limit:
        return False
    before: List[int] = []
    previous = list(range(len(b) + 1))
    previous_min = 0
    for i in range(1, len(a) + 1):
        current = [i] + [0] * len(b)
        row_min = current[0]
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            value = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                value = min(value, before[j - 2] + 1)
            current[j] = value
            row_min = min(row_min, value)
        if row_min > limit and previous_min > limit:
            return False
        before, previous, previous_min = previous, current, row_min
    return previous[-1] <= limit


def fuzzy_limit(term: str) -> int:
    """Typos tolerated for a term: none under 5 letters, 1 from 5, 2 from 9. Numbers must match exactly."""
    if not term.isalpha():
        return 0
    if len(term) >= 9:
        return 2
    if len(term) >= 5:
        return 1
    return 0


def fuzzy_member(term: str, pool: Set[str]) -> Optional[str]:
    """The pool term that matches `term` exactly or within its typo limit, else None. Deterministic."""
    if term in pool:
        return term
    limit = fuzzy_limit(term)
    if limit == 0:
        return None
    for candidate in sorted(pool):
        if candidate[:1] == term[:1] and within_distance(term, candidate, limit):
            return candidate
    return None


def compound_member(term: str, pool: Set[str]) -> bool:
    """`term` (5+ letters) starts or ends a longer word of the pool: identifiers typed in lower case
    ("dictreader", "fieldnames") still contain their parts ("reader", "field")."""
    if len(term) < 5 or not term.isalpha():
        return False
    return any(len(word) >= len(term) + 3 and (word.startswith(term) or word.endswith(term)) for word in pool)


def group_present(group: Sequence[str], pool: Set[str]) -> bool:
    """All terms of the AND-group are in the pool (fuzzy, or as part of a lower-case compound), or the group
    written as one word is."""
    if not group:
        return False
    if all(fuzzy_member(term, pool) is not None or compound_member(term, pool) for term in group):
        return True
    if len(group) > 1:
        joined = "".join(group)
        return fuzzy_member(joined, pool) is not None
    return False


def alternatives_present(alternatives: Sequence[Sequence[str]], pool: Set[str]) -> Optional[int]:
    """Index of the first AND-group present in the pool, else None."""
    for index, group in enumerate(alternatives):
        if group_present(group, pool):
            return index
    return None


# --------------------------------------------------------------------------------------------- quotes


def sentences(text: str) -> List[str]:
    """Sentences or clauses of the text, each an exact substring of it."""
    return [m.group(0).strip() for m in _SENTENCE.finditer(text or "") if m.group(0).strip()]


def find_quote(text: str, wanted: Iterable[str], limit: int = 200) -> Optional[str]:
    """Shortest exact substring of `text` (a sentence or clause) that contains any of the wanted terms.

    The result is copied from `text`, so it passes the harness quote check after whitespace
    normalization. Returns None when no sentence contains a wanted term.
    """
    wanted_set = set(wanted)
    if not wanted_set:
        return None
    for sentence in sentences(text):
        pool = term_set(sentence)
        if any(fuzzy_member(term, pool) is not None for term in wanted_set):
            return clip_quote(sentence, limit)
    return None


def clip_quote(text: str, limit: int = 200) -> str:
    """Exact prefix of `text` of at most `limit` characters, cut at a word boundary, never empty."""
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    cut = stripped[:limit]
    space = cut.rfind(" ")
    if space > limit * 0.5:
        cut = cut[:space]
    return cut.rstrip()


def first_words(text: str, count: int = 25) -> Optional[str]:
    """Exact prefix of the text with at most `count` words, or None for blank text."""
    stripped = (text or "").strip()
    if not stripped:
        return None
    matches = list(re.finditer(r"\S+", stripped))
    end = matches[min(count, len(matches)) - 1].end()
    return stripped[:end]


# ------------------------------------------------------------------------------------------- detectors


def is_dont_know(answer: str) -> bool:
    """True when the answer is mostly a statement of not knowing (short and matching a pattern)."""
    flat = normalize_space(answer)
    if not flat:
        return False
    if _SKIP_ONLY.match(flat):
        return True
    return bool(_DONT_KNOW.search(flat)) and len(terms(flat)) <= 12


# Single marker words, also accepted with one typo (the phrase patterns above need exact words).
_CAUSAL_WORDS = ("because", "otherwise", "instead", "tradeoff", "reason", "avoid", "prevent", "faster", "slower",
                 "simpler", "easier", "harder", "safer", "cheaper", "memory", "latency", "overhead", "complexity",
                 "downside", "drawback", "benefit", "advantage", "disadvantage")
_ADAPT_WORDS = ("would", "replace", "switch", "migrate", "rewrite", "refactor", "introduce")


def _fuzzy_marker(text: str, markers: Sequence[str]) -> bool:
    """A marker word written with one typo. Markers of 7+ letters accept any single edit; shorter ones
    only a swap of two neighbouring letters ("woudl" is "would", but "world" is not)."""
    words = sorted({w.lower() for w in re.findall(r"[A-Za-z]+", text or "") if len(w) >= 5})
    for word in words:
        for marker in markers:
            if word == marker:
                return True
            if len(marker) >= 7:
                if abs(len(word) - len(marker)) <= 1 and within_distance(word, marker, 1):
                    return True
            elif len(word) == len(marker) and sorted(word) == sorted(marker) and within_distance(word, marker, 1):
                return True
    return False


def has_causal(answer: str) -> bool:
    return bool(_CAUSAL.search(answer or "")) or _fuzzy_marker(answer, _CAUSAL_WORDS)


def has_adaptation(answer: str) -> bool:
    return bool(_ADAPT.search(answer or "")) or _fuzzy_marker(answer, _ADAPT_WORDS)


def find_admissions(answer: str) -> List[str]:
    """Exact sentences of the answer that say someone else wrote it, or that it was copied/generated."""
    found = []
    for sentence in sentences(answer or ""):
        if _ADMISSION.search(sentence):
            found.append(clip_quote(sentence))
    return found


def negated_near(words: Sequence[str], index: int, window: int = 3) -> bool:
    """True when one of the `window` raw words before position `index` negates it."""
    start = max(0, index - window)
    return any(w.lower().replace("'", "") in _NEGATION for w in words[start:index])


def raw_words(text: str) -> List[str]:
    return [m.group(0) for m in _WORD.finditer(nfkc(text or ""))]


def specificity(answer_terms: Iterable[str], vocabulary: Set[str]) -> int:
    """Number of distinct answer terms that belong to the project vocabulary and are not generic."""
    return len({t for t in answer_terms if t in vocabulary and t not in GENERIC_TERMS and len(t) > 2})
