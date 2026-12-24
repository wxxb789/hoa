"""Run the fixed, two-turn DeepSeek Flash suffix A/B on an authenticated OMP route."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRIAL = HERE / "trial_specs" / "dsv41f-suffix-ab.json"
EXTENSION = HERE.parent / "extensions" / "dsv41f-enhance" / "adapters" / "pi-family.ts"
USAGE_KEYS = ("input", "output", "cacheRead", "cacheWrite")


def call(args, cwd, env, expected):
    start = time.perf_counter()
    result = subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, encoding="utf-8", timeout=70, check=True
    )
    elapsed = round(time.perf_counter() - start, 3)
    events = (json.loads(line) for line in result.stdout.splitlines() if line)
    (assistant,) = (
        event["message"]
        for event in events
        if event["type"] == "message_end" and event["message"]["role"] == "assistant"
    )
    if assistant["stopReason"] != "stop":
        raise ValueError(f"unexpected stop reason: {assistant['stopReason']}")
    answer = "".join(part["text"] for part in assistant["content"] if part["type"] == "text")
    try:
        correct = json.dumps(json.loads(answer)) == json.dumps(expected)
    except json.JSONDecodeError:
        correct = False
    usage = assistant["usage"]
    counters = {key: usage[key] for key in USAGE_KEYS}
    if any(type(value) is not int or value < 0 for value in counters.values()):
        raise ValueError(f"invalid OMP usage counters: {counters}")
    return {
        "correct": correct,
        "elapsed_s": elapsed,
        **counters,
        "cost_usd": usage["cost"]["total"],
        "observed_model": assistant["model"],
        "observed_provider": assistant["provider"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="authenticated OMP provider/DeepSeek Flash route")
    parser.add_argument("--omp", default="omp", help="OMP executable (default: omp)")
    args = parser.parse_args()
    trial = json.loads(TRIAL.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="hoa-flash-ab-") as design:
        sandbox = Path(design)
        for index, task in enumerate(trial["tasks"]):
            order = ("off", "on") if index % 2 == 0 else ("on", "off")
            for arm in order:
                cell = sandbox / f"{task['id']}-{arm}"
                cell.mkdir()
                state = cell / "state"
                env = {**os.environ, "HOA_DSV41F_STEER": arm, "HOA_DSV41F_DEBUG": "1", "XDG_STATE_HOME": str(state)}
                env.pop("HOA_DSV41F_ENHANCE_DISABLE", None)
                command = [
                    args.omp, "--print", "--mode", "json", "--model", args.model, "--thinking", "high",
                    "--system-prompt", trial["system_prompt"], "--no-context-files", "--no-rules", "--no-skills",
                    "--no-extensions", "--extension", str(EXTENSION), "--no-lsp", "--offline", "--no-prewalk",
                    "--tools", "read", "--approval-mode", "always-ask", "--only-mcp", "none",
                    "--session-dir", str(cell / "sessions"), "--session-id", str(uuid.uuid4()),
                    "--max-time", "60", "--max-cost", "0.05",
                ]
                log = state / "hoa" / "dsv41f" / "steering.jsonl"
                samples = []
                for turn_no, turn in enumerate(task["turns"], 1):
                    sample = call([*command, turn["prompt"]], cell, env, turn["expected"])
                    if sample["observed_provider"] + "/" + sample["observed_model"] != args.model:
                        raise ValueError(f"unexpected route in {task['id']} {arm} turn {turn_no}")
                    records = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
                    if len(records) != (turn_no if arm == "on" else 0):
                        raise ValueError(f"steering treatment not observed in {task['id']} {arm} turn {turn_no}")
                    samples.append({"task": task["id"], "suffix": arm, "turn": turn_no, **sample})
                (session,) = (cell / "sessions").rglob("*.jsonl")
                observed = [
                    "".join(part["text"] for part in message["content"] if part["type"] == "text")
                    for row in map(json.loads, session.read_text(encoding="utf-8").splitlines())
                    if row["type"] == "message" and (message := row["message"])["role"] == "user"
                ]
                if observed != [turn["prompt"] for turn in task["turns"]]:
                    raise ValueError(f"session did not preserve bare user turns in {task['id']} {arm}")
                for sample in samples:
                    print(json.dumps(sample), flush=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"OMP exited with {error.returncode}: {error.stderr.strip()}")
