"""
dashboard.py - a live web view of classification decisions for the demo.

Reads logs/events.jsonl (written by the ICAP server) and shows a table that
refreshes every 3 seconds: time, user, file, detected label, content signal,
flags and the allow/block action.

Run:  uvicorn dashboard:app --host 0.0.0.0 --port 8090
Open: http://<ubuntu-ip>:8090
"""

import html
import json
from collections import Counter
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

EVENTS = Path("logs/events.jsonl")
app = FastAPI(title="AI-Assisted Data Classification with SSLO - dashboard")

# Colors by level so the room can read the screen from the back.
LEVEL_COLORS = {"TOP SECRET": "#f5a623", "SECRET": "#d0021b", "CONFIDENTIAL": "#2e64d6",
                "CUI": "#7b3fa0", "UNCLASSIFIED": "#2e7d32", "UNMARKED": "#666"}


def load_events(limit=200):
    """Newest first. Bad lines are skipped rather than crashing the page."""
    if not EVENTS.exists():
        return []
    events = []
    for line in EVENTS.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(events))


@app.get("/api/events")
def api_events(limit: int = 200):
    """Raw JSON, handy for scripts or a SIEM pull."""
    return load_events(limit)


@app.get("/", response_class=HTMLResponse)
def index():
    events = load_events()
    counts = Counter(e.get("action", "?") for e in events)
    levels = Counter(e.get("level", "?") for e in events)
    e = html.escape

    rows = []
    for ev in events:
        level = ev.get("level", "")
        color = LEVEL_COLORS.get(level, "#666")
        action = ev.get("action", "")
        content = f"{ev.get('content_top') or '-'} {ev.get('content_score', 0):.2f}" if ev.get("content_top") else "-"
        rows.append(
            f"<tr class='{e(action)}'><td>{e(ev.get('ts', '')[11:19])}</td><td>{e(ev.get('user') or ev.get('client_ip') or '-')}</td>"
            f"<td>{e(ev.get('filename', ''))}</td><td>{e(ev.get('extraction', ''))}</td>"
            f"<td><span class='lvl' style='background:{color}'>{e(ev.get('label', ''))}</span></td>"
            f"<td>{e(content)}</td><td>{e(', '.join(ev.get('flags', [])))}</td>"
            f"<td class='act'>{e(action.upper())}</td><td>{e(str(ev.get('latency_ms', '')))}</td></tr>"
        )

    summary = " · ".join(f"{e(k)}: {v}" for k, v in levels.most_common())
    return f"""<!doctype html><html><head><meta charset='utf-8'>
<meta http-equiv='refresh' content='3'><title>AI-Assisted Data Classification with SSLO</title>
<style>
 body{{font-family:system-ui,sans-serif;margin:24px;background:#fafafa;color:#222}}
 h1{{font-size:20px;margin:0 0 4px}} .sub{{color:#666;margin-bottom:16px}}
 .tiles{{display:flex;gap:12px;margin-bottom:16px}} .tile{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:10px 16px}}
 .tile b{{font-size:22px;display:block}}
 table{{border-collapse:collapse;width:100%;background:#fff;font-size:13px}}
 th,td{{border-bottom:1px solid #eee;padding:6px 8px;text-align:left;vertical-align:top}}
 th{{background:#f0f0f0}} .lvl{{color:#fff;border-radius:4px;padding:2px 6px;font-weight:600;font-size:12px}}
 tr.block .act{{color:#d0021b;font-weight:700}} tr.allow .act{{color:#2e7d32;font-weight:700}}
</style></head><body>
<h1>AI-Assisted Data Classification with SSLO</h1>
<div class='sub'>SSLO decrypt → ICAP → classifier · refreshes every 3 s · synthetic exercise data</div>
<div class='tiles'><div class='tile'><b>{len(events)}</b>files inspected</div>
<div class='tile'><b style='color:#d0021b'>{counts.get('block', 0)}</b>blocked</div>
<div class='tile'><b style='color:#2e7d32'>{counts.get('allow', 0)}</b>allowed</div>
<div class='tile'>{summary or 'no events yet'}</div></div>
<table><tr><th>Time (UTC)</th><th>User / client</th><th>File</th><th>Read via</th><th>Detected label</th>
<th>Content signal</th><th>Flags</th><th>Action</th><th>ms</th></tr>{''.join(rows)}</table>
</body></html>"""
