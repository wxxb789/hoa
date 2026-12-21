---
name: ssh-access-forensics
disable-model-invocation: true
description: >-
  Investigate Linux SSH login storms, unexpected source IPs, suspected key compromise, or listening
  port exposure using journalctl/sshd logs, authorized_keys fingerprint correlation, IP attribution,
  and netfilter rules. Read-only triage first; not for sshd hardening or application auth audits.
metadata:
  revision: "2"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "triage Linux SSH access anomalies, source IPs, key fingerprints, and port exposure read-only"
  summary_zh: "只读取证 Linux SSH 登录异常、源 IP 归属、公钥指纹关联与端口实际暴露面"
  kind: "entry"
---

# SSH Access Forensics

Read-only Linux host triage (`systemd`/`journalctl`, `sshd`, `ss`, `iptables`/`ip6tables`) for SSH
login spikes, unknown source IPs, suspected key leaks, and listening-port reachability. Key
rotation, `sshd_config` edits, and firewall changes are separate, explicitly approved actions—never
fold them into triage.

Not for: hardening `sshd` from scratch, auditing application-layer auth, or general network routing
unrelated to host remote access. Checking real exposure of listening ports and retiring unused
remote-access channels (e.g., mesh VPN daemons) **are** in scope (see §7).

Answer three questions **in order**, because each changes the next step:

1. **Who is connecting** — rate, source IPs, and time buckets.
2. **Did they present credentials** — accepted auth vs. failed credential attempts vs. empty probes.
3. **Did anything change on the host** — accounts, keys, cron/timers, listeners, established peers.

## 1. Measure rate and window first

```bash
journalctl -u ssh -o short-iso --no-pager \
  | grep -E "Accepted (publickey|certificate) for" \
  | sed -E 's/^([0-9-]+)T[0-9:+-]+ .*from ([0-9a-fA-F:.]+) port.*/\1 \2/' \
  | sort | uniq -c | sort -k2,2
```

- Bucket daily -> hourly -> 10-minute intervals; a midday daily total understates an overnight storm.
- Always report the **last seen timestamp** ("0 events since 10:21:35" beats "looks quiet now").
- State the journal coverage window before any metric: if journal retention starts after the
  incident, say so instead of claiming "never happened".
- Show trend across buckets (`264 -> 3468 -> 4053 -> 5102`) to separate escalation from background
  noise.

## 2. Classify by sshd log line

| journald pattern | Meaning |
|---|---|
| `Accepted publickey for U from IP` | Authenticated — peer holds the matching private key |
| `Failed publickey` / `Failed password` / `Invalid user` | Credential attempt (brute force or user enumeration) |
| `Connection closed by authenticating user U IP port N [preauth]` with **zero** `Failed publickey` lines from that IP | **Empty probe**: disconnected before presenting credentials |
| `userauth_pubkey: signature algorithm ssh-rsa not in PubkeyAcceptedAlgorithms` | Legacy SHA-1 RSA client rejected by algorithm policy |

Empty probes != brute force. Do **not** tighten `MaxStartups` or add rate-limit drops solely for
empty probes—they present zero credentials and aggressive rate limits break legitimate reconnects.

## 3. Correlate key fingerprints

```bash
ssh-keygen -lf ~/.ssh/authorized_keys
journalctl -u ssh --no-pager \
  | grep -E "Accepted (publickey|certificate) for" \
  | grep -oP 'SHA256:[A-Za-z0-9+/=]+' | sort | uniq -c
```

- Multiple source IPs presenting the **same fingerprint** = the same keyholder changing egress, not
  a different key. Reframe "whose IP is this?" to "which host holds this private key?".
- An `Accepted` fingerprint absent from current `authorized_keys` (or mismatched against expected
  keys) is the real anomaly.
- Extract fingerprints per IP (`grep '<ip>' | grep -oP 'SHA256:...'`) to distinguish one multi-egress
  client from two distinct keyholders.

## 4. Source IP attribution

`dig -x` frequently returns empty PTR records for cloud IP ranges; do not treat missing PTR as
suspicious. For Microsoft/Azure ranges, use the two-step ipinfo + ServiceTag workflow in
[`references/azure-ip-attribution.md`](references/azure-ip-attribution.md) to separate generic
compute egress from dedicated platform services (Bastion, Front Door).

Multiple IPs from distinct `/16` blocks arriving within the same second indicate a **shared egress
pool** (corporate proxy, PaaS, or NAT pool), not a single static host. Conversely, a client's
self-reported egress IP missing from server logs does not rule out that client if a proxy NATs it.

## 5. Host integrity checks

```bash
awk -F: '$3>=1000 && $3<65534 {print $1, $3, $7}' /etc/passwd    # human accounts
ls -la --time-style=long-iso ~/.ssh/                              # authorized_keys / known_hosts mtime
crontab -l; ls -la /etc/cron.d/                                   # scheduled tasks
find ~/.config/systemd /etc/systemd/system -newermt '<window-start>' \( -name '*.service' -o -name '*.timer' \)
ss -tulnp | awk 'NR==1 || $5 !~ /^(127\.|\[::1\])/'               # non-loopback listeners
ss -tnp state established                                         # active peers
```

- `session opened` outnumbering `session closed` is normal for killed tunnels, not proof of lingering
  shells; verify with `who`, `last`, and `ps`.
- `who` and `last` often show `0.0.0.0` behind proxies; trust `sshd` logs for source attribution.
- Report "no sign of compromise" as a verifiable inventory (account count, key mtime, cron entries,
  listening ports), never as bare prose.

### Disproving local-loopback / self-connection claims

Four read-only checks close the question:

```bash
loginctl list-sessions --no-legend | awk '{print $1}' | while read -r s; do
  echo "$s remote=$(loginctl show-session "$s" -p Remote --value) host=$(loginctl show-session "$s" -p RemoteHost --value)"
done
ss -tnp | awk '$5 ~ /:22$/'
curl -s --max-time 10 https://api.ipify.org
journalctl -u ssh --no-pager | grep -cE 'from (127\.0\.0\.1|::1) port'
```

- Public `RemoteHost` + `remote=yes` + zero loopback `from` entries rules out local self-connections.
- Host public egress IP absent from the source IP list also rules out hairpin loopback.
- `peer=127.0.0.1` in an application log behind an SSH tunnel is the tunnel's local exit, not client
  attribution. Avoid `/proc/net/nf_conntrack` in read-only triage (usually requires root).

## 6. Report structure

- Lead with the binary call ("authorized keyholder, not brute force"), then evidence, explicit
  **Fact / Inference** split, and at most 3 costed next actions with one recommendation.
- Group IPs by **behavior** (authenticated / empty probe / known scanner), not geography; give count
  + last-seen timestamp for every IP in the investigation.
- When server logs cannot prove which client machine connected, say so plainly and give the one
  decisive test (have the operator connect now and correlate the source IP within 30 s) rather than
  guessing identity from GEO/ASN.

## 7. Verify actual exposure of non-22 listening ports

Seeing `*:PORT` in `ss -tlnp` does **not** prove public reachability. Check bind address, IPv4
rules, IPv6 rules (commonly missed on dual-stack v6 sockets), and persistence before calling a port
exposed; see [`references/host-access-surface.md`](references/host-access-surface.md) for the
4-step reachability check, loopback self-test trap, and unused-channel decommissioning procedure.

## Pitfalls

- **`grep "Accepted"` matches `PubkeyAcceptedAlgorithms`**, fabricating fake logins. Always match
  `Accepted (publickey|certificate) for`.
- **Localized `journalctl` timestamps break column-based `awk`**; always pass `-o short-iso` or
  `LC_ALL=C`.
- **Unit file defaults lie** when `*.service.d/*.conf` drop-ins override `Environment=`.
- **~10-minute drifting zero-credential connections** are usually health probes/monitors—separate
  them from authenticated clients in counts.
- For bounded live observation windows, use [`scripts/ssh-watch.sh`](scripts/ssh-watch.sh) (Linux
  `journalctl` + `md5sum`, read-only, writes `events.log` and `WATCH_DONE`). Check `events.log` and
  `WATCH_DONE` rather than trusting noisy background-shell warnings.
- Being asked to "keep investigating" does not authorize rotating keys or editing `sshd_config`;
  each requires explicit approval and a rollback plan.

## References

- [`references/azure-ip-attribution.md`](references/azure-ip-attribution.md) — ipinfo + Microsoft
  ServiceTag two-step attribution for Azure/Microsoft IP ranges.
- [`references/host-access-surface.md`](references/host-access-surface.md) — 4-step port
  reachability verification and unused remote-access channel retirement.
- [`scripts/ssh-watch.sh`](scripts/ssh-watch.sh) — read-only deduplicated `journalctl` observation
  window for Linux hosts.
