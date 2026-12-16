#!/usr/bin/env python3
"""Read-only Hermes prompt/tool/skill/memory/session overhead report."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path


def hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser()


def latest_prompts(db: Path):
    if not db.exists():
        return None, None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        text = con.execute(
            "select prompt from system_prompts where prompt not like '{\"version\"%' "
            "order by rowid desc limit 1"
        ).fetchone()
        tools = con.execute(
            "select prompt from system_prompts where prompt like '{\"version\"%' "
            "order by rowid desc limit 1"
        ).fetchone()
        return (text[0] if text else None, tools[0] if tools else None)
    finally:
        con.close()


def section(text: str, start: str, end: str) -> int:
    i = text.find(start)
    if i < 0:
        return 0
    j = text.find(end, i)
    return (j + len(end) - i) if j >= 0 else len(text) - i


def main() -> int:
    home = hermes_home()
    db = home / "state.db"
    text, tools_raw = latest_prompts(db)
    print(f"HERMES_HOME={home}")
    if text:
        print(f"text_prompt_bytes={len(text.encode())}")
        print(f"skills_section_bytes={section(text, '<available_skills>', '</available_skills>')}")
        for marker in ("# AGENTS.md", "## Skills", "MEMORY", "USER PROFILE"):
            print(f"marker[{marker}]={text.find(marker)}")
    else:
        print("text_prompt=missing")
    if tools_raw:
        data = json.loads(tools_raw)
        tools = data.get("tools", [])
        sizes = sorted(
            ((len(json.dumps(t, ensure_ascii=False)), t.get("function", {}).get("name")) for t in tools),
            reverse=True,
        )
        print(f"tool_schema_bytes={len(tools_raw.encode())} tools={len(tools)}")
        for size, name in sizes[:10]:
            print(f"  {size:6} {name}")
    else:
        print("tool_schema=missing")
    for name in ("MEMORY.md", "USER.md"):
        p = home / "memories" / name
        print(f"{name}_bytes={p.stat().st_size if p.exists() else 0}")
    if db.exists():
        print(f"state_db_mb={db.stat().st_size / 1024 / 1024:.1f}")
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            print(f"sessions={con.execute('select count(*) from sessions').fetchone()[0]}")
            print(f"messages={con.execute('select count(*) from messages').fetchone()[0]}")
            try:
                rows = con.execute(
                    "select name, sum(pgsize)/1024/1024.0 as mb from dbstat "
                    "group by name order by mb desc limit 8"
                ).fetchall()
                for name, mb in rows:
                    print(f"db_table[{name}]={mb:.1f}MB")
            except sqlite3.Error:
                pass
            try:
                n, chars = con.execute(
                    "select count(*), coalesce(sum(length(value)),0) from state_meta "
                    "where key like 'gateway.admission.result.v1.%'"
                ).fetchone()
                print(f"admission_results={n} admission_result_chars={chars}")
            except sqlite3.Error:
                pass
            now = time.time()
            for label, lo, hi in (("<7d", 0, 7), ("7-30d", 7, 30), ("30-90d", 30, 90), (">90d", 90, 10**9)):
                n = con.execute(
                    "select count(*) from sessions where started_at is not null and started_at >= ? and started_at < ?",
                    (now - hi * 86400, now - lo * 86400),
                ).fetchone()[0]
                print(f"sessions_{label}={n}")
        finally:
            con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
