"""Per-user deployment coordination. The browser never supplies an executable path."""

import contextlib
import json
import os
import subprocess
import time
from pathlib import Path

import psutil


class Runtime:
    def __init__(self, server):
        self.server = server
        self.root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "eprjphys"
        self.directory = self.root / "runtime"
        self.record = self.directory / "instance.json"
        self.owned = server.life.managed and server.server_address[1] == 49620 and os.name == "nt"
        self.next_check = 0
        self.drain_started = 0
        self.child = None
        if self.owned:
            self.directory.mkdir(parents=True, exist_ok=True)
            proc = psutil.Process()
            data = dict(
                pid=proc.pid,
                created=proc.create_time(),
                path=proc.exe(),
                version=server.build_info["version"],
                address=server.server_address,
                instance_id=server.life.instance,
                ownership="managed",
            )
            tmp = self.record.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf8")
            tmp.replace(self.record)

    def close(self):
        if self.owned:
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(self.record.read_text(encoding="utf8"))
                if data.get("instance_id") == self.server.life.instance:
                    self.record.unlink()

    def state(self):
        if not self.owned:
            return "UNMANAGED"
        if self.child and self.child.poll() is None:
            return "DOWNLOADING"
        if (self.directory / "ready.json").is_file():
            return "UPDATE_READY"
        if (self.directory / "offline").exists():
            return "OFFLINE"
        if self.child and self.child.returncode:
            return "FAILED"
        return "IDLE"

    def tick(self, busy):
        if not self.owned:
            return
        now = time.monotonic()
        if now < self.next_check:
            return
        self.next_check = now + 1
        life = self.server.life
        request = self.directory / "drain"
        drain_requested = False
        with contextlib.suppress(OSError, ValueError):
            drain_requested = request.read_text().strip() == life.instance
        with life.lock:
            if drain_requested and not life.draining:
                life.draining = True
                self.drain_started = now
            draining = life.draining
        if draining:
            if not self.drain_started:
                # HTTP drain belongs to the caller, not the managed updater.
                return
            request_missing = not request.exists()
            timed_out = now - self.drain_started > 120
            if request_missing or timed_out:
                with life.lock:
                    life.draining = False
                self.drain_started = 0
                with contextlib.suppress(OSError):
                    request.unlink(missing_ok=True)
            else:
                with life.lock:
                    if (
                        not busy
                        and not life.active
                        and not any(c[0] != "eda" for c in life.clients.values())
                    ):
                        life.stopping = True
            return
        check = self.directory / "checked"
        bootstrap = self.root / "bootstrap" / "Bootstrap.exe"
        if (
            self.state() in {"IDLE", "FAILED"}
            and bootstrap.is_file()
            and (self.directory / "updates").exists()
            and (not check.exists() or time.time() - check.stat().st_mtime >= 86400)
        ):
            with contextlib.suppress(OSError):
                check.touch()
                self.child = subprocess.Popen(
                    [str(bootstrap), "--prepare"], creationflags=subprocess.CREATE_NO_WINDOW
                )


def service(server):
    life = server.life
    with life.lock:
        if life.stopping:
            return
    # Expire and collect stale clients under life.lock only; perform scheduler,
    # progressive job cancellation, busy checks, and managed disk I/O outside
    # life.lock so incoming POST requests and the accept loop never stall.
    for client in life.drain_expired():
        server.scheduler.cancel(client, check_vault=False)
    if hasattr(server, "progressive_jobs"):
        for job in server.progressive_jobs.cancel_abandoned():
            server.scheduler.cancel(
                job.owner, job.scheduler_id, force=True, check_vault=False
            )
    server.scheduler.enforce_deadlines()
    busy = (
        server.pending_requests_count()
        or server.active_plans
        or server.solver_runner.active_workers
        or server.coordinator.pending_count
        or server.has_uncertain_state()
    )
    if hasattr(server, "upgrade_coordinator"):
        server.upgrade_coordinator.tick(busy_now=bool(busy))
    if not life.idle_exit:
        return
    if life.managed:
        server.runtime.tick(busy)
    if life.retire(busy) or life.stopping:
        server.schedule_shutdown()
