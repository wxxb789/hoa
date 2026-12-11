"""Shared synthetic git-repo fixtures and samples for check_unfettered tests.

Token-shaped and address-shaped samples are assembled at runtime so this file
carries no token-like or address-like literal; the feed-host sample is
assembled for the same reason.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

HARNESS_DIR = Path(__file__).resolve().parents[1]
REPO = HARNESS_DIR.parent
CHECKER = HARNESS_DIR / "checks" / "check_unfettered.py"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
BS = chr(92)


def ip4(a: int, b: int, c: int, d: int) -> str:
    """Assemble an IPv4 sample so this source carries no literal address."""
    return ".".join(str(part) for part in (a, b, c, d))


def ip6(*hextets: str) -> str:
    """Assemble an IPv6 sample; an empty hextet makes the `::` run."""
    return ":".join(hextets)


PRIVATE_KEY = "-----BEGIN RSA " + "PRIVATE KEY-----"
OPENSSH_KEY = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"
ENCRYPTED_KEY = "-----BEGIN ENCRYPTED " + "PRIVATE KEY-----"
PGP_KEY = "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----"
GITHUB_TOKEN = "gh" + "p_" + "A" * 20
GITHUB_PAT = "github" + "_pat_" + "A" * 20
SLACK_TOKEN = "xoxb" + "-" + "A" * 20
AWS_KEY = "AKIA" + "A1B2C3D4E5F6G7H8"
AWS_SESSION_KEY = "ASIA" + "A1B2C3D4E5F6G7H8"
OPENAI_PROJECT = "sk-" + "proj-" + "A" * 20
OPENAI_SERVICE = "sk-" + "svcacct-" + "A" * 20
OPENAI_LEGACY = "sk-" + "A" * 48
STRIPE_KEY = "sk_" + "live_" + "A" * 16
STRIPE_TEST_KEY = "sk_" + "test_" + "A" * 16
EMAIL_SAMPLE = "person@" + "acme-corp.com"
HOME_POSIX = "/home/" + "alice42"
HOME_WINDOWS = "C:" + BS + "Users" + BS + "bob"
FEED_URL = "https://" + "pkgs." + "dev" + ".azure.com/org/_packaging/npm"

CLEAN_SAMPLES = [
    "person@example.com",
    "person@" + "sub" + ".example.net",
    "person@host.test",
    "person@host.example",
    "person@host.invalid",
    "person@host.com1",
    "gh" + "p_" + "A" * 19,
    "gh" + "p_" + "A" * 20 + "-",
    "AKIA" + "A" * 15,
    "AKIA" + "A" * 17,
    "AKIA" + "A" * 16 + "z",
    "ASIA" + "A" * 15,
    "ASIA" + "A" * 17,
    "ASIA" + "A" * 16 + "z",
    "sk-" + "A" * 47,
    "sk-" + "svcacct-" + "A" * 19,
    "sk_" + "test_" + "A" * 15,
    "sk_" + "test_" + "A" * 16 + "-",
    "-----BEGIN PUBLIC " + "KEY-----",
    "/home/" + "<user>" + "/project",
    "/Users/" + "<name>",
    "/home/" + "~" + "/x",
    "C:" + BS + "Users" + BS + "Public" + BS + "x",
    "C:" + BS + "Users" + BS + "Default" + BS + "x",
    "C:" + BS + "Users" + BS + "Default User" + BS + "x",
    "C:" + BS + "Users" + BS + "All Users" + BS + "x",
    "C:" + BS + "Users" + BS + "~",
    "/srv/home/" + "alice",
    "/home//x",
    ip4(127, 0, 0, 1),
    ip4(169, 254, 10, 10),
    ip4(192, 0, 2, 1),
    ip4(198, 51, 100, 1),
    ip4(203, 0, 113, 1),
    ip6("fe80", "", "1"),
    ip6("", "", "1"),
    ip4(172, 15, 255, 255),
    ip4(172, 32, 0, 0),
    ip4(192, 169, 0, 1),
    ip4(11, 0, 0, 1),
    ip6("", "", "ffff", ip4(8, 8, 8, 8)),
    ip6("", "", "ffff", ip4(127, 0, 0, 1)),
    ip6("2001", "db8", "", "1"),
    "dev." + "azure.com/org/project/_git/repo",
]


def git_bytes(root: Path, *args: str, input: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        input=input, capture_output=True, creationflags=NO_WINDOW)
    assert result.returncode == 0, f"git {args}: {result.stderr!r}"
    return result.stdout


def git_text(root: Path, *args: str, input: bytes | None = None) -> str:
    return git_bytes(root, *args, input=input).decode("utf-8", "replace").strip()


def init_repo(tmp_path: Path, name: str = "repo") -> Path:
    root = tmp_path / name
    root.mkdir()
    git_text(root, "init", "--quiet", "--template=")
    git_text(root, "config", "user.email", "test@example.invalid")
    git_text(root, "config", "user.name", "Test")
    return root


def write(root: Path, relative: str, content: str | bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def valid_skill(name: str, description: str | None = None) -> str:
    if description is None:
        description = f"{name} does one thing."
    return (f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n")


def commit_all(root: Path, message: str = "change") -> str:
    git_text(root, "add", "-A")
    git_text(root, "commit", "--quiet", "-m", message)
    return git_text(root, "rev-parse", "HEAD")


def run_checker(root: Path, *args: str, env: dict[str, str] | None = None):
    process_env = dict(os.environ)
    process_env.update(env or {})
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW, env=process_env)


def assert_no_sample_leak(output: str, sample: str, min_len: int = 4) -> None:
    """No diagnostic may echo the value or any part of it."""
    for size in range(min_len, len(sample) + 1):
        for start in range(len(sample) - size + 1):
            part = sample[start:start + size]
            assert part not in output, f"diagnostic leaked {part!r}"


def _blob(root: Path, data: bytes) -> str:
    return git_text(root, "hash-object", "-w", "--stdin", input=data)


def _mktree(root: Path, records: list[tuple[str, str, str, str]]) -> str:
    payload = b"".join(
        f"{mode} {kind} {object_id}\t".encode("utf-8") + name.encode("utf-8") + b"\0"
        for mode, kind, object_id, name in records)
    return git_text(root, "mktree", "-z", input=payload)


def _build(root: Path, node: dict) -> str:
    records: list[tuple[str, str, str, str]] = []
    for name, value in node.items():
        if isinstance(value, dict):
            records.append(("040000", "tree", _build(root, value), name))
            continue
        if isinstance(value, tuple):
            mode, data = value
        else:
            mode, data = "100644", value
        if mode == "160000":
            records.append((mode, "commit", data.decode("ascii"), name))
        else:
            records.append((mode, "blob", _blob(root, data), name))
    return _mktree(root, records)


def _tree(root: Path, files: dict[str, object]) -> str:
    nodes: dict = {}
    for path, value in files.items():
        cursor = nodes
        parts = path.split("/")
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = value
    return _build(root, nodes)


def plumb_commit(root: Path, files: dict[str, object], parent: str | None = None,
                 message: str = "plumb") -> str:
    tree = _tree(root, files)
    args = ["commit-tree", tree]
    if parent is not None:
        args += ["-p", parent]
    args += ["-m", message]
    commit = git_text(root, *args)
    git_text(root, "update-ref", "HEAD", commit)
    return commit


def push_env(before: str, after: str) -> dict[str, str]:
    return {"GITHUB_EVENT_NAME": "push", "PUSH_BEFORE": before, "PUSH_AFTER": after}


def pr_env(base: str, head: str) -> dict[str, str]:
    return {"GITHUB_EVENT_NAME": "pull_request",
            "PR_BASE_SHA": base, "PR_HEAD_SHA": head}
