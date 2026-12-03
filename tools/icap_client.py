"""
icap_client.py - pretend to be SSLO. Sends a file to the ICAP server exactly
the way an ICAP client would (REQMOD, preview, chunked body), so you can test
the classifier BEFORE wiring up the BIG-IP.

    python tools/icap_client.py --host 127.0.0.1 corpus/secret_01.txt
    python tools/icap_client.py --options          # health check, like SSLO's monitor
"""

import argparse
import socket
import uuid
from pathlib import Path


def recv_until(sock, marker, buf=b""):
    while marker not in buf:
        data = sock.recv(65536)
        if not data:
            break
        buf += data
    return buf


def build_http_upload(filename, data, host="repo.lab.local"):
    """Build the HTTP request a browser/curl would send: multipart/form-data."""
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    headers = (
        f"POST /upload HTTP/1.1\r\nHost: {host}\r\n"
        f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode()
    return headers, body


def chunked(data):
    return (f"{len(data):x}\r\n".encode() + data + b"\r\n") if data else b""


def reqmod(host, port, filename, data, preview=4096, client_ip="10.1.10.50", user="lab\\analyst"):
    """Send one REQMOD with a preview, like SSLO does. Returns raw ICAP reply."""
    http_hdr, http_body = build_http_upload(filename, data)
    first, rest = http_body[:preview], http_body[preview:]
    ieof = not rest  # whole body fits in the preview
    icap = (
        f"REQMOD icap://{host}:{port}/reqmod ICAP/1.0\r\nHost: {host}\r\n"
        f"X-Client-IP: {client_ip}\r\nX-Authenticated-User: {user}\r\n"
        "Allow: 204\r\n"
        f"Preview: {preview}\r\n"
        f"Encapsulated: req-hdr=0, req-body={len(http_hdr)}\r\n\r\n"
    ).encode()
    with socket.create_connection((host, port), timeout=60) as s:
        s.sendall(icap + http_hdr + chunked(first) + (b"0; ieof\r\n\r\n" if ieof else b"0\r\n\r\n"))
        if not ieof:
            reply = recv_until(s, b"\r\n\r\n")
            if not reply.startswith(b"ICAP/1.0 100"):
                return reply  # server answered early from the preview
            s.sendall(chunked(rest) + b"0\r\n\r\n")
        reply = recv_until(s, b"\r\n\r\n")
        # Read the rest of an encapsulated message, if any.
        if b"res-body" in reply or b"req-body" in reply:
            reply = recv_until(s, b"0\r\n\r\n", reply)
        return reply


def options(host, port):
    with socket.create_connection((host, port), timeout=10) as s:
        s.sendall(f"OPTIONS icap://{host}:{port}/reqmod ICAP/1.0\r\nHost: {host}\r\nEncapsulated: null-body=0\r\n\r\n".encode())
        return recv_until(s, b"\r\n\r\n")


def summarize(reply):
    """Turn the raw ICAP reply into a one-line result."""
    text = reply.decode("latin-1")
    status = text.split("\r\n", 1)[0]
    if " 204 " in status:
        return "ALLOW (204, unchanged)"
    if "HTTP/1.1 403" in text:
        return "BLOCK (403 page returned)"
    tag = next((l for l in text.split("\r\n") if l.lower().startswith("x-data-class")), "")
    return f"ALLOW (forwarded) {tag}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=1344)
    ap.add_argument("--options", action="store_true")
    a = ap.parse_args()
    if a.options:
        print(options(a.host, a.port).decode())
    for f in a.files:
        p = Path(f)
        print(f"{p.name:34} {summarize(reqmod(a.host, a.port, p.name, p.read_bytes()))}")
