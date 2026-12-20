---
name: jlc-extension-novice-qa
description: Build the JLC EDA extension and backend, install into pro.lceda.cn/editor, and run interactive UI/copy/UX acceptance testing as a novice hardware engineer.
---

# JLC Extension Novice-Engineer QA Workflow

Use this skill when asked to build, install, and interactively accept/test the `eprjphys` JLC EDA extension in the browser.

## 1. Build Extension & Start Backend
1. Build the iframe bundle and `.eext` package:
   ```powershell
   .venv\Scripts\python.exe jlc-extension\build_iframe.py
   .venv\Scripts\python.exe jlc-extension\build_eext.py
   ```
   Output: `.local\runs\eprjphys.eext`.
2. Start the local backend daemon:
   ```powershell
   .venv\Scripts\python.exe -m eprjphys daemon start
   ```
   Verify it reports `state: running` / `lifecycle_state: READY` on `127.0.0.1:49620` (`eprjphys daemon status`).

## 2. Stage & Install in JLC EDA Pro (`https://pro.lceda.cn/editor`)
1. Copy `.local\runs\eprjphys.eext` to `<Artifact Directory Path>/browser_sandbox/uploads/eprjphys.eext`.
2. Delegate to the `browser` subagent:
   - Open `https://pro.lceda.cn/editor`.
   - Go to **高级 -> 扩展管理器 -> 已安装 -> 导入**, upload `eprjphys.eext` (overwrite if already installed).
   - Open the plugin from the top menu (**EprjPhys -> 打开电热与回流预检面板**).

## 3. Novice-Engineer QA Persona & Checklist
Test all tabs and states (empty/no-PCB, unconnected-engine, and real PCB opened) with this strict persona:
- **No unexplained jargon**: Flag raw software/Git/CI terms (`HEAD`, `repo_root`, `二进制锁`, `SARIF`, `JUnit`, `YAML`) and unexplained EM/SI academic terms (`|Z21|`, `f_RL`, `f_anti`, `Antipad`, camelCase rule IDs like `copperThickness1oz`).
- **Zero tolerance for AI-slop copy**: Flag templated 3-part slogans (`XX · XX · XX`), hollow promises, and contradictory instructions (e.g., claiming no bootstrapper exists while highlighting "Install & Start").
- **Zero tolerance for duplicates & junk**: Flag duplicate action buttons, duplicate empty-state cards, duplicate `技术详情` toggles, and cross-tab lingering error banners.
- **Intuitive layout & theme**: Flag dark/light theme breaks, overflowing/clipped panels, misaligned checkboxes, misplaced settings (e.g., telemetry inside Design Rules), and unexplained disabled buttons.
