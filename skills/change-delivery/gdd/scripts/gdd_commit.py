"""Git worktree scope sealing, hygiene checks, gate execution, and push for `gdd.py commit`."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import tempfile
import time
from pathlib import Path
from subprocess import CalledProcessError

import agent_run
import check_workspace_hygiene
import gdd_process
import skill_config
import stage_result

from gdd_plan import (
    LedgerError,
    base_ref,
    config,
    configured_gates,
    ledger_append,
)
from gdd_launch import active_runs

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


class CommitRefusal(Exception):
    def __init__(self, code, detail, exit_code=3):
        super().__init__(detail)
        self.code = code
        self.exit_code = exit_code


def process_detail(proc):
    detail = proc.stderr or proc.stdout
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", "replace")
    return (detail or f"exit {proc.returncode}").strip()


def git_inventory(repo):
    data = gdd_process.run(
        [
            "git",
            "--no-optional-locks",
            "-C",
            repo,
            "status",
            "--porcelain=v1",
            "-z",
            "-uall",
            "--no-renames",
            "--ignore-submodules=none",
        ],
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    return [(entry[:2], entry[3:]) for entry in data.split("\0") if entry]


def pending_paths(inventory, excluded=()):
    return {path for _, path in inventory} - set(excluded)


def scope_tool():
    configured = config("GDD_WORKTREE_SCOPE", default="", allow_repo=False)
    skill_dir = os.path.dirname(SCRIPT_DIR)
    if configured:
        resolved = os.path.expanduser(configured)
        if not os.path.isabs(resolved):
            resolved = os.path.normpath(os.path.join(skill_dir, resolved))
        if not os.path.isfile(resolved):
            raise skill_config.ConfigError(
                f"GDD_WORKTREE_SCOPE does not resolve to a file: {resolved}"
            )
        return resolved
    # Default: the bundled scripts/worktree-scope.py, which ships with gdd, then the
    # flat-installed accept-handoff sibling as fallback.
    candidates = (
        os.path.normpath(os.path.join(SCRIPT_DIR, "worktree-scope.py")),
        os.path.normpath(os.path.join(skill_dir, "..", "accept-handoff", "scripts", "worktree-scope.py")),
    )
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    raise skill_config.ConfigError(
        f"GDD_WORKTREE_SCOPE does not resolve to a file (tried: {', '.join(candidates)})"
    )


def scope_run(tool, repo, goal, verb, *options, env=None):
    return gdd_process.run(
        [
            agent_run.interpreter(),
            tool,
            verb,
            "--repo",
            repo,
            "--label",
            goal,
            "--json",
            *options,
        ],
        capture_output=True,
        text=True,
        env=env,
    )


def scope_status(tool, repo, goal):
    proc = scope_run(tool, repo, goal, "status")
    if proc.returncode == 2 and proc.stderr.startswith("worktree-scope: no state for "):
        return None
    proc.check_returncode()
    status = json.loads(proc.stdout)
    return status if status["baseline"] else None


def scope_diff(tool, repo, goal, *, preview_state=None):
    if preview_state is None:
        proc = scope_run(tool, repo, goal, "diff")
    else:
        # The scope tool saves its diff; a preview must leave the real state unchanged.
        source = Path(preview_state)
        with tempfile.TemporaryDirectory(prefix="gdd-scope-preview-") as directory:
            copy = Path(directory, source.parent.name, source.name)
            copy.parent.mkdir()
            shutil.copyfile(source, copy)
            proc = scope_run(
                tool,
                repo,
                goal,
                "diff",
                "--state-file",
                directory,
                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            )
    proc.check_returncode()
    return json.loads(proc.stdout)


def _load_purposes(result_paths):
    purposes = {}
    if not result_paths:
        return purposes
    schema = json.loads(Path(stage_result.SCHEMA).read_text(encoding="utf-8"))
    for result in result_paths:
        try:
            changes = json.loads(Path(result).read_text(encoding="utf-8"))[
                "changed_files"
            ]
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise CommitRefusal("INVALID_INPUT", f"{result}: {exc}", 2) from exc
        problem = stage_result.error(
            changes, schema["properties"]["changed_files"], "changed_files"
        )
        if problem:
            raise CommitRefusal("INVALID_INPUT", f"{result}: {problem}", 2)
        for change in changes:
            purpose = " ".join(change["purpose"].splitlines()).strip()
            if purpose or change["path"] not in purposes:
                purposes[change["path"]] = purpose
    return purposes


def _run_gates(repo, gates, report, evidence):
    from nonconvergence import record_operator_gate

    env = agent_run.child_env(())
    for command in gates:
        start = time.monotonic()
        argv = None
        gate = execution_argv = None
        try:
            argv = shlex.split(command, posix=True) or None
            if not argv or not argv[0].strip() or any("\0" in token for token in argv):
                argv = None
                raise ValueError("invalid command")
            name = os.path.expanduser(argv[0])
            if os.path.dirname(name):
                binary = name
            else:
                # The gate runs in the repo, so a relative PATH entry (and the current directory
                # that Windows searches first) is relative to the repo, not to the caller.
                with contextlib.chdir(repo):
                    binary = shutil.which(name, path=env.get("PATH"))
            binary = binary and os.path.join(repo, binary)
            if not binary or not os.path.isfile(binary):
                raise FileNotFoundError(f"gate executable not found: {name}")
            if problem := agent_run.shim_hazard(binary, argv[1:]):
                raise ValueError(problem)
            execution_argv = agent_run.command_prefix(binary) + argv[1:]
            gate = gdd_process.run(execution_argv, cwd=repo, env=env, capture_output=True)
            rc, detail = gate.returncode, process_detail(gate)
        except OSError as exc:
            rc, detail = 127, str(exc)
        except ValueError as exc:
            rc, detail = 2, str(exc)
        report["gates"].append(
            dict(command=command, argv=list(argv) if argv is not None else None,
                 exit_code=rc, duration_s=time.monotonic() - start)
        )
        record_operator_gate(evidence, argv, gate, execution_argv=execution_argv)
        if rc:
            raise CommitRefusal("GATE_FAILED", f"{command} rc={rc}: {detail}", 4)


def run_commit(args, repo, report):
    def run_git(*argv, check=True, **options):
        return gdd_process.run(
            ["git", "-C", repo, *argv], capture_output=True, check=check, **options
        )

    def git_text(*argv):
        return run_git(*argv).stdout.decode("utf-8").strip()

    def diff_paths(*argv):
        return set(
            run_git("diff", "--name-only", "-z", "--no-renames", *argv, "--")
            .stdout.decode("utf-8")
            .split("\0")
        ) - {""}

    def refuse_paths(code, paths):
        raise CommitRefusal(code, ", ".join(sorted(paths)))

    if running := active_runs(repo):
        raise CommitRefusal("ACTIVE_RUN", ", ".join(name for name, _ in running))
    fetched = run_git("fetch", "--", args.remote, check=False)
    if fetched.returncode:
        raise CommitRefusal("FETCH_FAILED", process_detail(fetched))
    main_ref = base_ref(repo, remote=args.remote, flag=args.base_branch)
    main = git_text("rev-parse", "--verify", main_ref)
    report["oid"] = git_text("rev-parse", "HEAD")
    merged = run_git("merge-base", report["oid"], main, check=False)
    if merged.returncode != 1:
        merged.check_returncode()
    report["base"] = merged.stdout.decode("ascii").strip() or None
    if report["base"] != main:
        raise CommitRefusal(
            "BEHIND_MAIN", f"merge base {report['base']} != {main_ref} ({main})"
        )
    report["branch"] = git_text("branch", "--show-current") or None
    if not report["branch"]:
        raise CommitRefusal("DETACHED_HEAD", "HEAD is not on a branch")

    tool = scope_tool()
    status = scope_status(tool, repo, args.goal)
    if not status:
        raise CommitRefusal("NO_BASELINE", f"no scope snapshot for label {args.goal!r}")
    baseline = status["baseline"]
    if baseline["head"] != main:
        raise CommitRefusal(
            "BASELINE_MISMATCH", f"snapshot {baseline['head']} != merge base {main}"
        )
    scope = scope_diff(tool, repo, args.goal)
    if scope["overlapping_paths"] and not args.accept_overlap:
        refuse_paths("OVERLAP", scope["overlapping_paths"])

    hygiene_violations = check_workspace_hygiene.check_repo_hygiene(
        repo, slug=str(args.goal)
    )
    if hygiene_violations:
        raise CommitRefusal(
            "WORKSPACE_HYGIENE", "; ".join(v.message for v in hygiene_violations)
        )

    inventory = git_inventory(repo)
    pending = pending_paths(inventory, scope["excluded_preexisting_paths"])
    purposes = _load_purposes(args.result)
    if unexplained := {path for path in pending if not purposes.get(path)}:
        refuse_paths("UNEXPLAINED_CHANGE", unexplained)
    if extra := purposes.keys() - pending:
        committed = diff_paths(main, report["oid"])
        if phantom := extra - committed:
            refuse_paths("PHANTOM_CHANGE", phantom)

    staged = {path for code, path in inventory if code[0] != " " and code != "??"}
    unresolved = {
        path
        for code, path in inventory
        if code in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
    }
    if mismatch := (staged - pending) | unresolved:
        refuse_paths("INDEX_MISMATCH", mismatch)
    unstaged = {path for code, path in inventory if path in pending and code[1] != " "}
    partial = staged & unstaged
    if partial and (vanishing := partial - diff_paths("HEAD")):
        refuse_paths("INDEX_MISMATCH", vanishing)

    gates = []
    if not args.no_push:
        gates = args.gate or configured_gates(repo=repo)
        if not gates:
            raise CommitRefusal(
                "NO_GATES", "supply --gate or configure GDD_GATES before pushing"
            )
        baseline_paths = {entry["path"] for entry in baseline["entries"]}
        if baseline_dirt := (pending_paths(inventory) & baseline_paths) - pending:
            refuse_paths("BASELINE_DIRT", baseline_dirt)

    paths = [{"path": path, "purpose": purposes[path]} for path in sorted(pending)]
    if pending:
        try:
            subject = (
                args.message
                if args.message is not None
                else Path(args.message_file).read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError) as exc:
            raise CommitRefusal("INVALID_INPUT", str(exc), 2) from exc
        subject = subject.strip()
        if not subject or len(subject.splitlines()) != 1:
            raise CommitRefusal(
                "INVALID_INPUT", "commit subject must be one non-empty line", 2
            )
        if unstaged:
            added = run_git(
                "--literal-pathspecs",
                "add",
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                input=("\0".join(sorted(unstaged)) + "\0").encode("utf-8"),
                check=False,
            )
            if added.returncode and partial:
                raise CommitRefusal(
                    "INDEX_MISMATCH",
                    f"{', '.join(sorted(partial))}: {process_detail(added)}",
                )
            added.check_returncode()
        if mismatch := diff_paths("--cached") ^ pending:
            refuse_paths("INDEX_MISMATCH", mismatch)

    seal = scope_run(
        tool,
        repo,
        args.goal,
        "seal",
        "--index",
        *(["--accept-overlap"] if args.accept_overlap else []),
    )
    if seal.returncode:
        raise CommitRefusal("SEAL_FAILED", process_detail(seal))
    report["scope_sha"] = json.loads(seal.stdout)["commit_seal"]["scope_sha"]
    if pending:
        with tempfile.TemporaryDirectory(prefix="gdd-commit-") as directory:
            message = Path(directory) / "message.txt"
            body = "\n".join(f"- {row['path']}: {row['purpose']}" for row in paths)
            message.write_text(f"{subject}\n\n{body}\n", encoding="utf-8")
            run_git("commit", "-F", str(message))
        report["committed"] = True
        report["paths"] = paths
        report["oid"] = git_text("rev-parse", "HEAD")

    oid = report["oid"]
    verified = scope_run(tool, repo, args.goal, "verify", "--commit", oid)
    if verified.returncode == 1:
        drift = json.loads(verified.stdout)["drift"]
        raise CommitRefusal(
            "SCOPE_DRIFT", ", ".join(f"{row['kind']} {row['path']}" for row in drift), 1
        )
    verified.check_returncode()
    report["scope_sha"] = json.loads(verified.stdout)["scope_sha"]

    remaining = git_inventory(repo)
    if args.no_push:
        if remaining:
            scope = scope_diff(tool, repo, args.goal)
            if leftovers := pending_paths(
                remaining, scope["excluded_preexisting_paths"]
            ):
                refuse_paths("LEFTOVERS", leftovers)
        return

    if leftovers := pending_paths(remaining):
        refuse_paths("LEFTOVERS", leftovers)

    from nonconvergence import capture_operator_gates

    evidence = None
    try:
        with capture_operator_gates(repo, args.goal, "commit", oid, len(gates)) as evidence:
            _run_gates(repo, gates, report, evidence)
    finally:
        if evidence:
            report["gate_evidence"] = evidence
    if (head := git_text("rev-parse", "HEAD")) != oid:
        raise CommitRefusal("HEAD_MOVED", f"verified {oid}, found {head} after gates")
    if leftovers := pending_paths(git_inventory(repo)):
        refuse_paths("LEFTOVERS", leftovers)
    post_gate_hygiene = check_workspace_hygiene.check_repo_hygiene(
        repo, slug=str(args.goal)
    )
    if post_gate_hygiene:
        raise CommitRefusal(
            "WORKSPACE_HYGIENE", "; ".join(v.message for v in post_gate_hygiene)
        )
    pushed = run_git(
        "push", "--", args.remote, f"{oid}:refs/heads/{report['branch']}", check=False
    )
    if pushed.returncode:
        raise CommitRefusal("PUSH_FAILED", process_detail(pushed), 5)
    report["pushed"] = True


def execute_commit(args):
    report = dict(
        ok=False,
        error_code=None,
        exit=0,
        detail="",
        branch=None,
        base=None,
        oid=None,
        scope_sha=None,
        committed=False,
        paths=[],
        gates=[],
        pushed=False,
    )
    repo = None
    try:
        root = gdd_process.run(
            ["git", "-C", args.repo, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=True,
        )
        repo = os.path.realpath(root.stdout.strip())
        run_commit(args, repo, report)
    except CommitRefusal as exc:
        report.update(error_code=exc.code, exit=exc.exit_code, detail=str(exc))
    except CalledProcessError as exc:
        code = "GIT_ERROR" if exc.cmd[0] == "git" else "SCOPE_FAILED"
        report.update(
            error_code=code,
            exit=2,
            detail=f"{' '.join(exc.cmd)}: {process_detail(exc)}",
        )
    except (OSError, ValueError, KeyError, TypeError, skill_config.ConfigError) as exc:
        report.update(error_code="INVALID_INPUT", exit=2, detail=str(exc))
    if repo is not None:
        base, oid, scope = (report[key] or "-" for key in ("base", "oid", "scope_sha"))
        pushed = "yes" if report["pushed"] else "no"
        note = (
            f"exit={report['exit']} code={report['error_code'] or 'ok'} "
            f"head={oid[:7]} scope={scope[:12]} pushed={pushed}"
        )
        gates = ";".join(
            f"{gate['command']} rc={gate['exit_code']}" for gate in report["gates"]
        )
        try:
            ledger_append(
                repo,
                args.goal,
                "commit",
                base,
                oid,
                gates.replace("\0", r"\0"),  # The ledger receives this as a CLI argument.
                note=note,
            )
        except (LedgerError, OSError, skill_config.ConfigError) as exc:
            if report["exit"]:
                report["detail"] += f"\n{exc}"
            else:
                report.update(error_code="LEDGER_FAILED", exit=5, detail=str(exc))
    report["ok"] = report["exit"] == 0
    if args.json:
        print(json.dumps(report))
    else:
        print(f"commit: {report['error_code'] or 'ok'} (exit={report['exit']})")
        for key in ("branch", "base", "oid", "scope_sha", "committed", "pushed"):
            print(f"{key}: {report[key] if report[key] is not None else '-'}")
        for row in report["paths"]:
            print(f"- {row['path']}: {row['purpose']}")
        for gate in report["gates"]:
            print(
                f"gate: {gate['command']} rc={gate['exit_code']} ({gate['duration_s']:.3f}s)"
            )
        if report["detail"]:
            print(report["detail"])
    return report["exit"]
