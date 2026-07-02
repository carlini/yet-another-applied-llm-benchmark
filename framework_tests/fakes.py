"""Test doubles: fake sandbox executes python locally, in-process."""

import subprocess
import sys
import tempfile
from pathlib import Path


class FakeSandbox:
    """Executes python/bash locally in a temp dir. NOT isolated — only for
    framework tests with trusted code."""

    def __init__(self, *args, **kwargs):
        self.dir = Path(tempfile.mkdtemp(prefix="benchtest-"))
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def ensure_started(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def put_files(self, files):
        for name, data in files.items():
            if isinstance(data, str):
                data = data.encode()
            target = self.dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    def run(self, files, cmd, out_bytes=False, timeout=30):
        self.ensure_started()
        self.put_files(files or {})
        if cmd and cmd[0] in ("python3", "python"):
            cmd = [sys.executable] + cmd[1:]
        # normalize `bash -lc` -> `bash -c` (login shell not needed locally)
        if len(cmd) >= 2 and cmd[0] == "bash" and cmd[1] == "-lc":
            cmd = ["bash", "-c"] + cmd[2:]
        try:
            r = subprocess.run(cmd, cwd=self.dir, capture_output=True, timeout=timeout)
            out = (r.stdout or b"") + (r.stderr or b"")
        except subprocess.TimeoutExpired:
            out = b"[timeout]"
        except FileNotFoundError as e:
            out = str(e).encode()
        return out if out_bytes else out.decode("utf-8", errors="ignore")

    def start_job(self, command, eos_string):
        return ""

    def send_to_job(self, text):
        return ""
