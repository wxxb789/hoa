"""Shared syntax for read-only GDD artifact consumers."""

GDD_COLUMNS = (
    "ts",
    "repo",
    "goal",
    "stage",
    "base_sha",
    "head_sha",
    "pr",
    "gates",
    "rounds_simplify",
    "rounds_review",
    "findings",
    "next_action",
    "note",
)
MACHINE_REVIEW_MARKER = "machine-review-state:v1"


class GDDColumnCountError(ValueError):
    def __init__(self, actual: int) -> None:
        super().__init__(actual)
        self.actual = actual


def parse_gdd_row(line: str, *, first: bool) -> dict[str, str] | None:
    """Parse a newline-free fixed-layout row; only the exact first-line header is skipped."""
    cells = line.split("\t")
    if first and tuple(cells) == GDD_COLUMNS:
        return None
    if len(cells) != len(GDD_COLUMNS):
        raise GDDColumnCountError(len(cells))
    return dict(zip(GDD_COLUMNS, cells, strict=True))
