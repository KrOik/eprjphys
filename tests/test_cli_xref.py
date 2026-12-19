"""CLI JSON projections should preserve numerical evidence and upstream failure states."""

from __future__ import annotations

import io
import json

import pytest

from eprjphys.cli.main import main
from eprjphys.demo import demo_board_path
from eprjphys.mcp.response_store import ResponseStore


def _cli(capsys, *args, code=0):
    actual = main(list(args))
    captured = capsys.readouterr()
    assert actual == code, captured.err
    assert len(captured.out.strip().encode("utf-8")) <= 4096
    result = json.loads(captured.out)
    assert "result_ref" not in result
    return result


def test_power_and_geometry_full_json_feed_the_same_selectors(monkeypatch, capsys):
    board = str(demo_board_path())
    args = ["board", "neighborhood", board, "--move", "U1", "0.1", "-0.3", "90", "--full"]
    assert main(args) == 0
    text = capsys.readouterr().out
    path = "preview.components[0].pads"
    expected = json.loads(text)["preview"]["components"][0]["pads"][14:17]
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    rows = _cli(
        capsys,
        "xref",
        "slice",
        "-",
        "--path",
        path,
        "--column",
        "pad",
        "--column",
        "net",
        "--column",
        "xy_mm",
        "--offset",
        "14",
        "--limit",
        "3",
    )
    assert rows["rows"] == [[p[k] for k in ("pad", "net", "xy_mm")] for p in expected]
    assert rows["next_offset"] == 17 and rows["total_items"] == 48
    assert rows["rows"][1] == ["U1.16", "PA6", [23.51601, 9.008684]]
    assert rows["source_status"] == {"ok": True}

    args = ["power", "resistance", board, "--pair", "C18.2", "U1.36", "--dx-mm", "0.2"]
    assert main([*args, "--full"]) == 0
    text = capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    r, p = "baseline.results[0].resistance_mohm", "baseline.results[0].dissipation_w"
    values = _cli(capsys, "xref", "slice", "-", "--field", r, "--field", p)
    raw = json.loads(text)["baseline"]["results"][0]
    assert values["complete"]
    assert values["values"] == {r: raw["resistance_mohm"], p: raw["dissipation_w"]}


def test_redirected_cli_json_is_utf8_even_under_legacy_pipe_encoding(tmp_path):
    import os
    import subprocess
    import sys

    value = "电源 Ω ↪ 💡"
    report = tmp_path / "报告.json"
    report.write_text(json.dumps({"label": value}, ensure_ascii=False), encoding="utf-8-sig")
    env = dict(os.environ, DO_NOT_TRACK="1", PYTHONIOENCODING="gbk", EPRJPHYS_HOME=str(tmp_path))
    command = [sys.executable, "-m", "eprjphys", "xref", "slice"]
    first = subprocess.run(
        [*command, str(report), "--path", "label"],
        env=env,
        capture_output=True,
        check=True,
        timeout=60,
    )
    assert json.loads(first.stdout.decode("utf-8"))["value"] == value
    second = subprocess.run(
        [*command, "-", "--path", "value"],
        input=first.stdout,
        env=env,
        capture_output=True,
        check=True,
        timeout=60,
    )
    assert json.loads(second.stdout.decode("utf-8"))["value"] == value


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_cli_utf_and_oversize_documents_have_no_mcp_store_limit(tmp_path, capsys, encoding):
    rows = [{"pad": f"R{i}.1", "noisy": "电" * 500, "at": [0.25, i]} for i in range(4001)]
    source = tmp_path / "完整报告.json"
    document = {"notes": "后续核对", "pads": rows}
    source.write_text(json.dumps(document, ensure_ascii=False), encoding=encoding)
    assert ResponseStore().save(document) is None
    cmd = ["xref", "slice", str(source)]
    page = _cli(capsys, *cmd, "--path", "pads", "--offset", "3999", "--column", "at[1]")
    assert page["rows"] == [[3999], [4000]]
    assert page["done"] and page["next_offset"] is None
    fields = _cli(capsys, *cmd, "--field", "notes", "--field", "pads", "--field", "height")
    assert fields["values"] == {"notes": "后续核对"}
    assert fields["omitted"] == ["pads"] and fields["missing"] == ["height"]
    assert not fields["complete"]
    directory = _cli(capsys, *cmd, "--directory")
    assert directory["directory"][-1] == {"path": "pads", "value_type": "list", "items": 4001}
    search = _cli(capsys, *cmd, "--search", "r4000")
    assert search["matches"][0]["path"] == "pads[4000].pad"


@pytest.mark.parametrize("action", ["padcheck", "dfm"])
def test_cli_slice_keeps_failed_gate_exit_code(tmp_path, capsys, action):
    assert main(["gate", action, str(demo_board_path())]) == 1
    raw = capsys.readouterr().out
    path = tmp_path / f"{action}.json"
    path.write_text(raw, encoding="utf8")
    result = _cli(
        capsys,
        "xref",
        "slice",
        str(path),
        "--path",
        "findings",
        "--column",
        "code",
        "--limit",
        "1",
        code=1,
    )
    assert result["ok"]
    assert result["source_status"]["ok"] is False
    assert result["source_status"]["verdict"] == "fail"
    assert result["rows"] == [[json.loads(raw)["findings"][0]["code"]]]
    assert path.read_text(encoding="utf8") == raw
    path.write_text('{"ok":false,"runnable":false,"verdict":"fail"}', encoding="utf8")
    assert not _cli(capsys, "xref", "slice", str(path), code=2)["source_status"]["runnable"]


def test_cli_slice_does_not_hide_missing_columns_or_change_numbers(tmp_path, capsys):
    path = tmp_path / "evidence.json"
    payload = [{"a": [0, 1.234567890123457], "b": None}, {"a": [1]}]
    path.write_text(json.dumps(payload))
    cmd = ["xref", "slice", str(path)]
    cli = _cli(capsys, *cmd, "--column", "a[1]", "--column", "b")
    store = ResponseStore()
    ref = store.save(payload)
    comparison = store.read(ref, columns=["a[1]", "b"], budget=4096)
    comparison.pop("result_ref")
    assert cli == comparison
    assert cli["missing_cells"] == [[1, 0], [1, 1]]
    assert cli["rows"][0] == [1.234567890123457, None]
    for flags, err in [
        (["--path", "[0].__class__"], "FORBIDDEN_PATH_SEGMENT"),
        (["--path", "[10]"], "RESULT_PATH_NOT_FOUND"),
        (["--field", "a", "--column", "b"], "INVALID_ARGUMENT"),
        (["--field", "a", "--limit", "2"], "INVALID_ARGUMENT"),
        (["--offset", "-1"], "INVALID_ARGUMENT"),
    ]:
        assert _cli(capsys, *cmd, *flags, code=1)["error_code"] == err


@pytest.mark.parametrize("raw", ["", "bad sensitive content", "{}{}", "[NaN]", "1e900"])
def test_cli_slice_requires_a_single_finite_json_document(monkeypatch, capsys, raw):
    monkeypatch.setattr("sys.stdin", io.StringIO(raw))
    assert main(["xref", "slice", "-"]) == 1
    io_result = capsys.readouterr()
    assert not io_result.out and "sensitive content" not in io_result.err
    assert "JSON" in io_result.err
