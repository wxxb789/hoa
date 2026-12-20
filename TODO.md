# Maintenance

- **Compatibility candidates:** Check external callers before removing the hidden `start` flags
  registered in `main` in [agent_run.py](skills/gdd/gdd/scripts/agent_run.py). The
  [OMP route](skills/gdd/gdd/scripts/routes/omp.py) accepts `--backend` (warns)
  and forwards `--profile`; the [DSH route](skills/gdd/gdd/scripts/routes/dsh.py)
  accepts `--session-id` as a resume alias. The tracked direct calls are in
  `test_legacy_start_flags` in the respective route suites.
- **Keep the OMP forwarder:** `skills/gdd/gdd/scripts/omp-run.sh` is a documented POSIX
  entry point in [gdd's OMP route dispatch rules](skills/gdd/gdd/references/routes/omp.md#dispatch).
  See `test_t15_omp_headless_forwarder_resolves_the_sibling_runner` in
  [test_agent_run.py](skills/gdd/gdd/scripts/tests/test_agent_run.py).
- **2027-04: Ubuntu 22.04 leaves standard support.** Raise `TMUX_MIN_VERSION` to 24.04's 3.4
  in [agent_run.py](skills/gdd/gdd/scripts/agent_run.py). Update the 3.2a documentation in
  [transport.md](skills/gdd/gdd/references/transport.md#headless-platform-rules),
  [run-failure-modes.md](skills/gdd/gdd/references/run-failure-modes.md) (detach-mode table),
  [omp.md](skills/gdd/gdd/references/routes/omp.md#dispatch),
  and [dsh/configuration.md](skills/gdd/gdd/references/routes/dsh/configuration.md). Update the default version
  in `SUPERVISOR` and the cases in `test_tmux_version_floor` in
  [test_detach_supervisors.py](skills/gdd/gdd/scripts/tests/test_detach_supervisors.py).
- **Managed resume deferred:** `gdd.py stage --resume-run` is not implemented; the design is in the
  2026-11-21 GDD resume-cap pre-review.
