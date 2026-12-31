# EprjPhys Tutorial Automation Pipeline

Developer & extension guide for the declarative tutorial media production, doc synchronization, incremental build, and quality-protection pipeline.

---

## 1. Architecture & Directory Layout

The pipeline separates **declarative definitions** (tracked in `docs/pipeline/`), **automation & quality code** (`scripts/docs_media.py` and `scripts/docs_pipeline/`), **sanitized public demo inputs** (`tests/fixtures/public/tutorial_demo/`), and **ephemeral runtime artifacts** (git-ignored `.local/docs_pipeline/`):

```text
scripts/
├── docs_media.py                      # Unified cross-platform CLI entrypoint
├── docs_media_wrapper.mjs             # Node launcher used by docs/guide/package.json (Windows/Linux)
└── docs_pipeline/
    ├── __init__.py                    # PipelinePaths & environment path overrides
    ├── cli.py                         # Subcommands: doctor, init, run, sync, verify, report
    ├── schema.py                      # Strict Pydantic v2 YAML/JSON schemas (extra="forbid")
    ├── inventory.py                   # 100% partition coverage mapper (pages, assets, scenes)
    ├── doctor.py                      # Environment probe (Python, Chrome/Playwright, FFmpeg, VitePress, panel bundle)
    ├── privacy.py                     # Zero-OCR PII, local path, credential & public-sync leak scanner
    ├── runner.py                      # Tier 1 / Tier 2 / Tier 3 execution orchestrator & session reuse
    ├── actions.py                     # 25 reusable high-level Playwright actions + semantic waits
    ├── media_capture.py               # Determinism barriers, raw capture, pure-stdlib lossless PNG optimizer
    ├── video_pipeline.py              # CDP/Playwright capture -> FFmpeg timeline/badges/poster/WebM/MP4
    ├── annotator.py                   # Zero-Pillow non-occluding SVG callout overlay compositor
    ├── quality.py                     # Zero-Pillow PNG + FFprobe/rawvideo + live DOM quality gates
    ├── staging.py                     # Per-run staging & atomic byte-change-only commit transaction
    ├── diagnostics.py                 # Failure bundle writer & last_failed index for --retry-failed
    ├── doc_sync.py                    # Managed Markdown block updater & pending_review_diff emitter
    ├── incremental.py                 # Git diff + SHA-256 input-signature blast-radius resolver
    └── verifier.py                    # Links, anchors, alt/caption provenance, UI parity & VitePress checks

docs/pipeline/
├── README.md                          # This developer & extension guide
├── dependency_map.json                # Module -> chapters, doc dirs, CLI domains & trigger groups
├── non_automatable.json               # Registry of tier3-host, reference-static & text-only entries
├── manifest.json                      # Provenance ledger (tier, data_source, sha256, input_signature, protected)
└── scenes/                            # 15 declarative module scene files (*.yaml)

tests/fixtures/public/tutorial_demo/   # Dedicated sanitized 4-layer public demo boards & Tier-1 fixtures
├── daplink_sanitized.epro2            # Baseline 4-layer sanitized demo board (<= 2 MiB)
├── daplink_sanitized_v2.epro2         # Minor-revision board for design-review & timeline comparison scenes
├── power-intent.yaml                  # Clean power-intent sidecar for the sanitized board
└── tier1_fixtures.json                # Verified deterministic API payload fixtures for Tier-1 scenes

docs/guide/
├── package.json                       # Exposes "docs:media" and "docs:verify" npm scripts
└── .vitepress/theme/components/
    └── doc_demo_video.mts             # Accessible <DocDemoVideo> Vue render component (no .vue SFC)

.local/docs_pipeline/                  # Git-ignored ephemeral runtime workspace (never committed)
├── staging/<run_id>/                  # Candidate artifacts before passing quality & privacy gates
├── diagnostics/<run_id>/<scene_id>/   # Failure screenshots, traces, action logs, console/HTTP errors & state diffs
├── reports/                           # run_summary.json, change_report.md, preview.html, pending_review_diff.{md,json}
├── cache/<run_id>/                    # Disposable board copies & temporary two-revision workspaces
└── raw/<scene_id>/                    # Clean unannotated raw PNG captures
```

---

## 2. CLI Commands & Cross-Platform Usage

Both Python and npm entrypoints share the exact same subcommands and flags on Linux and Windows:

```bash
# Direct Python CLI (Linux / macOS)
.venv/bin/python scripts/docs_media.py <subcommand> [options]

# Cross-platform npm wrapper (Windows & POSIX)
npm --prefix docs/guide run docs:media -- <subcommand> [options]
npm --prefix docs/guide run docs:verify
```

| Command | Purpose |
| --- | --- |
| `doctor [--no-probe-browser] [--json]` | Probes Python `>= 3.11`, `pydantic`/`pyyaml`/`numpy`/`scipy`, Playwright/Chromium, FFmpeg/FFprobe encoders, Node/VitePress, and extension panel bundle freshness. |
| `init [--json]` | Creates `.local/docs_pipeline/{staging,diagnostics,reports,cache,raw}` and builds the compiled extension panel bundle via `jlc-extension/build_iframe.py` if missing or stale. |
| `run --plan [--changed\|--module M\|--doc D\|--scene S]` | Dry-run impact resolution and scene selection without launching Chromium (`--dry-run` alias). |
| `run --changed [--base <ref>]` | Re-runs only scenes affected by Git diff or SHA-256 input-signature drift; skips unchanged scenes and never rewrites byte-identical assets. |
| `run --module <name>` / `--doc <page_or_ch>` / `--scene <id>` | Filters execution by logical module, tutorial chapter/page path, or scene ID (repeatable). |
| `run --all [--tier <tier>]` | Runs all declared scenes (optionally filtered by `tier1-fixture`, `tier2-backend`, or `tier3-host`). |
| `run --check` | Executes selected scenes into `.local/docs_pipeline/staging/` and runs all quality/privacy gates without modifying `docs/guide/` or `manifest.json`. |
| `run --retry-failed` | Replays only the failed scene IDs recorded in `.local/docs_pipeline/last_failed.json`. |
| `sync [--doc <page_or_ch>] [--check] [--json]` | Updates `<!-- docs-media:begin/end -->` blocks in `docs/guide/<chapter>/*.md` and regenerates `.local/docs_pipeline/reports/pending_review_diff.{md,json}`. |
| `verify [--strict-build] [--json]` | Audits 100% partition coverage, relative links, `#anchor` slugs, asset `alt`/caption provenance, UI/CLI parity, privacy leaks, `check_versions.py`, and `vitepress build`. |
| `report [--json]` | Prints current chapter/page/asset/scene coverage statistics and runs a privacy scan on `docs/pipeline/`. |

### Cross-Platform Environment Variables

`scripts/docs_media_wrapper.mjs` resolves Python in order: `$EPRJPHYS_PYTHON` -> `.venv/Scripts/python.exe` (Windows) -> `.venv/bin/python` (POSIX) -> `python3` -> `python` -> `py -3`.

| Variable | Purpose |
| --- | --- |
| `EPRJPHYS_PYTHON` | Explicit Python interpreter path override for `docs_media_wrapper.mjs`. |
| `EPRJPHYS_FFMPEG_BIN` / `EPRJPHYS_FFPROBE_BIN` | Explicit FFmpeg / FFprobe binary paths (falls back to `PATH`, `~/bin`, `~/scoop/shims`, and `~/.local`). |
| `EPRJPHYS_EDA_CDP_URL` | CDP endpoint URL (e.g., `http://127.0.0.1:9222`) for Tier-3 JLC EDA Pro host sessions. |
| `CHROMIUM_PATH` / `EPRJPHYS_CHROME_BIN` | Explicit Chromium / Chrome / Edge executable path override. |
| `EPRJPHYS_DOCS_PIPELINE_LOCAL_DIR` | Override `.local/docs_pipeline/` runtime directory (used by isolated verification drills and tests). |

---

## 3. Declarative YAML Schema & Reusable Action Library

Scene files live under `docs/pipeline/scenes/*.yaml` and are strictly validated by Pydantic v2 (`extra="forbid"` in `scripts/docs_pipeline/schema.py`).

### 3.1 Top-Level & Scene Fields

- **`SceneFile`**: `schema_version: 1`, `module` (key in `dependency_map.json`), `default_tier`, `default_demo_project`, `scenes: list[SceneSpec]`.
- **`SceneSpec`**:
  - Identity & docs binding: `id` (`^[a-z0-9][a-z0-9_-]*$`), `title`, `chapter`, `doc_pages` (`docs/guide/.../*.md`).
  - Execution & provenance: `tier` (`tier1-fixture | tier2-backend | tier3-host`), `data_source` (e.g. `real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2` or `fixture:...`), `simulated_host` (`bool`), `prerequisites` (`requires_backend`, `requires_eda_host`, `requires_ffmpeg`).
  - Panel state: `demo_project` (`tutorial_daplink | tutorial_daplink_v2 | builtin_demo | mini_4layer | revision_pair`), `viewport` (`width`, `height`, `dpr`), `theme` (`dark | light`), `zoom_pct` (`75..130`), `edition` (`standard | advanced`), `initial_state` (`workspace`, `rail`, `voltage_v`, `current_a`, `coupled`, `project_name`), `api_overrides`.
  - Execution & media: `steps: list[StepSpec]`, optional `video: VideoSpec`.
  - Validation & cleanup: `expected_ui_state` (`visible_selectors`, `hidden_selectors`, `no_truncation_selectors`, `text_assertions`), `success_criteria` (`zero_console_errors`, `zero_page_errors`, `zero_http_4xx_5xx`, `backend_solve_status`, `max_image_bytes`, `max_video_bytes`, `min_sharpness`), `cleanup` (`reset_storage`, `close_modals`, `clear_highlights`).
- **`StepSpec`**: `action`, optional `name` (binds marker `<scene_id>:<name>`), `args`, `wait` (`selector`, `text_regex`, `network_idle_api`, `canvas_settled`, `fonts_ready`, `timeout_ms`, `delay_ms`), `output` (`docs/guide/assets/...`), `alt`, `annotations: list[AnnotationSpec]`, `selector` / `clip` / `full_page`, `optional`.
- **`AnnotationSpec`**: `type` (`box | arrow | badge | highlight`), `target` (CSS/Playwright selector), `label`, `placement` (`top-outside | bottom-outside | left-outside | right-outside | auto`), optional `color`.
- **`VideoSpec`**: `id`, `enabled`, `fps` (`12..24`), `min_duration_s`, `max_duration_s`, `formats` (`webm | mp4 | webp | gif`), `poster_output`, `output_base`, `caption`, `segments: list[VideoSegmentSpec]` (`step_index`, `mode: realtime|speedup|pause`, `badge`, `speed_factor`, `max_wait_display_s`, `click_ripple`, `hold_ms`).

### 3.2 Reusable Action Registry (`ACTION_REGISTRY`)

`scripts/docs_pipeline/actions.py` implements 25 declarative actions (plus alias pairs):

| Category | Action Names | Behavior |
| --- | --- | --- |
| **Session & Board** | `start_backend`, `connect_extension`, `open_panel`, `open_demo_project`, `load_demo_board`, `sync_pcb_data` | Verifies backend `/health`, opens compiled panel bundle with theme/zoom/edition init script, copies source board into `.local/docs_pipeline/cache/<run_id>/` (or builds an ephemeral two-revision repo for `revision_pair`), and waits for board load + `/api/v1/inspect`. |
| **Navigation** | `switch_workspace`, `switch_tab`, `expand_drawer`, `open_modal`, `close_modal` | Navigates across workspaces (`physics`, `review`, `signoff`, `versions`, `analytics`), workbenches (`gnd`, `topology`, `silkscreen`, `filter`, `about`, `rules`), sub-tab groups (`layer`, `mode`, `right`, `gnd_view`, `gnd_console`, `topo_mode`, `flt_mode`, `silk_mode`, `rules`, `review`, `rev_mode`, `pi`, `analytics`), drawers (`advBar`, `intentDrawer`, `stitchDrawer`, `thermalStudy`, `inspector`), and modals. |
| **Parameters & Actions** | `select_rail`, `fill_params`, `set_checkbox`, `run_primary_action`, `run_solve`, `click`, `upload_file`, `press_key`, `wait` | Sets rail selection, logical or CSS form inputs, checkboxes, triggers active workspace solve CTA while monitoring `#edsComputeHud` & progressive bars, uploads sanitized files or synthetic monochrome logo PNGs. |
| **Inspection & Canvas** | `expand_result_details`, `inspect_item`, `view_risk_info`, `canvas_interact` | Clicks result rows, expands `<details>` evidence blocks, and drives smooth `hover`, `click`, `dblclick`, `wheel_zoom`, `drag_pan`, and `orbit_3d` interactions on canvases. |
| **Capture & Cleanup** | `capture_screenshot`, `restore_initial_state` | Runs readiness barriers, saves clean raw PNG + non-occluding annotated staged PNG, clears highlights, closes modals, and resets ephemeral browser storage. |

---

## 4. Three-Tier Execution Model & Tier-3 Limitations

| Tier | Environment & Mechanism | Provenance & Honesty Rule |
| --- | --- | --- |
| **`tier1-fixture`** | Real extension panel in headless Chromium with `page.route(...)` fulfilling `/api/v1/*` from `tier1_fixtures.json` (plus optional `simulated_host: true` `window.eda` contract mock). | Used for offline/disconnected UI states or deterministic fixture views. **Never** allowed to claim real solve or real EDA output in `data_source`, `alt`, `caption`, or manifest entries. |
| **`tier2-backend`** | Real extension panel + ephemeral local Python backend server (`port=0`, isolated cache/workspace dirs) executing real solvers against disposable copies of sanitized public boards. | Fully verified end-to-end on headless Linux and Windows. Records `solver_version`, `board_sha256`, and `real_solver:<board_path>` in `manifest.json`. |
| **`tier3-host`** | `Tier3CdpHostAdapter` connects via CDP (`EPRJPHYS_EDA_CDP_URL` or `--remote-debugging-port`) to a live JLC EDA Pro (`>= 4.1.0`) desktop or authenticated editor session using a disposable demo project copy. | Recorded with `protected: true`. On headless Linux without JLC EDA Pro, scenes skip cleanly with `SKIPPED_UNSUPPORTED_HOST_ON_LINUX` and never overwrite existing verified host screenshots. |

**Session reuse & isolation**: `runner.py` reuses one headless Chromium browser instance and one ephemeral backend server per run while giving every scene a fresh `BrowserContext`, clean storage, fresh board copy under `.local/docs_pipeline/cache/<run_id>/`, and a per-scene timeout budget.

### Tier-3 Headless Linux Limitations & Next Steps

- **Current limitation**: Headless Linux CI lacks the JLC EDA Pro desktop client (`>= 4.1.0`) and authenticated `pro.lceda.cn/editor` host chrome, so host welcome screens, extension manager dialogs, cloud project trees, and native PCB canvas write/undo transactions cannot be captured natively in Linux headless runs.
- **Remediation**: Panel-side host interactions (e.g., highlight/zoom/placement callbacks) are exercised via `simulated_host: true` in Tier 1/2, while the 8 true host-chrome entries remain `protected: true` in `non_automatable.json` until executed via `Tier3CdpHostAdapter` on a Windows/desktop host with `--remote-debugging-port=9222` and `EPRJPHYS_EDA_CDP_URL=http://127.0.0.1:9222`.

---

## 5. Screenshot, Annotation & Video Pipeline

### 5.1 Deterministic Screenshot Capture & Non-Occluding Annotations

1. **Readiness barriers (`media_capture.py`)**: Before capture, waits for `document.fonts.ready`, two `requestAnimationFrame` ticks, all visible `<img>` elements complete, `#edsComputeHud` and progressive bars hidden, finite CSS animations settled, cursor parked at `(0, 0)` (unless testing hover), and two consecutive identical canvas/SVG snapshots.
2. **Raw preservation & lossless optimization**: Saves unannotated raw PNGs to `.local/docs_pipeline/raw/<scene_id>/<name>.png`, strips ancillary text/EXIF/time chunks, and recompresses `IDAT` at zlib level 9 using pure Python stdlib (zero Pillow dependency).
3. **Non-occluding SVG callouts (`annotator.py`)**: Measures target `boundingBox()` and protected widget rectangles (`.kpi-card`, `table`, `#edsContextBar`, `.banner`, `.risk-badge`, `.eds-status-pill`, `#edsInspectorBody`), scoring `top-outside`, `bottom-outside`, `left-outside`, and `right-outside` placements so numbered step badges and callout pills never cover critical metrics or risk warnings.

### 5.2 FFmpeg Video Pipeline & `<DocDemoVideo>`

- **Capture & timeline post-processing (`video_pipeline.py`)**: Captures crisp frames via Playwright video recording (when Playwright FFmpeg is installed) or `CdpScreencastRecorder` (`Page.startScreencast`) with a synthetic cursor and click-ripple overlay, then trims/speeds up solver-wait segments (`mode: speedup`) with a non-occluding UTF-8 pill badge rendered in Chromium.
- **Duration, FPS & encoding**: Enforces **5–20 s** duration, **12–24 FPS** (default 15 FPS), and **`< 2 MiB`** hard size cap (`max_video_bytes` default 1.5 MiB). Probes `ffmpeg -encoders` at runtime: encodes primary `.webm` (`libvpx-vp9`), optional `.mp4` (`libx264` or `libopenh264`, cleanly skipped with a warning if neither H.264 encoder is compiled), and a crisp solved-state `.png` poster frame.
- **VitePress `<DocDemoVideo>` component (`doc_demo_video.mts`)**: Implemented with Vue `defineComponent` + `h()` (compatible with public-repo export rules). Supports native controls + `>= 44×44 px` mobile play/pause/replay buttons, `prefers-reduced-motion: reduce` poster fallback, and `Save-Data` / slow-network (`slow-2g`/`2g`/`3g`) `preload="none"` click-to-load gating.

---

## 6. Managed Doc Sync, Incremental Resolution & Quality Protection

### 6.1 Managed Markdown Sync & `pending_review_diff.md`

- `doc_sync.py` edits **only** content inside `<!-- docs-media:begin id="..." --> ... <!-- docs-media:end -->` in `docs/guide/<chapter>/*.md`, preserving all human-written prose, engineering notes, data tables, and `> [!NOTE]` / `> [!TIP]` / `> [!WARNING]` blocks, and skipping `protected: true` assets.
- `verifier.py` extracts UI ground truth from `jlc-extension/iframe/src/{html,js}/` (buttons, tab orders, input defaults, selected options, units) plus canonical CLI/MCP names from `src/eprjphys/naming.py`, and compares bound scene interactive step order against tutorial prose. Any ambiguous drift is reported in `.local/docs_pipeline/reports/pending_review_diff.md` for human review rather than fabricated automatically.

### 6.2 Incremental Change Detection (`incremental.py`)

- **Blast-radius triggers**:
  - **Global triggers** (`shell.css`, `shell_body.html`, `boot.js`, `router.js`, `components.js`, `shell_chrome.js`, `core_theme.js`, design tokens, `dependency_map.json`) expand `run --changed` to **all GUI scenes**.
  - **Per-module triggers** map module-specific UI partials, backend route/solver files, demo fixtures, and `docs/pipeline/scenes/<module>.yaml` strictly to the affected module's scenes.
- **Git-diff + non-Git fallback**: When inside a Git worktree, unions `git diff` / untracked paths against trigger globs with SHA-256 input-signature comparison against `docs/pipeline/manifest.json`. When `.git` is absent (such as exported/copied workspaces), input-signature drift against `manifest.json` still resolves changed scenes accurately.
- **Byte-identical no-op skip**: `StagingTransaction` compares staged SHA-256 against destination files and skips writing unchanged pixels (`unchanged_skipped`), avoiding unnecessary churn and preserving file timestamps/inodes.

### 6.3 Quality Gates, Atomic Staging & Failure Diagnostics

- **Image & video gates (`quality.py`)**: Pure-stdlib PNG decoder + NumPy checks non-blank/non-solid (`max_channel_std > 5.0`, `quantized_colors > 16`), Laplacian sharpness (`>= 15.0`), byte budget, and optional SSIM/MAE visual diff. Video gate streams raw RGB24 frames via FFmpeg to verify duration, FPS, non-blank frames, motion ratio (`>= 25%`), and max static stretch (`<= 3.5 s`).
- **DOM & VitePress gates**: Verifies zero uncaught console/page/HTTP errors, no stuck `#edsComputeHud`/spinners, no horizontal or element text truncation, valid relative links/anchors, valid `alt`/captions, and VitePress chapter numbering & `check_versions.py` parity (plus `npm run docs:build` when `docs/guide/node_modules` is present, or `SKIPPED_MISSING_NODE_MODULES` unless `--strict-build` is passed).
- **Atomic commit & failure protection (`staging.py`, `diagnostics.py`)**: All artifacts render into `.local/docs_pipeline/staging/<run_id>/` and are atomically swapped (`os.replace`) only after all quality and privacy checks pass. On any failure, existing assets under `docs/guide/assets/` remain untouched and a full diagnostic bundle is written to `.local/docs_pipeline/diagnostics/<run_id>/<scene_id>/` (`failure.png`, `action_log.json`, `console_and_errors.json`, `state_diff.json`, `trace.zip`, `error.txt`), indexed in `last_failed.json` for `run --retry-failed`.
- **Privacy & board-copy isolation (`privacy.py`)**: Scans text files, DOM/SVG text snapshots, and PNG `tEXt`/`zTXt`/`iTXt`/`eXIf` chunks for local user paths, internal hostnames, private IPv4 ranges, OS usernames, credentials, and public-sync forbidden patterns. Source demo boards are always copied into `.local/docs_pipeline/cache/<run_id>/` before any upload or write-capable action.

---

## 7. Current Coverage Inventory

The pipeline maintains a **100% partition invariant** (`inventory.assert_full_coverage`) across all 176 chapter pages (180 tracked pages) and 373 referenced assets in `docs/guide/`:

- **Automated declarative coverage**: **64 scenes** across **15 modules** producing **349 declared assets** (`341` screenshots, `4` posters, `4` multi-step animated WebM videos; `346` `tier2-backend`, `3` `tier1-fixture`):
  - `physics`: 12 scenes, 47 assets (includes `physics_quickstart_flow_video`)
  - `gnd-return`: 6 scenes, 48 assets (includes `gnd_sweep_and_via_trial_video`)
  - `filter-esd`: 4 scenes, 20 assets (includes `filter_design_and_e24_video`)
  - `review`: 1 scene, 19 assets (includes `review_diff_flow_video`)
  - `topology` (4 scenes / 19 assets), `interface` (10 / 28), `getting-started` (5 / 13), `rules` (5 / 31), `power-integrity` (4 / 29), `signal-integrity` (4 / 39), `silkscreen` (4 / 21), `signoff` (1 / 13), `versions` (1 / 10), `analytics` (1 / 8), `automation` (2 / 4).
- **Explicit non-automatable registry (`docs/pipeline/non_automatable.json`)**: **47 entries** (`0` pending/uncovered):
  - `tier3-host` (**8 entries**): Live JLC EDA Pro host chrome, extension installation/permissions, online cloud project tree, and live PCB write/undo pages (`protected: true`; remediated via Tier-3 CDP host runs on Windows/desktop).
  - `reference-static` (**9 entries**): Chapter 4 external commercial solver benchmarks and large private boards excluded by the 2 MiB repo limit (`protected: true`; quantitative tables cross-checked via `eprjphys kit benchmark --json`).
  - `text-only` (**30 entries**): Pure conceptual, file-format, CLI/MCP text reference, and disclaimer pages without GUI image slots (validated for link, CLI/MCP name, and privacy compliance).

---

## 8. Extending the Pipeline & High-ROI Roadmap

### 8.1 Adding a New Module, Scene, or Action

1. **Register module triggers**: Add the logical module entry to `docs/pipeline/dependency_map.json` and internal file globs to `MODULE_TRIGGER_PATTERNS` in `scripts/docs_pipeline/incremental.py` (keep internal module names out of `docs/pipeline/`).
2. **Add reusable actions if needed**: Implement new actions in `scripts/docs_pipeline/actions.py` (`ACTION_REGISTRY`) with semantic wait barriers; prefer accessible selectors, stable IDs, or non-UX-altering `data-testid` attributes in `jlc-extension/iframe/src/`.
3. **Author scenes**: Create or extend `docs/pipeline/scenes/<module>.yaml`, validate with `.venv/bin/python scripts/docs_media.py run --plan --module <module>`, and run `.venv/bin/python scripts/docs_media.py run --check --module <module>`.
4. **Bind & verify docs**: Add `<!-- docs-media:begin id="..." --> ... <!-- docs-media:end -->` markers in the target `docs/guide/<chapter>/*.md`, then run `run`, `sync`, and `verify`.

### 8.2 High-ROI Future Expansion Directions

- **Windows Tier-3 CDP Host CI Runner**: Run `Tier3CdpHostAdapter` on a self-hosted Windows runner with JLC EDA Pro (`--remote-debugging-port=9222`) against a disposable demo copy to keep the 8 `tier3-host` screenshots continuously refreshed.
- **PR Visual-Diff Artifact Previews**: Publish `.local/docs_pipeline/reports/preview.html` and per-asset SSIM/MAE tables as CI job artifacts whenever UI or solver changes trigger `run --changed`.
- **Interactive SVG / Chart Assertions**: Extend `expected_ui_state` with declarative assertions on plotted SVG curve counts, axis bounds, and legend entries for Bode, impedance, and thermal derating charts.
- **Multi-Language Documentation Sync**: Parameterize `SceneSpec.doc_pages` and locale-aware UI init scripts so future English (`docs/guide/en/`) tutorial pages share the same declarative scenes and video pipelines.
