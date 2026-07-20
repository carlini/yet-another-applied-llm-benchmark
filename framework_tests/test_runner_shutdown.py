"""Runner.shutdown() sets every active run's abort_event and pause_requested."""

import threading

from bench.runner import Runner, RunControl


class FakeStore:
    def __init__(self):
        self.updates = []

    def update_run(self, run_id, **kw):
        self.updates.append((run_id, kw))


class FakeRegistry:
    def __init__(self):
        self.tasks = {}


class FakeBus:
    def subscribe(self):
        return FakeQueue()

    def unsubscribe(self, q):
        pass

    def publish(self, event, payload=None):
        pass


class FakeQueue:
    def get(self):
        pass

    def put(self, item):
        pass


class FakeConfig:
    pass


def test_runner_shutdown_sets_all_abort_events():
    runner = Runner(
        store=FakeStore(),
        registry=FakeRegistry(),
        config=FakeConfig(),
        bus=FakeBus(),
    )

    ctl1 = RunControl(run_id=1, concurrency=2)
    ctl2 = RunControl(run_id=2, concurrency=1)
    runner._controls = {1: ctl1, 2: ctl2}

    runner.shutdown()

    assert ctl1.abort_event.is_set()
    assert ctl1.pause_requested.is_set()
    assert ctl1.stopping is True
    assert ctl2.abort_event.is_set()
    assert ctl2.pause_requested.is_set()
    assert ctl2.stopping is True