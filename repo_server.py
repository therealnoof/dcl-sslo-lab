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

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import HTMLResponse

STORE = Path("repo_store")
STORE.mkdir(exist_ok=True)
INDEX = STORE / "_received.jsonl"

app = FastAPI(title="Lab document repository")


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
    return {"stored": safe, **record(safe, len(data), request)}


@app.put("/files/{name}")
async def put_file(name: str, request: Request):
    """`curl -T doc.pdf https://repo/files/doc.pdf`"""
    data = await request.body()
    safe = Path(name).name
    (STORE / safe).write_bytes(data)
    return {"stored": safe, **record(safe, len(data), request)}


@app.get("/", response_class=HTMLResponse)
def index():
    rows = []
    if INDEX.exists():
        for line in reversed(INDEX.read_text().splitlines()[-200:]):
            e = json.loads(line)
            rows.append(f"<tr><td>{e['ts'][11:19]}</td><td>{e['file']}</td><td>{e['size']}</td>"
                        f"<td><b>{e['x_data_class']}</b></td><td>{e['request_id']}</td></tr>")
    return ("<html><head><meta http-equiv='refresh' content='3'><title>Repository</title></head>"
            "<body style='font-family:sans-serif'><h2>Document repository - files received</h2>"
            "<form action='/upload' method='post' enctype='multipart/form-data'>"
            "<input type='file' name='file'> <button>Upload</button></form><br>"
            "<table border='1' cellpadding='4' style='border-collapse:collapse'>"
            "<tr><th>Time</th><th>File</th><th>Bytes</th><th>X-Data-Class (tagged in flight)</th><th>Request</th></tr>"
            + "".join(rows) + "</table></body></html>")
