#!/usr/bin/env python3
"""Measure preparation time, time per suggestion and peak memory per candidate.

    python3 tools/measure.py [--candidates ...] [--mode copilot]

Each interview runs in a fresh Python process (so peak memory is that interview's own),
with 10 scripted answers. Prints a Markdown table for doc/LATENCY.md. The system does not
use a GPU, so VRAM is 0.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "starter-kit")]

from tests.fixtures import sample_ids, synthetic_ids  # noqa: E402

CHILD = r"""
import json, resource, sys, time
sys.path[:0] = [%(root)r, %(kit)r]
from copilot.system import Copilot
from tests.fixtures import start_params
params = start_params(%(cid)r, mode=%(mode)r)
times = {"suggest": [], "record": [], "notes": []}
t0 = time.perf_counter(); s = Copilot(); s.start(**params); start = time.perf_counter() - t0
answers = ["It reads the input, keeps the state in one place and writes the result.", "",
           "I changed the storage because the old format broke when a save was cut off."]
for turn in range(10):
    t = time.perf_counter(); q = s.suggest(); times["suggest"].append(time.perf_counter() - t)
    if q.get("question") is None:
        break
    s.asked(question=q["question"])
    t = time.perf_counter(); s.record(candidate_answer=answers[turn %% 3]); times["record"].append(time.perf_counter() - t)
    t = time.perf_counter(); s.notes(); times["notes"].append(time.perf_counter() - t)
t = time.perf_counter(); s.report(); report = time.perf_counter() - t
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
out = {"start": start, "report": report, "peak_kb": peak}
for k, v in times.items():
    out[k + "_mean"] = sum(v) / len(v) if v else 0.0
    out[k + "_max"] = max(v) if v else 0.0
print("RESULT " + json.dumps(out))
"""


def measure(cid: str, mode: str) -> dict:
    code = CHILD % {"root": ROOT, "kit": os.path.join(ROOT, "starter-kit"), "cid": cid, "mode": mode}
    done = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          universal_newlines=True, timeout=900)
    for line in done.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[7:])
    raise RuntimeError("measurement failed for %s" % cid)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidates", nargs="*", default=None)
    ap.add_argument("--mode", default="copilot")
    args = ap.parse_args()
    ids = args.candidates or (sample_ids() + synthetic_ids())
    rows = []
    for cid in ids:
        r = measure(cid, args.mode)
        rows.append((cid, r))
    print("Machine: %s, Python %s, %s" % (platform.platform(), platform.python_version(), platform.processor() or
                                          platform.machine()))
    print("")
    print("| candidate | start (s) | suggest mean / max (s) | record max (s) | notes max (s) | report (s) | peak RAM (MB) |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for cid, r in rows:
        print("| %s | %.2f | %.3f / %.3f | %.3f | %.3f | %.3f | %.1f |" % (
            cid, r["start"], r["suggest_mean"], r["suggest_max"], r["record_max"], r["notes_max"], r["report"],
            r["peak_kb"] / 1024.0))
    worst = max(r["start"] for _c, r in rows)
    print("\nWorst start: %.2f s of 600 s. Worst other method: %.3f s of 20 s. VRAM: 0 (no GPU used)." % (
        worst, max(max(r["suggest_max"], r["record_max"], r["notes_max"], r["report"]) for _c, r in rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
