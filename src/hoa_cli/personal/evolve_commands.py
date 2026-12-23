"""CLI for skill evolution, recurrence measurement, and exact rollback."""

from __future__ import annotations

import argparse
from pathlib import Path

from .commands import _emit, _proposal_input, _source_path
from .rules import PREFERENCE_HELP, TRIGGER_HELP


def _plan(args: argparse.Namespace) -> int:
    from ..mirror.recurrence import read_recurrence_profile
    from .evolve import Composition, evolve_proposal
    from .proposal import load_proposal
    from .skillfile import PersonalError, validate_slug

    applying = args.evolution_command == "apply"
    if applying and not args.accept:
        raise PersonalError(
            "explicit --accept is required to apply an evolution; no files written"
        )
    if bool(args.baseline_profile) != bool(args.signal) or (
        applying and not args.baseline_profile
    ):
        raise PersonalError(
            "pass --baseline-profile and --signal together; both are required to apply"
        )
    if args.signal_kind is not None and not args.signal:
        raise PersonalError("--signal-kind requires --signal")
    if not args.create and (args.capability or args.trigger or args.preference):
        raise PersonalError(
            "--capability, --trigger, and --preference are only valid with --create"
        )
    if args.source is not None and not (args.create or args.merge):
        raise PersonalError("--source requires --create or --merge")
    merge = tuple(
        dict.fromkeys(
            validate_slug(part.strip(), label="merge capability")
            for value in args.merge
            for part in value.split(",")
        )
    )
    record = load_proposal(args.file, proposal_id=args.proposal_id)
    baseline = (
        read_recurrence_profile(
            args.baseline_profile,
            args.signal,
            signal_kind=args.signal_kind,
            require_signal=True,
        )
        if args.baseline_profile
        else None
    )
    result = evolve_proposal(
        record,
        dest=args.dest,
        name=args.name,
        baseline=baseline,
        apply=applying,
        composition=Composition(
            create=args.create,
            merge=merge,
            capabilities=tuple(args.capability),
            triggers=tuple(args.trigger),
            preferences=tuple(args.preference),
            source=args.source,
        ),
    )
    if result["already_adopted"]:
        human = f"proposal {result['proposal_id']} already active on {result['target_skill']}"
    elif applying:
        human = f"applied {result['proposal_id']} to {result['target_skill']} (snapshot {result['snapshot']['id']})"
    else:
        human = f"validated {result['proposal_id']} on {result['target_skill']} using deterministic routing replay"
    check = result["routing_check"]
    if check is not None and not result["already_adopted"]:
        human += f"\n{'installed' if applying else 'would install'} routing check in the personal manifest: {check['label']}"
    if args.evolution_command != "validate":
        human = result["diff"] + human
    _emit(result, args, human)
    return 0


def _load_adoption(args: argparse.Namespace, root: Path):
    from .evolve import adoption_receipt, target_name
    from .proposal import load_proposal
    from .skillfile import PersonalError, entry_path, load_manifest, validate_slug

    record = load_proposal(args.file, proposal_id=args.proposal_id)
    name = target_name(record, args.name)
    directory = entry_path(root, name)
    if args.snapshot is not None:
        validate_slug(args.snapshot, label="snapshot ID")
    manifest = load_manifest(directory)
    selected = adoption_receipt(record, manifest, args.snapshot)
    if selected is None or "baseline" not in selected[1]:
        raise PersonalError(
            f"{directory}: no active evolution adoption matches this exact record and snapshot"
        )
    return directory, manifest, selected


def _rollback(args: argparse.Namespace) -> int:
    from .mutation import PersonalWrite, plan_snapshot_rollback, run_personal_write
    from .skillfile import PersonalError

    if not args.accept:
        raise PersonalError(
            "explicit --accept is required to roll back an evolution; no files written"
        )

    def plan(operation: PersonalWrite) -> dict:
        directory, manifest, (_, receipt, snapshot) = _load_adoption(
            args, operation.root
        )
        outcome = plan_snapshot_rollback(
            operation, directory, manifest, snapshot["id"], evolution=True
        )
        return {
            "ok": True,
            "proposal_id": receipt["proposal_id"],
            "target_skill": directory.name,
            "snapshot_id": snapshot["id"],
            "restored": outcome["restored"],
            "removed_siblings": outcome["removed_siblings"],
            "rolled_back": True,
        }

    result = run_personal_write(args.dest, "rollback", plan)
    _emit(
        result,
        args,
        f"rolled back {result['proposal_id']} on {result['target_skill']} to {result['snapshot_id']}",
    )
    return 0


def _measure(args: argparse.Namespace) -> int:
    from .mutation import run_personal_write

    result = run_personal_write(
        args.dest,
        "measure",
        lambda operation: _measure_adoption(args, operation),
        write=args.accept,
    )
    delta = result["rate_delta"]
    rates = (
        f" ({result['baseline']['rate']:.1%} → {result['post']['rate']:.1%})"
        if delta is not None
        else " (no comparable rate)"
    )
    _emit(
        result,
        args,
        f"{result['signal_kind']}:{result['signal']}: recurrence {result['outcome']}{rates}; observational, not causal",
    )
    return 0


def _measure_adoption(args: argparse.Namespace, operation) -> dict:
    from ..mirror.recurrence import read_recurrence_profile
    from .skillfile import (
        PersonalError,
        ensure_evolution_state,
        verify_manifest,
    )

    directory, manifest, (index, receipt, snapshot) = _load_adoption(
        args, operation.root
    )
    ensure_evolution_state(directory, manifest, snapshot)
    baseline = receipt["baseline"]
    if not baseline.get("signal_kind"):
        raise PersonalError(
            "adopted baseline has no signal kind; roll back and adopt with a regenerated profile"
        )
    post = read_recurrence_profile(
        args.post_profile,
        baseline["signal"],
        signal_kind=baseline["signal_kind"],
        expected_sources=baseline.get("detection_sources", []),
    )
    if baseline["unit"] != post["unit"]:
        raise PersonalError(
            "post profile must measure the adopted baseline's recurrence unit"
        )
    if baseline["data_origin"] != post["data_origin"]:
        raise PersonalError("baseline and post profile data_origin must match")
    if not set(baseline["population"]).isdisjoint(post["population"]):
        raise PersonalError(
            "baseline and post recurrence populations overlap; supply independent sessions"
        )
    before, after = baseline["rate"], post["rate"]
    delta = None if before is None or after is None else after - before
    outcome = (
        "unknown"
        if delta is None
        else "reduced"
        if delta < 0
        else "increased"
        if delta > 0
        else "unchanged"
    )
    measurement = {
        "data_origin": baseline["data_origin"],
        "signal": baseline["signal"],
        "signal_kind": baseline["signal_kind"],
        "unit": baseline["unit"],
        "baseline": baseline,
        "post": post,
        "rate_delta": delta,
        "outcome": outcome,
        "causal_effect_established": False,
    }
    persisted = measurement in receipt.get("measurements", [])
    if args.accept and not persisted:
        verify_manifest(directory, manifest)
        adoptions = manifest["proposal_adoptions"].copy()
        adoptions[index] = dict(
            receipt, measurements=[*receipt.get("measurements", []), measurement]
        )
        operation.update_entry(
            directory, manifest, dict(manifest, proposal_adoptions=adoptions), {}, {}
        )
        persisted = True
    return {
        "ok": True,
        "proposal_id": receipt["proposal_id"],
        "target_skill": directory.name,
        "snapshot_id": snapshot["id"],
        "persisted": persisted,
        **measurement,
    }


def register(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    evolve = commands.add_parser(
        "evolve", help="preview, adopt, reverse, and measure skill evolutions"
    )
    verbs = evolve.add_subparsers(dest="evolution_command", required=True)
    for verb, help_text in (
        ("validate", "validate an evolution against existing routing and composition"),
        (
            "preview",
            "show the exact planned skill and package changes without adopting",
        ),
        ("apply", "validate and explicitly adopt an evolution"),
        ("rollback", "restore the exact state before the latest evolution adoption"),
        (
            "measure",
            "compare independent post-adoption recurrence to the stored baseline",
        ),
    ):
        cmd = verbs.add_parser(verb, help=help_text)
        _proposal_input(cmd)
        cmd.add_argument("--dest", required=True, type=Path, help="host skills root")
        cmd.add_argument(
            "--name", help="target skill when the proposal does not select one"
        )
        cmd.add_argument("--json", action="store_true", help="emit JSON output")
        if verb in ("apply", "rollback", "measure"):
            cmd.add_argument(
                "--accept",
                action="store_true",
                help="explicitly authorize writing the change",
            )
        if verb in ("validate", "preview", "apply"):
            lifecycle = cmd.add_mutually_exclusive_group()
            lifecycle.add_argument(
                "--create", action="store_true", help="compose a new named entry skill"
            )
            lifecycle.add_argument(
                "--merge",
                action="append",
                default=[],
                metavar="CAPABILITY",
                help="compose an extra capability by reference (repeatable)",
            )
            cmd.add_argument(
                "--capability",
                action="append",
                default=[],
                help="capability for --create (repeatable)",
            )
            cmd.add_argument(
                "--trigger",
                action="append",
                default=[],
                help=TRIGGER_HELP,
            )
            cmd.add_argument(
                "--preference",
                action="append",
                default=[],
                help=PREFERENCE_HELP,
            )
            cmd.add_argument(
                "--source",
                type=_source_path,
                help="skill catalog for --create or --merge",
            )
            cmd.add_argument(
                "--baseline-profile",
                type=Path,
                help="baseline hoa.mirror.profile.v1 JSON",
            )
            cmd.add_argument(
                "--signal", help="stable recurrence signal from the baseline profile"
            )
            cmd.add_argument(
                "--signal-kind", help="required when the signal ID is shared"
            )
            cmd.set_defaults(func=_plan)
        else:
            cmd.add_argument(
                "--snapshot", help="select the receipt's exact snapshot ID"
            )
            cmd.set_defaults(func=_rollback if verb == "rollback" else _measure)
            if verb == "measure":
                cmd.add_argument(
                    "--post-profile",
                    required=True,
                    type=Path,
                    help="independent post-adoption profile JSON",
                )
