#!/usr/bin/env python3
"""Render the post_tool_call audit trail as a human-readable ZH view.

Reads $HERMES_HOME/logs/activity.jsonl (written by activity-log.py hook) plus each profile's own
trail under $HERMES_HOME/profiles/*/logs/activity.jsonl, and prints a compact summary: header,
tool mix, profile mix, busiest sessions, and the most recent calls.
Prints NOTHING when there is no activity in the window, so a caller stays silent.

Usage: activity-view.py [--days N] [--top K] [--profile P] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
from collections import Counter


def home() -> pathlib.Path:
    env = os.environ.get("HERMES_HOME")
    return pathlib.Path(env) if env else pathlib.Path.home() / ".hermes"


def log_paths() -> list[pathlib.Path]:
    """The default home's trail plus every profile's (a profile with its own hook writes into its
    own HERMES_HOME). Missing files are skipped, so this is correct before those hooks exist."""
    base = home()
    paths = [base / "logs" / "activity.jsonl"]
    profiles = base / "profiles"
    if profiles.is_dir():
        for entry in sorted(profiles.iterdir()):
            paths.append(entry / "logs" / "activity.jsonl")
    return paths


def parse_ts(value: str) -> float | None:
    """Epoch seconds from an ISO-ish ts ('2026-12-10T08:52:14+0800'); None when unparseable."""
    try:
        return time.mktime(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def load(days: float, profile: str | None) -> list[dict]:
    cutoff = time.time() - days * 86400
    rows: list[dict] = []
    for path in log_paths():
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            epoch = parse_ts(rec.get("ts", ""))
            if epoch is None or epoch < cutoff:
                continue
            if profile and rec.get("profile") != profile:
                continue
            rec["_epoch"] = epoch
            rows.append(rec)
    rows.sort(key=lambda r: r["_epoch"])
    return rows


def _hm(epoch: float) -> str:
    return time.strftime("%H:%M", time.localtime(epoch))


def _mix(counter: Counter, limit: int) -> str:
    return " · ".join(f"{k}×{v}" for k, v in counter.most_common(limit))


def render(rows: list[dict], days: float, top: int) -> str:
    if not rows:
        return ""
    tools: Counter = Counter()
    profiles: Counter = Counter()
    sessions: dict[str, list[dict]] = {}
    for rec in rows:
        tools[rec.get("tool") or "-"] += 1
        profiles[rec.get("profile") or "-"] += 1
        sessions.setdefault(rec.get("session") or "-", []).append(rec)

    window = f"近 {days:g} 天"
    out = [f"Activity {window}：{len(rows)} 次工具调用 · {len(sessions)} 个会话",
           f"工具：{_mix(tools, 6)}",
           f"profile：{_mix(profiles, 6)}"]

    busy = sorted(sessions.items(), key=lambda kv: -len(kv[1]))[:top]
    if busy:
        out.append(f"最忙会话（前 {len(busy)}）：")
        for sid, recs in busy:
            span = _hm(recs[0]["_epoch"]) if len(recs) == 1 else f"{_hm(recs[0]['_epoch'])}→{_hm(recs[-1]['_epoch'])}"
            mix = Counter(r.get("tool") or "-" for r in recs)
            out.append(f"  {sid} · {len(recs)} 次 · {span} · {_mix(mix, 4)}")

    out.append("最近：")
    for rec in rows[-5:]:
        target = (rec.get("target") or "")[:60]
        out.append(f"  {_hm(rec['_epoch'])} {rec.get('tool') or '-'} {rec.get('profile') or '-'} "
                   f"{rec.get('cwd') or '-'} {target}".rstrip())
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the activity.jsonl audit trail.")
    parser.add_argument("--days", type=float, default=1.0)
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    rows = load(args.days, args.profile)
    if args.json:
        if rows:
            for rec in rows:
                rec.pop("_epoch", None)
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    text = render(rows, args.days, args.top)
    if text:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
