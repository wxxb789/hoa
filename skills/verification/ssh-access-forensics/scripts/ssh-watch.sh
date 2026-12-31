#!/usr/bin/env bash
# Read-only deduplicated sshd journalctl observation window for Linux hosts (no root required).
#
# Usage: ssh-watch.sh <outdir> [minutes=35] [grep-regex='Accepted publickey|Invalid user']
# Outputs: <outdir>/events.log (timestamp | raw log line), <outdir>/.seen (dedup hashes)
#
# Design notes:
#   - Poll window (50s) must exceed poll interval (20s) to avoid missing events.
#   - Deduplicates via md5sum so overlapping windows never double-record a line.
#   - Emits WATCH_DONE on completion so callers distinguish normal finish from early kill.
set -uo pipefail

DIR=${1:?usage: ssh-watch.sh <outdir> [minutes] [regex]}
MIN=${2:-35}
PAT=${3:-'Accepted publickey|Invalid user'}

mkdir -p "$DIR"
OUT="$DIR/events.log"
SEEN="$DIR/.seen"
touch "$OUT" "$SEEN"
echo "START $(date '+%F %T') pattern=$PAT minutes=$MIN" >> "$OUT"

END=$(( $(date +%s) + MIN * 60 ))
while [ "$(date +%s)" -lt "$END" ]; do
  journalctl -u ssh -o short-iso --since "50 seconds ago" --no-pager 2>/dev/null \
    | grep -E "$PAT" \
    | grep -vE "session (opened|closed)" \
    | while IFS= read -r line; do
        key=$(printf '%s' "$line" | md5sum | cut -d' ' -f1)
        if ! grep -qx "$key" "$SEEN"; then
          printf '%s | %s\n' "$(date '+%F %T')" "$line" >> "$OUT"
          echo "$key" >> "$SEEN"
        fi
      done
  sleep 20
done

echo "WATCH_DONE $(date '+%F %T')" >> "$OUT"
