import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
import yaml

from eprjphys.adapters.pdn_importers import hydrate
from eprjphys.core.intent import (
    LoadGroupIntent,
    LoadStep,
    PowerIntent,
    RegulatorIntent,
    load_power_intent,
)
from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, TraceSegment
from eprjphys.core.result_archive import open_result, save_result
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.watermark import extract_watermark
from eprjphys.pipeline import run_integrity, save_intent
from eprjphys.solvers.tolerance_stack import stack


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "private"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    yield
    reset_default_tracker()


def test_stack_and_uncertainty():
    load = LoadGroupIntent(
        "U", "V", 1, total_tolerance="5%", dc_tolerance=[30, 25], ac_tolerance=20
    )
    t = dict(undershoot_mv=10, overshoot_mv=12)
    budget = stack(load, 1, -12, 5, [3, 4], t)
    assert budget["status"] == "PASS"
    assert budget["rows"][-1]["used_mv"] == [32, 10]
    load.total_tolerance = 30
    assert stack(load, 1, -12, 5, [3, 4], t)["status"] == "FAIL"
    assert stack(load, 1, -12, 5, None, t)["status"] == "INCOMPLETE"


def test_hydrate_untrusted_and_snapshot(tmp_path):
    path = tmp_path / "model.pdn.json"
    path.write_text(
        json.dumps(
            dict(
                sources=[dict(refdes="J", net="V", voltage=1, confirmed=True)],
                loads=[dict(net="V", refdes="U", current_a=0.1, confirmed=True)],
            )
        )
    )
    intent = hydrate([path])
    assert intent.unconfirmed_count() == 2
    assert hydrate([path], trust_imported=True).unconfirmed_count() == 0
    out = tmp_path / "power.yaml"
    save_intent(intent, out)
    assert load_power_intent(out) == intent
    result = dict(values=np.linspace(1, 10, 50).tolist())
    p = tmp_path / "snapshot.zip"
    save_result(p, result)
    assert open_result(p) == result
    assert extract_watermark(p, require_valid_mac=True)
    other = io.BytesIO()
    np.save(other, np.array([object()]))
    with zipfile.ZipFile(p, "a") as z:
        z.writestr("unexpected.npy", other.getvalue())
    with pytest.raises(ValueError):
        open_result(p)


def test_connected_sweep_and_thermal(tmp_path):
    board = BoardGeometry(
        "twoport",
        stackup=[
            StackupLayer("T", 0, "copper", 35e-6),
            StackupLayer("FR", 1, "dielectric", 0.2e-3),
            StackupLayer("B", 2, "copper", 35e-6),
        ],
    )
    for name, layer in [("V", "T"), ("GND", "B")]:
        board.traces.append(TraceSegment(name, layer, (0, 0), (10, 0), 1.0))
        for ref, x in [("J", 0), ("C1", 8), ("U", 10)]:
            board.pads.append(Pad(ref, layer, name, layer, x, 0, 0.5, 0.5))
    intent = PowerIntent(
        regulators=[RegulatorIntent("J", "V", 1, confirmed=True, dc_accuracy_pct_or_v="1%")],
        loads=[
            LoadGroupIntent(
                "U",
                "V",
                0.1,
                confirmed=True,
                total_tolerance=100,
                dc_tolerance=40,
                ac_tolerance=60,
                load_step=LoadStep(0.1, 1),
            )
        ],
        models={"capacitors": {"C1": {"nominal_f": 1e-6, "esl_h": 0.5e-9, "esr_ohm": 0.01}}},
        analysis=dict(thermal=dict(airflow_m_per_s=1), ripple_mv=[1, 2], points_per_decade=10),
    )
    result = run_integrity(board, "margins", intent=intent)
    assert result["status"] == "PASS"
    assert result["metrics"]["tolerance_stack_worst_margin_mv"] > 0
    assert result["dc"]["thermal"]["heat_balance_error_w"] < 1e-7
    assert result["profiles"][0]["capacitors"][0]["voltage_v"] < 1
    assert not (tmp_path / "private").exists()


@pytest.mark.integration
def test_cli_and_mcp(tmp_path, capsys):
    from conftest import McpSyncTestClient
    from eprjphys.cli.main import main

    board = Path("src/eprjphys/demo/eprjphys_demo.epro2")
    config = tmp_path / "settings.yaml"
    config.write_text(yaml.safe_dump(dict(harmonics=12, limit=1)))
    html = tmp_path / "noise.html"
    assert (
        main(["power", "crosstalk", str(board), "--config", str(config), "--out-html", str(html)])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["noise"]["preview"]
    assert extract_watermark(html, require_valid_mac=True)
    html_text = html.read_text(encoding="utf8")
    assert "data-cursor" in html_text
    assert "同步游标" not in html_text
    client = McpSyncTestClient()
    result = client.call_dict(
        "eprjphys_power_crosstalk", {"board_path": str(board), "config": {"harmonics": 12}}
    )
    assert result["ok"]
    ref = result["board_ref"]
    margin_intent = tmp_path / "margins_intent.yaml"
    margin_intent.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "ground_nets": ["GND"],
                "rails": [
                    {
                        "net": "+5V",
                        "nominal_voltage_v": 5.0,
                        "max_current_a": 1.0,
                        "source_refs": ["USB1"],
                        "load_refs": ["LDO1"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert client.call_dict(
        "eprjphys_power_margins", {"board_ref": ref, "intent_path": str(margin_intent)}
    )["ok"]
    assert not (tmp_path / "private").exists()


def test_missing_budget_is_a_gate_finding():
    from eprjphys.vcs.ci_runner import emit_sarif_210, run_ci_pipeline
    from eprjphys.vcs.manifest import default_manifest

    board = Path("src/eprjphys/demo/eprjphys_demo.epro2")
    manifest = default_manifest(board_path=str(board), project_name="incomplete")
    manifest.gates.min_tolerance_stack_worst_margin_mv = 0
    result = run_ci_pipeline(board, manifest=manifest, target="tapeout-signoff")
    assert result["exit_code"] == 1
    sarif = json.loads(emit_sarif_210(result))
    assert sarif["version"] == "2.1.0"
    assert any(
        row["ruleId"] == "GATE_MIN_TOLERANCE_STACK_WORST_MARGIN_MV"
        for row in sarif["runs"][0]["results"]
    )


def test_panel_import_is_a_draft_not_a_file_read():
    from eprjphys.pipeline import preview_hydrate

    base = PowerIntent(models={"capacitors": {"C0": {"nominal_f": 1e-6}}})
    item = {
        "name": "power.pdn.json",
        "text": json.dumps(
            dict(
                sources=[dict(refdes="J", net="V", voltage=5, confirmed=True)],
                capacitors={"C1": {"nominal_f": 1e-5}},
            )
        ),
    }
    preview = preview_hydrate([item], base, None)["intent"]
    assert not preview["regulators"][0]["confirmed"]
    assert set(preview["models"]["capacitors"]) == {"C0", "C1"}
    assert set(base.models["capacitors"]) == {"C0"}
    with pytest.raises(ValueError):
        preview_hydrate([{**item, "name": "../bad.json"}], base, None)
