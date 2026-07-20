"""SIGINT/SIGTERM handler for serve mode."""

import signal
import threading

import pytest

from bench.__main__ import install_serve_signal_handler


class FakeRunner:
    """Minimal Runner stub with shutdown() method."""

    def __init__(self):
        self.shutdown_called = False
        self.shutdown_count = 0

    def shutdown(self):
        self.shutdown_called = True
        self.shutdown_count += 1


def test_sigint_handler_first_call_shutdown(monkeypatch):
    """First signal calls runner.shutdown(), does not exit."""
    runner = FakeRunner()
    exit_code = [None]

    def fake_exit(code):
        exit_code[0] = code

    monkeypatch.setattr("os._exit", fake_exit)
    state = install_serve_signal_handler(runner)

    # Simulate first SIGINT
    handler = signal.getsignal(signal.SIGINT)
    handler(signal.SIGINT, None)

    assert runner.shutdown_called is True
    assert state["shutting_down"] is True
    # First call should NOT call os._exit
    assert exit_code[0] is None


def test_sigint_handler_second_call_os_exit(monkeypatch):
    """Second signal calls os._exit(0)."""
    runner = FakeRunner()
    exit_code = [None]

    def fake_exit(code):
        exit_code[0] = code

    monkeypatch.setattr("os._exit", fake_exit)
    state = install_serve_signal_handler(runner)

    handler = signal.getsignal(signal.SIGINT)

    # First signal — shutdown
    handler(signal.SIGINT, None)
    assert runner.shutdown_count == 1
    assert exit_code[0] is None

    # Second signal — os._exit(0)
    handler(signal.SIGINT, None)
    assert exit_code[0] == 0


def test_sigterm_handler_same_as_sigint(monkeypatch):
    """SIGTERM uses the same escalation policy as SIGINT."""
    runner = FakeRunner()
    exit_code = [None]

    def fake_exit(code):
        exit_code[0] = code

    monkeypatch.setattr("os._exit", fake_exit)
    install_serve_signal_handler(runner)

    sigterm_handler = signal.getsignal(signal.SIGTERM)
    sigint_handler = signal.getsignal(signal.SIGINT)
    assert sigterm_handler is sigint_handler

    sigterm_handler(signal.SIGTERM, None)
    assert runner.shutdown_called is True


def test_grace_timeout_exits(monkeypatch):
    """After grace timeout, os._exit is called."""
    runner = FakeRunner()
    exit_code = [None]
    short_timeout = 0.05  # 50ms for fast test

    def fake_exit(code):
        exit_code[0] = code

    monkeypatch.setattr("os._exit", fake_exit)
    install_serve_signal_handler(runner, grace_timeout=short_timeout)

    handler = signal.getsignal(signal.SIGINT)
    handler(signal.SIGINT, None)

    # Wait for grace timeout to fire
    threading.Event().wait(short_timeout + 0.05)

    assert exit_code[0] == 0