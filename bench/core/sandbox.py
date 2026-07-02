"""Container sandbox for executing LLM-generated code.

Pure-CLI implementation that works identically with docker and podman —
no docker SDK dependency. One container per attempt, torn down afterwards.
"""

from __future__ import annotations

import io
import logging
import os
import re
import select
import shutil
import subprocess
import tarfile
import threading
import time

log = logging.getLogger(__name__)

DEFAULT_IMAGE = "llm-benchmark-image"
EXEC_TIMEOUT = 90          # seconds for a single exec
SETUP_TIMEOUT = 60

_build_lock = threading.Lock()
_image_ready: set[tuple[str, str]] = set()


class SandboxError(RuntimeError):
    pass


def detect_backend(preferred: str = "auto") -> str:
    """Return 'podman' or 'docker'. Raises SandboxError if neither works."""
    order = {
        "podman": ["podman"],
        "docker": ["docker"],
        "auto": ["podman", "docker"],
    }.get(preferred, ["podman", "docker"])
    for backend in order:
        if shutil.which(backend) is None:
            continue
        try:
            r = subprocess.run([backend, "info"], capture_output=True, timeout=20)
            if r.returncode == 0:
                return backend
        except (subprocess.TimeoutExpired, OSError):
            continue
    raise SandboxError(
        "No working container backend found. Install docker or podman and make "
        "sure the daemon/machine is running (sandbox.backend in config.yaml)."
    )


def ensure_image(backend: str, image: str, build_path: str) -> None:
    """Build the benchmark image from the repo Dockerfile if missing."""
    key = (backend, image)
    if key in _image_ready:
        return
    with _build_lock:
        if key in _image_ready:
            return
        r = subprocess.run([backend, "images", "-q", image], capture_output=True, text=True)
        if not r.stdout.strip():
            log.info("Image %s not found — building from %s (one-time, may take a while)",
                     image, build_path)
            b = subprocess.run([backend, "build", "-t", image, build_path],
                               capture_output=True, text=True)
            if b.returncode != 0:
                raise SandboxError(f"Image build failed:\n{b.stderr[-4000:]}")
        _image_ready.add(key)


def _make_tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in files.items():
            if isinstance(data, str):
                data = data.encode()
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(data))
    buf.seek(0)
    return buf.read()


_ANSI_RE = re.compile(r"(\x9B|\x1B\[)[0-?]*[ -\/]*[@-~]")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


class InteractiveJob:
    """A long-lived interactive process inside the container (bash -i style).

    Used for terminal-agent tasks: send a line to stdin, read output until an
    EOS marker or the stream goes idle.
    """

    def __init__(self, backend: str, container_id: str, eos_string: str):
        self.eos_string = eos_string
        self.container_id = container_id
        self.backend = backend
        self._special_repl = False  # sqlite3 etc: no prompt, idle-based reads
        self.process = subprocess.Popen(
            [backend, "exec", "-i", container_id, "/bin/bash"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True,
        )
        self._fd = self.process.stdout.fileno()

    def _read_until_idle(self, timeout_per_read: float, max_idle_rounds: int) -> str:
        output, idle = [], 0
        while idle < max_idle_rounds:
            ready, _, _ = select.select([self._fd], [], [], timeout_per_read)
            if not ready:
                idle += 1
                continue
            idle = 0
            try:
                chunk = os.read(self._fd, 4096).decode("utf-8", errors="ignore")
            except (OSError, ValueError):
                break
            if not chunk:
                break
            output.append(chunk)
        return "".join(output)

    def send(self, cmd: str) -> str:
        if self.process.poll() is not None:
            return f"Process terminated (exit code: {self.process.returncode})"
        if not isinstance(cmd, str):
            cmd = str(cmd)
        is_startup = "sqlite3" in cmd.lower()
        if is_startup:
            self._special_repl = True
        try:
            self.process.stdin.write(cmd.strip() + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            return f"Process communication failed: {e}"

        if is_startup:
            time.sleep(0.5)
            return strip_ansi(self._read_until_idle(1.0, 2))
        if self._special_repl:
            return strip_ansi(self._read_until_idle(2.0, 2))

        # EOS-based read for normal programs
        total, timeouts = "", 0
        while timeouts < 3:
            ready, _, _ = select.select([self._fd], [], [], 10)
            if not ready:
                timeouts += 1
                continue
            timeouts = 0
            try:
                chunk = os.read(self._fd, 4096).decode("utf-8", errors="ignore")
            except (OSError, ValueError):
                break
            if not chunk:
                break
            total += chunk
            if self.eos_string and self.eos_string in total:
                break
        return strip_ansi(total)

    __call__ = send

    def close(self):
        try:
            self.process.stdin.close()
        except Exception:
            pass
        try:
            self.process.terminate()
        except Exception:
            pass


class Sandbox:
    """One container per attempt. Lazily started on first use."""

    def __init__(self, backend: str = "auto", image: str = DEFAULT_IMAGE,
                 build_path: str = ".", network: bool = True):
        self._preferred = backend
        self.image = image
        self.build_path = build_path
        self.network = network
        self.backend: str | None = None
        self.container_id: str | None = None
        self.job: InteractiveJob | None = None

    # -- lifecycle -----------------------------------------------------

    def start(self) -> None:
        if self.container_id:
            return
        self.backend = detect_backend(self._preferred)
        ensure_image(self.backend, self.image, self.build_path)
        cmd = [self.backend, "run", "-d", "-t"]
        if not self.network:
            cmd += ["--network", "none"]
        cmd += [self.image]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=SETUP_TIMEOUT)
        if r.returncode != 0:
            raise SandboxError(f"container start failed: {r.stderr[-2000:]}")
        self.container_id = r.stdout.strip()
        log.debug("sandbox started: %s (%s)", self.container_id[:12], self.backend)

    def ensure_started(self) -> None:
        if not self.container_id:
            self.start()

    def stop(self) -> None:
        if self.job:
            self.job.close()
            self.job = None
        if self.container_id:
            cid, backend = self.container_id, self.backend
            self.container_id = None

            def _kill():
                subprocess.run([backend, "rm", "-f", cid], capture_output=True)

            threading.Thread(target=_kill, daemon=True).start()

    # -- operations ----------------------------------------------------

    def put_files(self, files: dict[str, bytes]) -> None:
        self.ensure_started()
        tar_bytes = _make_tar(files)
        r = subprocess.run(
            [self.backend, "cp", "-", f"{self.container_id}:/usr/src/app"],
            input=tar_bytes, capture_output=True, timeout=SETUP_TIMEOUT,
        )
        if r.returncode != 0:
            # /usr/src/app may not exist in custom images; fall back to /
            r2 = subprocess.run(
                [self.backend, "exec", self.container_id, "mkdir", "-p", "/usr/src/app"],
                capture_output=True, timeout=SETUP_TIMEOUT)
            r = subprocess.run(
                [self.backend, "cp", "-", f"{self.container_id}:/usr/src/app"],
                input=tar_bytes, capture_output=True, timeout=SETUP_TIMEOUT)
            if r.returncode != 0:
                raise SandboxError(f"file copy failed: {r.stderr[-1000:].decode(errors='ignore') if isinstance(r.stderr, bytes) else r.stderr}")

    def run(self, files: dict[str, bytes], cmd: list[str],
            out_bytes: bool = False, timeout: int = EXEC_TIMEOUT):
        """Copy files in, run cmd in the workdir, return combined output."""
        self.ensure_started()
        if files:
            self.put_files(files)
        full = [self.backend, "exec", "-w", "/usr/src/app", self.container_id] + list(cmd)
        try:
            r = subprocess.run(full, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            partial = b""
            for stream in (e.stdout, e.stderr):
                if stream:
                    partial += stream if isinstance(stream, bytes) else stream.encode()
            suffix = f"\n\n[timeout: command exceeded {timeout}s and was killed]".encode()
            out = partial + suffix
            return out if out_bytes else out.decode("utf-8", errors="ignore")
        out = (r.stdout or b"") + (r.stderr or b"")
        return out if out_bytes else out.decode("utf-8", errors="ignore")

    def start_job(self, command: str, eos_string: str) -> str:
        """Start an interactive job; returns its initial output."""
        self.ensure_started()
        if self.job:
            self.job.close()
        self.job = InteractiveJob(self.backend, self.container_id, eos_string)
        return self.job.send(command)

    def send_to_job(self, text: str) -> str:
        if not self.job:
            return "No interactive job is running"
        return self.job.send(text)
