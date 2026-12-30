
  const MIL_PER_MM = 39.37007874;
  const ZOOM_HALF_MIL = 120;
  const WORKBENCH_PANEL_ID = 'eprjphys_main_panel';
  const THEME_STORAGE_KEY = 'eprjphys_ui_theme';
  const BRIDGE_URL_STORAGE_KEY = 'eprjphys_bridge_url';
  const BRIDGE_URL_REMEMBER_REMOTE_KEY = 'eprjphys_bridge_url_remember_remote';
  const VCS_REPO_STORAGE_KEY = 'eprjphys_vcs_repo_root';
  const VCS_BOARD_STORAGE_KEY = 'eprjphys_vcs_board_path';
  const VCS_OWNER_STORAGE_KEY = 'eprjphys_vcs_owner';
  const VCS_OVERRIDE_STORAGE_PREFIX = 'eprjphys_vcs_override_';
  const AUTO_ANALYZE_STORAGE_KEY = 'eprjphys_auto_analyze_on_load'; // default on ('0' = opt-out)
  const AUTO_HOT_RELOAD_STORAGE_KEY = 'eprjphys_auto_hot_reload_on_config_change'; // default on ('0' = opt-out)
  const BRIDGE_TIMEOUT_STORAGE_KEY = 'eprjphys_bridge_timeout_s';
  const PERF_MODE_STORAGE_KEY = 'eprjphys_perf_mode_enabled'; // default off ('1' = opt-in)
  const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';
  // Raise only when the panel requires a newer daemon API.
  const MIN_ENGINE_VERSION = '0.4.0';
  const MIN_THERMAL_VERSION = '0.4.1';
  // Raise only when an engine update is needed, independently of the bundled installer.
  const ENGINE_AUTO_UPGRADE_BELOW = '0.4.2';
  const EXTENSION_BASE_VERSION = '__EPRJPHYS_VERSION__';
  const ENGINE_PACKAGE_VERSION = EXTENSION_BASE_VERSION;
  const GLOSSARY = {
    roi: '用更细的网格重新计算热点附近的压降。',
    loop: '同时计算电源送电和地线回流造成的压降。',
    intent: '设置供电器件、用电器件及其电流。',
    preview: '比较应用选中建议前后的计算结果。',
  };
  const CHECK_TARGET_LABELS = {
    'quick-drc': '快速设计规则检查',
    'signoff': '投板预检',
    'pr-fast': '快速检查',
    'physics-full': '物理检查',
    'tapeout-signoff': '投板终审',
  };
  // UI-only check display labels for keys absent from Python metric_catalog.CATALOG.
  // Catalog-backed labels are derived from BUILT_IN_METRIC_CATALOG.metrics below.
  const UI_ONLY_CHECK_METRIC_LABELS = {
    assertions_checked: '已检设计断言',
    assertions_skipped: '跳过设计断言',
    collision_3d_errors: '3D 干涉错误',
    collision_3d_warnings: '3D 干涉警告',
    electrical_warnings: '电气检查警告',
    electrical_erc_errors: '电气规则检查错误',
    native_drc_warnings: '原生 DRC 警告',
    native_drc_waived_esd_open_links: '已豁免的 ESD 开路数',
    collision_3d_coverage_ratio: '3D 干涉检查覆盖率',
    dfm_unresolved_pad_records: '制造预检未解析焊盘数',
    padcheck_unresolved_pad_records: '焊盘检查未解析记录数',
    padcheck_skipped: '跳过的焊盘检查数',
    pads_checked: '已检查焊盘数',
    default_base_rules_active: '默认基础规则启用状态',
    format_audit_ok: '格式审计通过状态',
    schematic_pins_count: '原理图引脚数',
    schematic_sheets_count: '原理图页数',
  };

  // Display aliases only. Ledger keys and exported column names stay unchanged.
  const CHECK_METRIC_LABELS = (() => {
    const labels = Object.assign({}, UI_ONLY_CHECK_METRIC_LABELS);
    const metrics = (
      typeof BUILT_IN_METRIC_CATALOG !== 'undefined' &&
      BUILT_IN_METRIC_CATALOG &&
      BUILT_IN_METRIC_CATALOG.metrics &&
      typeof BUILT_IN_METRIC_CATALOG.metrics === 'object'
    ) ? BUILT_IN_METRIC_CATALOG.metrics : null;
    if (metrics) {
      for (const [key, spec] of Object.entries(metrics)) {
        if (spec && typeof spec.label_zh === 'string' && spec.label_zh) {
          labels[key] = spec.label_zh;
        }
      }
    }
    return labels;
  })();

  function checkDisplayText(value) {
    return String(value || '').replace(/\b(?:[a-z]+(?:-[a-z]+)+|[a-z0-9]+(?:_[a-z0-9]+)+|[a-z]+ (?:errors|warnings))\b/gi, token => {
      const key = token.toLowerCase();
      return CHECK_TARGET_LABELS[key] || CHECK_METRIC_LABELS[key.replace(/ /g, '_')] || token;
    });
  }

  function selectedCheckStages() {
    const target = state.vcs.ciTarget || 'pr-fast';
    const configured = (state.vcs.manifestTargets || {})[target];
    const stages = Array.isArray(configured) ? configured : configured?.stages;
    if (Array.isArray(stages)) {
      if (target !== 'physics-full' || stages.includes('physics')) return stages;
      const index = stages.indexOf('constraints');
      const copy = stages.slice();
      copy.splice(index < 0 ? copy.length : index, 0, 'physics');
      return copy;
    }
    if (target === 'pr-fast') return ['netcheck', 'native_drc'];
    if (target === 'physics-full') return ['semantic_diff', 'physics', 'constraints'];
    return ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc'];
  }

  function checkTargetLabel(target) {
    return CHECK_TARGET_LABELS[target] || (target ? String(target) : '检查');
  }
  function canLocateBoardInEda() {
    return Boolean(hasEda() && state.loadedBoardIdentity && !state.sample);
  }
  const LOCALHOST_URL_RE = /^https?:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?$/i;
  function isLoopbackHostname(hostname) {
    const host = String(hostname || '').toLowerCase();
    return host === '127.0.0.1' || host === 'localhost' || host === '[::1]' || host === '::1';
  }
  function parseRawEndpointCandidate(rawUrl) {
    const trimmed = String(rawUrl || '').trim().replace(/\/+$/, '');
    if (!trimmed) return { empty: true, parsed: null };
    if (/\s/.test(trimmed)) return { empty: false, parsed: null };
    let candidate = trimmed;
    if (/^:?\d{1,5}$/.test(trimmed)) {
      const portNum = Number(trimmed.replace(/^:/, ''));
      if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) return { empty: false, parsed: null };
      candidate = 'http://' + '127.0.0.1:' + portNum;
    } else if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(trimmed)) {
      if (trimmed.includes('://')) return { empty: false, parsed: null };
      if (
        /^\[[^\]]+\](?::\d{1,5})?$/.test(trimmed) ||
        /^[a-zA-Z0-9.-]+:\d{1,5}$/.test(trimmed) ||
        /^(?:localhost|127\.0\.0\.1|0\.0\.0\.0)$/i.test(trimmed) ||
        /^[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$/.test(trimmed)
      ) {
        candidate = 'http://' + trimmed;
      } else {
        return { empty: false, parsed: null };
      }
    }
    let parsed;
    try {
      parsed = new URL(candidate);
    } catch (_e) {
      return { empty: false, parsed: null };
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return { empty: false, parsed: null };
    if (parsed.username || parsed.password) return { empty: false, parsed: null };
    if (!parsed.hostname) return { empty: false, parsed: null };
    if (parsed.pathname && parsed.pathname !== '/') return { empty: false, parsed: null };
    if (parsed.search || parsed.hash) return { empty: false, parsed: null };
    if (parsed.port) {
      const portNum = Number(parsed.port);
      if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) return { empty: false, parsed: null };
    }
    if (parsed.hostname === '0.0.0.0') {
      parsed.hostname = '127.0.0.1';
    }
    return { empty: false, parsed };
  }
  function isBlockedPlainHttpRemoteUrl(rawUrl) {
    const res = parseRawEndpointCandidate(rawUrl);
    if (!res.parsed) return false;
    return res.parsed.protocol === 'http:' && !isLoopbackHostname(res.parsed.hostname);
  }
  function parseEngineEndpointUrl(rawUrl) {
    const res = parseRawEndpointCandidate(rawUrl);
    if (res.empty) return DEFAULT_BRIDGE_URL;
    if (!res.parsed) return null;
    if (res.parsed.protocol === 'http:' && !isLoopbackHostname(res.parsed.hostname)) {
      return null;
    }
    return res.parsed.origin;
  }
  function isLoopbackEndpointUrl(rawUrl) {
    const origin = parseEngineEndpointUrl(rawUrl);
    if (!origin) return false;
    try {
      const parsed = new URL(origin);
      return isLoopbackHostname(parsed.hostname);
    } catch (_e) {
      return false;
    }
  }
  function classifyEngineEndpoint(rawUrl) {
    const origin = parseEngineEndpointUrl(rawUrl);
    if (!origin) return null;
    const isLoopback = isLoopbackEndpointUrl(origin);
    const isHttps = origin.startsWith('https://');
    return {
      origin,
      isLoopback,
      isHttps,
      isRemotePlainHttp: false,
    };
  }
  function buildLoopbackFallbackOrigins(rawUrl) {
    const info = classifyEngineEndpoint(rawUrl);
    if (!info || !info.isLoopback) return [];
    let parsed;
    try {
      parsed = new URL(info.origin);
    } catch (_e) {
      return [];
    }
    const host = String(parsed.hostname || '').toLowerCase();
    const defaultPort = new URL(DEFAULT_BRIDGE_URL).port || '49620';
    const port = parsed.port || defaultPort;
    const candidates = [];
    const pushUnique = (u) => {
      if (u && u !== info.origin && !candidates.includes(u)) candidates.push(u);
    };
    if (info.isHttps) {
      pushUnique('http://' + '127.0.0.1:' + port);
      if (host !== '127.0.0.1') {
        const bracketed = host.includes(':') && !host.startsWith('[') ? '[' + host + ']' : host;
        pushUnique('http://' + bracketed + ':' + port);
      }
    } else if (host === 'localhost' || host === '[::1]' || host === '::1') {
      pushUnique('http://' + '127.0.0.1:' + port);
    }
    return candidates;
  }
  const EDA_PERMISSION_HINT = '请在嘉立创 EDA 中选择「高级 → 扩展管理器 → EprjPhys → 允许外部交互」。';
  function daemonLogHint(rawUrl) {
    const endpoint = classifyEngineEndpoint(rawUrl);
    if (!endpoint) return '请先填写有效的引擎地址。';
    if (!endpoint.isLoopback) return '远程引擎的日志保存在服务端，请联系服务器管理员查看。';
    const port = new URL(endpoint.origin).port || (endpoint.isHttps ? '443' : '80');
    return 'Windows 本机后台服务默认日志：%TEMP%\\eprjphys-daemon-' + port + '.log';
  }
  const ANALYSIS_CACHE_MAX = 24;
  const DEFAULT_TOP_N = 10;
  const OFFICIAL_RELEASE_KEY_ID = '0de81f3d7120800d';
  const BUILD_STAMP_TOKEN = '__EPRJPHYS_BUILD_STAMP__';
  const BUILD_STAMP =
    BUILD_STAMP_TOKEN.indexOf('__EPRJPHYS_') === 0 ? 'source' : BUILD_STAMP_TOKEN;
  /** @type {string} */
  const BUILD_CHANNEL_TOKEN = '__EPRJPHYS_BUILD_CHANNEL__';
  const ATTESTATION_FP_TOKEN = '__EPRJPHYS_ATTESTATION_FP__';
  const EXT_ATTESTATION_FP =
    ATTESTATION_FP_TOKEN.indexOf('__EPRJPHYS_') === 0 ? '' : ATTESTATION_FP_TOKEN;
  const EXT_IS_VERIFIED_RELEASE =
    BUILD_CHANNEL_TOKEN === 'release' &&
    EXT_ATTESTATION_FP.indexOf(OFFICIAL_RELEASE_KEY_ID + ':') === 0;
  const EXT_IS_STORE_BUILD = EXT_IS_VERIFIED_RELEASE || BUILD_CHANNEL_TOKEN === 'store';
  const EXT_BUILD_CHANNEL = EXT_IS_VERIFIED_RELEASE
    ? 'release'
    : (BUILD_CHANNEL_TOKEN === 'store' ? 'store' : 'dev');
  const EXT_IS_DEV_BUILD = !EXT_IS_VERIFIED_RELEASE;
  const EXT_EFFECTIVE_VERSION = EXT_IS_DEV_BUILD
    ? (EXTENSION_BASE_VERSION.indexOf('-dev') >= 0
        ? EXTENSION_BASE_VERSION
        : EXTENSION_BASE_VERSION + '-dev')
    : EXTENSION_BASE_VERSION;

  // Build commands only from validated local addresses. Never put free-form URL input
  // or the user's PCB paths into shell commands or the text sent to an AI client.
  function engineSetupCommands(rawUrl, bundledWheelName) {
    const endpoint = classifyEngineEndpoint(rawUrl);
    if (!endpoint || !endpoint.isLoopback || endpoint.isHttps) return null;
    const url = new URL(endpoint.origin);
    const host = url.hostname === '[::1]' ? '::1' : url.hostname;
    const port = url.port || '80';
    const args = ' --host ' + host + ' --port ' + port;
    const configArgs = endpoint.origin === DEFAULT_BRIDGE_URL ? '' : args;
    const file = 'eprjphys-' + ENGINE_PACKAGE_VERSION + '-py3-none-any.whl';
    const hasBundled = bundledWheelName === file;
    const wheel = (EXT_IS_DEV_BUILD || hasBundled)
      ? '.\\' + file
      : 'https://github.com/KrOik/eprjphys/releases/download/v' + EXTENSION_BASE_VERSION + '/' + file;
    const start = 'eprjphys daemon start' + args;
    const config = 'eprjphys kit info --mcp-config stdio' + configArgs;
    const codex = 'eprjphys kit info --codex-config stdio' + configArgs;
    return {
      uv: 'winget install --id=astral-sh.uv -e',
      install: 'uv tool install --python ">=3.11" --reinstall-package eprjphys "' + wheel + '"',
      pip: 'python -m pip install "' + wheel + '"',
      start, config, codex,
      prompt: '请帮我安装并验证 EprjPhys ' + EXTENSION_BASE_VERSION + ' 扩展。优先复用兼容的引擎，缺少引擎时使用 ' + file + '，' +
        '按 AGENT-SETUP.md 操作（安装后可运行 eprjphys kit info --agent-setup）。' +
        '启动 ' + endpoint.origin + ' 的本机服务，按 eprjphys kit info --skill-dir 安装完整 Skill。' +
        '运行 ' + config + '（Codex 改用 ' + codex + '），仅合并 eprjphys 项，保留其他配置。' +
        '在嘉立创 EDA 专业版导入扩展并开启允许外部交互。重载后用 eprjphys_kit_doctor、' +
        'eprjphys_kit_tools、eprjphys_workbench_peers 和示例板只读验收，报告各项结果。不要改板或启用 unsafe。',
    };
  }

  function makeClientId() {
    let hex = '';
    try {
      if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
        const bytes = new Uint8Array(6);
        crypto.getRandomValues(bytes);
        for (let i = 0; i < bytes.length; i += 1) {
          hex += bytes[i].toString(16).padStart(2, '0');
        }
      }
    } catch (_e) {
      hex = '';
    }
    if (!hex) {
      hex = Math.floor(Math.random() * 0xffffffffffff).toString(16).padStart(12, '0');
    }
    return 'eprjphys-ui-' + hex;
  }

  const CLIENT_ID = makeClientId();

  function emptyEngineSession() {
    return {
      connected: false,
      engineVersion: '',
      engineDisplayVersion: '',
      engineInstallKind: '',
      enginePendingUpdate: null,
      thermalUnavailableReason: '',
      engineBlockReason: '',
      engineInstanceId: '',
      engineBuildStamp: '',
      engineBuildTrust: null,
    };
  }

  const state = {
    ...emptyEngineSession(),
    pcbScene: null, pcbSceneToken: null, edaLayerColors: null,
    stitchPlan: null, stitchReport: null, stitchRun: null, stitchVersion: 0,
    workspaceError: '', workspaceErrorDetail: '', boardName: '',
    railPeakJByNet: {}, paramsEditedSinceSolve: false, lastPreviewFailure: null,
    impedanceRescanning: false, lowSpeedNetFilter: '', overviewFindingFilter: 'all',
    issueFilters: {}, rulesDirty: false,
    _stackupPresetsCache: null, lastBoardSyncError: null, clearingVault: false,
    envelopeQuestionDismissed: false, hoveredComponentRef: null,
    ruleAliases: null, ruleCatalog: null, busy: false, rightTab: '',
    maxRailPeakJEnrich: undefined, esdPinPairsMm: null, esdPinPairsMil: null,
    lastSchematicFetchDiag: null, waiveEsdUnrouted: false,
    bridgeGeneration: 0,
    requireManualBoardRead: false,
    boardToken: null,
    geometryHash: null,
    filename: '',
    sample: null,
    offlineDemo: false,
    lastUpload: null, // Sealed upload metadata for transparent recovery on BOARD_TOKEN_NOT_FOUND
    documentUuid: null,
    loadedDocumentUuid: null,
    loadedBoardIdentity: null,
    canvasSignature: null,
    lastVerifiedCanvasExport: null,
    canvasRevision: 0,
    boardReadVersion: 0,
    projectUuid: null,
    projectName: '',
    autoLoadInFlight: false,
    lastFocusCheckMs: 0,
    ownerCustomized: false,
    defaultOwner: 'human:engineer',
    activeBusyTasks: 0,
    activePerfModeTasks: 0,
    deferredSolve: null, // { taskLabel, onResume, at }
    rails: [],
    boardSummary: null,
    analysis: null,
    dcBaseline: null, // Lightweight snapshot of pinned DC Drop solve for inline KPI deltas
    analysisRun: null,
    analysisProgress: null,
    lastCacheOrigin: null, // 'client' | 'server_memory' | 'server_disk' | 'computed'
    activeLayer: null,
    userPickedLayerNet: null, // Manual tab selection survives late scene and analysis responses.
    railSelectionVersion: 0,
    activeMode: 'drop_mv', // 'drop_mv' | 'j_a_mm2' | 'temp_c'
    activeRightTab: 'overview', // 'overview' | 'rails' | 'hotspots' | 'vias' | 'splits' | 'impedance' | 'patches' | 'vcs'
    inspectParseWarnings: [], // parse_warnings from /api/v1/inspect
    analyzeParseWarnings: [], // parse_warnings from /api/v1/analyze
    parseWarningsDismissedSig: '',
    parseWarningsExpanded: false,
    activeTarget: null, // { id, net, layer, xMm, yMm, xMil, yMil, label }
    highlightedNets: new Set(),
    selectedPatchIds: new Set(),
    appliedPatchIds: new Set(),
    lastDrcReport: null,
    boardDirty: false,
    txRunning: false,
    patchApplyConfirmPending: false, // inline "确认修改 PCB" step before handleApplySelectedPatches
    autoAnalyzeOnLoad: (() => {
      try {
        return window.localStorage.getItem(AUTO_ANALYZE_STORAGE_KEY) !== '0';
      } catch (_e) {
        return true;
      }
    })(),
    autoHotReloadOnConfigChange: (() => {
      try {
        return window.localStorage.getItem(AUTO_HOT_RELOAD_STORAGE_KEY) !== '0';
      } catch (_e) {
        return true;
      }
    })(),
    bridgeTimeoutSec: (() => {
      try {
        const raw = Number(window.localStorage.getItem(BRIDGE_TIMEOUT_STORAGE_KEY));
        if (Number.isFinite(raw) && raw >= 15 && raw <= 600) return Math.round(raw);
      } catch (_e) {
        // ignore
      }
      return 120;
    })(),
    perfModeEnabled: (() => {
      try {
        return window.localStorage.getItem(PERF_MODE_STORAGE_KEY) === '1';
      } catch (_e) {
        return false;
      }
    })(),
    gitRevision: null,
    showHeatmapOverlay: true,
    highlightFilters: { modifiedPoints: true, components: true, copper: true, vias: true },
    advOpen: false,
    intentOpen: false,
    readinessOpen: false,
    readinessData: null,
    readinessBoardToken: null,
    readinessLoading: false,
    readinessError: '',
    readinessErrorObj: null,
    intentDirty: false,
    intentSource: 'draft', // 'draft' | 'memory' | 'file'
    intentPath: '',
    intentData: null,
    railRolesByNet: {}, // { [net]: [{ refdes, role: 'source'|'sink'|'ignore', pad_count, current_a, weight }] }
    devicePowers: [], // [{ refdes, dissipation_w, theta_ja_c_per_w, note }]
    whatIfRunning: false,
    whatIfResult: null,
    whatIfStale: false,
    dcViaStudyRunning: false,
    dcViaStudyResult: null,
    jointSynthesisRunning: false,
    jointSynthesisResult: null,
    jointDrawerOpen: false,
    jointSynthForm: {
      K: /** @type {number | string} */ (2),
      W: /** @type {number | string} */ (2),
      M: /** @type {number | string} */ (1),
      dropMv: '',
      includeReturnDc: false,
      includePdn: true,
    },
    comparisonResult: null,
    lastBeforeSnapshot: null,
    railScanRunning: false,
    railScanRun: null,
    railScanReport: null,
    railScanEdits: null,
    railScanSort: { key: 'rank', dir: 'asc' },
    showPatchOverlay: true,
    hidePassed: true,
    hideWaived: false,
    tableStates: {},
    canvasPatchHitboxes: [],
    hoveredPatchId: null,
    exportingReport: false,
    requestGen: 0,
    analysisCache: new Map(), // LRU Map<cacheKey, { data, cachedAt }>
    plotRect: null, // {x, y, w, h, originX, originY, widthMm, heightMm, hm, unit}
    rafHeatmapId: null,
    vcs: {
      repoRoot: '',
      boardPath: '',
      projectKey: '',
      projectName: '',
      workspaceManaged: false,
      managedRepoRoot: '',
      managedBoardPath: '',
      owner: 'human:engineer',
      lockReason: '',
      releaseLockOnCommit: false,
      initialized: false,
      branch: null,
      headCommit: null,
      boardStatus: null,
      editorPending: false,
      locks: [],
      branches: [],
      tags: [],
      commits: [],
      ledger: [],
      activeLockToken: '',
      conflictAlert: null, // { title, message, owner, reason, expiresAt, kind }
      subSection: 'all', // 'all' | 'repo' | 'timeline' | 'diff' | 'ci'
      secOpen: { repo: true, timeline: true, diff: true, ci: true },
      newBranchOpen: false,
      newBranchName: '',
      tagOpen: false,
      tagName: '',
      tagRequireChecks: true,
      tagUseWaiver: false,
      tagWaiverBy: '',
      tagWaiverReason: '',
      commitMsg: '',
      statusBusy: false,
      commitBusy: false,
      revisionBusy: false,
      lockBusy: false,
      diffBaseRef: 'HEAD',
      diffHeadRef: '__WORKDIR__',
      diffData: null,
      diffError: null,
      diffErrorKey: null,
      reviewData: null,
      reviewBusy: false,
      reviewPairKey: null,
      diffBusy: false,
      diffStartedAt: null,
      diffExportBusy: false,
      diffMode: 'overlay', // 'overlay' | 'swipe' | 'blink' | 'side-by-side'
      swipeFrac: 0.5,
      blinkHz: 1.5,
      blinkPlaying: true,
      blinkShowHead: true,
      diffOnly: false,
      diffExpanded: false,
      filters: {
        layers: /** @type {Record<string, boolean>} */ ({}),
        kinds: {
          traces: true,
          pours: true,
          vias: true,
          pads: true,
          components: true,
          outline: true,
        },
      },
      diffIsolation: {
        active: false,
        source: /** @type {'none' | 'search' | 'ecn'} */ ('none'),
      },
      diffRuler: {
        active: false,
        p1: /** @type {{ x: number, y: number, label?: string } | null} */ (null),
        p2: /** @type {{ x: number, y: number, label?: string } | null} */ (null),
        snapPoint: /** @type {{ x: number, y: number, label?: string } | null} */ (null),
      },
      ecnSevFilter: 'all',
      diffCam: { scale: 6, ox: 20, oy: 20 },
      diffTargetCam: null,
      diffFocusBox: null,
      diffFocusUntil: 0,
      diffBoardBbox: [0, 0, 100, 100],
      diffCursorWorld: null,
      diffCanvasBound: false,
      diffRafId: null,
      ciTarget: 'pr-fast',
      ciBusy: false,
      ciJobId: null,
      ciLastJobId: null,
      ciProgress: null,
      ciReport: null,
      ciGeneration: 0,
      ciRunId: 0,
      ciBinding: null,
      gitRevision: null,
      ciEmitters: null,
      ciTemplates: null,
      ciTplOpen: false,
      ciTplBusy: false,
      moveToleranceMm: 0.05,
      lockTtlSeconds: 3600,
      tagGateTarget: '',
      manifestSummary: null,
      manifestTargets: null,
      manifestGates: null,
      protectedBranches: [],
      lastBlinkTick: 0,
      ttlTimerId: null,
    },
  };

  /** @template {string} K @param {K} id */
  const $ = (id) => document.getElementById(id);

  function hasEda() {
    return typeof eda !== 'undefined' && eda !== null;
  }

  // Host UI calls are optional. A stalled SDK must not lock the controls or
  // override a later action with a late result.
  async function tryHostUi(call, timeoutMs = 5000) {
    let timer;
    try {
      if (!hasEda()) return null;
      return await Promise.race([
        call(),
        new Promise(resolve => { timer = setTimeout(() => resolve(null), timeoutMs); }),
      ]);
    } catch (_) {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  function escapeHtml(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtNum(v, digits) {
    if (v == null || v === '' || !Number.isFinite(Number(v))) return '--';
    return EDS.reading(v, digits != null ? digits : 2);
  }

  function savedQuantity(value, digits, unit) {
    if (value == null || value === '' || !Number.isFinite(Number(value))) return '暂无可比数据';
    const n = Number(value);
    const amount = fmtNum(Math.abs(n), digits) + (unit === '%' ? '' : ' ') + unit;
    if (!n) return '无变化（' + amount + '）';
    return (n > 0 ? '减少 ' : '增加 ') + amount;
  }

  function formatLayerDisplay(layerName, providedDisplay) {
    if (providedDisplay && String(providedDisplay).trim()) return String(providedDisplay).trim();
    const raw = String(layerName || '').trim();
    if (!raw) return '-';
    const low = raw.toLowerCase();
    if (low === 'toplayer' || low === 'top' || low === 'f.cu' || low === 'l1') return '顶层 (' + raw + ')';
    if (low === 'bottomlayer' || low === 'bottom' || low === 'b.cu') return '底层 (' + raw + ')';
    const m = /^(?:inner|in|signal|plane|mid|l)[\s_-]?(\d+)$/i.exec(raw);
    if (m) return '内层 ' + m[1] + ' (' + raw + ')';
    return raw;
  }

  function splitTargetId(item) {
    return String(item.id || ['sp', item.net, item.layer, item.kind, item.x_mm, item.y_mm].join('_'));
  }

  function translateSplitKind(kind) {
    const k = String(kind || '').toLowerCase();
    if (k === 'split_crossing' || k === 'plane_split_crossing') return '跨越铜皮缝隙';
    if (k === 'antipad_void') return '经过过孔挖空区';
    if (k === 'layer_transition') return '换层缺回流地孔';
    return kind || '参考平面不连续';
  }

  function translatePatchKind(kind) {
    const k = String(kind || '').toLowerCase();
    if (k === 'add_current_via' || k === 'add_via') return '并联载流过孔';
    if (k === 'add_thermal_via') return '散热过孔';
    if (k === 'add_stitching_via') return '地回流缝合孔';
    if (k === 'add_pad_via') return '焊盘扇出过孔';
    if (k === 'widen_trace') return '加宽走线';
    if (k === 'shove_trace') return '偏心让位加宽';
    if (k === 'add_copper_strap') return '局部咽喉补铜';
    if (k === 'fit_mlcc' || k === 'replace_mlcc') return '替换 MLCC 型号';
    return kind || '补孔建议';
  }

  function translateBlockingReason(reason) {
    const r = String(reason || '').toLowerCase();
    if (r === 'no_matching_trace') return '附近未找到可连接铜皮或走线';
    if (r === 'no_free_space' || r === 'clearance_conflict') return '周围布线密集，无满足安全间距的空位';
    if (r === 'keepout_conflict') return '位置落在禁止布线/禁布区内';
    if (r === 'unsupported_via_type') return '当前过孔类型暂不支持自动放置';
    return reason || '周围空间不足，需手动调整';
  }

  function normalizeSeverity(level, fallbackScore) {
    const s = String(level || '').toLowerCase();
    if (s === 'error' || s === 'err' || s === 'high' || s === 'overload' || s === 'critical') return 'error';
    if (s === 'warn' || s === 'warning' || s === 'medium') return 'warn';
    if (s === 'ok' || s === 'low' || s === 'pass' || s === 'info') return 'ok';
    if (fallbackScore != null && Number.isFinite(Number(fallbackScore))) {
      const n = Number(fallbackScore);
      if (n >= 3.0) return 'error';
      if (n > 0) return 'warn';
    }
    return 'warn';
  }

  function severityBadgeHtml(sevLevel, customLabel) {
    const sev = normalizeSeverity(sevLevel);
    const cls = sev === 'error' ? 'err' : sev === 'warn' ? 'warn' : 'ok';
    const label = customLabel || (sev === 'error' ? '严重' : sev === 'warn' ? '警告' : '通过');
    return '<span class="badge ' + cls + '">' + escapeHtml(label) + '</span>';
  }

  function stripStandardCitations(rawText) {
    if (rawText == null) return '';
    let s = String(rawText);
    if (!s) return s;
    s = s
      .replace(/依据(?:《[^》]*(?:华为|Huawei|IPC|国标|GB|GJB|SJ\/T)[^》]*》|(?:IPC|GB\/T|GJB|SJ\/T)[-\sA-Z0-9.]+)[^，。；\n]*[，,]\s*/gi, '')
      .replace(/单孔\s*IPC-2152\s*孤立绝热/gi, '单孔孤立绝热')
      .replace(/孤立单孔\s*IPC-2152\s*绝热/gi, '孤立单孔绝热')
      .replace(/单孔\s*IPC-2152\s*估算/gi, '单孔绝热估算')
      .replace(/不含单孔\s*IPC-2152\s*/gi, '不含单孔')
      .replace(/IPC-2152\s*保守估算/gi, '单孔绝热保守估算')
      .replace(/按\s*IPC-2152\s*孤立/gi, '按孤立')
      .replace(/不是\s*IPC-2152\s*实板认证/gi, '不替代实板温升测试')
      .replace(/《[^》]*华为[^》]*》/g, '')
      .replace(/华为(?:单板)?\s*PCB\s*(?:工艺)?设计规范/gi, '')
      .replace(/\bIPC-(?:[0-9]{3,4}[A-Z]?|A-[0-9]{3})(?:\s*(?:§\s*[0-9.]+|Type\s+[IVX]+))?\b/gi, '')
      .replace(/\b(?:GB\/T|GJB|SJ\/T)\s*[0-9]+(?:[-—.][0-9]+)*\b/gi, '')
      .replace(/^\s*(?:依据|按照|参照|根据)\s*(?:与|及|和)?\s*[，,]\s*/g, '');
    return s;
  }

