"""
tests/test_lab.py - automated checks for the lab. No model download needed:
the semantic layer uses a tiny fake encoder here.

Run from the lab folder:  python -m pytest -q
"""

import asyncio
import re
import socket
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from dcl import markings  # noqa: E402
from dcl.engine import Engine  # noqa: E402
from dcl.semantic import ContentClassifier  # noqa: E402


def cfg(**policy):
    c = yaml.safe_load((ROOT / "config.yaml").read_text())
    c["semantic"]["enabled"] = False
    c["policy"].update(policy)
    return c


# ---------------------------------------------------------------- markings
@pytest.mark.parametrize("text,level", [
    ("SECRET//NOFORN\n(S//NF) Body.\nSECRET//NOFORN", "SECRET"),
    ("TOP SECRET//SI//NOFORN\n(TS//SI//NF) Body.", "TOP SECRET"),
    ("CUI//SP-EXPT\nControlled By: X\n(CUI) Body.", "CUI"),
    ("UNCLASSIFIED//FOR OFFICIAL USE ONLY\nBody", "CUI"),       # legacy FOUO
    ("UNCLASSIFIED\n(U) Body.\n(S//NF) Hidden secret para.", "SECRET"),  # mismarked
])
def test_marking_levels(text, level):
    assert markings.parse(text).level_name == level


@pytest.mark.parametrize("text", [
    "The secret to good coffee is fresh beans.",
    "This is a trade secret of Acme Corp.",
    "(C) 2024 Acme Corp. All rights reserved.",
    "Top Secret Recipe Cookbook, chapter 3",      # not uppercase whole-line
    "We keep it secret.\nSECRET SANTA signup sheet",  # banner must be ONLY the marking
])
def test_no_false_positives(text):
    assert markings.parse(text).level is None


def test_mismark_flag():
    r = markings.parse("UNCLASSIFIED\n(U) ok\n(S//NF) not ok\nUNCLASSIFIED")
    assert "portion_exceeds_banner" in r.issues


# ---------------------------------------------------------------- engine
def test_block_policy_and_multipart():
    eng = Engine(cfg())
    boundary = "XyZ"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.txt\"\r\n\r\n"
            "CONFIDENTIAL\n(C) plan\n"
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"b.txt\"\r\n\r\n"
            "SECRET\n(S) plan\n"
            f"\r\n--{boundary}--\r\n").encode()
    v = eng.analyze_request(body, f"multipart/form-data; boundary={boundary}", "/upload")
    assert [f["action"] for f in v["files"]] == ["allow", "block"]
    assert v["verdict"] == "block"   # any blocked file blocks the request


class FakeEncoder:
    """Bag-of-words vectors: enough to test the plumbing, not real meaning."""
    def encode(self, texts, normalize_embeddings=True, convert_to_numpy=True):
        v = np.zeros((len(texts), 512), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in re.findall(r"[a-z]+", t.lower()):
                v[i, sum(map(ord, w)) % 512] += 1
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


UNMARKED_INTEL = "Signals intercepts indicate the regiment is preparing to relocate near the source."


def test_spillage_flag_with_semantic_layer():
    content = ContentClassifier(ROOT / "examples", encoder=FakeEncoder())
    eng = Engine(cfg(), content)
    r = eng.analyze_file("note.txt", UNMARKED_INTEL.encode())
    assert r["level"] == "UNMARKED"
    assert r["content_top"] == "intelligence" and r["sensitive_margin"] > 0
    assert "possible_spillage" in r["flags"]
    assert r["action"] == "allow"   # spillage_action defaults to log
    eng_block = Engine(cfg(spillage_action="block"), content)
    assert eng_block.analyze_file("note.txt", UNMARKED_INTEL.encode())["action"] == "block"


def test_no_spillage_flag_on_cui_or_routine_docs():
    content = ContentClassifier(ROOT / "examples", encoder=FakeEncoder())
    eng = Engine(cfg(), content)
    cui = "CUI//SP-EXPT\n(CUI) " + UNMARKED_INTEL   # sensitive content, but already controlled
    assert "possible_spillage" not in eng.analyze_file("a.txt", cui.encode())["flags"]
    routine = "Reminder: the cafeteria will be closed Monday and the town hall is Friday."
    assert "possible_spillage" not in eng.analyze_file("b.txt", routine.encode())["flags"]
    # A high margin requirement suppresses the flag.
    strict = Engine(cfg(spillage_margin=5.0), content)
    assert "possible_spillage" not in strict.analyze_file("c.txt", UNMARKED_INTEL.encode())["flags"]


# ---------------------------------------------------------------- ICAP end to end
@pytest.fixture(scope="module")
def icap_server(tmp_path_factory):
    import icap_server as srv
    from dcl.eventlog import EventLog

    logdir = tmp_path_factory.mktemp("logs")
    c = cfg()
    service = srv.IcapService(Engine(c), EventLog(logdir / "events.jsonl"), c)
    with socket.socket() as s:   # find a free port
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    loop = asyncio.new_event_loop()

    async def run():
        server = await asyncio.start_server(service.handle, "127.0.0.1", port)
        async with server:
            await server.serve_forever()

    threading.Thread(target=lambda: loop.run_until_complete(run()), daemon=True).start()
    time.sleep(0.5)
    yield port, logdir / "events.jsonl"


def test_icap_options(icap_server):
    import icap_client
    reply = icap_client.options("127.0.0.1", icap_server[0]).decode()
    assert reply.startswith("ICAP/1.0 200") and "Methods: REQMOD" in reply


@pytest.mark.parametrize("doc,expected", [
    ("UNCLASSIFIED\n(U) Lunch menu.\nUNCLASSIFIED", "ALLOW"),
    ("TOP SECRET//SI//NOFORN\n(TS//SI//NF) " + "x" * 9000, "BLOCK"),  # > preview: tests 100-Continue
])
def test_icap_reqmod(icap_server, doc, expected):
    import icap_client
    port, events = icap_server
    reply = icap_client.reqmod("127.0.0.1", port, "doc.txt", doc.encode())
    assert icap_client.summarize(reply).startswith(expected)
    assert events.exists() and events.read_text().strip()


# ---------------------------------------------------------------- ICAP 204 rules (RFC 3507)
def _raw_icap(port, method, http_hdr, body, preview=None, allow_204=False, send_rest=True):
    """Send one ICAP request by hand and return the raw reply."""
    import socket as s
    sec = "res" if method == "RESPMOD" else "req"
    hdr = http_hdr.encode()
    if method == "RESPMOD":
        req = b"GET / HTTP/1.1\r\nHost: repo.lab.local\r\n\r\n"
        enc = f"req-hdr=0, res-hdr={len(req)}, res-body={len(req) + len(hdr)}"
        hdr = req + hdr
    else:
        enc = f"req-hdr=0, req-body={len(hdr)}"
    lines = [f"{method} icap://127.0.0.1:{port}/{method.lower()} ICAP/1.0", "Host: 127.0.0.1", f"Encapsulated: {enc}"]
    if allow_204:
        lines.append("Allow: 204")
    if preview is not None:
        lines.append(f"Preview: {preview}")
    msg = ("\r\n".join(lines) + "\r\n\r\n").encode() + hdr
    chunk = lambda b: (f"{len(b):x}\r\n".encode() + b + b"\r\n") if b else b""
    with s.create_connection(("127.0.0.1", port), timeout=10) as c:
        if preview is None:
            c.sendall(msg + chunk(body) + b"0\r\n\r\n")
        else:
            first, rest = body[:preview], body[preview:]
            c.sendall(msg + chunk(first) + (b"0; ieof\r\n\r\n" if not rest else b"0\r\n\r\n"))
            if rest:
                reply = c.recv(65536)
                if not reply.startswith(b"ICAP/1.0 100"):
                    return reply
                c.sendall(chunk(rest) + b"0\r\n\r\n")
        data = b""
        while b"\r\n\r\n" not in data or (b"-body=" in data.split(b"\r\n\r\n")[0] and not data.endswith(b"0\r\n\r\n")):
            part = c.recv(65536)
            if not part:
                break
            data += part
        return data


PAGE = "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 40\r\n\r\n"
PAGE_BODY = b"<html><body>Repository page</body></html>"[:40]


def test_respmod_no_allow204_no_preview_echoes_body(icap_server):
    # The blank-page bug: without "Allow: 204" and outside preview, we must
    # send the response back, not a body-less 204.
    reply = _raw_icap(icap_server[0], "RESPMOD", PAGE, PAGE_BODY)
    assert reply.startswith(b"ICAP/1.0 200")
    assert b"Repository page" in reply


def test_respmod_in_preview_may_204(icap_server):
    reply = _raw_icap(icap_server[0], "RESPMOD", PAGE, PAGE_BODY, preview=0)
    assert reply.startswith(b"ICAP/1.0 204")      # answered during the preview: allowed


def test_reqmod_past_preview_without_allow204_never_204(icap_server):
    # Upload larger than the preview, client didn't allow 204: reply must carry the request.
    body = b"UNCLASSIFIED\n(U) " + b"x" * 6000 + b"\nUNCLASSIFIED"
    http = "POST /files/a.txt HTTP/1.1\r\nHost: repo.lab.local\r\nContent-Type: text/plain\r\n\r\n"
    reply = _raw_icap(icap_server[0], "REQMOD", http, body, preview=1024)
    assert reply.startswith(b"ICAP/1.0 200")
    assert b"X-Data-Class: UNCLASSIFIED" in reply and b"xxxx" in reply


def _start_server(c, logfile):
    """Start an ICAP server with a custom config on a free port."""
    import icap_server as srv
    from dcl.eventlog import EventLog
    service = srv.IcapService(Engine(c), EventLog(logfile), c)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    loop = asyncio.new_event_loop()

    async def run():
        server = await asyncio.start_server(service.handle, "127.0.0.1", port)
        async with server:
            await server.serve_forever()

    threading.Thread(target=lambda: loop.run_until_complete(run()), daemon=True).start()
    time.sleep(0.4)
    return port


def test_regression_no_204_after_full_body(tmp_path):
    """The exact blank-page case: preview sent, body longer than the preview,
    no 'Allow: 204', reply not modified (tagging off / RESPMOD scanned).
    The old code answered 204 here; the reply must carry the message."""
    c = cfg()
    c["icap"]["tag_header"] = False
    c["icap"]["respmod_scan"] = True
    port = _start_server(c, tmp_path / "e.jsonl")
    big = b"UNCLASSIFIED\n(U) " + b"y" * 6000 + b"\nUNCLASSIFIED"
    http = "POST /files/b.txt HTTP/1.1\r\nHost: repo.lab.local\r\nContent-Type: text/plain\r\n\r\n"
    reply = _raw_icap(port, "REQMOD", http, big, preview=1024)
    assert reply.startswith(b"ICAP/1.0 200") and b"yyyy" in reply
    page = "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 6012\r\n\r\n"
    reply = _raw_icap(port, "RESPMOD", page, b"<p>" + b"z" * 6000 + b"</p>", preview=1024)
    assert reply.startswith(b"ICAP/1.0 200") and b"zzzz" in reply


# ---------------------------------------------------------------- retry protection
class SlowEngine:
    """Fake engine that takes 0.5 s and counts calls."""
    def __init__(self):
        self.calls = 0

    def analyze_request(self, body, ctype, url_path, cenc, meta):
        self.calls += 1
        time.sleep(0.5)
        return {"request_id": f"r{self.calls}", "verdict": "allow", "highest_label": "UNCLASSIFIED",
                "files": [], "latency_ms": 500, **meta}


def test_duplicate_uploads_share_one_classification(tmp_path):
    import icap_server as srv
    from dcl.eventlog import EventLog
    c = cfg()
    eng = SlowEngine()
    service = srv.IcapService(eng, EventLog(tmp_path / "e.jsonl"), c)

    def form(boundary, data):   # same file, different multipart boundary (like a browser re-send)
        return (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.pdf\"\r\n\r\n").encode() \
            + data + f"\r\n--{boundary}--\r\n".encode()

    async def run():
        a = service.classify(form("AAA", b"same"), "multipart/form-data; boundary=AAA", "/upload", "", {})
        b = service.classify(form("BBB", b"same"), "multipart/form-data; boundary=BBB", "/upload", "", {})
        (v1, d1), (v2, d2) = await asyncio.gather(a, b)       # concurrent: second waits on the first
        v3, d3 = await service.classify(form("CCC", b"same"), "multipart/form-data; boundary=CCC", "/upload", "", {})
        v4, d4 = await service.classify(form("DDD", b"other"), "multipart/form-data; boundary=DDD", "/upload", "", {})
        return (d1, d2, d3, d4), (v1["request_id"], v2["request_id"], v3["request_id"])

    dupes, ids = asyncio.run(run())
    assert eng.calls == 2                       # "same" once, "other" once
    assert sorted(dupes[:2]) == [False, True]   # one real, one shared in flight
    assert dupes[2] is True and dupes[3] is False
    assert len(set(ids)) == 1                   # all three "same" requests got the same verdict
