"""One engine per endpoint. Client lifetime is independent of board routing."""

import contextlib
import ctypes
import hashlib
import os
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

import psutil


@contextlib.contextmanager
def startup_lock(port):
    if os.name != "nt":
        import fcntl

        # A per-user advisory lock serializes the probe/drain/start sequence across
        # processes. Never unlink it: another starter can be waiting on the inode.
        directory = Path.home() / ".cache" / "eprjphys" / "locks"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(directory / f"startup-{int(port)}.lock", flags, 0o600)
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Engine startup lock timed out") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                # A forked child may still own a duplicate of this open description.
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
        return
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    user = hashlib.sha256(psutil.Process().username().lower().encode()).hexdigest()[:20]
    handle = kernel.CreateMutexW(None, False, f"Local\\EprjPhys-{user}-{port}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    handle = wintypes.HANDLE(handle)
    try:
        if kernel.WaitForSingleObject(handle, 30000) not in (0, 128):
            raise TimeoutError("Engine startup lock timed out")
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def _session(pid):
    value = ctypes.c_ulong()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(value)):
        raise OSError("Session unavailable")
    return value.value


class Host:
    def __init__(self, proc):
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x101000, False, proc.pid)
        if not handle:
            raise OSError("Host unavailable")
        self.handle = wintypes.HANDLE(handle)
        self.kernel = kernel
        self.proc = proc
        if not self.alive():
            self.close()
            raise OSError("Host replaced")

    def alive(self):
        if self.handle is None:
            return False
        return self.kernel.WaitForSingleObject(self.handle, 0) == 258 and self.proc.is_running()

    def close(self):
        handle = self.handle
        if handle is not None:
            self.handle = None
            self.kernel.CloseHandle(handle)


def identify_host(peer_port, server_port):
    """Resolve the actual loopback peer. Never accept a PID from a request."""
    if os.name != "nt":
        return None
    with contextlib.suppress(OSError, psutil.Error, StopIteration):
        pid = next(
            c.pid
            for c in psutil.net_connections("tcp4")
            if c.pid
            and c.laddr.port == peer_port
            and c.raddr
            and c.raddr.port == server_port
            and c.laddr.ip == "127.0.0.1"
        )
        proc = psutil.Process(pid)
        me = psutil.Process()
        exe = Path(proc.exe())
        if exe.name.lower() != "lceda-pro.exe" or not exe.is_file():
            return None
        me_username = me.username()
        me_session = _session(me.pid)
        for candidate in [proc, *proc.parents()]:
            if Path(candidate.exe()) != exe or candidate.username() != me_username:
                break
            if _session(candidate.pid) != me_session:
                break
            if not any(a.startswith("--type=") for a in candidate.cmdline()):
                return Host(candidate)
    return None


class Lifecycle:
    def __init__(self, managed=False, clock=time.monotonic):
        self.lock = threading.RLock()
        self.clock = clock
        self.started = clock()
        self.instance = uuid.uuid4().hex
        self.managed = managed
        self.idle_exit = managed or os.environ.get("EPRJPHYS_IDLE_EXIT") == "1"
        self.clients = {}
        self.hosts = {}
        self.idle = None
        self.deadline = self.started + 60
        self.stopping = False
        self.draining = False
        self.active = 0
        # Includes admitted POSTs still reading their body. Heartbeats and
        # control requests must not keep a deferred update busy.
        self.work_posts: set[threading.Thread] = set()
        self.expired = set()

    def _expire(self):
        now = self.clock()
        for pid, host in list(self.hosts.items()):
            if not host.alive():
                host.close()
                del self.hosts[pid]
                for key, (_, _, owner) in list(self.clients.items()):
                    if owner == pid:
                        self.expired.add(key)
                        del self.clients[key]
        for key, (kind, expiry, _) in list(self.clients.items()):
            if expiry <= now:
                if kind != "cli":
                    self.expired.add(key)
                del self.clients[key]

    def touch(self, key, kind, peer=None, release=False):
        if kind not in {"eda", "mcp", "cli"} or not key or len(key) > 128:
            raise ValueError("Invalid lifecycle client")
        need_host = False
        with self.lock:
            self._expire()
            self.expired.discard(key)
            if release:
                self.clients.pop(key, None)
                return
            if self.stopping or len(self.clients) >= 512 and key not in self.clients:
                raise ValueError("Engine unavailable")
            if kind == "eda" and peer and key not in self.clients:
                need_host = True
            else:
                pid = self.clients.get(key, (None, None, None))[2]
                now = self.clock()
                self.clients[key] = kind, now + 60, pid
                self.idle = None
                self.deadline = now + 60 if kind == "eda" and not pid else now
                return

        # Run psutil.net_connections("tcp4") outside self.lock so BridgeServer.service_actions()
        # never stalls HTTP accepts waiting on a system-wide TCP table scan.
        host = identify_host(*peer) if need_host else None
        try:
            with self.lock:
                self._expire()
                self.expired.discard(key)
                if self.stopping or len(self.clients) >= 512 and key not in self.clients:
                    raise ValueError("Engine unavailable")
                pid = self.clients.get(key, (None, None, None))[2]
                if host is not None:
                    pid = host.proc.pid
                    if pid in self.hosts:
                        host.close()
                    else:
                        self.hosts[pid] = host
                    host = None
                now = self.clock()
                self.clients[key] = kind, now + 60, pid
                self.idle = None
                self.deadline = now + 60 if kind == "eda" and not pid else now
        finally:
            if host is not None:
                host.close()

    def retire(self, busy):
        with self.lock:
            self._expire()
            if not self.idle_exit or self.stopping or self.draining:
                return False
            if self.clients or self.hosts or self.active or busy:
                self.idle = None
                return False
            now = self.clock()
            if self.idle is None:
                self.idle = now
            self.stopping = now >= max(self.deadline, self.idle + 10)
            return self.stopping

    def snapshot(self):
        from eprjphys.server.daemon_runtime import has_uri_launcher_registered

        caps = ["leases", "jobs", "managed-start", "control-upgrade"]
        if has_uri_launcher_registered():
            caps.append("uri-launcher")
        with self.lock:
            self._expire()
            counts = Counter(v[0] for v in self.clients.values())
            return dict(
                instance_id=self.instance,
                protocol_version=1,
                capabilities=caps,
                lifecycle_state="DRAINING" if self.draining or self.stopping else "READY",
                ownership="managed" if self.managed else "manual",
                uptime_s=int(self.clock() - self.started),
                clients={**counts, "hosts": len(self.hosts)},
            )

    def drain_expired(self) -> list[str]:
        """Expire stale hosts/clients and atomically return newly expired client IDs."""
        with self.lock:
            self._expire()
            if not self.expired:
                return []
            expired = list(self.expired)
            self.expired.clear()
            return expired

    def close(self):
        with self.lock:
            for host in self.hosts.values():
                host.close()
            self.hosts.clear()
