"""Free board legends are read-only, paginated data in both inspect interfaces."""

import json
import shutil
from pathlib import Path

import pytest

from conftest import parse_call_tool_dict
from eprjphys.cli import main
from eprjphys.core.ir import BoardGeometry, SilkscreenText
from eprjphys.mcp.schemas.board import BoardNeighborhoodRequest
from eprjphys.solvers.board_index import BoardIndex
from eprjphys.solvers.pad_probes import PadIndex


def test_labels_keep_duplicates_and_filter_by_anchor():
    top = "Top Silkscreen Layer"
    board = BoardGeometry(
        "rows",
        silkscreen_texts=[
            SilkscreenText(top, "Ch1", -1, 2, 1, -90, "RIGHT_TOP"),
            SilkscreenText(top, "Ch1", 0, 2, 1),
            SilkscreenText(top, "Ch2", -1, 3, 1),
            SilkscreenText("Bottom", "Ch3", -1, 2, 1),
            SilkscreenText(top, "电压", -1, 2, 1),
        ],
    )
    query = BoardIndex(PadIndex(board)).query
    page = query(view="labels", layer=top.lower(), search="ch", bbox_mm=[-1, 2, 0, 3])
    assert page["rows"] == [["Ch1", top, -1, 2, 270, "RIGHT_TOP", 1]]
    assert query(view="labels", search="ch1", columns=["text"])["rows"] == [["Ch1"], ["Ch1"]]
    for field in ["refs", "nets"]:
        with pytest.raises(ValueError, match="labels"):
            query(view="labels", **{field: ["Ch1"]})
        with pytest.raises(ValueError, match="labels"):
            BoardNeighborhoodRequest(board_path="a.epro2", view="labels", **{field: ["Ch1"]})


def test_empty_and_clipped_labels():
    board = BoardGeometry("labels")
    assert BoardIndex(PadIndex(board)).query(view="labels")["rows"] == []
    text = "字" * 4000
    board.silkscreen_texts.append(SilkscreenText("Top", text, 0, 0, 1))
    query = BoardIndex(PadIndex(board)).query
    assert query(view="labels")["page"]["clipped_text"]
    assert query(view="labels", full=True)["rows"][0][0] == text


@pytest.mark.integration
def test_inspect_labels_cli_and_mcp_cursor(tmp_path, capsys, mcp_test_client):
    src = Path(__file__).parent / "fixtures/public/mini_4layer.eprj3"
    project = shutil.copytree(src, tmp_path / "labels.eprj3")
    pcb = project / "PCB/board.epcb2"
    with pcb.open("a", encoding="utf-8") as f:
        for i, (lid, text) in enumerate([(3, "通道1"), (1, "copper"), (4, '{"view":"pads"}')]):
            head = dict(type="STRING", ticket=900 + i, id=f"s{i}")
            body = dict(layerId=lid, text=text, x=100, y=200, angle=90, origin="LEFT_BOTTOM")
            f.write(f"\n{json.dumps(head)}||{json.dumps(body)}|\n")
    before = pcb.read_bytes()
    assert main(["board", "inspect", str(project), "--view", "labels"]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli["columns"] == [
        "text",
        "layer",
        "x_mm",
        "y_mm",
        "angle_deg",
        "origin",
        "font_size_mm",
    ]
    assert [r[0] for r in cli["rows"]] == ["通道1", '{"view":"pads"}']
    assert cli["rows"][0][2:6] == [2.54, 5.08, 90, "LEFT_BOTTOM"]
    args = dict(view="labels", board_path=str(project), limit=1)
    rows = []
    for _ in range(2):
        result = mcp_test_client.call_tool("eprjphys_board_inspect", args)
        data = parse_call_tool_dict(result)
        assert not result.is_error, data
        rows.extend(data["rows"])
        args["cursor"] = data.get("nextCursor")
    assert rows == cli["rows"]
    assert args["cursor"] is None
    assert pcb.read_bytes() == before
