"""
repo_server.py - the "share / document repository" the client uploads to.

It sits on the far side of SSLO. Uploads that SSLO lets through land here,
and we record the X-Data-Class tag the classifier added in flight - proof
that the label travelled with the file.

Why HTTPS and not an SMB share: SSLO's ICAP service inspects HTTP. SMB file
shares are not decrypted and handed to ICAP, so the demo repo speaks HTTPS
(browser upload, curl -F, or HTTP PUT).

Run (TLS, so SSLO has something to decrypt):
    ./make_certs.sh
    uvicorn repo_server:app --host 0.0.0.0 --port 443 \
        --ssl-keyfile certs/repo.key --ssl-certfile certs/repo.crt
"""

import html
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

STORE = Path("repo_store")
STORE.mkdir(exist_ok=True)
INDEX = STORE / "_received.jsonl"

app = FastAPI(title="AI-Assisted Data Classification with SSLO - document repository")


def record(name, size, request):
    """Remember what arrived and which label it carried."""
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "file": name,
        "size": size,
        "x_data_class": request.headers.get("x-data-class", "(no tag - classifier bypassed?)"),
        "request_id": request.headers.get("x-dcl-request-id", ""),
        "client": request.client.host if request.client else "",
    }
    with INDEX.open("a") as fh:
        fh.write(json.dumps(entry) + "\n")
    return entry


@app.post("/upload")
async def upload(request: Request, file: UploadFile):
    """Browser form or `curl -F file=@doc.pdf https://repo/upload`."""
    data = await file.read()
    safe = Path(file.filename).name  # never trust client paths
    (STORE / safe).write_bytes(data)
    entry = {"stored": safe, **record(safe, len(data), request)}
    # Browsers (form post) get a readable page; curl and scripts get JSON.
    if "text/html" in request.headers.get("accept", ""):
        return HTMLResponse(result_page(entry))
    return entry


@app.put("/files/{name}")
async def put_file(name: str, request: Request):
    """`curl -T doc.pdf https://repo/files/doc.pdf`"""
    data = await request.body()
    safe = Path(name).name
    (STORE / safe).write_bytes(data)
    return {"stored": safe, **record(safe, len(data), request)}


STYLE = ("<style>body{font-family:Segoe UI,Arial,sans-serif;margin:24px}"
         "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:4px 8px}"
         "th{background:#f0f0f0}.tag{font-weight:bold}.box{border:1px solid #ccc;padding:12px;"
         "margin-bottom:16px;display:inline-block}.result{margin-top:10px;padding:6px 8px;font-weight:bold}"
         ".ok{background:#e5f4e4;color:#1b5e20}.blocked{background:#fbebeb;color:#b71c1c}"
         ".busy{background:#eef3fb}.warn{background:#fff4e0}</style>")


def received_table(limit=200):
    """HTML table of files received, newest first."""
    rows = []
    if INDEX.exists():
        for line in reversed(INDEX.read_text().splitlines()[-limit:]):
            e = json.loads(line)
            rows.append(f"<tr><td>{e['ts'][11:19]}</td><td>{html.escape(e['file'])}</td><td>{e['size']}</td>"
                        f"<td class='tag'>{html.escape(e['x_data_class'])}</td><td>{html.escape(e['request_id'])}</td></tr>")
    return ("<table><tr><th>Time (UTC)</th><th>File</th><th>Bytes</th>"
            "<th>X-Data-Class (tagged in flight)</th><th>Request</th></tr>" + "".join(rows) + "</table>")


def result_page(entry):
    """Shown in the browser after an allowed upload."""
    return (f"<html><head><meta http-equiv='refresh' content='4;url=/'><title>Upload accepted</title>{STYLE}</head><body>"
            "<h2>Upload accepted</h2><div class='box'>"
            f"<p><b>File:</b> {html.escape(entry['file'])} ({entry['size']} bytes)</p>"
            f"<p><b>Label tagged in flight:</b> <span class='tag'>{html.escape(entry['x_data_class'])}</span></p>"
            f"<p><b>Reference:</b> {html.escape(entry['request_id'] or '-')}</p></div>"
            "<p>Returning to the upload page in 4 seconds. <a href='/'>Go now</a></p>"
            "</body></html>")


# JavaScript for the upload page. Written in old-style JavaScript (ES5:
# var, function, XMLHttpRequest) so it runs in Internet Explorer 11.
UPLOAD_JS = """
(function () {
  var lastCount = -1;

  // Build the table from the JSON list. textContent keeps file names safe.
  function render(entries) {
    var body = document.getElementById('rows');
    while (body.firstChild) { body.removeChild(body.firstChild); }
    for (var i = 0; i < entries.length; i++) {
      var e = entries[i], tr = document.createElement('tr');
      var cells = [e.ts.substr(11, 8), e.file, e.size, e.x_data_class, e.request_id];
      for (var j = 0; j < cells.length; j++) {
        var td = document.createElement('td');
        td.textContent = String(cells[j]);
        if (j === 3) { td.className = 'tag'; }
        tr.appendChild(td);
      }
      body.appendChild(tr);
    }
  }

  // Ask the server for the list; redraw only if something new arrived.
  // The "?t=" timestamp stops IE from caching the request.
  function refresh(force) {
    var x = new XMLHttpRequest();
    x.open('GET', '/api/received?t=' + new Date().getTime(), true);
    x.onreadystatechange = function () {
      if (x.readyState === 4 && x.status === 200) {
        var entries = JSON.parse(x.responseText);
        if (force || entries.length !== lastCount) {
          lastCount = entries.length;
          render(entries);
        }
      }
    };
    x.send();
  }

  refresh(true);
  setInterval(function () { refresh(false); }, 3000);
})();
"""


@app.get("/", response_class=HTMLResponse)
def index():
    """Upload page. Uploads are a normal form post (reliable in IE11). Only the
    list is updated by JavaScript (polling /api/received), so the page never
    reloads on its own and a picked file is never cleared."""
    return (f"<html><head><meta http-equiv='X-UA-Compatible' content='IE=edge'>"
            f"<title>Repository</title>{STYLE}</head><body>"
            "<h2>Document repository</h2><div class='box'>"
            "<form id='upform' action='/upload' method='post' enctype='multipart/form-data'>"
            "<input type='file' name='file' id='file'> <button type='submit'>Upload</button></form>"
            "</div>"
            "<h3>Files received <small>(updates automatically)</small></h3>"
            "<table><thead><tr><th>Time (UTC)</th><th>File</th><th>Bytes</th>"
            "<th>X-Data-Class (tagged in flight)</th><th>Request</th></tr></thead><tbody id='rows'></tbody></table>"
            f"<script>{UPLOAD_JS}</script></body></html>")


@app.get("/api/received")
def api_received(limit: int = 200):
    """Files received, newest first, as JSON (used by the upload page)."""
    entries = []
    if INDEX.exists():
        for line in reversed(INDEX.read_text().splitlines()[-limit:]):
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    # no-store: IE otherwise caches repeated GETs and the list never changes
    return JSONResponse(entries, headers={"Cache-Control": "no-store"})


@app.get("/received", response_class=HTMLResponse)
def received():
    """Auto-refreshing list for a second screen during the demo."""
    return (f"<html><head><meta http-equiv='refresh' content='3'><title>Files received</title>{STYLE}</head>"
            "<body><h2>Document repository - files received</h2>"
            "<p>Refreshes every 3 seconds. <a href='/'>Upload page</a></p>" + received_table() + "</body></html>")
