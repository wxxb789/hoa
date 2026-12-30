# Host Remote Access Surface: Reachability & Channel Retirement

## A. Checking whether a listening port is actually exposed

Complete all four steps before reporting exposure; bind address alone misleads:

```bash
ss -tlnp | grep -E ":PORT\b"                        # 1. bind address / socket family
sudo iptables -S INPUT | grep "PORT"                # 2. IPv4 rules
sudo ip6tables -S INPUT | grep "PORT"               # 3. IPv6 rules (most commonly missed)
systemctl is-enabled netfilter-persistent            # 4. survives reboot?
sudo grep -n "PORT" /etc/iptables/rules.v4 /etc/iptables/rules.v6
```

- On Linux, `*:PORT` is an IPv6 dual-stack socket accepting IPv4-mapped connections: blocking IPv4
  while leaving IPv6 open is a common gap. Keep v4 and v6 rules symmetric.
- Loopback-only rule pair (order matters—`ACCEPT` must precede `DROP`):

```text
-A INPUT -i lo -p tcp --dport PORT -j ACCEPT
-A INPUT -p tcp --dport PORT -j DROP
```

- Persist changes with `sudo netfilter-persistent save` (writes both `rules.v4` and `rules.v6`).
- Prefer process-level binding first: check `--help` or flags for `--host`/`--bind`/`--listen` so
  the daemon binds `127.0.0.1` directly. Fall back to firewall rules only when the binary lacks a
  bind flag, and state that explicitly in the report.

### Local self-test trap

| Test | Result | Meaning |
|---|---|---|
| `curl 127.0.0.1:PORT` | 200 | Local access works |
| `curl <host-eth0-IP>:PORT` | 200 / 421 | Still routes over `lo` and hits `-i lo ACCEPT`—**does not** prove external blocking |
| `iptables -L INPUT -n -v` DROP packet count | 0 pkts | No external hits observed yet |

True proof of blocking requires either an external probe or non-zero DROP rule counters.

## B. Retiring an unused remote-access channel (e.g., Tailscale)

Confirm the channel is genuinely unused before touching it:

```bash
command -v tailscale && tailscale status      # Logged out but active = idle daemon
systemctl is-enabled tailscaled; systemctl is-active tailscaled
ip link show | grep -i tailscale; ss -ulnp | grep 41641
dpkg -l | grep -i tailscale; snap list | grep -i tailscale
```

Procedure:

1. Back up state outside any git-synced repository and lock permissions (`chmod 600`—state
   directories contain node private keys):

```bash
sudo tar czf /var/backups/<pkg>-state-and-config.tgz -C / \
  var/lib/<pkg> etc/default/<pkg> etc/apt/sources.list.d/<pkg>.list \
  usr/share/keyrings/<pkg>-archive-keyring.gpg
sudo chmod 600 /var/backups/<pkg>-state-and-config.tgz
```

2. `sudo systemctl stop <svc>` && `sudo systemctl disable <svc>`
3. `sudo DEBIAN_FRONTEND=noninteractive apt-get purge -y <pkg> <pkg>-archive-keyring`
4. Remove leftover files: `/etc/apt/sources.list.d/<pkg>.list`, `/run/<pkg>`, `/var/lib/<pkg>`,
   then run `sudo apt-get update`.
5. Verify five clearances: package absent (`dpkg -l`), binary absent, network interface absent,
   listening port absent, systemd unit absent; then check config references (`/etc/hosts`,
   `~/.ssh/config`, host automation/cron/service configs).
6. Record pre-change state, actions taken, verification results, and rollback command in a local
   operator log.

### Pitfalls

- **`apt-get purge` does not remove manually added apt list files**, leaving `apt-get update`
  hitting a dead repository unless deleted explicitly.
- **`/var/lib/<pkg>` contains private keys**: keep backups out of version-controlled directories
  with `0600` permissions.
- Avoid unbounded `grep -r` over large home directories; scope config checks to known config paths
  (`/etc/hosts`, `~/.ssh/config`, active service/cron configs).
