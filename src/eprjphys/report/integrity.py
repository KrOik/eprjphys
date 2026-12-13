"""Self-contained offline study report sharing the EDS workbench renderers."""

import json
from pathlib import Path

from eprjphys.core.watermark import embed_html_watermark

from .design_tokens import EDS_TOKENS_CSS
from .html_report import _build_html_watermark_payload


def _asset(name):
    local = Path(__file__).parent / "integrity_assets" / name
    if not local.is_file():
        local = Path(__file__).resolve().parents[3] / "jlc-extension" / "iframe" / "src" / name
    return local.read_text(encoding="utf-8")


def render_html(data):
    styles = "\n".join(
        [
            EDS_TOKENS_CSS,
            *(
                _asset("css/" + name + ".css")
                for name in ("components", "gnd_workbench", "integrity")
            ),
        ]
    )
    scripts = "\n".join(
        _asset("js/" + name + ".js") for name in ("components", "gnd_charts", "integrity")
    )
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False).replace("<", r"\u003c")
    title = {"margins": "电压容差", "zprofile": "阻抗与阶跃", "crosstalk": "开关串扰"}[
        data["action"]
    ]
    html = f"""<!doctype html>
<html lang="zh-CN" data-theme="light"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EprjPhys · {title}</title><style>{styles}
body {{ margin:0; }}
</style></head><body class="pi-study">
<header><strong>EprjPhys · {title}</strong><button id="theme">切换明暗</button>
<button id="print">打印 / PDF</button></header><main class="pi-main pi-stack"></main>
<script>
'use strict';
function escapeHtml(v) {{
  const element=document.createElement('div');
  element.textContent=String(v??'');
  return element.innerHTML.replaceAll('"','&quot;').replaceAll("'",'&#39;');
}}
function edsNum(v) {{ return v==null||!Number.isFinite(Number(v))?null:Number(v); }}
{scripts}
const redraw=IntegrityView.mount(document.querySelector('main'),{payload});
document.getElementById('theme').onclick=()=>{{
  const root=document.documentElement;
  root.dataset.theme=root.dataset.theme==='dark'?'light':'dark';
  redraw();
}};
document.getElementById('print').onclick=()=>window.print();
</script></body></html>"""
    return embed_html_watermark(html, _build_html_watermark_payload(), inject_text_zw=False)
