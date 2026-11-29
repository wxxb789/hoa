# Operations

## Job wiring

Two scheduled jobs, both delivering to local files (their stdout is the status line):

| Job | Schedule | Work |
|---|---|---|
| open | once each morning | create the day's post with the opener line (idempotent: skip if today's post exists) |
| collect | two or three times a day, last one late evening | `collect --report`, then `organize` |

Hermes `cron --script` accepts a **bare filename** under the scripts directory and **no arguments**,
so each job points at a one-line launcher that calls the real CLI. Put both stages in the collect
launcher and run them in order:

```python
HERE = pathlib.Path(__file__).resolve().parent
rc = subprocess.run([sys.executable, str(HERE / "voice-log.py"), "collect", "--report"], check=False).returncode
rc2 = subprocess.run([sys.executable, str(HERE / "voice-log-organize.py")], check=False).returncode
sys.exit(rc or rc2)
```

Ordering inside one job beats a second job scheduled a few minutes later: a slow transcription run
cannot then overlap the model stage.

Set failure delivery to the operator's channel, and keep the job's timezone explicit.

## Silence rules

- Empty stdout means the scheduler sends nothing. Anything printed becomes a message, so **print
  only when something landed or was routed**.
- The receipt line ("landed: N entries → <path>") is gated to the **last run of the day** by
  comparing the local clock against `VOICE_LOG_REPORT_AFTER`; earlier runs stay quiet.
- A day with no dictation: no handoff, no note change, no output.
- Unchanged input: no output (cache hit) — this is what keeps a two-a-day schedule from becoming
  two notifications a day.

## Cross-midnight coverage

Without an explicit date, process **today and yesterday**. The last run of the day happens before
some people finish talking, and there is no later run to catch a post that belongs to the previous
day's note. `organize` must mirror this date list, or yesterday's digest never renders.

## Validation

```bash
# 1. dry run: neither stage writes, both print what they would do
python3 voice-log.py collect --date <YYYY-MM-DD> --dry-run
python3 voice-log-organize.py --date <YYYY-MM-DD> --dry-run

# 2. real run, then immediately again — the second must print nothing
python3 voice-log-organize.py
python3 voice-log-organize.py          # silent == cache hit

# 3. byte-level idempotency of the daily note
sha256sum <vault>/journals/daily/<YYYY>/<YYYY-MM-DD>.md   # before and after re-running collect

# 4. the section survives the vault's other daily writers
#    probe: hash the whole file, the region outside the section, and the section itself
#    run the other writer for that day, probe again -> outside + section hashes must be identical
#    (a changed whole-file hash is fine: another writer owns its own block)

# 5. work-chronology branch without touching the real vault
#    point VOICE_LOG_VAULT at a scratch tree containing only the weekly index, call the upsert,
#    then assert: file created, block inserted before the nav line, index pointer moved forward,
#    second identical call changes nothing, empty work content removes the block
```

Test seam worth keeping: an env var that feeds the classification from a file instead of calling a
model (`VOICE_LOG_ORG_STUB_JSON`), so the routing branch is testable offline and deterministically.

## Rollback

- Disable the collect job, or point the launcher at `collect` only — the vault keeps working, the
  digest stops updating.
- The digest is derived: deleting its cache and re-running rebuilds it.
- Nothing here commits: reverting written content is the vault's own `git` history.

## Provider/model resolution

Read the runtime's configuration file rather than importing it (avoid a YAML dependency in a
stdlib-only script):

```python
block = re.search(r"^model:\s*$(.*?)(?=^\S)", config_text, re.M | re.S)
provider = re.search(r"^\s+provider:\s*(\S+)", block.group(1), re.M)
default  = re.search(r"^\s+default:\s*(\S+)",  block.group(1), re.M)
```

Env overrides win; if neither resolves, exit with a clear error instead of guessing a model.
