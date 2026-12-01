"""Runtime configuration. Read once from the environment; never changes during a run."""
from __future__ import annotations

import os

QUESTION_LIMIT = 10          # harness rule: at most 10 questions per interview
START_LIMIT_SECONDS = 600    # harness rule
OTHER_LIMIT_SECONDS = 20     # harness rule

# "null" = deterministic templates and rules only (no model). "llamacpp" = local GGUF model.
LLM_BACKEND = os.environ.get("LLM_BACKEND", "null").strip().lower() or "null"
LLM_MODEL_PATH = os.environ.get("LLM_MODEL_PATH", "")

# Upper bounds that keep every method far inside its time limit.
MAX_FILES_ANALYZED = 4000            # tracked files read per repository
MAX_FILE_BYTES = 400_000             # larger files are listed but not parsed
MAX_COMMITS_DIFFED = 60              # commits whose diffs are inspected for history questions
GIT_TIMEOUT_SECONDS = 60
