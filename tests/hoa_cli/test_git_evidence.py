"""Contract tests for the shared Git evidence reader."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from hoa_cli.harness import git_evidence as evidence


def _git(root: Path, *args: str, data: bytes = b"") -> bytes:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        input=data,
        capture_output=True,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def test_tracked_and_worktree_queries_preserve_names_and_distinguish_ignored_files(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "répo with spaces"
    repo.mkdir()
    _git(repo, "init", "--quiet", "--template=")
    (repo / ".gitignore").write_bytes(b"ignored*\n!ignored-keep.txt\n")
    (repo / "tracked ñ.txt").touch()
    _git(repo, "add", "--", ".gitignore", "tracked ñ.txt")
    (repo / "tracked ñ.txt").unlink()
    for path in ("untracked.txt", "ignored with space.txt", "ignored-keep.txt"):
        (repo / path).touch()

    assert evidence.resolve_git_root(repo) == repo.resolve()
    tracked = {".gitignore", "tracked ñ.txt"}
    assert set(evidence.list_tracked_files(repo)) == tracked
    assert set(evidence.list_working_tree_files(repo)) == tracked | {
        "untracked.txt",
        "ignored-keep.txt",
    }
    assert evidence.check_ignored_paths(
        repo, ["ignored with space.txt", "ignored-keep.txt"]
    ) == {"ignored with space.txt"}
    assert evidence.check_ignored_paths(repo, ["untracked.txt"]) == set()


@pytest.mark.skipif(os.name == "nt", reason="Windows Git paths are normally UTF-8")
def test_index_preserves_invalid_utf8_and_newlines(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet", "--template=")
    oid = _git(tmp_path, "hash-object", "-w", "--stdin", data=b"content\n").strip()
    name = b"bad-\xff\t\r\n.txt"
    _git(
        tmp_path,
        "update-index",
        "-z",
        "--index-info",
        data=b"100755 " + oid + b"\t" + name + b"\0",
    )

    [tracked] = evidence.list_tracked_files(tmp_path)
    [entry] = evidence.read_index_entries(tmp_path, include_eol=True)
    assert tracked.encode("utf-8", "surrogateescape") == name
    assert (entry.path, entry.mode, entry.object_id, entry.eol) == (
        tracked,
        evidence.GitMode.EXECUTABLE,
        oid.decode("ascii"),
        evidence.IndexEol.LF,
    )


def test_tracked_names_are_not_truncated_at_command_display_limit(
    tmp_path: Path,
) -> None:
    paths = [f"{index:05d}-{'A' * 170}.txt" for index in range(25_000)]
    payload = ("\0".join(paths) + "\0").encode("utf-8")
    assert len(payload) > 4 * 1024 * 1024
    with patch.object(
        evidence.subprocess,
        "run",
        return_value=subprocess.CompletedProcess([], 0, payload),
    ):
        assert evidence.list_tracked_files(tmp_path) == paths


def test_batch_reads_binary_and_empty_blobs_and_refuses_missing_or_wrong_type(
    tmp_path: Path,
) -> None:
    _git(tmp_path, "init", "--quiet", "--template=")
    payload = b"\x00\x01\n\xff"
    blob = (
        _git(tmp_path, "hash-object", "-w", "--stdin", data=payload)
        .strip()
        .decode("ascii")
    )
    empty = _git(tmp_path, "hash-object", "-w", "--stdin").strip().decode("ascii")
    tree = _git(tmp_path, "mktree", "-z").strip().decode("ascii")
    assert evidence.batch_read_blobs(tmp_path, [blob, empty, blob]) == {
        blob: payload,
        empty: b"",
    }
    for oid in ("1" * len(blob), tree):
        with pytest.raises(
            evidence.GitEvidenceError, match="missing blob or invalid object header"
        ):
            evidence.batch_read_blobs(tmp_path, [oid])


@pytest.mark.parametrize(
    "output",
    [
        b"{id} blob 1\na",
        b"{id} blob 1\na\nextra",
        b"{id} blob -1\n",
        b"bad-id blob 1\na\n",
    ],
)
def test_batch_rejects_malformed_blob_records(tmp_path: Path, output: bytes) -> None:
    oid = "1" * 40
    output = output.replace(b"{id}", oid.encode("ascii"))
    with patch.object(
        evidence.subprocess,
        "run",
        return_value=subprocess.CompletedProcess([], 0, output),
    ):
        with pytest.raises(evidence.GitEvidenceError, match="evidence is invalid"):
            evidence.batch_read_blobs(tmp_path, [oid])


@pytest.mark.parametrize(
    "outcome",
    [
        FileNotFoundError("private path"),
        subprocess.TimeoutExpired("private path", 1),
        subprocess.CompletedProcess([], 128, b"", b"private path"),
    ],
)
def test_ignore_query_raises_without_untrusted_diagnostics(
    tmp_path: Path, outcome: object
) -> None:
    with patch.object(evidence.subprocess, "run", side_effect=[outcome]):
        with pytest.raises(
            evidence.GitEvidenceError, match="git check-ignore"
        ) as error:
            evidence.check_ignored_paths(tmp_path, ["missing.txt"], timeout=1)
    assert "private path" not in str(error.value)


@pytest.mark.parametrize(
    "status, output",
    [
        (0, b""),
        (1, b"./missing.txt\0"),
        (0, b"./unexpected.txt\0"),
        (0, b"./missing.txt"),
    ],
)
def test_ignore_query_rejects_inconsistent_output(
    tmp_path: Path, status: int, output: bytes
) -> None:
    with patch.object(
        evidence.subprocess,
        "run",
        return_value=subprocess.CompletedProcess([], status, output),
    ):
        with pytest.raises(evidence.GitEvidenceError, match="evidence is invalid"):
            evidence.check_ignored_paths(tmp_path, ["missing.txt"])
