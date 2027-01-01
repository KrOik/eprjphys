"""Self-contained offline study report sharing the EDS workbench renderers."""

import json
from pathlib import Path

from eprjphys.core.watermark import maybe_embed_html_watermark
from eprjphys.version import __version__

from .design_tokens import EDS_TOKENS_CSS
from .html_shell import render_html_shell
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
            """body { margin:0; }
.pi-study header h1 {
  font-size: var(--fs-title);
  font-weight: var(--fw-strong, 600);
  margin: 0 auto 0 0;
}
.pi-disclaimer {
  font-size: var(--fs-meta); color: var(--text-muted);
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--border-subtle); text-align: center;
}""",
        ]
    )
    scripts = "\n".join(_asset(f"js/{name}") for name in _INTEGRITY_JS_FILES)
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False).replace("<", r"\u003c")
    title = {"margins": "电压容差", "zprofile": "阻抗与阶跃", "crosstalk": "开关串扰"}[
        data["action"]
    ]
    header_html = (
        f'<h1>EprjPhys · {title}</h1>'
        '<button id="theme" type="button" aria-pressed="false">切换明暗</button>\n'
        '<button id="print" type="button">打印 / PDF</button>'
    )
    script = f"""
'use strict';
function escapeHtml(v) {{
  const element=document.createElement('div');
  element.textContent=String(v??'');
  return element.innerHTML.replaceAll('"','&quot;').replaceAll("'",'&#39;');
}}
function edsNum(v) {{ return v==null||!Number.isFinite(Number(v))?null:Number(v); }}
{scripts}
const redraw=IntegrityView.mount(document.querySelector('main'),{payload});
const themeBtn=document.getElementById('theme');
themeBtn.onclick=()=>{{
  const root=document.documentElement;
  const isDark=root.dataset.theme!=='dark';
  root.dataset.theme=isDark?'dark':'light';
  themeBtn.setAttribute('aria-pressed',String(isDark));
  redraw();
}};
document.getElementById('print').onclick=()=>window.print();
"""
    html = render_html_shell(
        title=f"EprjPhys · {title}",
        styles=styles,
        header_html=header_html,
        main_html="",
        footer_html=NON_CERTIFICATION_DISCLAIMER_ZH,
        script=script,
        html_attrs={"data-theme": "light"},
        body_class="pi-study",
        main_class="pi-main pi-stack",
        footer_class="pi-disclaimer",
    )
    return maybe_embed_html_watermark(
        html,
        surface="html_report",
        build_stamp=__version__,
        inject_text_zw=False,
    )
