"""Passive, read-only usage extractors for local agent logs and GDD ledgers.

Every extractor returns plain dictionaries matching the Mirror ``UsageRecord`` contract.
Canonical token rule: ``input_tokens`` includes ``cache_read_tokens``/``cache_write_tokens``
subsets, ``output_tokens`` includes ``reasoning_tokens``, and
``total_tokens = input_tokens + output_tokens``. Subsets are reported alongside and never
added again. Missing usage stays ``None`` (never coerced to zero).
"""

from .usage_codex import codex_meta, parse_codex_roots
from .usage_common import ROLES, SNAPSHOT_MODES, session_meta, usage_files
from .usage_gdd import (
    AGENT_GDD_STAGES,
    GDD_COLUMNS,
    TERMINAL_GDD_RUN_STATES,
    gdd_roles_for_rows,
    read_gdd_ledger,
    read_gdd_run_states,
)
from .usage_hosts import (
    parse_agy_root,
    parse_claude_root,
    parse_claude_roots,
    parse_cursor_root,
    parse_omp_root,
)

__all__ = [
    "AGENT_GDD_STAGES",
    "GDD_COLUMNS",
    "ROLES",
    "SNAPSHOT_MODES",
    "TERMINAL_GDD_RUN_STATES",
    "codex_meta",
    "gdd_roles_for_rows",
    "parse_agy_root",
    "parse_claude_root",
    "parse_claude_roots",
    "parse_codex_roots",
    "parse_cursor_root",
    "parse_omp_root",
    "read_gdd_ledger",
    "read_gdd_run_states",
    "session_meta",
    "usage_files",
]
