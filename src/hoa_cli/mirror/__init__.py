"""Passive cost–quality Mirror: read-only attribution, comparison, frontier, and proposals."""

from .analyze import CohortInputs, build_analysis, discover_cohort
from .compare import compare_cohorts
from .invariants import validate_analysis_report, validate_compare_report
from .proposals import validate_proposal, validate_proposal_list

__all__ = [
    "CohortInputs",
    "build_analysis",
    "compare_cohorts",
    "discover_cohort",
    "validate_analysis_report",
    "validate_compare_report",
    "validate_proposal",
    "validate_proposal_list",
]
