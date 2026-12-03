"""
eventlog.py - record every classification decision.

Two outputs:
  1. logs/events.jsonl  - one JSON object per file, read by the dashboard
  2. syslog (optional)  - the same record sent to a SIEM (Splunk, Elastic,
                          Sentinel) over UDP or TCP, CEF-free plain JSON
"""

import json
import logging
import logging.handlers
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path


class EventLog:
    def __init__(self, path="logs/events.jsonl", syslog_host=None, syslog_port=514, syslog_tcp=False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()  # many requests may log at the same time

        self.syslog = None
        if syslog_host:
            self.syslog = logging.getLogger("dcl.syslog")
            self.syslog.setLevel(logging.INFO)
            handler = logging.handlers.SysLogHandler(
                address=(syslog_host, int(syslog_port)),
                socktype=socket.SOCK_STREAM if syslog_tcp else socket.SOCK_DGRAM,
            )
            handler.setFormatter(logging.Formatter("dcl-classifier: %(message)s"))
            self.syslog.addHandler(handler)

    def write(self, verdict):
        """Write one line per file in the request (flattened for easy search)."""
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        base = {k: v for k, v in verdict.items() if k != "files"}
        lines = []
        for f in verdict["files"] or [{}]:
            record = {"ts": ts, **base, **f}
            record.pop("data", None)
            lines.append(json.dumps(record))
        with self.lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        if self.syslog:
            for line in lines:
                self.syslog.info(line)
