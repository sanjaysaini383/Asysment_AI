"""JSON-lines entry point for --cmd and Docker submissions.

    python3 -m copilot.stdio_main

One request per line on standard input ({"method": ..., "params": {...}}), exactly one
reply per line on standard output ({"result": ...}). Standard output is reserved for
replies: anything else printed during a call is redirected to standard error.
"""
from __future__ import annotations

import io
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from copilot.system import Copilot  # noqa: E402

_METHODS = ("start", "suggest", "asked", "record", "notes", "report", "rank")


def main() -> int:
    replies = sys.stdout
    sys.stdout = sys.stderr  # stray prints from any library go to stderr
    system = Copilot()
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    for line in stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            method = request.get("method")
            params = request.get("params") or {}
            if method not in _METHODS or not isinstance(params, dict):
                raise ValueError("unknown method or bad params: %r" % (method,))
            result = getattr(system, method)(**params)
            if result is None:
                result = {}
            reply = {"result": result}
        except Exception as exc:  # noqa: BLE001 - report as a protocol error reply
            reply = {"error": {"message": "%s: %s" % (type(exc).__name__, exc)}}
        replies.write(json.dumps(reply, ensure_ascii=False) + "\n")
        replies.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
