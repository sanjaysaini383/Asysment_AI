#!/usr/bin/env python3
"""Cross-process reproducibility: the same interview in two processes with different hash seeds.

    python3 tools/repro_check.py [--candidates ...] [--modes copilot ai_only]

`harness repro --class` runs both interviews in one Python process, so it cannot catch output
that depends on set or dict ordering under hash randomization. This tool runs each interview
(genuine persona answers from tools/simulate.py) in two fresh processes with PYTHONHASHSEED 0
and 4242 and compares every reply: brief, suggestions, feedback, notes, report, and ranking.
Exit code 1 when anything differs.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "starter-kit")]

from tests.fixtures import RANKING_JD, sample_ids, synthetic_ids  # noqa: E402

CHILD = r"""
import json, sys
sys.path[:0] = [%(root)r, %(kit)r]
from copilot.system import Copilot
from tests.fixtures import start_params
from tools.simulate import genuine
replies = []
s = Copilot()
replies.append(s.start(**start_params(%(cid)r, mode=%(mode)r, job_description=%(jd)r)))
for turn in range(10):
    q = s.suggest(); replies.append(q)
    if q.get("question") is None:
        break
    question = s._state.suggested
    s.asked(question=q["question"])
    replies.append(s.record(candidate_answer=genuine(question, s._prep, turn)))
    replies.append(s.notes())
report = s.report(); replies.append(report)
print("RESULT " + json.dumps({"replies": replies, "report": report}, sort_keys=True))
"""

RANK = r"""
import json, sys
sys.path[:0] = [%(root)r, %(kit)r]
from copilot.system import Copilot
print("RESULT " + json.dumps(Copilot().rank(job_description={"path": %(jd)r}, reports=json.loads(sys.stdin.read())),
                             sort_keys=True))
"""


def child(code: str, seed: str, stdin: str = "") -> dict:
    env = dict(os.environ, PYTHONHASHSEED=seed)
    done = subprocess.run([sys.executable, "-c", code], input=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, universal_newlines=True, env=env, timeout=900)
    for line in done.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[7:])
    raise RuntimeError("child process failed")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidates", nargs="*", default=None)
    ap.add_argument("--modes", nargs="*", default=["copilot", "ai_only"])
    args = ap.parse_args()
    ids = args.candidates or (sample_ids() + synthetic_ids())
    kit = os.path.join(ROOT, "starter-kit")
    jd = str(RANKING_JD)
    failures, reports = [], []
    for cid in ids:
        for mode in args.modes:
            code = CHILD % {"root": ROOT, "kit": kit, "cid": cid, "mode": mode, "jd": jd}
            a, b = child(code, "0"), child(code, "4242")
            same = json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
            first = None
            if not same:
                for i, (x, y) in enumerate(zip(a["replies"], b["replies"])):
                    if json.dumps(x, sort_keys=True) != json.dumps(y, sort_keys=True):
                        first = i
                        break
                failures.append("%s/%s differs (first at reply %s)" % (cid, mode, first))
            print("%-14s %-8s %s" % (cid, mode, "identical" if same else "DIFFERENT (reply %s)" % first))
            if mode == "copilot" and cid in sample_ids():
                reports.append({"candidate": cid, "report": a["report"]})
    if reports:
        rank_code = RANK % {"root": ROOT, "kit": kit, "jd": jd}
        payload = json.dumps(reports)
        r1, r2 = child(rank_code, "0", payload), child(rank_code, "4242", json.dumps(list(reversed(reports))))
        same = r1 == r2
        print("ranking (input order reversed, other seed): %s" % ("identical" if same else "DIFFERENT"))
        print("order:", " > ".join(e["candidate"] for e in r1["ranking"]))
        if not same:
            failures.append("ranking differs")
    print("\n%d difference(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
