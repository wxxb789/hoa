---
name: hermes-activity-view
description: Show what this install has been doing, from the post_tool_call audit trail.
metadata:
  summary: "render $HERMES_HOME/logs/activity.jsonl as a ZH per-profile / per-session view"
  summary_zh: "把 activity.jsonl 审计轨迹渲染成按 profile/会话聚合的中文视图"
  kind: entry
---

# activity-view

## Trigger

The owner wants to **see what the agent has been doing** — "今天它干了什么 / 最近在忙什么 /
这周都跑了啥 / 看一下活动记录". Also served by the `/activity` config quick command.

## What the surface is

`$HERMES_HOME/logs/activity.jsonl` is the `post_tool_call` audit trail: one compact JSON line
per tool call (ts / profile / session / tool / cwd / target), written by `activity-log.py hook`.
It records **actions, not intentions** — it is an audit trail, not a plan. Say so when you show it.

Scope: each profile has its own `HERMES_HOME`, so its trail is its own file. The renderer scans
the default trail **and** every `$HERMES_HOME/profiles/*/logs/activity.jsonl` that exists. A profile
only appears once its own config carries the hook — until then the view shows `default` alone.
Absent profiles are a coverage gap to name, not a zero to report.

Wiring: `/activity` is a config exec entry whose value is the absolute path of this skill's
`scripts/activity-view.py`. If the skill moves, repoint that value; never copy the script into
`$HERMES_HOME/scripts/` (chezmoi-managed — placement rule in `workflow-capture`).

## Flow

1. Run the renderer:

   `scripts/activity-view.py [--days N] [--top K] [--profile P] [--json]`

   Defaults: `--days 1`, `--top 5`. Prints ZH: header (calls · sessions), tool mix,
   profile mix, the busiest sessions with their time span, and the last few calls.
   **Prints nothing when there is no activity** — stay silent, do not post an empty view.
2. Zero in when the owner asks for more: `--profile <p>` for one bot, `--days 7` for a week,
   `--json` to then aggregate differently (by cwd, by tool, by hour) yourself.
3. Point at the raw trail for drill-down: `$HERMES_HOME/logs/activity.jsonl` (0600; the
   repo autosync refuses `*.jsonl`, so it stays local). Secrets are redacted at write time.

## Boundaries

- The trail is per-tool-call and cannot say *why*. Do not dress it up as a narrative of intent;
  pair it with session history when the owner asks "why".
- A session id alone is opaque. When it matters, resolve it with the session-search tool rather
  than guessing from the id.
- No activity is a valid answer ("这台机器过去的 N 天没有工具调用记录"), never a fabricated one.
- **An empty view with a hook configured is a matcher bug before it is idle time.** Hook matchers are
  regexes, so `'*'` is a literal star that matches no tool name and the trail stays empty forever —
  use `'.*'`, then confirm one line lands after a single tool call.
