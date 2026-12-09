"""The GitHub REST API client of the sourcing tool: three public endpoints, cached, rate-limit aware.

Endpoints (the official REST API at https://api.github.com only; no HTML page is ever fetched and
no endpoint that needs a private scope is used):

- ``GET /search/repositories?q=...&per_page=N``
- ``GET /repos/{owner}/{repo}``
- ``GET /users/{login}``

Every response is trimmed to the public fields the pipeline uses before it is stored (the
``email`` field of a profile is never kept, and e-mail-like strings are removed from every text
field) and cached as JSON under the cache directory, keyed by the request URL. A re-run in the
same output directory therefore repeats the first run exactly, and a recorded cache serves as an
offline fixture (``offline_dir``: read-only, no network, a miss raises ``OfflineMiss``).

Rate limits, read from the response headers at run time (GitHub documents 10 search requests per
minute without a token and 30 with one; 60 other requests per hour without a token and 5,000
with one): when ``X-RateLimit-Remaining`` reaches 0 the client sleeps until ``X-RateLimit-Reset``
before the next request to that resource; a 403 or 429 is retried after ``Retry-After`` seconds,
else after the reset time, else after one minute, at most three attempts in all.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

API_ROOT = "https://api.github.com"
USER_AGENT = "asysment-bonus-candidate-sourcing/0.1 (research prototype; official REST API only)"
API_VERSION = "2022-11-28"
MAX_ATTEMPTS = 3
MAX_WAIT_SECONDS = 180      # longest single wait for a rate limit; beyond it the request fails
REQUEST_TIMEOUT = 30

REPO_FIELDS = ("id", "name", "full_name", "html_url", "description", "fork", "archived", "disabled", "private",
               "visibility", "created_at", "updated_at", "pushed_at", "size", "stargazers_count", "forks_count",
               "language", "default_branch", "topics")
OWNER_FIELDS = ("login", "id", "type", "html_url")
USER_FIELDS = ("login", "id", "type", "name", "html_url", "bio", "public_repos", "created_at")

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
EMAIL_PLACEHOLDER = "[e-mail removed]"


class GitHubError(Exception):
    """A request failed for good (network, HTTP error, rate limit that cannot be waited out)."""


class OfflineMiss(GitHubError):
    """Offline mode: the request is not in the recorded fixtures."""


# ------------------------------------------------------------------------------------- trimming


def scrub(value: Any) -> Any:
    """The value without any ``email`` key and without e-mail-like text, recursively."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if str(k).lower() != "email"}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        return _EMAIL.sub(EMAIL_PLACEHOLDER, value)
    return value


def trim_repo(item: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: item.get(k) for k in REPO_FIELDS}
    owner = item.get("owner") or {}
    out["owner"] = {k: owner.get(k) for k in OWNER_FIELDS}
    topics = item.get("topics") or []
    out["topics"] = sorted(str(t) for t in topics if isinstance(t, str))
    return scrub(out)


def trim_user(item: Dict[str, Any]) -> Dict[str, Any]:
    return scrub({k: item.get(k) for k in USER_FIELDS})


def trim_search(body: Dict[str, Any]) -> Dict[str, Any]:
    items = body.get("items") or []
    return {"total_count": body.get("total_count"), "incomplete_results": bool(body.get("incomplete_results")),
            "items": [trim_repo(i) for i in items if isinstance(i, dict)]}


def trim(kind: str, body: Any) -> Any:
    if not isinstance(body, dict):
        return None
    if kind == "search":
        return trim_search(body)
    if kind == "repo":
        return trim_repo(body)
    if kind == "user":
        return trim_user(body)
    return scrub(body)


def cache_name(kind: str, url: str) -> str:
    return "%s-%s.json" % (kind, hashlib.sha1(url.encode("utf-8")).hexdigest()[:16])


# --------------------------------------------------------------------------------------- client


class GitHubClient(object):
    def __init__(self, cache_dir: Optional[str], token: Optional[str] = None, offline_dir: Optional[str] = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                 log: Optional[Callable[[str], None]] = None):
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.offline_dir = Path(offline_dir) if offline_dir else None
        self.token = token or None
        self._sleep = sleep
        self._clock = clock
        self._log = log or (lambda msg: print(msg, file=sys.stderr))
        self.requests_made = 0
        self.cache_hits = 0
        self.misses: List[str] = []
        self.manifest: List[Dict[str, Any]] = []
        self.limits: Dict[str, Dict[str, Optional[int]]] = {}
        self._reset_at: Dict[str, int] = {}

    # -- endpoints ----------------------------------------------------------------------------------

    def search_repositories(self, q: str, per_page: int) -> Dict[str, Any]:
        query = urllib.parse.urlencode({"q": q, "per_page": int(per_page)}, quote_via=urllib.parse.quote)
        body = self._get("search", "%s/search/repositories?%s" % (API_ROOT, query))
        return body if isinstance(body, dict) else {"total_count": 0, "incomplete_results": False, "items": []}

    def repository(self, owner: str, repo: str) -> Optional[Dict[str, Any]]:
        url = "%s/repos/%s/%s" % (API_ROOT, urllib.parse.quote(owner, safe=""), urllib.parse.quote(repo, safe=""))
        body = self._get("repo", url)
        return body if isinstance(body, dict) else None

    def user(self, login: str) -> Optional[Dict[str, Any]]:
        body = self._get("user", "%s/users/%s" % (API_ROOT, urllib.parse.quote(login, safe="")))
        return body if isinstance(body, dict) else None

    # -- cache --------------------------------------------------------------------------------------

    def _get(self, kind: str, url: str) -> Any:
        name = cache_name(kind, url)
        if self.offline_dir is not None:
            path = self.offline_dir / name
            if not path.is_file():
                self.misses.append(url)
                raise OfflineMiss("not in the offline fixtures: %s" % url)
            record = json.loads(path.read_text(encoding="utf-8"))
            self.cache_hits += 1
            self.manifest.append({"kind": kind, "url": url, "file": name, "status": record.get("status"),
                                  "source": "fixture"})
            return record.get("body")
        path = self.cache_dir / name if self.cache_dir is not None else None
        if path is not None and path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
            self.cache_hits += 1
            self.manifest.append({"kind": kind, "url": url, "file": name, "status": record.get("status"),
                                  "source": "cache"})
            return record.get("body")
        status, raw = self._fetch(url)
        body = trim(kind, raw) if status == 200 else None
        record = {"kind": kind, "url": url, "status": status, "body": body}
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        self.manifest.append({"kind": kind, "url": url, "file": name, "status": status, "source": "network"})
        return body

    # -- network ------------------------------------------------------------------------------------

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
                   "User-Agent": USER_AGENT}
        if self.token:
            headers["Authorization"] = "Bearer %s" % self.token
        return headers

    def _fetch(self, url: str) -> Tuple[int, Any]:
        resource = "search" if "/search/" in url else "core"
        last = "no response"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._wait_for_reset(resource)
            request = urllib.request.Request(url, headers=self._headers())
            try:
                with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                    status, headers, data = response.status, response.headers, response.read()
            except urllib.error.HTTPError as exc:
                status, headers = exc.code, exc.headers
                try:
                    data = exc.read()
                except Exception:  # the body of an error reply is optional
                    data = b""
            except (urllib.error.URLError, OSError) as exc:
                last = "network error: %s" % exc
                self._log("request failed (%s), attempt %d of %d" % (last, attempt, MAX_ATTEMPTS))
                if attempt < MAX_ATTEMPTS:
                    self._sleep(2 * attempt)
                continue
            self.requests_made += 1
            self._note_limits(resource, headers)
            message = _error_message(data)
            if status == 200:
                try:
                    return 200, json.loads(data.decode("utf-8"))
                except ValueError:
                    raise GitHubError("GitHub returned a reply that is not JSON for %s" % url)
            if status == 404:
                return 404, None
            if status in (403, 429):
                wait = self._retry_after(headers)
                last = "HTTP %d: %s" % (status, message)
                if attempt < MAX_ATTEMPTS and wait <= MAX_WAIT_SECONDS:
                    self._log("rate limited (%s); waiting %d s" % (last, wait))
                    self._sleep(wait)
                    continue
                raise GitHubError("GitHub refused %s (%s)" % (url, last))
            if status >= 500 and attempt < MAX_ATTEMPTS:
                last = "HTTP %d" % status
                self._sleep(3 * attempt)
                continue
            raise GitHubError("GitHub returned HTTP %d for %s: %s" % (status, url, message))
        raise GitHubError("giving up on %s after %d attempts (%s)" % (url, MAX_ATTEMPTS, last))

    def _note_limits(self, resource: str, headers: Any) -> None:
        limit = _int(headers.get("X-RateLimit-Limit"))
        remaining = _int(headers.get("X-RateLimit-Remaining"))
        reset = _int(headers.get("X-RateLimit-Reset"))
        self.limits[resource] = {"limit": limit, "remaining": remaining, "reset": reset}
        if remaining == 0 and reset:
            self._reset_at[resource] = reset

    def _wait_for_reset(self, resource: str) -> None:
        reset = self._reset_at.pop(resource, None)
        if not reset:
            return
        wait = int(reset - self._clock()) + 1
        if wait <= 0:
            return
        if wait > MAX_WAIT_SECONDS:
            raise GitHubError("the %s rate limit resets in %d s, longer than the tool waits" % (resource, wait))
        self._log("%s rate limit reached; waiting %d s for the reset" % (resource, wait))
        self._sleep(wait)

    def _retry_after(self, headers: Any) -> int:
        retry = _int(headers.get("Retry-After"))
        if retry is not None:
            return max(1, retry) + 1
        if _int(headers.get("X-RateLimit-Remaining")) == 0:
            reset = _int(headers.get("X-RateLimit-Reset"))
            if reset:
                return max(1, int(reset - self._clock()) + 1)
        return 60   # GitHub: without a Retry-After header, wait at least one minute


def _int(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _error_message(data: bytes) -> str:
    try:
        body = json.loads(data.decode("utf-8"))
        if isinstance(body, dict) and isinstance(body.get("message"), str):
            return body["message"][:200]
    except (ValueError, UnicodeDecodeError):
        pass
    return ""
