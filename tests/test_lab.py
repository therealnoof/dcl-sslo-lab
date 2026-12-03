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
