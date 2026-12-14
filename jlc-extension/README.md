# EprjPhys JLC EDA Pro Extension

This directory contains public metadata (`extension.json`) and branding assets for
the **EprjPhys** extension targeting **JLC EDA Pro 4.1+** (License: `AGPL-3.0-only`).

Prebuilt extension packages (`eprjphys.eext`) are published on GitHub Releases and
verified with SHA-256 digests recorded in `../release-manifest.json`.

## Installation

### Option 1: One-Click Windows Installer (Recommended)

Run from the repository root in Windows PowerShell:

```powershell
.\scripts\install_windows.ps1
```

This fetches and verifies both the local Windows engine and `eprjphys.eext`.

### Option 2: Manual Download from GitHub Releases

1. Download `eprjphys.eext` from:
   `https://github.com/KrOik/eprjphys/releases/download/v0.3.0/eprjphys.eext`
2. Verify its SHA-256 digest against `release-manifest.json`.
3. Open **JLC EDA Pro 4.1+** -> **扩展 (Extensions)** -> **扩展管理器 (Extension Manager)**
   -> **导入扩展 (Import Extension)** and select `eprjphys.eext`.
4. Start the local Windows companion engine: unzip `eprjphys-engine-win-x64.zip` and
   double-click **启动 EprjPhys 引擎.cmd** (or `eprjphys.exe` itself). No terminal and
   no Python installation are required; the engine keeps running in the background.
   Advanced (optional): `eprjphys.exe engine vitals` / `eprjphys.exe engine park`.
5. Open the **EprjPhys** menu in the PCB editor to run pre-layout checks. Without a
   PCB at hand, click **打开示例板** in the panel to try the built-in demo board.
