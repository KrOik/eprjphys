"""Shared accessible HTML5 report shell for standalone offline engineering reports.

Provides consistent WCAG 2.2 Level A & AA document landmarks, skip navigation,
visible keyboard focus indicators, screen-reader-only helpers, and responsive
horizontal table scroll wrappers while allowing each report to own its theme.
"""

from __future__ import annotations

import html
from collections.abc import Mapping

SHARED_REPORT_A11Y_CSS: str = """\
.skip-link {
  position: absolute;
  left: -9999px;
  top: 0;
  z-index: 1000;
  padding: 8px 14px;
  background: var(--bg-recessed, var(--surface, #ffffff));
  color: var(--text-primary, var(--text, #0f172a));
  border: 2px solid var(--int-focus, var(--accent, #0958d9));
  border-radius: 4px;
  text-decoration: none;
  font-weight: 600;
}
.skip-link:focus,
.skip-link:focus-visible {
  left: 12px;
  top: 12px;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
:is(a, button, input, select, textarea, summary, [tabindex]):focus-visible {
  outline: 2px solid var(--int-focus, var(--accent, #0958d9));
  outline-offset: 2px;
  box-shadow: var(--int-focus-ring, 0 0 0 2px var(--int-focus, var(--accent, #0958d9)));
}
.table-wrap {
  width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
}
@media print {
  .skip-link { display: none; }
}
"""


def _format_attrs(attrs: Mapping[str, str] | None) -> str:
    if not attrs:
        return ""
    parts = [
        f'{html.escape(k, quote=True)}="{html.escape(v, quote=True)}"'
        for k, v in attrs.items()
    ]
    return " " + " ".join(parts)


def render_html_shell(
    *,
    title: str,
    header_html: str,
    main_html: str,
    styles: str = "",
    footer_html: str | None = None,
    script: str | None = None,
    lang: str = "zh-CN",
    html_attrs: Mapping[str, str] | None = None,
    body_class: str | None = None,
    header_class: str | None = None,
    main_class: str | None = None,
    footer_class: str | None = None,
    skip_label: str = "跳转到主要内容",
) -> str:
    """Render a self-contained accessible HTML5 report document.

    Emits:
    - ``<!doctype html>`` with ``lang`` (default ``zh-CN``) and viewport meta tag
    - Verbatim caller ``styles`` plus ``SHARED_REPORT_A11Y_CSS``
    - Skip link targeting ``#main-content``
    - One top-level ``<header>`` landmark
    - One ``<main id="main-content">`` landmark
    - Optional ``<footer>`` landmark and single inline ``<script>`` block
    """
    escaped_title = html.escape(title)
    escaped_lang = html.escape(lang, quote=True)
    escaped_skip = html.escape(skip_label)

    extra_html_attrs = _format_attrs(html_attrs)
    body_attr = f' class="{html.escape(body_class, quote=True)}"' if body_class else ""
    header_attr = f' class="{html.escape(header_class, quote=True)}"' if header_class else ""
    main_attr = f' class="{html.escape(main_class, quote=True)}"' if main_class else ""
    footer_attr = f' class="{html.escape(footer_class, quote=True)}"' if footer_class else ""

    combined_styles = f"{styles}\n{SHARED_REPORT_A11Y_CSS}" if styles else SHARED_REPORT_A11Y_CSS
    footer_block = (
        f"\n<footer{footer_attr}>{footer_html}</footer>" if footer_html is not None else ""
    )
    script_block = f"\n<script>{script}</script>" if script is not None else ""

    return (
        f'<!doctype html>\n<html lang="{escaped_lang}"{extra_html_attrs}>\n'
        f'<head>\n<meta charset="utf-8">\n'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escaped_title}</title>\n"
        f"<style>\n{combined_styles}</style>\n</head>\n"
        f"<body{body_attr}>\n"
        f'<a class="skip-link" href="#main-content">{escaped_skip}</a>\n'
        f"<header{header_attr}>{header_html}</header>\n"
        f'<main id="main-content"{main_attr}>{main_html}</main>'
        f"{footer_block}"
        f"{script_block}\n</body>\n</html>\n"
    )
