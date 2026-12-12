import http.client
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.jobs import JobRejectedError, Scheduler
from eprjphys.server.lifecycle import Lifecycle


def test_shared_lifetime(monkeypatch):
    now = [0]

    class Host:
        proc = type("Proc", (), {"pid": 23})()
        alive = True
        closed = False

        def close(self):
            self.closed = True

    host = Host()
    host.alive = lambda: now[0] < 120
    monkeypatch.setattr("eprjphys.server.lifecycle.identify_host", lambda *_: host)
    life = Lifecycle(True, lambda: now[0])
    life.touch("panel", "eda", (2, 4))
    life.touch("panel", "eda", release=True)
    now[0] = 100
    assert not life.retire(False)
    life.touch("agent", "mcp")
    now[0] = 121
    assert not life.retire(False)
    assert host.closed
    life.touch("agent", "mcp", release=True)
    assert not life.retire(False)
    now[0] += 12
    assert not life.retire(True)
    assert not life.retire(False)
    now[0] += 10
    assert life.retire(False)


def test_lease_expiry_and_manual():
    now = [0]
    manual = Lifecycle(False, lambda: now[0])
    life = Lifecycle(True, lambda: now[0])
    life.touch("panel", "eda")
    now[0] = 61
    assert not life.retire(False)
    now[0] = 70
    life.touch("agent", "mcp")
    now[0] = 100
    assert not life.retire(False)
    now[0] = 131
    assert not life.retire(False)
    now[0] = 142
    assert life.retire(False)
    assert not manual.retire(False)


def wait_for(fn):
    end = time.monotonic() + 8
    while not fn():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_coalesce_cancel_and_fairness():
    s = Scheduler()
    gate = threading.Event()
    seen = []
    with ThreadPoolExecutor(10) as pool:
        first = pool.submit(s.run, "a", "analysis", lambda: gate.wait(10), "interactive", "share")
        wait_for(lambda: s.running)
        other = pool.submit(
            s.run, "b", "analysis", lambda: pytest.fail("duplicate"), "interactive", "share"
        )
        wait_for(lambda: s.snapshot()["items"][0]["subscribers"] == 2)
        assert not s.cancel("unknown", s.running.id)
        assert s.cancel("a", s.running.id)
        assert not s.running.cancelled.is_set()
        futures = []
        for i in range(6):
            lane = "normal" if i == 0 else "interactive"
            futures.append(pool.submit(s.run, str(i), "job", lambda i=i: seen.append(i), lane))
            wait_for(lambda i=i: len(s.waiting) == i + 1)
        gate.set()
        with pytest.raises(JobRejectedError):
            first.result()
        assert other.result()
        for f in futures:
            f.result()
    assert seen == [1, 2, 3, 0, 4, 5]


def test_lifecycle_http(monkeypatch):
    monkeypatch.setenv("EPRJPHYS_MANAGED", "1")
    server = create_bridge_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def call(path, body=None, client="test"):
        conn = http.client.HTTPConnection(*server.server_address, timeout=4)
        try:
            conn.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body),
                {"X-EprjPhys-Client-Id": client, "Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    try:
        status, health = call("/health")
        assert status == 200 and health["ownership"] == "managed"
        assert health["instance_id"] == call("/status")[1]["instance_id"]
        for action in ("register", "heartbeat", "release"):
            status, data = call("/api/v1/lifecycle/" + action, {"kind": "mcp"})
            assert status == 200
            assert data["clients"].get("mcp", 0) == int(action != "release")
        assert call("/api/v1/jobs/list", {}, "")[0] == 403
        server.life.draining = True
        assert call("/api/v1/analyze", {})[0] == 503
        assert call("/health")[1]["lifecycle_state"] == "DRAINING"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)
