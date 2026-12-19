# Stack Overlay: K8s / Helm / Windows Ops

- Verify third-party sidecar listen/bind defaults against kubelet pod-IP probes (e.g. `cloud-sql-proxy` `127.0.0.1` vs `--http-address=0.0.0.0`), proxy CLI vs `--configFile` precedence, and Helm `pre-install` hook `ServiceAccount` ordering.
- Verify cloud K8s/IAM annotations (EKS IRSA, ACK RRSA, GKE Ingress) and `values.schema.json` `required` keys blocking `--set ...=null` bypasses against real docs/runtimes.
- Verify mocked external CLI flags via `<tool> <subcommand> --help`.
- On Windows PowerShell remediation scripts, wrap multi-statement blocks in `& { ... }` (safe under `-Command -`), preserve `RegistryValueKind.ExpandString` on `PATH`, guard destructive deletes against dirty/unregistered worktrees, and check POSIX `/tmp` UID ownership on cross-OS code.
