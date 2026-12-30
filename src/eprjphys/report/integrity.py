"""Self-contained offline study report sharing the EDS workbench renderers."""

import json
from pathlib import Path

from eprjphys.core.watermark import maybe_embed_html_watermark
from eprjphys.version import __version__

from .design_tokens import EDS_TOKENS_CSS
from .provenance_copy import NON_CERTIFICATION_DISCLAIMER_ZH

_INTEGRITY_CSS_FILES: tuple[str, ...] = (
    "components.css",
    "gnd_workbench.css",
    "integrity.css",
)
_INTEGRITY_JS_FILES: tuple[str, ...] = (
    "components.js",
    "gnd_charts.js",
    "integrity.js",
)


def _asset(name):
    local = Path(__file__).parent / "integrity_assets" / name
    if not local.is_file():
        local = Path(__file__).resolve().parents[3] / "jlc-extension" / "iframe" / "src" / name
    return local.read_text(encoding="utf-8")


def render_html(data):
    styles = "\n".join(
        [
            EDS_TOKENS_CSS,
            *(_asset(f"css/{name}") for name in _INTEGRITY_CSS_FILES),
        ]
    )
    scripts = "\n".join(_asset(f"js/{name}") for name in _INTEGRITY_JS_FILES)
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False).replace("<", r"\u003c")
    title = {"margins": "电压容差", "zprofile": "阻抗与阶跃", "crosstalk": "开关串扰"}[
        data["action"]
    ]
    html = f"""<!doctype html>
<html lang="zh-CN" data-theme="light"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EprjPhys · {title}</title><style>{styles}
body {{ margin:0; }}
.pi-disclaimer {{
  font-size: var(--fs-meta); color: var(--text-muted);
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--border-subtle); text-align: center;
}}
</style></head><body class="pi-study">
<header><strong>EprjPhys · {title}</strong><button id="theme">切换明暗</button>
<button id="print">打印 / PDF</button></header><main class="pi-main pi-stack"></main>
<footer class="pi-disclaimer">{NON_CERTIFICATION_DISCLAIMER_ZH}</footer>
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
    return maybe_embed_html_watermark(
        html,
        surface="html_report",
        build_stamp=__version__,
        inject_text_zw=False,
    )
