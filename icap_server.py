"""
icap_server.py - the ICAP service SSLO sends decrypted traffic to.

ICAP (RFC 3507) in one paragraph: SSLO decrypts a TLS session, then for each
HTTP request (REQMOD) or response (RESPMOD) it opens a TCP connection to us on
port 1344 and sends: ICAP headers, then the HTTP headers, then the HTTP body in
"chunked" encoding. We answer with one of:
  204 No Content  -> "leave it alone, let it through unchanged"
  200 OK + a new HTTP request  -> "send this (modified) request instead"
                                  (we use this to add an X-Data-Class tag header)
  200 OK + an HTTP response    -> "don't forward; return this to the user"
                                  (we use this to send a 403 block page)

Run:  python icap_server.py --config config.yaml
"""

import argparse
import asyncio
import hashlib
import html
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

# Tesseract 4.x uses OpenMP and tries to grab every CPU core for each image.
# With several OCR jobs at once that thrashes the CPU (seen: 45 s per file).
# One thread per OCR job is much faster overall. Set before any OCR runs;
# the tesseract subprocess inherits it.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

import yaml

from dcl import extract
from dcl.engine import Engine
from dcl.eventlog import EventLog

log = logging.getLogger("icap")
ISTAG = '"dcl-lab-1"'          # service tag; change it when the policy changes
SERVICE = "AI-Assisted Data Classification with SSLO 1.0"


# ---------------------------------------------------------------------- #
# Low-level ICAP reading helpers
# ---------------------------------------------------------------------- #
async def read_header_block(reader):
    """Read lines until a blank line. Returns (first_line, {lowercase: value})."""
    raw = await reader.readuntil(b"\r\n\r\n")
    lines = raw.decode("latin-1").split("\r\n")
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return lines[0], headers


async def read_chunked(reader):
    """Read an HTTP-chunked body. Returns (bytes, ieof_flag).
    'ieof' marks the end of a preview that already contained the whole body."""
    body = bytearray()
    while True:
        size_line = await reader.readuntil(b"\r\n")
        size_part, _, ext = size_line.decode("latin-1").strip().partition(";")
        size = int(size_part.strip(), 16)
        if size == 0:
            await reader.readuntil(b"\r\n")   # blank line after the last chunk
            return bytes(body), "ieof" in ext
        body += await reader.readexactly(size)
        await reader.readexactly(2)           # CRLF after each chunk


def parse_encapsulated(value):
    """'req-hdr=0, req-body=412' -> [('req-hdr', 0), ('req-body', 412)]"""
    parts = []
    for item in value.split(","):
        name, _, offset = item.strip().partition("=")
        parts.append((name.strip(), int(offset)))
    return sorted(parts, key=lambda p: p[1])


def parse_http_headers(block):
    """Split an HTTP header block into (start_line, {lowercase: value})."""
    lines = block.decode("latin-1").split("\r\n")
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return lines[0], headers


def chunk(body):
    """Encode bytes as a single chunk + terminator."""
    if not body:
        return b"0\r\n\r\n"
    return f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"


# ---------------------------------------------------------------------- #
# The ICAP service
# ---------------------------------------------------------------------- #
class IcapService:
    def __init__(self, engine, events, cfg):
        self.engine = engine
        self.events = events
        self.cfg = cfg
        self.max_body = int(cfg["icap"].get("max_body_mb", 50)) * 1024 * 1024
        self.tag_header = cfg["icap"].get("tag_header", True)
        self.preview = int(cfg["icap"].get("preview_bytes", 4096))
        self.respmod_scan = cfg["icap"].get("respmod_scan", False)
        # At most this many classifications run at once; others wait their turn.
        # Running everything in parallel made every job slower (CPU contention).
        self.executor = ThreadPoolExecutor(max_workers=int(cfg["icap"].get("workers", 2)))
        # Duplicate protection: a browser re-sends an upload if the reply is slow.
        # Same file(s) to the same URL -> share the in-flight or recent result.
        self.dedupe_ttl = int(cfg["icap"].get("dedupe_seconds", 120))
        self.inflight = {}   # key -> asyncio.Future (classification still running)
        self.recent = {}     # key -> (expiry time, verdict)

    async def handle(self, reader, writer):
        """One TCP connection. SSLO may send several ICAP requests on it."""
        peer = writer.get_extra_info("peername")
        try:
            while True:
                try:
                    first, icap_hdrs = await read_header_block(reader)
                except (asyncio.IncompleteReadError, ConnectionResetError):
                    break  # client closed the connection
                method = first.split(" ")[0].upper()
                if method == "OPTIONS":
                    await self.options(writer, first)
                elif method in ("REQMOD", "RESPMOD"):
                    await self.modify(reader, writer, method, icap_hdrs)
                else:
                    writer.write(b"ICAP/1.0 405 Method Not Allowed\r\nEncapsulated: null-body=0\r\n\r\n")
                await writer.drain()
                if icap_hdrs.get("connection", "").lower() == "close":
                    break
        except Exception:
            log.exception("error on connection from %s", peer)
            writer.write(b"ICAP/1.0 500 Server Error\r\nEncapsulated: null-body=0\r\n\r\n")
        finally:
            writer.close()

    async def options(self, writer, first_line):
        """Tell SSLO what we support. SSLO polls this as a health check."""
        methods = "RESPMOD" if "/respmod" in first_line.lower() else "REQMOD"
        writer.write(
            (
                "ICAP/1.0 200 OK\r\n"
                f"Methods: {methods}\r\n"
                f"Service: {SERVICE}\r\n"
                f"ISTag: {ISTAG}\r\n"
                "Max-Connections: 200\r\n"
                "Options-TTL: 3600\r\n"
                "Allow: 204\r\n"
                f"Preview: {self.preview}\r\n"
                "Transfer-Preview: *\r\n"
                "Encapsulated: null-body=0\r\n\r\n"
            ).encode()
        )

    async def modify(self, reader, writer, method, icap_hdrs):
        """Handle REQMOD (uploads) or RESPMOD (downloads)."""
        sections = parse_encapsulated(icap_hdrs.get("encapsulated", "null-body=0"))

        # Read each HTTP header section (their sizes come from the offsets).
        http_blocks = {}
        for (name, off), (_, next_off) in zip(sections, sections[1:]):
            http_blocks[name] = await reader.readexactly(next_off - off)
        body_kind = sections[-1][0]  # req-body, res-body or null-body

        # When may we answer "204 No Content" (= "unchanged, use your copy")?
        # RFC 3507: only if the client sent "Allow: 204", OR while we are still
        # inside the preview (before we sent "100 Continue"). Answering 204 after
        # the full body without "Allow: 204" leaves the client with no body,
        # which showed up as a blank page in the browser.
        client_allows_204 = "204" in icap_hdrs.get("allow", "")
        in_preview = "preview" in icap_hdrs

        # Read the body, honouring the preview handshake.
        body = b""
        if body_kind != "null-body":
            body, ieof = await read_chunked(reader)
            if in_preview and not ieof:
                # Responses (downloads) aren't scanned unless enabled: answer 204
                # now, while still in the preview, where 204 is always allowed.
                if method == "RESPMOD" and not self.respmod_scan:
                    return self.reply_204(writer)
                writer.write(b"ICAP/1.0 100 Continue\r\n\r\n")
                await writer.drain()
                rest, _ = await read_chunked(reader)
                body += rest
                in_preview = False      # past the preview now: 204 needs "Allow: 204"
        allow_204 = client_allows_204 or in_preview

        # Responses aren't classified unless icap.respmod_scan is true. This lab
        # is about uploads; scanning every page and JSON reply only adds noise.
        if method == "RESPMOD" and not self.respmod_scan:
            return self.reply_unchanged(writer, http_blocks, body, allow_204)

        # Nothing to classify (GET, empty POST, etc.) -> let it through quickly.
        if not body:
            return self.reply_unchanged(writer, http_blocks, body, allow_204)

        req_line, req_hdrs = parse_http_headers(http_blocks.get("req-hdr", b""))
        url_path = req_line.split(" ")[1] if " " in req_line else ""
        if method == "RESPMOD" and "res-hdr" in http_blocks:
            _, content_hdrs = parse_http_headers(http_blocks["res-hdr"])
        else:
            content_hdrs = req_hdrs

        meta = {
            "icap_method": method,
            "http_request": req_line,
            "host": req_hdrs.get("host", ""),
            # SSLO can be configured to send these ICAP headers:
            "client_ip": icap_hdrs.get("x-client-ip", ""),
            "user": icap_hdrs.get("x-authenticated-user", icap_hdrs.get("x-client-username", "")),
        }

        duplicate = False
        if len(body) > self.max_body:
            verdict = {"request_id": "oversize", "verdict": "allow", "highest_label": "NOT SCANNED",
                       "files": [{"filename": url_path, "size": len(body), "action": "allow",
                                  "reason": "over max_body_mb, not scanned", "flags": ["oversize"]}],
                       "latency_ms": 0, **meta}
        else:
            # Classification is CPU work (OCR, embeddings): run it in a thread
            # so one big PDF doesn't stall every other connection.
            try:
                verdict, duplicate = await self.classify(
                    body, content_hdrs.get("content-type", ""), url_path,
                    content_hdrs.get("content-encoding", ""), meta,
                )
            except Exception as exc:
                duplicate = False
                log.exception("classification failed")
                fail_closed = self.cfg["policy"].get("fail_mode") == "closed"
                verdict = {"request_id": "error", "verdict": "block" if fail_closed else "allow",
                           "highest_label": "ERROR", "latency_ms": 0, **meta,
                           "files": [{"filename": url_path, "action": "block" if fail_closed else "allow",
                                      "reason": f"engine error: {exc}", "flags": ["engine_error"]}]}

        if duplicate:
            # A retry of an upload that is (or just was) being classified:
            # reuse the answer, don't log it twice.
            log.info("%s %s -> %s [%s] duplicate (reused result)", meta["client_ip"] or "-",
                     req_line, verdict["verdict"].upper(), verdict["highest_label"])
        else:
            self.events.write(verdict)
            timing = ", ".join(f"{f.get('filename', '?')}: extract {f.get('extract_ms', '-')} ms, "
                               f"content {f.get('content_ms', '-')} ms" for f in verdict.get("files", []))
            log.info("%s %s -> %s [%s] %sms (%s)", meta["client_ip"] or "-", req_line,
                     verdict["verdict"].upper(), verdict["highest_label"], verdict["latency_ms"], timing)

        if verdict["verdict"] == "block":
            return self.reply_block(writer, verdict)
        if method == "REQMOD" and self.tag_header:
            return self.reply_tagged(writer, http_blocks, body, verdict)
        return self.reply_unchanged(writer, http_blocks, body, allow_204)

    # ------------------------------------------------------------------ #
    # Classification with duplicate protection and limited concurrency
    # ------------------------------------------------------------------ #
    def _dedupe_key(self, body, content_type, url_path, content_encoding):
        """Fingerprint of the uploaded file(s), ignoring the multipart boundary
        (a re-sent form may use a new one). Falls back to the raw body."""
        h = hashlib.sha256(url_path.encode())
        try:
            for name, data, _ in extract.split_body(body, content_type, url_path, content_encoding):
                h.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        except Exception:
            h.update(body)
        return h.hexdigest()

    async def classify(self, body, content_type, url_path, content_encoding, meta):
        """Return (verdict, duplicate). Identical uploads share one classification."""
        loop = asyncio.get_running_loop()
        key = self._dedupe_key(body, content_type, url_path, content_encoding)
        now = time.monotonic()
        for k in [k for k, (exp, _) in self.recent.items() if exp < now]:
            del self.recent[k]                      # forget expired results

        if key in self.recent:                      # same upload finished recently
            return self.recent[key][1], True
        if key in self.inflight:                    # same upload still being classified
            return await asyncio.shield(self.inflight[key]), True

        future = loop.create_future()
        self.inflight[key] = future
        try:
            verdict = await loop.run_in_executor(
                self.executor, self.engine.analyze_request, body, content_type,
                url_path, content_encoding, meta)
            future.set_result(verdict)
            self.recent[key] = (time.monotonic() + self.dedupe_ttl, verdict)
            return verdict, False
        except Exception as exc:
            future.set_exception(exc)
            future.exception()                      # mark retrieved (no "never retrieved" warning)
            raise
        finally:
            self.inflight.pop(key, None)

    # ------------------------------------------------------------------ #
    # Responses
    # ------------------------------------------------------------------ #
    def reply_204(self, writer):
        """'No modification needed' - the client forwards its own copy."""
        writer.write(f"ICAP/1.0 204 No Content\r\nISTag: {ISTAG}\r\nEncapsulated: null-body=0\r\n\r\n".encode())

    def reply_unchanged(self, writer, http_blocks, body, allow_204):
        if allow_204:
            return self.reply_204(writer)
        # 204 not permitted here: echo the original message back unchanged.
        self._echo(writer, http_blocks, body)

    def reply_tagged(self, writer, http_blocks, body, verdict):
        """Forward the upload with tag headers added, so the receiving server
        (and anything after it) knows the label: X-Data-Class: CUI//SP-EXPT"""
        req = http_blocks["req-hdr"].decode("latin-1")
        head, _, _ = req.partition("\r\n\r\n")
        label = verdict["highest_label"].replace("\r", " ").replace("\n", " ")
        head += f"\r\nX-Data-Class: {label}\r\nX-DCL-Request-Id: {verdict['request_id']}"
        self._echo(writer, {"req-hdr": (head + "\r\n\r\n").encode("latin-1")}, body)

    def _echo(self, writer, http_blocks, body):
        """Send back the HTTP message (possibly with modified headers).
        RESPMOD returns the response section; REQMOD returns the request."""
        if "res-hdr" in http_blocks:
            name, hdr = "res", http_blocks["res-hdr"]
        else:
            name, hdr = "req", http_blocks.get("req-hdr", b"")
        body_part = f"{name}-body={len(hdr)}" if body else f"null-body={len(hdr)}"
        writer.write(
            f"ICAP/1.0 200 OK\r\nISTag: {ISTAG}\r\nEncapsulated: {name}-hdr=0, {body_part}\r\n\r\n".encode()
            + hdr + (chunk(body) if body else b"")
        )

    def reply_block(self, writer, verdict):
        """Replace the request with a 403 page the user sees."""
        names = ", ".join(html.escape(f.get("filename", "")) for f in verdict["files"] if f.get("action") == "block")
        reasons = "; ".join(html.escape(f.get("reason", "")) for f in verdict["files"] if f.get("action") == "block")
        page = (
            "<html><head><title>Upload blocked</title></head><body style='font-family:sans-serif'>"
            "<h2>Upload blocked by data classification policy</h2>"
            f"<p><b>File:</b> {names}</p><p><b>Detected label:</b> {html.escape(verdict['highest_label'])}</p>"
            f"<p><b>Reason:</b> {reasons}</p><p><b>Reference:</b> {verdict['request_id']}</p>"
            "<p>This network is not authorized for this information. Contact your security office.</p>"
            "<p><a href='javascript:history.back()'>Back to upload</a></p>"
            "</body></html>"
        ).encode()
        res_hdr = (
            "HTTP/1.1 403 Forbidden\r\nContent-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(page)}\r\nX-DCL-Request-Id: {verdict['request_id']}\r\n"
            "Connection: close\r\n\r\n"
        ).encode()
        writer.write(
            f"ICAP/1.0 200 OK\r\nISTag: {ISTAG}\r\nEncapsulated: res-hdr=0, res-body={len(res_hdr)}\r\n\r\n".encode()
            + res_hdr + chunk(page)
        )


# ---------------------------------------------------------------------- #
def build_engine(cfg):
    """Create the engine; the semantic layer is optional and fails soft."""
    content = None
    sem = cfg.get("semantic", {})
    if sem.get("enabled"):
        try:
            from dcl.semantic import ContentClassifier
            content = ContentClassifier(sem["examples_dir"], sem["model"], top_k=sem.get("top_k", 3))
            log.info("semantic layer loaded: %s (%d categories)", sem["model"], len(content.categories))
        except Exception as exc:
            log.warning("semantic layer disabled (%s); markings-only mode", exc)
    return Engine(cfg, content)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()
    cfg = yaml.safe_load(open(args.config))

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    lc = cfg.get("logging", {})
    events = EventLog(lc.get("events_file", "logs/events.jsonl"), lc.get("syslog_host"),
                      lc.get("syslog_port", 514), lc.get("syslog_tcp", False))
    service = IcapService(build_engine(cfg), events, cfg)

    server = await asyncio.start_server(service.handle, cfg["icap"]["listen"], int(cfg["icap"]["port"]))
    log.info("ICAP listening on %s:%s (REQMOD /reqmod, RESPMOD /respmod)", cfg["icap"]["listen"], cfg["icap"]["port"])
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
