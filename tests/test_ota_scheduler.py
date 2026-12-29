"""Unit and integration tests for the idle-aware OTA auto-update scheduler."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.ota_registry import OtaCatalogRegistry, reset_ota_pack
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.ota_catalogs import (
    HttpFetchResult,
    OtaCatalogStore,
    OtaRemoteSyncClient,
    OtaRemoteSyncConfig,
    sign_ota_pack,
)
from eprjphys.server.ota_scheduler import (
    HostLoadProbe,
    OtaAutoUpdateConfig,
    OtaAutoUpdateScheduler,
    sample_host_cpu_pct,
)
from eprjphys.server.release_trust import ed25519_generate_keypair


@pytest.fixture(autouse=True)
def _clean_global_ota():
    reset_ota_pack()
    yield
    reset_ota_pack()


def _signed_remote_fixture(tmp_path: Path, revision: str = "2026.08.1"):
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    reg = OtaCatalogRegistry()
    store = OtaCatalogStore(
        tmp_path / "ota",
        registry=reg,
        require_signature=True,
        public_key_raw_b64=pub_b64,
    )
    pack = {
        "schema_version": 1,
        "pack_id": "sched-pack",
        "revision": revision,
        "domains": {"numeric_rules": {"padcheck_rules": {"short_error_mm": 0.13}}},
    }
    pack_bytes = json.dumps(pack, sort_keys=True).encode("utf-8")
    pack_sha = hashlib.sha256(pack_bytes).hexdigest()
    sig = sign_ota_pack(pack, seed)
    manifest_bytes = json.dumps(
        {
            "revision": revision,
            "pack_url": "https://cdn.example.com/ota/pack.json",
            "sha256": pack_sha,
            "signature": sig,
        }
    ).encode("utf-8")
    return reg, store, pub_b64, manifest_bytes, pack_bytes


def test_startup_grace_defers_check_until_elapsed(tmp_path: Path):
    reg, store, pub_b64, manifest_bytes, pack_bytes = _signed_remote_fixture(tmp_path)
    clock = [1000.0]
    fetch_calls = []

    def fetcher(url: str, _t: float, _m: int) -> bytes:
        fetch_calls.append(url)
        return manifest_bytes if "manifest" in url else pack_bytes

    client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=fetcher,
    )
    probe = HostLoadProbe(
        cpu_sampler=lambda: 10.0,
        active_work_fn=lambda: 0,
        last_work_monotonic_fn=lambda: 0.0,
        monotonic_fn=lambda: clock[0],
    )
    sched = OtaAutoUpdateScheduler(
        client,
        OtaAutoUpdateConfig(enabled=True, startup_delay_s=180.0, check_interval_s=3600.0),
        load_probe=probe,
        monotonic_fn=lambda: clock[0],
        jitter_fn=lambda _a, _b: 0.0,
    )

    # During startup grace (t=1000 -> 1100 < 1180): must defer and NEVER hit network
    clock[0] = 1100.0
    r1 = sched.run_once_if_idle()
    assert r1["action"] == "deferred"
    assert r1["reason"] == "startup_grace"
    assert fetch_calls == []
    assert sched.status()["in_startup_grace"] is True
    assert sched.status()["last_deferred_reason"] == "startup_grace"

    # After startup grace (t=1185 >= 1180): runs cleanly
    clock[0] = 1185.0
    r2 = sched.run_once_if_idle()
    assert r2["action"] == "checked"
    assert r2["result"]["status"] == "applied"
    assert reg.get_active_snapshot().manifest.revision == "2026.08.1"
    assert len(fetch_calls) == 2


def test_high_cpu_active_solve_and_cooldown_deferrals(tmp_path: Path):
    _reg, store, pub_b64, manifest_bytes, pack_bytes = _signed_remote_fixture(tmp_path)
    clock = [500.0]
    active_work = [1]
    last_work = [0.0]
    cpu_pct = [82.5]
    fetch_calls: list[str] = []

    client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=lambda url, _t, _m: (
            fetch_calls.append(url) or (manifest_bytes if "manifest" in url else pack_bytes)
        ),
    )
    probe = HostLoadProbe(
        cpu_sampler=lambda: cpu_pct[0],
        active_work_fn=lambda: active_work[0],
        last_work_monotonic_fn=lambda: last_work[0],
        monotonic_fn=lambda: clock[0],
    )
    applied_events: list[dict[str, Any]] = []
    sched = OtaAutoUpdateScheduler(
        client,
        OtaAutoUpdateConfig(
            enabled=True,
            startup_delay_s=0.0,
            max_host_cpu_pct=45.0,
            solve_cooldown_s=30.0,
            defer_backoff_base_s=60.0,
            defer_backoff_max_s=300.0,
        ),
        load_probe=probe,
        on_applied=applied_events.append,
        monotonic_fn=lambda: clock[0],
        jitter_fn=lambda _a, _b: 0.0,
    )

    # 1. Active solve -> deferred with engine_busy (60s backoff)
    r_busy = sched.run_once_if_idle()
    assert r_busy["action"] == "deferred"
    assert r_busy["reason"] == "engine_busy"
    assert r_busy["retry_in_s"] == pytest.approx(60.0)

    # 2. Solve just finished 10s ago -> deferred with solve_cooldown (120s backoff)
    active_work[0] = 0
    last_work[0] = 490.0
    r_cool = sched.run_once_if_idle()
    assert r_cool["action"] == "deferred"
    assert r_cool["reason"] == "solve_cooldown"
    assert r_cool["retry_in_s"] == pytest.approx(120.0)

    # 3. Past cooldown, but host CPU is 82.5% > 45% -> deferred (240s backoff)
    clock[0] = 530.0
    r_cpu = sched.run_once_if_idle()
    assert r_cpu["action"] == "deferred"
    assert r_cpu["reason"] == "high_host_cpu:82.5%"
    assert r_cpu["retry_in_s"] == pytest.approx(240.0)
    assert fetch_calls == []
    assert sched.status()["deferred_count"] == 3
    assert sched.status()["consecutive_defers"] == 3

    # 4. Host CPU drops to 12% -> idle window succeeds, on_applied fires, defers reset
    cpu_pct[0] = 12.0
    r_ok = sched.run_once_if_idle()
    assert r_ok["action"] == "checked"
    assert r_ok["result"]["status"] == "applied"
    assert len(applied_events) == 1
    assert sched.status()["consecutive_defers"] == 0
    assert sched.status()["checks_completed"] == 1


def test_conditional_etag_304_skips_full_pack_download(tmp_path: Path):
    reg, store, pub_b64, manifest_bytes, pack_bytes = _signed_remote_fixture(tmp_path)
    seen_etags: list[str | None] = []
    pack_downloads = [0]

    def cond_fetch(
        url: str, _t: float, _m: int, if_none_match: str | None
    ) -> HttpFetchResult:
        if "manifest" in url:
            seen_etags.append(if_none_match)
            if if_none_match == '"rev-2026.08.1"':
                return HttpFetchResult(status=304, body=b"", etag='"rev-2026.08.1"')
            return HttpFetchResult(status=200, body=manifest_bytes, etag='"rev-2026.08.1"')
        pack_downloads[0] += 1
        return HttpFetchResult(status=200, body=pack_bytes, etag=None)

    client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        conditional_fetcher=cond_fetch,
    )
    sched = OtaAutoUpdateScheduler(
        client,
        OtaAutoUpdateConfig(enabled=True, startup_delay_s=0.0),
        load_probe=HostLoadProbe(cpu_sampler=lambda: 5.0),
    )

    first = sched.run_once_if_idle()
    assert first["result"]["status"] == "applied"
    assert pack_downloads[0] == 1
    assert reg.get_active_snapshot().manifest.revision == "2026.08.1"

    # Second check sends If-None-Match -> 304 Not Modified -> zero extra pack downloads
    second = sched.run_once_if_idle()
    assert second["result"]["status"] == "not_modified"
    assert seen_etags == [None, '"rev-2026.08.1"']
    assert pack_downloads[0] == 1


def test_background_thread_runs_in_idle_window_and_stops_cleanly(tmp_path: Path):
    reg, store, pub_b64, manifest_bytes, pack_bytes = _signed_remote_fixture(tmp_path)
    done_evt = threading.Event()

    client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=lambda url, _t, _m: manifest_bytes if "manifest" in url else pack_bytes,
    )
    sched = OtaAutoUpdateScheduler(
        client,
        OtaAutoUpdateConfig(
            enabled=True,
            startup_delay_s=0.05,
            check_interval_s=3600.0,
        ),
        load_probe=HostLoadProbe(cpu_sampler=lambda: 8.0),
        on_applied=lambda _r: done_evt.set(),
    )

    assert sched.start() is True
    assert sched.is_running is True
    assert done_evt.wait(timeout=3.0)
    assert reg.get_active_snapshot().manifest.revision == "2026.08.1"

    t0 = time.monotonic()
    sched.stop(timeout_s=2.0)
    assert time.monotonic() - t0 < 1.5
    assert sched.is_running is False


def test_disabled_when_unconfigured_and_env_parsing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EPRJPHYS_OTA_STARTUP_DELAY_S", "240")
    monkeypatch.setenv("EPRJPHYS_OTA_CHECK_INTERVAL_S", "7200")
    monkeypatch.setenv("EPRJPHYS_OTA_MAX_HOST_CPU_PCT", "35")
    monkeypatch.setenv("EPRJPHYS_OTA_SOLVE_COOLDOWN_S", "45")

    cfg_off = OtaAutoUpdateConfig.from_env(has_remote_url=False)
    assert cfg_off.enabled is False
    assert cfg_off.startup_delay_s == pytest.approx(240.0)
    assert cfg_off.check_interval_s == pytest.approx(7200.0)
    assert cfg_off.max_host_cpu_pct == pytest.approx(35.0)
    assert cfg_off.solve_cooldown_s == pytest.approx(45.0)

    cfg_on = OtaAutoUpdateConfig.from_env(has_remote_url=True)
    assert cfg_on.enabled is True

    # Real OS CPU probe smoke test
    host_cpu, _proc_cpu = sample_host_cpu_pct(interval_s=0.03)
    assert host_cpu is None or (0.0 <= host_cpu <= 100.0)


@pytest.mark.integration
def test_http_bridge_exposes_auto_update_status_and_stops_cleanly(tmp_path: Path):
    _reg, store, pub_b64, manifest_bytes, pack_bytes = _signed_remote_fixture(tmp_path)
    sync_client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=lambda url, _t, _m: manifest_bytes if "manifest" in url else pack_bytes,
    )
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        ota_root=tmp_path / "ota",
        ota_catalog_store=store,
        ota_sync_client=sync_client,
        ota_auto_update_config=OtaAutoUpdateConfig(
            enabled=True,
            startup_delay_s=180.0,
            check_interval_s=21600.0,
            max_host_cpu_pct=45.0,
        ),
        quiet=True,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert server.ota_scheduler.is_running is True
        req = urllib.request.Request(f"http://127.0.0.1:{server.port}/api/v1/ota/status")
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True
        auto = payload["auto_update"]
        assert auto["enabled"] is True
        assert auto["running"] is True
        assert auto["in_startup_grace"] is True
        assert auto["startup_delay_s"] == pytest.approx(180.0)
        assert auto["check_interval_s"] == pytest.approx(21600.0)
        assert auto["max_host_cpu_pct"] == pytest.approx(45.0)
    finally:
        server.shutdown()
        server.server_close()

    assert server.ota_scheduler.is_running is False
