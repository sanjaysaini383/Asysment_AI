#!/usr/bin/env bash
# Check the whole system end to end with the organizers' harness.
#
# Usage, inside WSL from the repo root (the repo path has a space: quote it):
#   bash tools/run_all.sh [options]
#
# Options:
#   --class FILE.py:Class   the system to test (default: copilot/system.py:Copilot)
#   --candidates "ID ..."   candidates split at whitespace: ids (folder names in
#                           starter-kit/candidates or test_candidates) or candidate folders. A
#                           value that is the path of one candidate folder is taken whole.
#   --candidate ID|DIR      one candidate, taken whole, so a folder path may contain spaces (the
#                           repo path does). Repeat it for more; it adds to --candidates, in order.
#                           Without either option: every sample in starter-kit/candidates, then
#                           every folder in test_candidates/ that has a candidate.json.
#   --modes "MODE ..."      interview modes (default: "copilot ai_only")
#   --out DIR               output folder (default: runs/all). An existing folder is deleted
#                           first, but only when it is inside runs/.
#   --skip-repro            leave out step 2
#   --skip-rank             leave out step 3
#   --lenient               pass --lenient to the harness: keep going after a missed time limit
#   -h, --help              show this help
#
# Steps:
#   1. One scripted interview per candidate and mode: OUT/<cand>-<mode>. The script is
#      tests/personas/<cand>/<mode>.json when it exists, else OUT/scripts/<mode>.json, a generic
#      10-turn script that always asks the suggested question.
#   2. harness repro per candidate in copilot mode, with the same script: OUT/repro-<cand>.
#   3. Ranking: every selected sample candidate (at least 2) is interviewed in copilot mode for
#      starter-kit/ranking/job_description.md (OUT/rank-<cand>), then harness rank is called
#      twice on those runs (OUT/ranking-a, OUT/ranking-b).
#   4. python3 tools/summarize_runs.py OUT prints the summary table and writes OUT/summary.json.
#
# The console output of each harness call goes to OUT/logs/<name>.log and its exit code to
# OUT/status.tsv. A failed step is recorded and the loop goes on.
# Exit code: the one of summarize_runs.py (0 all clear, 1 problems or differences, 2 a failed
# run or a missed time limit), 3 for bad usage, 130 when interrupted.
# Python: $PYTHON if set, else python3 of the active virtualenv, else .venv/bin/python3, else python3.

set -u

SELF="${BASH_SOURCE[0]}"
ORIG_PWD="$PWD"
ROOT="$(cd "$(dirname "$SELF")/.." && pwd -P)" || exit 3

usage() {
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$SELF"
}

die() {
  printf 'run_all: %s\n' "$*" >&2
  exit 3
}

# A path given on the command line is relative to the folder run_all.sh was started from.
absolute() {
  case "$1" in
    /*) printf '%s\n' "$1" ;;
    *) printf '%s\n' "$ORIG_PWD/$1" ;;
  esac
}

# A path relative to the repo root when it is inside it, for messages.
shown() {
  case "$1" in
    "$ROOT") printf '.\n' ;;
    "$ROOT"/*) printf '%s\n' "${1#"$ROOT"/}" ;;
    *) printf '%s\n' "$1" ;;
  esac
}

# --------------------------------------------------------------------------------------- options

CLASS_SPEC=""
CANDIDATES_SET=0
CAND_REQUESTS=()        # the candidates asked for with --candidate and --candidates, in order
CAND_SPLIT=()           # 1 when the request may be part of a path that --candidates cut at a space
MODES="copilot ai_only"
OUT=""
SKIP_RANK=0
SKIP_REPRO=0
LENIENT=0

# --candidate: one id or folder, taken whole.
request_candidate() {
  CANDIDATES_SET=1
  CAND_REQUESTS+=("$1")
  CAND_SPLIT+=("${2:-0}")
}

# --candidates: ids or folders split at whitespace, newlines included. A value that is itself the
# path of one candidate folder is taken whole, so a single path with spaces works too.
request_candidates() {
  local words=() word split=0
  CANDIDATES_SET=1
  case "$1" in
    *[[:space:]]*)
      if [ -f "$(absolute "$1")/candidate.json" ]; then
        request_candidate "$1"
        return 0
      fi
      ;;
  esac
  read -r -d '' -a words <<< "$1"     # -d '': the whole value, not only its first line
  case "$1" in
    */*) if [ ${#words[@]} -gt 1 ]; then split=1; fi ;;    # paths, so one may have been cut
  esac
  for word in ${words[@]+"${words[@]}"}; do
    request_candidate "$word" "$split"
  done
}

while [ $# -gt 0 ]; do
  case "$1" in
    --class) [ $# -ge 2 ] || die "--class needs a value"; CLASS_SPEC="$2"; shift 2 ;;
    --class=*) CLASS_SPEC="${1#*=}"; shift ;;
    --candidate) [ $# -ge 2 ] && [ -n "$2" ] || die "--candidate needs a value"; request_candidate "$2"; shift 2 ;;
    --candidate=?*) request_candidate "${1#*=}"; shift ;;
    --candidate=) die "--candidate needs a value" ;;
    --candidates) [ $# -ge 2 ] || die "--candidates needs a value"; request_candidates "$2"; shift 2 ;;
    --candidates=*) request_candidates "${1#*=}"; shift ;;
    --modes) [ $# -ge 2 ] || die "--modes needs a value"; MODES="$2"; shift 2 ;;
    --modes=*) MODES="${1#*=}"; shift ;;
    --out) [ $# -ge 2 ] || die "--out needs a value"; OUT="$2"; shift 2 ;;
    --out=*) OUT="${1#*=}"; shift ;;
    --skip-rank) SKIP_RANK=1; shift ;;
    --skip-repro) SKIP_REPRO=1; shift ;;
    --lenient) LENIENT=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'run_all: unknown option %s\n\n' "$1" >&2; usage >&2; exit 3 ;;
  esac
done

if [ -z "${PYTHON:-}" ]; then
  if [ -n "${VIRTUAL_ENV:-}" ]; then
    PYTHON=python3
  elif [ -x "$ROOT/.venv/bin/python3" ]; then
    PYTHON="$ROOT/.venv/bin/python3"
  else
    PYTHON=python3
  fi
fi
command -v "$PYTHON" >/dev/null 2>&1 || die "python not found: $PYTHON"

real() {
  realpath -m -- "$1" 2>/dev/null || "$PYTHON" -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

# The system to test.
if [ -z "$CLASS_SPEC" ]; then
  CLASS_FILE="$ROOT/copilot/system.py"
  CLASS_NAME="Copilot"
else
  case "$CLASS_SPEC" in
    *.py:?*) ;;
    *) die "--class needs FILE.py:ClassName, got: $CLASS_SPEC" ;;
  esac
  CLASS_FILE="$(real "$(absolute "${CLASS_SPEC%:*}")")"
  CLASS_NAME="${CLASS_SPEC##*:}"
fi
[ -f "$CLASS_FILE" ] || die "the class file $(shown "$CLASS_FILE") does not exist. Pass --class FILE.py:ClassName to test another system."
CLASS_ARG="$CLASS_FILE:$CLASS_NAME"

# Interview modes, without repeats.
read -r -a MODE_WORDS <<< "$MODES"
MODE_LIST=()
for mode in ${MODE_WORDS[@]+"${MODE_WORDS[@]}"}; do
  case "$mode" in
    copilot|ai_only) ;;
    *) die "unknown mode $mode: use copilot and/or ai_only" ;;
  esac
  case " ${MODE_LIST[*]-} " in
    *" $mode "*) ;;
    *) MODE_LIST+=("$mode") ;;
  esac
done
[ ${#MODE_LIST[@]} -gt 0 ] || die "--modes is empty"

# Candidates: name (also the output folder prefix), folder, and whether it is a sample.
SAMPLES_DIR="$ROOT/starter-kit/candidates"
SYNTH_DIR="$ROOT/test_candidates"
SAMPLES_REAL="$(real "$SAMPLES_DIR")"
CAND_NAMES=()
CAND_DIRS=()
CAND_SAMPLE=()

list_ids() {
  local dir
  [ -d "$1" ] || return 0
  for dir in "$1"/*; do
    if [ -f "$dir/candidate.json" ]; then
      printf '%s\n' "${dir##*/}"
    fi
  done | LC_ALL=C sort
}

add_candidate() {
  local i
  for i in ${CAND_NAMES[@]+"${!CAND_NAMES[@]}"}; do
    if [ "${CAND_NAMES[$i]}" = "$1" ]; then
      printf 'run_all: candidate %s is listed twice; using %s\n' "$1" "$(shown "${CAND_DIRS[$i]}")" >&2
      return 0
    fi
  done
  CAND_NAMES+=("$1")
  CAND_DIRS+=("$2")
  CAND_SAMPLE+=("$3")
}

# resolve_candidate TOKEN SPLIT: SPLIT is 1 when TOKEN may be part of a path cut at a space.
resolve_candidate() {
  local token="$1" split="${2:-0}" dir="" sample=0 hint=""
  case "$token" in
    */*|.|..) ;;
    *)
      if [ -f "$SAMPLES_DIR/$token/candidate.json" ]; then
        dir="$SAMPLES_DIR/$token"
      elif [ -f "$SYNTH_DIR/$token/candidate.json" ]; then
        dir="$SYNTH_DIR/$token"
      fi
      ;;
  esac
  if [ -z "$dir" ]; then
    dir="$(real "$(absolute "$token")")"
    if [ ! -f "$dir/candidate.json" ]; then
      if [ "$split" = 1 ]; then
        hint=". --candidates splits its value at whitespace: give a folder whose path has spaces with --candidate DIR, once per folder"
      fi
      die "no candidate folder named $token (looked in starter-kit/candidates, test_candidates and the path $token)$hint"
    fi
  fi
  if [ "$(real "$(dirname "$dir")")" = "$SAMPLES_REAL" ]; then
    sample=1
  fi
  add_candidate "${dir##*/}" "$dir" "$sample"
}

if [ "$CANDIDATES_SET" = 1 ]; then
  for i in ${CAND_REQUESTS[@]+"${!CAND_REQUESTS[@]}"}; do
    resolve_candidate "${CAND_REQUESTS[$i]}" "${CAND_SPLIT[$i]}"
  done
else
  while IFS= read -r id; do add_candidate "$id" "$SAMPLES_DIR/$id" 1; done < <(list_ids "$SAMPLES_DIR")
  while IFS= read -r id; do add_candidate "$id" "$SYNTH_DIR/$id" 0; done < <(list_ids "$SYNTH_DIR")
fi
[ ${#CAND_NAMES[@]} -gt 0 ] || die "no candidates to run"

cd "$ROOT" || die "cannot enter the repo root $ROOT"
export PYTHONPATH="starter-kit:."
# Every harness process gets its own random hash seed, so comparing runs made by different
# processes (the two rank calls, a copilot run against its repro) also catches an order that
# depends on the hash seed, such as iterating over a set of strings.
unset PYTHONHASHSEED
"$PYTHON" -c 'import harness' >/dev/null 2>&1 || die "$PYTHON cannot import the harness from starter-kit/"

# The output folder: deleted first, but only when it is inside runs/. Nothing is deleted before
# every option has been checked.
if [ -n "$OUT" ]; then
  OUT_ABS="$(real "$(absolute "$OUT")")"
else
  OUT_ABS="$(real "$ROOT/runs/all")"
fi
RUNS_REAL="$(real "$ROOT/runs")"
INSIDE_RUNS=0
case "$OUT_ABS/" in
  "$RUNS_REAL"/?*/) INSIDE_RUNS=1 ;;
esac
if [ -e "$OUT_ABS" ] || [ -L "$OUT_ABS" ]; then
  if [ "$INSIDE_RUNS" = 1 ]; then
    rm -rf -- "$OUT_ABS" || die "cannot delete $(shown "$OUT_ABS")"
  elif [ -d "$OUT_ABS" ] && [ -z "$(ls -A -- "$OUT_ABS" 2>/dev/null)" ]; then
    :
  else
    die "$(shown "$OUT_ABS") exists and is not inside runs/, so it is not deleted. Delete it yourself or choose another --out."
  fi
fi
mkdir -p -- "$OUT_ABS/scripts" "$OUT_ABS/logs" || die "cannot create $(shown "$OUT_ABS")"

# ------------------------------------------------------------------------------- default scripts

write_default_script() {
  cat > "$1" <<'JSON'
{
  "notes_after_each_turn": true,
  "turns": [
    {"question": null, "answer": "Placeholder answer 1: it is a small project that takes some input, processes it and shows the result."},
    {"question": null, "answer": "Placeholder answer 2: the main logic is in one module, with a few helper files around it."},
    {"question": null, "answer": "Placeholder answer 3: I chose this approach because it was simple and worked well enough for me."},
    {"question": null, "answer": "Placeholder answer 4: I tested it by running it a few times and checking the output by hand."},
    {"question": null, "answer": "Placeholder answer 5: if the input grew a lot, I would add caching and split the work into smaller steps."},
    {"question": null, "answer": "Placeholder answer 6: I wrote most of it over a few weeks and fixed some bugs along the way."},
    {"question": null, "answer": "Placeholder answer 7: there were some edge cases with empty input that I handled separately."},
    {"question": null, "answer": "Placeholder answer 8: I do not remember the exact details of that part."},
    {"question": null, "answer": "Placeholder answer 9: it could be improved with better error handling and more tests."},
    {"question": null, "answer": ""}
  ]
}
JSON
}

write_default_script "$OUT_ABS/scripts/copilot.json" || die "cannot write the default scripts"
write_default_script "$OUT_ABS/scripts/ai_only.json" || die "cannot write the default scripts"

# The persona script of a candidate and mode when there is one, else the default script.
script_for() {
  local persona="$ROOT/tests/personas/$1/$2.json"
  if [ -f "$persona" ]; then
    printf '%s\n' "$persona"
  else
    printf '%s\n' "$OUT_ABS/scripts/$2.json"
  fi
}

script_label() {
  case "$1" in
    "$OUT_ABS"/scripts/*) printf 'default script\n' ;;
    *) printf 'script %s\n' "$(shown "$1")" ;;
  esac
}

# ---------------------------------------------------------------------------------------- steps

STATUS="$OUT_ABS/status.tsv"
: > "$STATUS"
LENIENT_ARGS=()
if [ "$LENIENT" = 1 ]; then
  LENIENT_ARGS=(--lenient)
fi
NAME_WIDTH=20
for name in "${CAND_NAMES[@]}"; do
  if [ $((${#name} + 8)) -gt "$NAME_WIDTH" ]; then
    NAME_WIDTH=$((${#name} + 8))
  fi
done

# The ranking interviews every selected sample candidate, and needs at least two.
RANK_JD="$ROOT/starter-kit/ranking/job_description.md"
RANK_INDEXES=()
for i in "${!CAND_NAMES[@]}"; do
  if [ "${CAND_SAMPLE[$i]}" = 1 ]; then
    RANK_INDEXES+=("$i")
  fi
done
TOTAL_STEPS=$((${#CAND_NAMES[@]} * ${#MODE_LIST[@]}))
if [ "$SKIP_REPRO" = 0 ]; then
  TOTAL_STEPS=$((TOTAL_STEPS + ${#CAND_NAMES[@]}))
fi
if [ "$SKIP_RANK" = 0 ] && [ ${#RANK_INDEXES[@]} -ge 2 ] && [ -f "$RANK_JD" ]; then
  TOTAL_STEPS=$((TOTAL_STEPS + ${#RANK_INDEXES[@]} + 2))
fi
STEP=0

trap 'printf "\nrun_all: interrupted\n" >&2; exit 130' INT TERM

# record KIND NAME CODE SECONDS DETAIL: one line of status.tsv ("-" as CODE: not run).
record() {
  printf '%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "${5:-}" >> "$STATUS"
}

# run_harness KIND NAME DETAIL HARNESS-ARGUMENTS...: one harness call, logged and recorded. The
# line is started before the call, so a slow step shows what is running.
run_harness() {
  local kind="$1" name="$2" detail="$3" began=$SECONDS code took log
  shift 3
  log="$OUT_ABS/logs/$name.log"
  STEP=$((STEP + 1))
  printf '[%*d/%d] %-5s %-*s ' "${#TOTAL_STEPS}" "$STEP" "$TOTAL_STEPS" "$kind" "$NAME_WIDTH" "$name"
  "$PYTHON" -m harness "$@" ${LENIENT_ARGS[@]+"${LENIENT_ARGS[@]}"} > "$log" 2>&1 < /dev/null
  code=$?
  took=$((SECONDS - began))
  record "$kind" "$name" "$code" "$took" "$detail"
  if [ "$code" -eq 0 ]; then
    printf 'exit 0   %5ss  %s\n' "$took" "$detail"
  else
    printf 'exit %-3s %5ss  %s  !! log: %s\n' "$code" "$took" "$detail" "$(shown "$log")"
  fi
  if [ "$code" -eq 130 ]; then
    printf 'run_all: the harness was interrupted\n' >&2
    exit 130
  fi
  return "$code"
}

STARTED=$SECONDS
printf 'run_all: system %s:%s\n' "$(shown "$CLASS_FILE")" "$CLASS_NAME"
printf 'run_all: %d candidate(s): %s\n' "${#CAND_NAMES[@]}" "${CAND_NAMES[*]}"
printf 'run_all: modes %s; output %s; python %s\n' "${MODE_LIST[*]}" "$(shown "$OUT_ABS")" "$PYTHON"

printf '\n== 1. Interviews\n'
for i in "${!CAND_NAMES[@]}"; do
  name="${CAND_NAMES[$i]}"
  for mode in "${MODE_LIST[@]}"; do
    script="$(script_for "$name" "$mode")"
    run_harness run "$name-$mode" "$(script_label "$script")" \
      run --class "$CLASS_ARG" --candidate "${CAND_DIRS[$i]}" --mode "$mode" \
      --script "$script" --out "$OUT_ABS/$name-$mode"
  done
done

printf '\n== 2. Repro: the same copilot script twice\n'
if [ "$SKIP_REPRO" = 1 ]; then
  record skip repro - 0 "--skip-repro"
  printf '   skipped (--skip-repro)\n'
else
  for i in "${!CAND_NAMES[@]}"; do
    name="${CAND_NAMES[$i]}"
    script="$(script_for "$name" copilot)"
    run_harness repro "repro-$name" "$(script_label "$script")" \
      repro --class "$CLASS_ARG" --candidate "${CAND_DIRS[$i]}" --mode copilot \
      --script "$script" --out "$OUT_ABS/repro-$name"
  done
fi

printf '\n== 3. Ranking: starter-kit/ranking/job_description.md\n'
if [ "$SKIP_RANK" = 1 ]; then
  record skip ranking - 0 "--skip-rank"
  printf '   skipped (--skip-rank)\n'
elif [ ${#RANK_INDEXES[@]} -lt 2 ]; then
  record skip ranking - 0 "fewer than 2 sample candidates selected"
  printf '   skipped: fewer than 2 sample candidates selected\n'
elif [ ! -f "$RANK_JD" ]; then
  for ranking in ranking-a ranking-b; do
    record rank "$ranking" - 0 "not run: starter-kit/ranking/job_description.md is missing"
  done
  printf '!! not run: starter-kit/ranking/job_description.md is missing\n'
else
  RANK_RUNS=()
  for i in "${RANK_INDEXES[@]}"; do
    name="${CAND_NAMES[$i]}"
    script="$(script_for "$name" copilot)"
    run_harness run "rank-$name" "$(script_label "$script"), ranking job description" \
      run --class "$CLASS_ARG" --candidate "${CAND_DIRS[$i]}" --mode copilot \
      --job-description "$RANK_JD" --script "$script" --out "$OUT_ABS/rank-$name"
    if [ -f "$OUT_ABS/rank-$name/report.json" ]; then
      RANK_RUNS+=("$OUT_ABS/rank-$name")
    fi
  done
  if [ ${#RANK_RUNS[@]} -lt 2 ]; then
    for ranking in ranking-a ranking-b; do
      record rank "$ranking" - 0 "not run: fewer than 2 rank runs have a report.json"
    done
    printf '!! rank not called: fewer than 2 rank runs have a report.json\n'
  else
    for ranking in ranking-a ranking-b; do
      run_harness rank "$ranking" "${#RANK_RUNS[@]} reports" \
        rank --class "$CLASS_ARG" --runs "${RANK_RUNS[@]}" --out "$OUT_ABS/$ranking"
    done
  fi
fi

printf '\nrun_all: harness steps took %ss\n\n' "$((SECONDS - STARTED))"
"$PYTHON" tools/summarize_runs.py "$(shown "$OUT_ABS")"
exit $?
