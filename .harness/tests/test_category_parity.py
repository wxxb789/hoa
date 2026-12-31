"""The category set is written in three places; they agree, and `hoa personal` honours it."""

from __future__ import annotations

import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import generate_manifests  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
from hoa_cli import personal  # noqa: E402
from hoa_cli.personal.graph import CATALOG_CATEGORIES  # noqa: E402
from lib.skill_metadata import CATEGORIES  # noqa: E402


def test_category_sets_agree_and_each_category_reads_as_a_catalog_source() -> None:
    packs = [category for category, *_ in generate_manifests.CATEGORY_SPECS]
    assert set(packs) == set(CATEGORIES) == CATALOG_CATEGORIES
    assert len(packs) == len(set(packs)), f"CATEGORY_SPECS repeats a category: {packs}"

    report = personal.inspect_root(REPO_ROOT / "skills")
    assert {
        skill["path"].split("/")[0]
        for skill in report["skills"]
        if skill["provenance"] == "catalog"
    } == set(CATEGORIES)
