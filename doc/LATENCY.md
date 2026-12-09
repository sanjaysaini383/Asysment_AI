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
| candidate_01 | 1.24 | 0.004 / 0.029 | 0.003 | 0.003 | 0.018 | 25.8 |
| candidate_02 | 1.13 | 0.009 / 0.078 | 0.005 | 0.005 | 0.016 | 25.4 |
| candidate_03 | 0.79 | 0.004 / 0.033 | 0.001 | 0.003 | 0.017 | 25.5 |
| candidate_04 | 0.77 | 0.004 / 0.038 | 0.002 | 0.002 | 0.015 | 24.3 |
| candidate_05 | 0.72 | 0.004 / 0.032 | 0.004 | 0.008 | 0.026 | 24.6 |
| candidate_06 | 1.01 | 0.005 / 0.041 | 0.003 | 0.003 | 0.018 | 24.8 |
| syn_01 | 0.53 | 0.003 / 0.022 | 0.001 | 0.002 | 0.016 | 23.5 |
| syn_02 | 0.68 | 0.004 / 0.034 | 0.003 | 0.003 | 0.014 | 23.7 |
| syn_03 | 0.59 | 0.004 / 0.035 | 0.002 | 0.002 | 0.013 | 23.8 |
| syn_04 | 0.59 | 0.005 / 0.045 | 0.002 | 0.002 | 0.015 | 23.6 |
| syn_05 | 0.47 | 0.003 / 0.024 | 0.002 | 0.001 | 0.011 | 23.3 |
| syn_06 | 0.56 | 0.005 / 0.041 | 0.007 | 0.009 | 0.029 | 23.8 |
| syn_07 | 0.46 | 0.004 / 0.039 | 0.003 | 0.002 | 0.018 | 23.4 |
| syn_08 | 0.42 | 0.003 / 0.028 | 0.002 | 0.002 | 0.016 | 23.5 |

- **Preparation (`start`)**: 0.4-1.3 s per candidate (limit 600 s); at most 1.9 s on 12 real public repositories in 11 languages (doc/TESTING.md section 7).
- **Time per suggestion**: 3-9 ms on average, at most 78 ms (limit 20 s). The first suggestion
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
