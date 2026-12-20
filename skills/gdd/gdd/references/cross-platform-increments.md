# Cross-platform increments

A repo that ships on more than one OS turns a Linux-only green into a false seal. The matrix is the
proof; a local pass proves nothing about the other platforms.

- **Fixtures carry platform assumptions.** `/tmp/...` or `C:\\...` literals are wrong wherever the other
  OS runs them: `filepath.IsAbs` is false for `/tmp/x` on Windows, so a *valid* input gets rejected and
  the test blames the product. Build fixtures with `t.TempDir()` + `filepath.Join`.
- **Never substitute a path into serialised JSON by text replace.** Encoders escape separators
  (`C:\\Users\\...`); decode first, substitute second, normalise separators third, compare last.
- **Prove a foreign-platform bug with a portable fixture.** Reproduce the *shape* (an escaped `C:\\...`
  string, a bracketed `[::1]` URL) so the assertion carries the same meaning on any OS; otherwise only
  the far CI can tell you, and nobody can debug it locally.
- **Signals, mode bits and process groups are POSIX API.** Use a durable control file the process polls;
  treat a signal as an optimisation. `os.Chmod(0o600)` creates no restrictive ACL on Windows — assert a
  mode only behind `runtime.GOOS != "windows"` and report it as skipped, never silently dropped.
- **Make the rule a gate, not a paragraph.** A deterministic check (path literals, banned APIs) with a
  mandatory justification comment per exception stops the next increment from re-introducing the class;
  the prose only explains why the gate exists.
- **A gate that reports a name without the reason costs a round trip.** When a matrix job fails, the
  failing test's own output has to reach the gate log, or every remote reader debugs blind.
- **One product decision hides per platform.** Printed shell commands are text for a specific shell:
  POSIX quoting is wrong in `cmd.exe`/PowerShell. Either render per detected shell or record the gap as
  open — never let it pass as cross-platform correctness.
- **Cross-drive junctions and host-layout symlinks break path resolution.** On Windows, resolving a
  module through a cross-drive junction (for example a repo on one drive and `TEMP` on another) can
  emit relative segments that fold into an invalid drive-prefixed path. On Linux CI runners, host
  paths like `/bin/true` can be symlinks that fail `ELOOP` checks even when local WSL passes. Copy
  test fixtures into `t.TempDir()` and verify drive/symlink handling explicitly.
- **`ubuntu-26.04` uutils `/usr/bin/test` ignores POSIX ACLs.** Runners using Rust/uutils coreutils
  can disagree with GNU coreutils on ACL permission checks (`test -r`/`-w`/`-x`). When targeting
  that environment locally, never brief a worker to use a nonexistent local WSL distro — name the
  exact container image or chroot mechanism that reproduces the runner's coreutils.
- **Setgid (`2770`) directories force GID inheritance on newly created files.** A regular file
  created inside a `2770` directory unconditionally inherits the directory's group ID rather than
  the process's primary GID; asserting `stat.Gid == creator_uid_gid` without an explicit `chgrp` is
  a fixture defect, not a product bug.
