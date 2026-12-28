"""Provision the dedicated Pi trial account and sandbox in an existing WSL distro."""

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from run_necessity_eval import EVALS, PI_ENV_MODEL, PI_ENV_PROVIDER, pi_provider, pi_target, run_process, wsl_pi


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wsl-distro", default=wsl_pi.DISTRO)
    parser.add_argument("--pi-version", default="1.6.0")
    parser.add_argument("--model", help=f"Pi model id or <provider>/<model> (env {PI_ENV_MODEL})")
    parser.add_argument("--pi-provider", help=f"Pi provider in ~/.pi/agent/models.json (env {PI_ENV_PROVIDER})")
    args = parser.parse_args()
    if os.name != "nt":
        print("Pi WSL setup: skipped; Windows-only")
        return 0
    wsl = shutil.which("wsl.exe")
    if not wsl or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.pi_version):
        parser.error("setup requires wsl.exe and a numeric Pi release version")
    wsl = Path(wsl).absolute()
    try:
        provider, model = pi_target(args.pi_provider, args.model)
    except ValueError as error:
        parser.error(str(error))
    try:
        files, keys, secrets = pi_provider(provider, model)
        if missing := sorted(key for key in keys if key not in os.environ):
            parser.error(f"missing Pi credential environment variables: {', '.join(missing)}")
        probe_files = []
        if env_probe := os.environ.get("HOA_WSL_PROBE_FILE", "").strip():
            probe_files.append(env_probe)
        readme = EVALS.parent / "README.md"
        if readme.is_file():
            readme_wsl = run_process(wsl_pi.wsl_command(wsl, args.wsl_distro, "/usr/bin/wslpath", "-a", "-u", readme),
                                     capture_output=True, check=True, timeout=30)
            if readme_path := readme_wsl.stdout.strip():
                probe_files.append(readme_path)
        config = {"files": files, "model": model, "env": {key: os.environ[key] for key in keys},
                  "secrets": sorted({value for value in secrets if value}),
                  "probe_files": probe_files}
        source = run_process(wsl_pi.wsl_command(wsl, args.wsl_distro, "/usr/bin/wslpath", "-a", "-u",
                                               EVALS / "wsl_pi.py"), capture_output=True, check=True, timeout=30)
        command = wsl_pi.wsl_command(wsl, args.wsl_distro, wsl_pi.PYTHON, "-I", source.stdout.strip(),
                                     "--setup", args.pi_version)
        run_process(command, input=json.dumps(config), cwd=EVALS, check=True, timeout=300)
        sandbox = wsl_pi.WslPi(run_process, wsl, args.wsl_distro, EVALS)
        print(json.dumps(sandbox.call("--probe")))
    except json.JSONDecodeError:
        parser.exit(2, "Pi WSL setup failed: JSONDecodeError\n")
    except ValueError as error:
        parser.exit(2, f"Pi WSL setup failed: {error}\n")
    except (OSError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Pi WSL setup failed: {type(error).__name__}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
