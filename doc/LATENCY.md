# Latency, memory and VRAM

Required by the challenge: preparation time per candidate, time per suggestion, and the memory
and VRAM use of the system. Reproduce with `python3 tools/measure.py` (one fresh Python process
per interview, 10 scripted answers) and `bash tools/run_all.sh` (through the harness).

## Configuration

- System: `LLM_BACKEND=null`, Python standard library only, single-threaded, no GPU.
- Machine measured: laptop, 12th Gen Intel Core i5-1235U, WSL2 Ubuntu 24.04, Python 3.12.3.
  The evaluation machine (a free Kaggle GPU session) has a comparable CPU; the system does not
  use its GPU.

## Per candidate (tools/measure.py)

| candidate | start (s) | suggest mean / max (s) | record max (s) | notes max (s) | report (s) | peak RAM (MB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| candidate_01 | 1.24 | 0.006 / 0.052 | 0.003 | 0.002 | 0.021 | 25.5 |
| candidate_02 | 0.95 | 0.004 / 0.035 | 0.003 | 0.004 | 0.026 | 25.1 |
| candidate_03 | 1.08 | 0.005 / 0.042 | 0.002 | 0.005 | 0.017 | 25.2 |
| candidate_04 | 0.89 | 0.004 / 0.036 | 0.003 | 0.002 | 0.023 | 23.8 |
| candidate_05 | 0.99 | 0.004 / 0.033 | 0.003 | 0.004 | 0.021 | 24.4 |
| candidate_06 | 0.91 | 0.004 / 0.036 | 0.002 | 0.002 | 0.017 | 25.0 |
| syn_01 | 0.58 | 0.004 / 0.036 | 0.002 | 0.003 | 0.017 | 23.5 |
| syn_02 | 0.58 | 0.004 / 0.034 | 0.002 | 0.003 | 0.018 | 23.6 |
| syn_03 | 0.65 | 0.005 / 0.039 | 0.003 | 0.004 | 0.019 | 23.6 |
| syn_04 | 0.54 | 0.004 / 0.037 | 0.002 | 0.002 | 0.018 | 23.1 |
| syn_05 | 0.56 | 0.004 / 0.035 | 0.003 | 0.002 | 0.024 | 23.1 |
| syn_06 | 0.57 | 0.004 / 0.033 | 0.003 | 0.004 | 0.018 | 23.5 |
| syn_07 | 0.52 | 0.004 / 0.038 | 0.002 | 0.003 | 0.019 | 23.2 |
| syn_08 | 0.52 | 0.004 / 0.036 | 0.003 | 0.003 | 0.018 | 23.1 |

- **Preparation (`start`)**: 0.5-1.3 s per candidate (limit 600 s).
- **Time per suggestion**: 4-6 ms on average, at most 52 ms (limit 20 s). The first suggestion
  of an interview is the slowest; later ones reuse the question bank built in `start`.
- **Peak memory**: 23-26 MB resident per interview process (`resource.getrusage` maximum RSS).
- **VRAM**: 0. No model and no GPU are used.

## Through the harness (tools/run_all.sh)

All 14 candidates in both modes (28 interviews), the reproducibility runs and the ranking:

- 0 format problems, 0 warnings, 0 time-limit violations in 34 harness runs.
- Harness-measured `start`: at most 10.9 s and every other method at most 0.09 s. These runs
  include the harness's own work in the same process (class mode loads the file and creates the
  object inside the `start` clock) and ran while other jobs used the CPU, so they are an upper
  bound.
- `rank` on 6 reports: 0.17-0.20 s.
- Standard input/output mode (the Docker entry point): `start` 8.9 s including process start on a
  busy CPU, other methods at most 0.05 s, peak memory 23 MB.
