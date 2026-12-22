  // ===== Sign-off Workspace (owned by @signoff) =====
  // Implements EDS §4.4 graded verdicts, StageCards S0-S5, blockers-first findings with
  // blocking-reason labels & deep links to 审查 / 物理, MetricAtom Inspector, PrimaryAction
  // state machine (运行签核 -> 定位首个阻断项 -> 导出签核报告), and secondary menu for CI templates.
  (() => {
    const STAGE_LABELS = {
      'S0:integrity': '完整性校验',
      'S6:netcheck': '原理图到 PCB 网络一致性',
      'S1:bom_netlist': '物料审核',
      'S2:semantic_diff': '语义 Diff',
      'S3:physics': '物理签核',
      'S4:constraints': '项目规则校验',
      'S5:native_drc': '原生 DRC',
    };

    const STAGE_SHORT_TITLES = {
      'S0:integrity': 'S0 完整性',
      'S6:netcheck': '原理图到 PCB 网络一致性',
      'S1:bom_netlist': 'S1 BOM/网表',
      'S2:semantic_diff': 'S2 语义 Diff',
      'S3:physics': 'S3 物理签核',
      'S4:constraints': 'S4 项目规则校验',
      'S5:native_drc': 'S5 原生 DRC',
    };

    function getDynamicTargetOptions() {
      const seen = new Set();
      const out = [];
      const pushTgt = (val, desc) => {
        if (!val || seen.has(val)) return;
        seen.add(val);
        const lbl = CHECK_TARGET_LABELS[val] || (desc ? (val + ' · ' + desc) : val);
        out.push({ value: val, label: lbl });
      };
      Object.keys(CHECK_TARGET_LABELS).forEach(name => pushTgt(name));
      const mfTargets = state.vcs && state.vcs.manifestTargets;
      if (mfTargets && typeof mfTargets === 'object') {
        for (const [k, cfg] of Object.entries(mfTargets)) {
          pushTgt(k, cfg && cfg.description ? String(cfg.description).slice(0, 18) : '');
        }
      }
      return out;
    }

    const PLACEHOLDER_RULE_NAME = '签核检查项';

    const S0_RULE_LABELS = {
      INTEGRITY_PARSE_WARNING: '文件解析告警',
      INTEGRITY_PARSE_ERROR: '文件解析失败',
      INTEGRITY_SOURCE_MUTATED: '只读源文件被修改',
    };

    function findingCode(f) {
      return String((f && (f.rule_id || f.code)) || '').trim();
    }

    function findingRuleName(f) {
      if (!f || typeof f !== 'object') return PLACEHOLDER_RULE_NAME;
      const rid = findingCode(f);
      const rawName = String(f.rule_name || '').trim();
      const rule = rid ? AppStore.getRuleSpec(rid) : null;
      if (rawName && rawName !== PLACEHOLDER_RULE_NAME) return rawName;
      if (rule && rule.name && rule.name !== PLACEHOLDER_RULE_NAME) return rule.name;
      if (rid) {
        if (S0_RULE_LABELS[rid]) return S0_RULE_LABELS[rid] + ' (' + rid + ')';
        if (rid.startsWith('FORMAT_')) return '格式审计 · ' + rid;
        return rid;
      }
      return PLACEHOLDER_RULE_NAME;
    }

    function parseFindingMessageAndLocation(f) {
      const rawMsg = String((f && f.message) || '').trim();
      let summary = rawMsg;
      let fileLoc = String((f && (f.file_loc || f.location || f.file_rel)) || '').trim();
      if (f && f.file_rel && f.line_no != null && !fileLoc.includes(':')) {
        fileLoc = String(f.file_rel) + ':' + String(f.line_no);
      }
      if (!fileLoc && rawMsg) {
        const m = rawMsg.match(/\s*\(([^()\r\n]+?:\d+(?::\d+)?)\)\s*$/);
        if (m) {
          fileLoc = m[1];
          summary = rawMsg.slice(0, m.index).trim();
        }
      }
      return { summary, fileLoc };
    }

    const INTEGRITY_GATES = {
      GATE_MIN_PDN_WORST_Z_MARGIN_DB: {key:'pdn_worst_z_margin_db',label:'阻抗最小裕量',unit:'dB',digits:3,kind:'absolute'},
      GATE_MAX_PDN_TRANSIENT_UNDERSHOOT_MV: {key:'pdn_transient_undershoot_mv',label:'阶跃最大跌落',unit:'mV',digits:3,kind:'absolute'},
      GATE_MIN_SWITCHER_VICTIM_MARGIN_PCT: {key:'switcher_victim_margin_pct',label:'串扰最小裕量',unit:'%',digits:3,kind:'absolute'},
      GATE_MIN_TOLERANCE_STACK_WORST_MARGIN_MV: {key:'tolerance_stack_worst_margin_mv',label:'容差最小裕量',unit:'mV',digits:3,kind:'absolute'},
    };
    function integrityMetrics(metrics, provenance, compact) {
      return Object.values(INTEGRITY_GATES).filter(s=>edsNum(metrics[s.key])!=null)
        .map(s=>EDS.MetricAtom({...s,metricKey:s.key,value:metrics[s.key],provenance,compact}));
    }
    const RULE_METRIC_MAP = {
      ...INTEGRITY_GATES,
      GATE_MAX_IR_DROP_MV: { key: 'worst_ir_drop_mv', label: '最大压降', unit: 'mV', digits: 2, kind: 'absolute' },
      GATE_MAX_TEMP_RISE_C: { key: 'worst_temp_rise_c', label: '最大温升 ΔT', unit: 'K', digits: 2, kind: 'delta' },
      PHY_IR_DROP: { key: null, label: '压降占比', unit: '%', digits: 2, kind: 'absolute' },
      PHY_VIA_LOAD: { key: null, label: '过孔负载率', unit: '%', digits: 2, kind: 'absolute' },
      PHY_TEMP_MAX: { key: 'worst_peak_temp_c', label: '最高温度 Tmax', unit: '°C', digits: 1, kind: 'absolute' },
      PHY_CURRENT_DENSITY: { key: 'peak_j_a_per_mm2', label: '峰值电流密度', unit: 'A/mm²', digits: 2, kind: 'absolute' },
      GATE_MAX_IMPEDANCE_VIOLATIONS: { key: 'impedance_violations', label: '阻抗违例', unit: '项', digits: 0, kind: 'absolute' },
      GATE_IR_DROP_REGRESSION_MV: { key: 'worst_ir_drop_mv', label: '压降回归量', unit: 'mV', digits: 2, kind: 'delta' },
      GATE_IR_DROP_REGRESSION_PCT: { key: null, label: '压降回归率', unit: '%', digits: 2, kind: 'delta' },
      GATE_RETURN_SPLIT_INCREASE: { key: 'return_path_delta', label: '跨分割增量', unit: '处', digits: 0, kind: 'delta' },
      GATE_MAX_CRITICAL_ECN: { key: 'critical_ecn', label: '高风险变更', unit: '项', digits: 0, kind: 'absolute' },
      GATE_MAX_HIGH_ECN: { key: 'high_ecn', label: '高风险变更', unit: '项', digits: 0, kind: 'absolute' },
      CONSTRAINT_MIN_TRACE_WIDTH: { key: null, label: '实测线宽', unit: 'mm', digits: 3, kind: 'absolute' },
      CONSTRAINT_EDGE_CLEARANCE: { key: null, label: '实测间距', unit: 'mm', digits: 3, kind: 'absolute' },
      CONSTRAINT_BOARD_SIZE_WIDTH: { key: null, label: '板宽', unit: 'mm', digits: 2, kind: 'absolute' },
      CONSTRAINT_BOARD_SIZE_HEIGHT: { key: null, label: '板高', unit: 'mm', digits: 2, kind: 'absolute' },
      CONSTRAINT_MIN_VIA_COUNT: { key: null, label: '网络过孔数', unit: '个', digits: 0, kind: 'absolute' },
      CONSTRAINT_KEEPOUT_OVERLAP: { key: null, label: '重叠面积', unit: 'mm²', digits: 2, kind: 'absolute' },
    };

    const ui = {
      stageFilter: null, // null = all stages, or stage id e.g. 'S3:physics'
      menuOpen: false,
      lastReportRef: null,
      inspectorView: null,
      collision3dBusy: false,
      collision3dResult: null,
      collision3dError: null,
      collision3dStrict: false,
    };

    function extractFindingRefdesList(f) {
      if (!f || typeof f !== 'object') return [];
      const out = [];
      const pushRef = (v) => {
        const s = String(v || '').trim();
        if (s && !out.includes(s)) out.push(s);
      };
      if (Array.isArray(f.refs)) f.refs.forEach(pushRef);
      if (Array.isArray(f.refdes_list)) f.refdes_list.forEach(pushRef);
      if (Array.isArray(f.refdes_pair)) f.refdes_pair.forEach(pushRef);
      if (Array.isArray(f.components)) f.components.forEach(pushRef);
      pushRef(f.refdes_a);
      pushRef(f.refdes_b);
      pushRef(f.refdes);
      return out;
    }

    function extractFindingBboxMm(f) {
      if (!f || typeof f !== 'object') return null;
      const cand = Array.isArray(f.overlap_bbox_mm) && f.overlap_bbox_mm.length === 4
        ? f.overlap_bbox_mm
        : (Array.isArray(f.keepout_bbox_mm) && f.keepout_bbox_mm.length === 4 ? f.keepout_bbox_mm : null);
      if (!cand) return null;
      const nums = cand.map((v) => edsNum(v));
      return nums.every((n) => n != null) ? nums : null;
    }

    function canCrossProbeFinding(f) {
      if (!f || typeof f !== 'object') return false;
      const refs = extractFindingRefdesList(f);
      const hasCoords = (edsNum(f.x_mm) != null && edsNum(f.y_mm) != null)
        || (Array.isArray(f.location_mm) && f.location_mm.length >= 2 && edsNum(f.location_mm[0]) != null && edsNum(f.location_mm[1]) != null)
        || (Array.isArray(f.center_mm) && f.center_mm.length >= 2 && edsNum(f.center_mm[0]) != null && edsNum(f.center_mm[1]) != null)
        || extractFindingBboxMm(f) != null;
      return refs.length > 0 || hasCoords;
    }

    function buildFindingLocateLabel(f, refs) {
      const ruleName = findingRuleName(f);
      if (f && f.subject_zh && f.target_zh) {
        return String(f.subject_zh) + ' → ' + String(f.target_zh);
      }
      if (f && f.subject_zh) {
        return ruleName + ' · ' + String(f.subject_zh);
      }
      return ruleName + (refs.length > 0 ? (' · ' + refs.join(' ↔ ')) : '');
    }

    function locateSignoffFindingInEda(f) {
      if (!f || typeof locateTarget !== 'function') return;
      const refs = extractFindingRefdesList(f);
      const locateLabel = buildFindingLocateLabel(f, refs);
      let xMm = null;
      let yMm = null;
      let zoomBoxMil = null;
      let focusSpanMm = 12.0;
      if (typeof InspectableItems !== 'undefined' && InspectableItems) {
        const entity = InspectableItems.from('signoff_finding', f, {
          label: locateLabel,
          refdesList: refs,
          refdes: refs[0] || null,
        });
        xMm = entity.xMm;
        yMm = entity.yMm;
        zoomBoxMil = entity.zoomBoxMil;
        focusSpanMm = entity.focusSpanMm;
      } else {
        const locArr = Array.isArray(f.location_mm) ? f.location_mm : (Array.isArray(f.center_mm) ? f.center_mm : null);
        const bboxMm = extractFindingBboxMm(f);
        xMm = edsNum(f.x_mm) != null
          ? Number(f.x_mm)
          : (locArr && edsNum(locArr[0]) != null
              ? Number(locArr[0])
              : (bboxMm ? 0.5 * (bboxMm[0] + bboxMm[2]) : null));
        yMm = edsNum(f.y_mm) != null
          ? Number(f.y_mm)
          : (locArr && edsNum(locArr[1]) != null
              ? Number(locArr[1])
              : (bboxMm ? 0.5 * (bboxMm[1] + bboxMm[3]) : null));
        if (bboxMm) {
          const spanW = Math.max(Math.abs(bboxMm[2] - bboxMm[0]), 0.5);
          const spanH = Math.max(Math.abs(bboxMm[3] - bboxMm[1]), 0.5);
          const padMm = Math.max(1.5, Math.min(Math.max(spanW, spanH) * 0.6, 4.0));
          focusSpanMm = Math.max(6.0, Math.min(Math.max(spanW, spanH) + padMm * 2.0, 24.0));
          const milPerMm = typeof MIL_PER_MM === 'number' ? MIL_PER_MM : 39.37007874;
          zoomBoxMil = [
            (bboxMm[0] - padMm) * milPerMm,
            (bboxMm[2] + padMm) * milPerMm,
            (bboxMm[1] - padMm) * milPerMm,
            (bboxMm[3] + padMm) * milPerMm,
          ];
        }
      }
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('signoff.finding_locate', {
          ws: 'signoff',
          has_coords: xMm != null && yMm != null,
          comp_count: refs.length,
        }, { status: 'ok' });
      }
      locateTarget(
        {
          id: f._fid || f.code || f.rule_id || 'signoff_finding',
          net: f.net || '',
          layer: f.layer || null,
          x_mm: xMm,
          y_mm: yMm,
          zoom_box_mil: zoomBoxMil,
          refdes: refs[0] || null,
          refdes_list: refs,
          headline: locateLabel,
        },
        {
          kind: 'signoff_finding',
          hasInternalCanvas: false,
          mode: 'eda',
          net: f.net || '',
          refdes: refs[0] || null,
          refdesList: refs,
          label: locateLabel,
          zoomBoxMil,
          focusSpanMm,
        }
      );
    }

    // Standalone, read-only geometry checks. A page switch only reads a finished snapshot.
    const gateNames = {padcheck:'焊盘检查', dfm:'可制造性检查'};
    let gateView = null;
    let gateHost = null;

    function gateSource() {
      if (state.boardToken) return {board_token:state.boardToken};
      return state.vcs.boardPath ? {board_path:state.vcs.boardPath} : null;
    }

    function gateCurrent(run) {
      return gateView === run && JSON.stringify(gateSource()) === run.source;
    }

    function renderGeometryGates() {
      const source = gateSource();
      if (gateView && !gateCurrent(gateView)) {
        gateView.controller?.abort();
        gateView = null;
      }
      if (!source) return '';
      return '<section class="so-section" data-so-geometry>' +
        '<div class="so-section-head"><h3 class="so-section-title">单项制板检查</h3>' +
        '<div class="so-gate-actions"><button type="button" class="btn btn-xs" data-gate-run="padcheck">焊盘检查</button>' +
        '<button type="button" class="btn btn-xs" data-gate-run="dfm">可制造性检查 (DFM)</button></div></div>' +
        '<div class="so-section-sub">' + (source.board_token ? '使用已同步的 PCB' : '使用工程板文件') +
        '，单独运行。</div>' +
        '<div data-gate-bar></div><div data-gate-status role="status"></div><div data-gate-list></div></section>';
    }

    function paintGeometryGate() {
      if (!gateHost?.isConnected) return;
      const run = gateView;
      const bar = gateHost.querySelector('[data-gate-bar]');
      const status = gateHost.querySelector('[data-gate-status]');
      const list = gateHost.querySelector('[data-gate-list]');
      gateHost.querySelectorAll('[data-gate-run]').forEach(b => { b.disabled = !!run?.busy; });
      if (!run || !gateCurrent(run)) return;
      if (run.busy && !run.reading) {
        ProgressiveRunner.paint(bar, run.progress || {current_label_zh:gateNames[run.kind]}, {
          onCancel:() => run.controller?.abort(),
        });
      } else {
        ProgressiveRunner.paint(bar, null);
      }
      status.textContent = run.message || '';
      if (!run.result) {
        list.innerHTML = '';
        return;
      }
      const r = run.result;
      const counts = r.summary || {};
      const total = r.findings_slice?.total ?? r.findings.length;
      const size = r.page_size || total || 1;
      const start = run.page * size;
      const pages = Math.max(1, Math.ceil(total / size));
      const label = r.runnable === false ? '条件不足' : (r.passed ? '无阻断项' : '存在阻断项');
      let html = '<div class="so-gate-actions"><strong>' + gateNames[run.kind] + ' · ' + label +
        '</strong> 错误 ' + Number(counts.errors || 0) + ' · 警告 ' + Number(counts.warnings || 0) +
        ' · 共 ' + total + ' 项' + (counts.score != null ? ' · 评分 ' + Number(counts.score) : '') + '</div>';
      if (pages > 1 && (r.page_id || run.localRows)) {
        html += '<div class="so-gate-actions"><button class="btn btn-xs" type="button" data-gate-prev' +
          (run.busy || !run.page ? ' disabled' : '') + '>上一页</button>' +
          '<label>第 <input type="number" class="num-input" min="1" max="' + pages +
          '" value="' + (run.page+1) + '" data-gate-page' + (run.busy ? ' disabled' : '') + '> / ' + pages +
          ' 页</label><button class="btn btn-xs" type="button" data-gate-next' +
          (run.busy || run.page+1>=pages ? ' disabled' : '') + '>下一页</button></div>';
      }
      const names = {error:'错误',warning:'警告',info:'提示'};
      html += '<div class="so-gate-rows">' + run.rows.map((row,i) =>
        '<div class="so-gate-row"><strong>' + (start+i+1) + ' · ' +
        escapeHtml((names[row.severity] || row.severity) + ' ' + row.code) + '</strong> ' +
        escapeHtml(row.message || '') + '</div>').join('') + '</div>';
      list.innerHTML = html;
      const prev = list.querySelector('[data-gate-prev]');
      const next = list.querySelector('[data-gate-next]');
      const jump = list.querySelector('[data-gate-page]');
      if (prev) prev.onclick = () => loadGatePage(run,run.page-1);
      if (next) next.onclick = () => loadGatePage(run,run.page+1);
      if (jump) jump.onchange = () => {
        const n = Number(jump.value);
        if (Number.isInteger(n) && n >= 1 && n <= pages) loadGatePage(run,n-1);
        else jump.value = String(run.page+1);
      };
    }

    async function loadGatePage(run, index) {
      if (run.busy || !gateCurrent(run) || index === run.page) return;
      if (run.localRows) {
        const size = run.result.page_size;
        run.rows = run.localRows.slice(index * size, (index+1) * size);
        run.page = index;
        paintGeometryGate();
        return;
      }
      run.busy = run.reading = true;
      run.message = '正在读取结果页…';
      run.controller = new AbortController();
      paintGeometryGate();
      try {
        const reply = await bridgeRequest('/api/v1/results/page','POST',{
          ...gateSource(), kind:run.kind, page_id:run.result.page_id, index,
        },{signal:run.controller.signal,timeoutMs:30000});
        if (!gateCurrent(run)) return;
        if (reply.page_id !== run.result.page_id || reply.index !== index || !Array.isArray(reply.items)) {
          throw new Error('未能读取该页，请重新检查。');
        }
        run.rows = reply.items;
        run.page = index;
        run.message = '';
      } catch (err) {
        run.message = err.message || '未能读取该页。';
      } finally {
        run.busy = run.reading = false;
        run.controller = null;
        paintGeometryGate();
      }
    }

    async function runGeometryGate(kind) {
      const source = gateSource();
      if (!source || gateView?.busy || !gateNames[kind]) return;
      const run = {kind, source:JSON.stringify(source), busy:true, controller:new AbortController(), page:0};
      gateView = run;
      paintGeometryGate();
      try {
        const result = await ProgressiveRunner.run({
          endpoint:'/api/v1/gate/' + kind, payload:{...source,paged:true},
          signal:run.controller.signal, timeoutMs:120000,
          onProgress: p => {
            if (!gateCurrent(run)) { run.controller?.abort(); return; }
            run.progress = p;
            paintGeometryGate();
          },
        });
        if (!gateCurrent(run)) return;
        const rows = result.findings || [];
        // Keep the DOM bounded even when a legacy server sends all findings.
        if (!result.page_id && rows.length > 100) {
          run.localRows = rows;
          run.result = {...result, page_size:100};
          run.rows = rows.slice(0,100);
        } else {
          run.result = result;
          run.rows = rows;
        }
      } catch (err) {
        run.message = err.cancelled || run.controller.signal.aborted
          ? '已取消' + gateNames[kind] + '。' : (err.message || '检查失败。');
      } finally {
        run.busy = false;
        run.controller = null;
        paintGeometryGate();
      }
    }

    function bindGeometryGates(panel) {
      gateHost = panel.querySelector('[data-so-geometry]');
      if (!gateHost) return;
      gateHost.querySelectorAll('[data-gate-run]').forEach(b => {
        b.onclick = () => runGeometryGate(b.dataset.gateRun);
      });
      paintGeometryGate();
    }


    async function runCollision3DCheck() {
      if (ui.collision3dBusy) return;
      const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
      const inEda = typeof hasEda === 'function' && hasEda();
      if (!hasBoard && !inEda) {
        EDS.openConnectWizard();
        return;
      }
      ui.collision3dBusy = true;
      ui.collision3dError = null;
      Router.updateToolbar();
      Router.refreshActive();
      const t0 = Date.now();
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('signoff.collision3d_run', {
          ws: 'signoff',
          strict: Boolean(ui.collision3dStrict),
          in_eda: Boolean(inEda),
        }, { status: 'ok' });
      }
      try {
        const body = { strict: Boolean(ui.collision3dStrict) };
        if (state.boardToken) {
          body.board_ref = state.boardToken;
        } else if (state.vcs.boardPath) {
          body.board_path = state.vcs.boardPath;
        }
        if (inEda && typeof collectHost3DMeshForCollision === 'function') {
          try {
            const hostMesh = await collectHost3DMeshForCollision();
            if (hostMesh && hostMesh.ok) {
              if (hostMesh.obj_zip_base64) {
                body.obj_zip_base64 = hostMesh.obj_zip_base64;
              } else if (hostMesh.obj_text) {
                body.obj_text = hostMesh.obj_text;
              }
              if (Array.isArray(hostMesh.eda_components) && hostMesh.eda_components.length > 0) {
                body.eda_components = hostMesh.eda_components;
              }
            }
          } catch (_collectErr) {
            // Fall back to cached .tmp/audit3d/board.obj or bridge-side CLI export.
          }
        }
        const resp = await bridgeRequest('/api/v1/gate/collision', 'POST', body, { timeoutMs: 120000 });
        ui.collision3dResult = resp && typeof resp === 'object' ? resp : null;
        const findings = Array.isArray(resp && resp.findings) ? resp.findings : [];
        const errCnt = findings.filter((x) => String((x && x.severity) || '').toLowerCase() === 'error').length;
        const noModelCnt = findings.filter((x) => String((x && x.code) || '').toUpperCase() === 'NO_3D_MODEL').length;
        if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
          EpTelemetry.track('signoff.collision3d_done', {
            ws: 'signoff',
            finding_count: findings.length,
            error_count: errCnt,
            missing_model_count: noModelCnt,
          }, { status: errCnt > 0 ? 'warn' : 'ok', duration_ms: Date.now() - t0 });
        }
        if (errCnt > 0) {
          showBanner('3D 实体干涉核验完成：发现 ' + errCnt + ' 项干涉/阻断问题，点击条目可在画布定位。', 'warn');
        } else if (noModelCnt > 0) {
          showBanner('3D 实体干涉核验完成：未发现实体穿透，但有 ' + noModelCnt + ' 个器件缺少 3D 模型（有条件通过）。', 'info');
        } else {
          showBanner('3D 实体干涉核验通过：未发现实体穿透或浮高异常。', 'ok');
        }
      } catch (err) {
        ui.collision3dError = String((err && err.message) || err || '3D 实体干涉核验失败');
        if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
          EpTelemetry.track('signoff.collision3d_done', { ws: 'signoff' }, { status: 'error', duration_ms: Date.now() - t0 });
        }
        showErrorBanner(err, '3D 实体干涉核验失败');
      } finally {
        ui.collision3dBusy = false;
        Router.updateToolbar();
        Router.refreshActive();
      }
    }

    function renderCollision3DSection() {
      if (!ui.collision3dResult && !ui.collision3dError && !ui.collision3dBusy) return '';
      if (ui.collision3dBusy && !ui.collision3dResult) {
        return '<section class="so-section" id="soCollision3dSection">' +
          '<div class="so-section-head">' +
            '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
            '<span class="so-section-sub">正在采集 3D 模型网格并执行三维几何求交…</span>' +
          '</div>' +
        '</section>';
      }
      if (ui.collision3dError && !ui.collision3dResult) {
        return '<section class="so-section" id="soCollision3dSection">' +
          '<div class="so-section-head">' +
            '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
            EDS.VerdictBadge('error', { label: '核验未完成' }) +
          '</div>' +
          '<div class="so-finding-msg">' + escapeHtml(ui.collision3dError) + '</div>' +
        '</section>';
      }
      const res = ui.collision3dResult || {};
      const findings = Array.isArray(res.findings) ? res.findings : [];
      const errCnt = findings.filter((f) => String((f && f.severity) || '').toLowerCase() === 'error').length;
      const warnCnt = findings.filter((f) => String((f && f.severity) || '').toLowerCase() === 'warning' || String((f && f.severity) || '').toLowerCase() === 'warn').length;
      const noModelItems = findings.filter((f) => String((f && f.code) || '').toUpperCase() === 'NO_3D_MODEL');
      const covRaw = edsNum(res.coverage_ratio != null ? res.coverage_ratio : (res.summary && res.summary.coverage_ratio));
      const covPct = covRaw != null ? Math.round((covRaw <= 1 ? covRaw * 100 : covRaw)) + '%' : null;
      const verdictLvl = errCnt > 0 ? 'fail' : (noModelItems.length > 0 ? 'conditional' : (warnCnt > 0 ? 'warn' : 'full'));
      const verdictLabel = errCnt > 0 ? '存在干涉' : (noModelItems.length > 0 ? '有条件通过' : (warnCnt > 0 ? '含警告' : '3D 核验通过'));

      const rowsHtml = findings.length === 0
        ? '<div class="so-pass-notice"><span>✓ 所有已导出 3D 实体均无穿透、接触或浮高异常。</span><span class="mono">0 干涉 · 0 缺模型</span></div>'
        : '<div class="so-finding-list">' + findings.map((f, idx) => {
            const sev = String((f && f.severity) || 'warning').toLowerCase();
            const isErr = sev === 'error';
            const refs = extractFindingRefdesList(f);
            const refText = refs.length > 0 ? refs.join(' ↔ ') : '';
            const code = String((f && (f.code || f.rule_id)) || 'COLLISION3D');
            const msg = String((f && (f.message || f.headline)) || code);
            const locBtn = canCrossProbeFinding(f)
              ? '<button type="button" class="btn btn-xs so-c3d-locate-btn" data-c3d-idx="' + idx + '">画布定位</button>'
              : '';
            return '<div class="so-finding-row ' + (isErr ? 'is-blocker' : 'is-warn') + '" data-c3d-idx="' + idx + '" tabindex="0" role="button">' +
              '<div class="so-finding-head">' +
                '<div class="so-finding-title">' +
                  EDS.VerdictBadge(isErr ? 'fail' : 'warn', { label: isErr ? '阻断' : '警告' }) +
                  '<span class="so-finding-rule mono">' + escapeHtml(code) + '</span>' +
                  (refText ? '<span class="so-verdict-chip mono">' + escapeHtml(refText) + '</span>' : '') +
                '</div>' +
                '<span class="so-finding-links">' + locBtn + '</span>' +
              '</div>' +
              '<div class="so-finding-msg">' + escapeHtml(msg) + '</div>' +
            '</div>';
          }).join('') + '</div>';

      return '<section class="so-section" id="soCollision3dSection">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
          '<div class="so-verdict-meta">' +
            EDS.VerdictBadge(verdictLvl, { label: verdictLabel }) +
            (covPct ? '<span class="so-verdict-chip mono">3D 覆盖率 ' + escapeHtml(covPct) + '</span>' : '') +
            (noModelItems.length > 0 ? '<span class="so-verdict-chip is-warn">未绑定/未导出模型 ' + noModelItems.length + ' 项</span>' : '') +
            '<label class="so-verdict-chip" style="cursor:pointer;"><input type="checkbox" id="chkSoCollisionStrict"' + (ui.collision3dStrict ? ' checked' : '') + '> 严格模式（缺模型阻断）</label>' +
          '</div>' +
        '</div>' +
        rowsHtml +
      '</section>';
    }

    function bindCollision3DEvents(panel) {
      bindGeometryGates(panel);
      const chk = panel.querySelector('#chkSoCollisionStrict');
      if (chk) {
        chk.addEventListener('change', () => {
          ui.collision3dStrict = Boolean(chk.checked);
        });
      }
      const findings = Array.isArray(ui.collision3dResult && ui.collision3dResult.findings)
        ? ui.collision3dResult.findings
        : [];
      panel.querySelectorAll('.so-c3d-locate-btn[data-c3d-idx]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const idx = Number(btn.getAttribute('data-c3d-idx'));
          if (Number.isInteger(idx) && findings[idx]) {
            locateSignoffFindingInEda(findings[idx]);
          }
        });
      });
      panel.querySelectorAll('#soCollision3dSection .so-finding-row[data-c3d-idx]').forEach((row) => {
        const idx = Number(row.getAttribute('data-c3d-idx'));
        row.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest('.so-c3d-locate-btn')) return;
          if (Number.isInteger(idx) && findings[idx]) {
            const f = findings[idx];
            AppStore.select({ ws: 'signoff', kind: 'finding', id: f._fid || ('c3d_' + idx), item: f, label: buildFindingLocateLabel(f, extractFindingRefdesList(f)) });
            panel.querySelectorAll('#soCollision3dSection .so-finding-row').forEach((r) => r.classList.toggle('selected', r === row));
          }
        });
      });
    }

    function stageDisplayName(stageOrId) {
      if (!stageOrId) return '未知阶段';
      if (typeof stageOrId === 'string') {
        return STAGE_SHORT_TITLES[stageOrId] || stageOrId;
      }
      const id = String(stageOrId.id || stageOrId.stage_id || '');
      return STAGE_SHORT_TITLES[id] || stageOrId.label_zh || stageOrId.name || id || '阶段';
    }

    function stageCardName(stage) {
      const id = String((stage && (stage.id || stage.stage_id)) || '');
      return STAGE_LABELS[id] || (stage && (stage.label_zh || stage.name)) || id || '阶段';
    }

    function stageShortCode(stageOrId) {
      const raw = typeof stageOrId === 'string'
        ? stageOrId
        : String((stageOrId && (stageOrId.id || stageOrId.stage_id || stageOrId.name)) || '');
      const idx = raw.indexOf(':');
      return idx > 0 ? raw.slice(0, idx) : raw;
    }

    function deriveSignoffInfo(report) {
      if (!report || typeof report !== 'object') return null;
      const stages = Array.isArray(report.stages) ? report.stages : [];
      const active = Array.isArray(report.findings) ? report.findings : [];
      const waived = Array.isArray(report.waived_findings) ? report.waived_findings : [];
      const raw = report.signoff && typeof report.signoff === 'object' ? report.signoff : null;

      const executedStages = stages.filter((s) =>
        s && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      );
      const optSkipped = raw && Array.isArray(raw.optional_skipped)
        ? raw.optional_skipped
        : stages
            .filter((s) => s && s.required === false && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'))
            .map((s) => s.id || s.name);
      const reqSkipped = raw && Array.isArray(raw.required_skipped)
        ? raw.required_skipped
        : stages
            .filter((s) => s && s.required !== false && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'))
            .map((s) => s.id || s.name);

      const blockers = active.filter((f) => isFindingBlocking(f));
      let level = raw && raw.level ? String(raw.level).toLowerCase() : null;
      if (!level) {
        const st = String(report.status || '').toLowerCase();
        if (st === 'error' || report.source_integrity_verified === false) level = 'error';
        else if (st === 'fail' || blockers.length > 0 || reqSkipped.length > 0) level = 'fail';
        else if (waived.length > 0) level = 'waived';
        else if (st === 'warn' || active.length > 0) level = 'warn';
        else if (optSkipped.length > 0) level = 'conditional';
        else level = 'full';
      }

      return {
        level,
        stagesExecuted: raw && raw.stages_executed != null ? Number(raw.stages_executed) : executedStages.length,
        stagesTotal: raw && raw.stages_total != null ? Number(raw.stages_total) : stages.length,
        optionalSkipped: optSkipped,
        requiredSkipped: reqSkipped,
        waivedCount: raw && raw.waived_count != null ? Number(raw.waived_count) : waived.length,
        blockingCount: raw && raw.blocking_count != null ? Number(raw.blocking_count) : blockers.length,
        blockingPolicy: (raw && raw.blocking_policy) || 'severity>=error',
        requireFullSignoff: Boolean(raw && raw.require_full_signoff),
      };
    }

    function isFindingBlocking(f) {
      if (!f || f._waived) return false;
      if (f.blocks_signoff !== undefined && f.blocks_signoff !== null) return Boolean(f.blocks_signoff);
      const sev = String(f.severity || '').toLowerCase();
      return sev === 'error' || sev === 'critical';
    }

    function describeBlockingReason(f) {
      const reason = String((f && f.blocking_reason) || '').toLowerCase();
      if (f && (f._waived || reason === 'waived')) {
        const exp = f.waived_by && f.waived_by.expires_on ? (' · 到期 ' + f.waived_by.expires_on) : '';
        return '已豁免' + exp;
      }
      const rawSev = String((f && f.severity) || '').toLowerCase();
      if (rawSev === 'pass' || rawSev === 'ok' || (f && f.severity_text === '通过')) {
        return '通过';
      }
      if (isFindingBlocking(f) || reason === 'severity_error') {
        return '严重';
      }
      return (f && f.severity_text) || (rawSev === 'info' || rawSev === 'note' ? '提示' : '警告');
    }

    function currentSignoffReport() {
      if (!state.vcs.ciBusy) return state.vcs.ciReport;
      const p = state.vcs.ciProgress;
      if (!p || !Array.isArray(p.partial_stages) || !p.partial_stages.length) return null;
      // Never blend data or a verdict from a previous run into a live report.
      return {
        _live: true,
        target: state.vcs.ciTarget,
        stages: p.partial_stages,
        findings: p.partial_findings || [],
        waived_findings: p.partial_waived_findings || [],
        metrics: p.partial_metrics || {},
      };
    }

    function collectFindings(report) {
      if (!report) return { all: [], blockers: [], nonBlockers: [], waived: [] };
      const active = Array.isArray(report.findings) ? report.findings : [];
      const waivedRaw = Array.isArray(report.waived_findings) ? report.waived_findings : [];
      // A newly arriving blocker can precede any warning. The final report
      // returns to rule order; neither transition should move the selection.
      const occurrences = new Map();
      const tag = (f, waived) => {
        const group = waived ? 'wav' : (isFindingBlocking(f) ? 'blk' : 'act');
        const key = [group, f.stage, f.rule_id, f.net, f.refdes].map((s) => encodeURIComponent(s || '')).join('/');
        const n = occurrences.get(key) || 0;
        occurrences.set(key, n + 1);
        return Object.assign({}, f, { _fid: key + '/' + n, _waived: waived });
      };
      const taggedActive = active.map((f) => tag(f, false));
      const taggedWaived = waivedRaw.map((f) => tag(f, true));
      const blockers = taggedActive.filter((f) => isFindingBlocking(f));
      const nonBlockers = taggedActive.filter((f) => !isFindingBlocking(f)).concat(taggedWaived);
      return {
        all: blockers.concat(nonBlockers),
        blockers,
        nonBlockers,
        waived: taggedWaived,
      };
    }

    function isPhysicsFinding(f) {
      if (!f) return false;
      const st = String(f.stage || '').toLowerCase();
      const rid = String(f.rule_id || '').toUpperCase();
      return st.includes('physics') || st.startsWith('s3') || rid.startsWith('PHY_');
    }

    function getFindingDeepLink(f) {
      if (isPhysicsFinding(f)) {
        const rid = String((f && f.rule_id) || '').toUpperCase();
        let tab = 'overview';
        if (rid.includes('IMPEDANCE')) tab = 'impedance';
        else if (rid.includes('RETURN') || rid.includes('SPLIT')) tab = 'splits';
        else if (rid.includes('VIA')) tab = 'vias';
        return {
          ws: 'physics',
          label: '在物理空间查看',
          opts: {
            tab,
            net: f.net || undefined,
            select: {
              kind: 'signoff_finding',
              id: f._fid || f.rule_id,
              item: f,
              label: findingRuleName(f) + (f.net ? (' · ' + f.net) : ''),
            },
          },
        };
      }
      const objKey = f.refdes || f.net || f.rule_id || f._fid;
      return {
        ws: 'review',
        label: '在审查空间定位',
        opts: {
          select: {
            kind: 'finding',
            id: String(objKey || ''),
            item: f,
            label: f.subject_zh || f.refdes || f.net || findingRuleName(f),
            refdes: f.refdes || null,
            net: f.net || null,
            layer: f.layer || null,
            x_mm: f.x_mm,
            y_mm: f.y_mm,
            bbox_mm: extractFindingBboxMm(f),
          },
        },
      };
    }

    function navigateToFinding(f) {
      if (!f) return;
      const link = getFindingDeepLink(f);
      Router.navigate(link.ws, link.opts);
    }

    function buildCiProvenance(report, ctx) {
      const prov = (report && report.provenance && typeof report.provenance === 'object')
        ? Object.assign({}, report.provenance)
        : {};
      if (!prov.scope) prov.scope = 'board';
      const railCnt = report && report.metrics && edsNum(report.metrics.rails_scanned);
      if (prov.scope === 'board' && railCnt != null && railCnt > 0 && !prov.railCount) {
        prov.railCount = railCnt;
      }
      if (!prov.revision) {
        prov.revision = {
          kind: ctx.revision.sha ? 'commit' : 'working',
          sha: ctx.revision.sha || null,
          dirty: ctx.revision.dirty,
        };
      }
      if (!prov.conditions && report && report.conditions) {
        prov.conditions = report.conditions;
      }
      if (!prov.source) prov.source = 'solved';
      return prov;
    }

    function inferMetricSpecForFinding(f) {
      const rid = String((f && (f.rule_id || f.rule_code)) || '').toUpperCase();
      if (rid === 'PHY_TEMP' && f.unit === 'K') return RULE_METRIC_MAP.GATE_MAX_TEMP_RISE_C;
      const canonical = AppStore.getRuleSpec(rid)?.code || rid;
      if (RULE_METRIC_MAP[canonical]) return RULE_METRIC_MAP[canonical];
      if (RULE_METRIC_MAP[rid]) return RULE_METRIC_MAP[rid];
      if (f && f.unit) {
        const u = String(f.unit);
        return { key: null, label: '实测值', unit: u, digits: u === '个' ? 0 : 2, kind: 'absolute' };
      }
      const msg = String((f && f.message) || '');
      if (/\bmV\b/.test(msg)) return { key: 'worst_ir_drop_mv', label: '实测值', unit: 'mV', digits: 2, kind: 'absolute' };
      if (/°C/.test(msg)) return { key: 'worst_peak_temp_c', label: '实测温度 Tmax', unit: '°C', digits: 1, kind: 'absolute' };
      if (/\bK\b/.test(msg)) return { key: 'worst_temp_rise_c', label: '实测温升 ΔT', unit: 'K', digits: 2, kind: 'delta' };
      if (/\bmm\b/.test(msg)) return { key: null, label: '实测值', unit: 'mm', digits: 3, kind: 'absolute' };
      return { key: null, label: '实测值', unit: '', digits: 2, kind: 'absolute' };
    }

    function formatMs(ms) {
      const n = edsNum(ms);
      if (n == null) return '—';
      if (n >= 1000) return (n / 1000).toFixed(2) + ' s';
      return Math.round(n) + ' ms';
    }

    async function exportSignoffReport() {
      if (!await confirmSignoffExport()) return;
      const rep = state.vcs.ciReport;
      if (!rep) {
        showBanner('尚无可导出的签核报告，请先运行签核。', 'warn');
        return;
      }
      const em = state.vcs.ciEmitters || {};
      const boardBase = vcsNormalizeBase(rep.board || state.vcs.boardPath || 'board').replace(/\.[^.]+$/, '') || 'board';
      const target = rep.target || state.vcs.ciTarget || 'signoff';
      if (em.pr_comment_md) {
        downloadTextBlob(em.pr_comment_md, 'eprjphys-signoff-' + boardBase + '-' + target + '.md', 'text/markdown;charset=utf-8');
        showBanner('已导出签核报告（Markdown 汇总）。', 'ok');
      } else {
        downloadTextBlob(JSON.stringify(rep, null, 2), 'eprjphys-signoff-' + boardBase + '-' + target + '.json', 'application/json;charset=utf-8');
        showBanner('已导出签核报告（JSON）。', 'ok');
      }
    }

    function focusFirstBlocker(panel) {
      const rep = state.vcs.ciReport;
      const groups = collectFindings(rep);
      const first = groups.blockers[0] || groups.all[0];
      if (!first) return;
      ui.stageFilter = null;
      AppStore.select({
        ws: 'signoff',
        kind: 'finding',
        id: first._fid,
        item: first,
        label: findingRuleName(first),
      });
      Router.refreshActive();
      const targetPanel = panel || $('wsPanelSignoff');
      if (targetPanel) {
        const el = targetPanel.querySelector('.so-finding-row[data-fid="' + first._fid + '"]');
        if (el && typeof el.scrollIntoView === 'function') {
          el.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
      }
    }

    function sanitizeSignoffCopy(text) {
      return String(text || '')
        .replace(/\btapeout-signoff\b/gi, '投板终审') // eds-allow: term
        .replace(/\bphysics-full\b/gi, '物理检查') // eds-allow: term
        .replace(/\bpr-fast\b/gi, '快速检查') // eds-allow: term
        .replace(/约束即代码/g, '项目规则校验') // eds-allow: copy
        .replace(/台账/g, '记录') // eds-allow: copy
        .replace(/门禁/g, '规则检查') // eds-allow: copy
        .replace(/高危/g, '高风险'); // eds-allow: copy
    }

    function renderVerdictBanner(report, signoff, groups) {
      const lvl = signoff.level;
      let detailLine = '';
      if (lvl === 'full') {
        detailLine = signoff.stagesExecuted + '/' + signoff.stagesTotal + ' 阶段全部执行并通过，满足流片签核要求。';
      } else if (lvl === 'conditional') {
        const skippedNames = signoff.optionalSkipped.map(stageDisplayName).join('、') || '可选阶段';
        detailLine = signoff.stagesExecuted + '/' + signoff.stagesTotal + ' 阶段已执行 · ' + skippedNames + ' 未执行（可选）';
      } else if (lvl === 'waived') {
        detailLine = '借助 ' + signoff.waivedCount + ' 项有效豁免通过签核（到期前需复核）。';
      } else if (lvl === 'warn') {
        detailLine = '存在 ' + groups.nonBlockers.length + ' 项警告发现 · 警告不阻断（闸门：仅 error 阻断）';
      } else if (lvl === 'fail') {
        if (signoff.requiredSkipped.length > 0 && groups.blockers.length === 0) {
          detailLine = '必选阶段未执行：' + signoff.requiredSkipped.map(stageDisplayName).join('、');
        } else {
          detailLine = '发现 ' + groups.blockers.length + ' 项阻断违例，必须修复后才能通过 ' + checkTargetLabel(report.target || state.vcs.ciTarget) + '。';
        }
      } else {
        detailLine = report.source_integrity_verified === false
          ? '源文件完整性校验失败，签核已中断。'
          : '签核流水线执行异常，请展开技术详情排查。';
      }
      detailLine = sanitizeSignoffCopy(detailLine);

      const waiverRows = [];
      if (lvl === 'waived' || groups.waived.length > 0) {
        for (const wf of groups.waived) {
          const wb = wf.waived_by || {};
          waiverRows.push(
            '<div class="so-waiver-item">' +
              '<span class="badge waived">⚑ ' + escapeHtml(findingRuleName(wf.rule_id ? wf : wb)) + '</span>' +
              '<span>' + escapeHtml(wb.reason || wf.message || '已登记豁免') + '</span>' +
              (wb.approved_by ? '<span class="so-verdict-chip">审批：' + escapeHtml(EDS.formatOwnerShort(wb.approved_by)) + '</span>' : '') +
              '<span class="so-waiver-exp">到期：' + escapeHtml(wb.expires_on || '未设定') + '</span>' +
            '</div>'
          );
        }
      }

      const s0Stage = (Array.isArray(report.stages) ? report.stages : []).find((s) => {
        const sid = String((s && (s.id || s.stage_id || s.name)) || '').toLowerCase();
        return sid === 's0:integrity' || sid === 'integrity' || sid.startsWith('s0:');
      });
      const s0Status = s0Stage ? String(s0Stage.status || '').toLowerCase() : '';
      const s0Failed = s0Status === 'fail' || s0Status === 'error'
        || groups.blockers.some((f) => String((f && f.stage) || '').toLowerCase().includes('integrity'));

      const integrityChip = report.source_integrity_verified === false
        ? '<span class="so-verdict-chip is-fail">完整性校验异常</span>'
        : (s0Failed
            ? '<span class="so-verdict-chip is-fail">完整性校验未通过</span>'
            : (report.source_integrity_verified === true
                ? '<span class="so-verdict-chip is-ok">完整性校验通过</span>'
                : ''));

      const blockerChip = groups.blockers.length > 0
        ? '<span class="so-verdict-chip is-fail">' + groups.blockers.length + ' 项阻断</span>'
        : '<span class="so-verdict-chip">0 项阻断</span>';

      const nonBlockerChip = groups.nonBlockers.length > 0
        ? '<span class="so-verdict-chip is-warn">' + groups.nonBlockers.length + ' 项非阻断</span>'
        : '';

      return '<section class="so-verdict-banner lvl-' + escapeHtml(lvl) + '" aria-live="polite">' +
        '<div class="so-verdict-main">' +
          '<div class="so-verdict-top">' +
            EDS.VerdictBadge(lvl, { size: 'display' }) +
            '<span class="so-verdict-detail">' + escapeHtml(detailLine) + '</span>' +
          '</div>' +
          '<div class="so-verdict-meta">' +
            '<span class="so-verdict-chip mono">方案：' + escapeHtml(checkTargetLabel(report.target || state.vcs.ciTarget)) + '</span>' +
            blockerChip +
            nonBlockerChip +
            integrityChip +
          '</div>' +
          (waiverRows.length > 0 ? '<div class="so-waiver-list">' + waiverRows.join('') + '</div>' : '') +
        '</div>' +
      '</section>';
    }

    function stageIsReady(st) {
      return st && st.status !== 'running' && st.status !== 'pending';
    }

    function renderStagePipeline(stages, sel) {
      const selStageId = sel && sel.kind === 'stage' ? sel.id : null;
      const executedCount = stages.filter((s) =>
        stageIsReady(s) && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      ).length;

      const cardsHtml = stages.map((st) => {
        const sid = String(st.id || st.stage_id || st.name || '');
        const executed = st.executed !== undefined ? Boolean(st.executed) : String(st.status || '').toLowerCase() !== 'skipped';
        const rawStatus = String(st.status || (executed ? 'pass' : 'skipped')).toLowerCase();
        const fCnt = st.finding_count != null ? st.finding_count : (st.findings_count != null ? st.findings_count : 0);
        const cardData = {
          id: stageShortCode(sid),
          stage_id: sid,
          label_zh: stageCardName(st),
          required: st.required !== undefined ? Boolean(st.required) : true,
          executed,
          status: rawStatus,
          duration_ms: st.duration_ms,
          findings_count: fCnt,
        };
        // StageCard interprets executed=false as skipped. Pending/running
        // stages have no verdict yet and are deliberately not interactive.
        if (!stageIsReady(st)) {
          const running = rawStatus === 'running';
          return '<div class="eds-stage-card ' + (running ? 'is-running' : 'is-pending') + '" data-stage-id="' + escapeHtml(sid) + '" aria-disabled="true">' +
            '<div class="eds-stage-top">' +
              '<span class="eds-stage-id">' + escapeHtml(cardData.id) + '</span>' +
              '<span class="eds-stage-req' + (cardData.required ? ' is-required' : '') + '">' + (cardData.required ? '必选' : '可选') + '</span>' +
            '</div>' +
            '<div class="eds-stage-name">' + escapeHtml(cardData.label_zh) + '</div>' +
            '<div class="eds-stage-meta">' +
              (running ? '<span class="so-progress-dot" aria-hidden="true"></span>运行中' : '待执行') +
            '</div>' +
          '</div>';
        }
        let cardHtml = EDS.StageCard(cardData, { selected: selStageId === sid });
        const statusCls = !executed ? ' is-skipped' : (rawStatus === 'fail' || rawStatus === 'error' ? ' is-fail' : (rawStatus === 'warn' ? ' is-warn' : ''));
        if (statusCls) {
          cardHtml = cardHtml.replace('class="eds-stage-card', 'class="eds-stage-card' + statusCls);
        }
        // Keep short code in the top-left label while preserving full stage id on data-stage-id
        cardHtml = cardHtml.replace(
          '<span class="eds-stage-id">' + escapeHtml(sid) + '</span>',
          '<span class="eds-stage-id">' + escapeHtml(stageShortCode(sid)) + '</span>'
        );
        return cardHtml;
      }).join('');

      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">流水线阶段</h3>' +
          '<span class="so-section-sub">已执行 ' + executedCount + ' / ' + stages.length + ' · 点击阶段卡查看指标与发现</span>' +
        '</div>' +
        '<div class="so-stage-grid">' + cardsHtml + '</div>' +
      '</section>';
    }

    function renderReportMetricsStrip(report, ctx) {
      const m = report && report.metrics && typeof report.metrics === 'object' ? report.metrics : null;
      if (!m) return '';
      const prov = buildCiProvenance(report, ctx);
      const atoms = integrityMetrics(m, prov, false);
      if (edsNum(m.worst_ir_drop_mv) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'worst_ir_drop_mv',
          value: m.worst_ir_drop_mv,
          provenance: prov,
          compact: false,
        }));
      }
      if (edsNum(m.worst_temp_rise_c) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'worst_temp_rise_c',
          label: '最大温升 ΔT',
          unit: 'K',
          kind: 'delta',
          value: m.worst_temp_rise_c,
          provenance: prov,
          compact: false,
        }));
      }
      if (edsNum(m.impedance_violations) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'impedance_violations',
          label: '阻抗违例',
          unit: '项',
          value: m.impedance_violations,
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.constraint_violations) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'constraint_violations',
          value: m.constraint_violations,
          severity: Number(m.constraint_violations) > 0 ? 'fail' : 'pass',
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.critical_ecn) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'critical_ecn',
          value: m.critical_ecn,
          severity: Number(m.critical_ecn) > 0 ? 'fail' : 'pass',
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.components) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'components',
          value: m.components,
          provenance: prov,
          compact: true,
        }));
      }
      if (atoms.length === 0) return '';
      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">签核关键指标</h3>' +
          '<span class="so-section-sub">全板汇总 · 来源与工况随指标绑定</span>' +
        '</div>' +
        '<div class="so-kpi-grid">' + atoms.join('') + '</div>' +
      '</section>';
    }

    function renderFindingRow(f, targetName, isSelected) {
      const blocking = isFindingBlocking(f);
      const rowCls = f._waived ? 'is-waived' : (blocking ? 'is-blocker' : 'is-warn');
      const badgeLvl = f._waived ? 'waived' : (blocking ? 'fail' : 'warn');
      const badgeLabel = f._waived ? '已豁免' : (blocking ? '阻断' : '警告');
      const reasonText = describeBlockingReason(f, targetName);
      const coord = (edsNum(f.x_mm) != null && edsNum(f.y_mm) != null)
        ? '(' + Number(f.x_mm).toFixed(1) + ', ' + Number(f.y_mm).toFixed(1) + ') mm'
        : '';
      const ruleName = findingRuleName(f);
      const rawHeadline = String(f.headline || '').trim();
      const headline = rawHeadline === PLACEHOLDER_RULE_NAME ? '' : rawHeadline;
      const stripRulePrefix = (txt) => {
        if (!txt || !ruleName) return txt;
        for (const sep of ['：', ':']) {
          const pfx = ruleName + sep;
          if (txt.startsWith(pfx)) return txt.slice(pfx.length).trim();
        }
        return txt;
      };
      const cleanHeadline = stripRulePrefix(headline);
      const measuredText = String(f.measured_text || '').trim();
      const parsedMsg = parseFindingMessageAndLocation(f);
      let msgSummary = '';
      if (cleanHeadline && cleanHeadline !== ruleName && measuredText) {
        msgSummary = cleanHeadline.includes(measuredText) ? cleanHeadline : (cleanHeadline + ' · ' + measuredText);
      } else if (f.subject_zh && measuredText && (!cleanHeadline || cleanHeadline === ruleName)) {
        const subjPart = f.target_zh ? (f.subject_zh + ' 侵入 ' + f.target_zh) : String(f.subject_zh);
        msgSummary = subjPart + ' · ' + measuredText;
      } else {
        msgSummary = cleanHeadline || measuredText || parsedMsg.summary || String(f.message || '').trim() || ruleName;
      }
      const nearbyRefs = Array.isArray(f.nearby_refdes) ? f.nearby_refdes.filter(Boolean) : [];
      const nearbyText = nearbyRefs.length > 0 && (!f.target_zh || !nearbyRefs.every((r) => String(f.target_zh).includes(String(r))))
        ? ('附近器件 ' + nearbyRefs.join('/'))
        : '';
      const metaParts = [
        f.stage ? stageDisplayName(f.stage) : '',
        parsedMsg.fileLoc || '',
        f.subject_zh || '',
        f.target_zh || '',
        nearbyText,
        (f.net && (!f.subject_zh || !String(f.subject_zh).includes(String(f.net)))) ? f.net : '',
        (f.refdes && (!f.subject_zh || !String(f.subject_zh).includes(String(f.refdes)))) ? f.refdes : '',
        f.layer ? formatLayerDisplay(f.layer) : '',
        coord,
      ].filter(Boolean).join(' · ');
      const link = getFindingDeepLink(f);

      return '<div class="so-finding-row ' + rowCls + (isSelected ? ' selected' : '') + '" data-fid="' + escapeHtml(f._fid) + '" tabindex="0" role="button">' +
        '<div class="so-finding-head">' +
          '<div class="so-finding-title">' +
            EDS.VerdictBadge(badgeLvl, { label: badgeLabel }) +
            '<span class="so-finding-rule">' + escapeHtml(ruleName) + '</span>' +
            (f.is_default_rule ? '<span class="so-verdict-chip">默认基础规则</span>' : '') +
            '<span class="so-finding-reason' + (blocking ? ' is-blocking' : '') + '" title="' + escapeHtml(reasonText) + '">' + escapeHtml(reasonText) + '</span>' +
          '</div>' +
          '<span class="so-finding-links">' +
            (canCrossProbeFinding(f)
              ? '<button type="button" class="btn btn-xs so-locate-btn" data-fid="' + escapeHtml(f._fid) + '">画布定位</button>'
              : '') +
            '<button type="button" class="btn btn-xs so-jump-btn" data-fid="' + escapeHtml(f._fid) + '">' + escapeHtml(link.label) + '</button>' +
          '</span>' +
        '</div>' +
        '<div class="so-finding-msg">' + escapeHtml(msgSummary) + '</div>' +
        (metaParts ? '<div class="so-finding-foot"><span class="so-finding-meta">' + escapeHtml(metaParts) + '</span></div>' : '') +
      '</div>';
    }

    function renderFindingsSection(report, groups, sel) {
      const stages = Array.isArray(report.stages) ? report.stages : [];
      const targetName = report.target || state.vcs.ciTarget || 'pr-fast';
      const selFid = sel && sel.kind === 'finding' ? sel.id : null;

      const filterFn = (f) => !ui.stageFilter || String(f.stage || '') === ui.stageFilter;
      const blockers = groups.blockers.filter(filterFn);
      const nonBlockers = groups.nonBlockers.filter(filterFn);
      const totalFiltered = blockers.length + nonBlockers.length;

      const filterBar = '<div class="so-findings-controls">' +
        '<button type="button" class="so-filter-pill' + (!ui.stageFilter ? ' active' : '') + '" data-stage-filter="">全部阶段（' + groups.all.length + '）</button>' +
        stages.map((st) => {
          const sid = String(st.id || st.name || '');
          const cnt = groups.all.filter((f) => String(f.stage || '') === sid).length;
          if (cnt === 0 && ui.stageFilter !== sid) return '';
          return '<button type="button" class="so-filter-pill' + (ui.stageFilter === sid ? ' active' : '') + '" data-stage-filter="' + escapeHtml(sid) + '">' +
            escapeHtml(stageShortCode(sid)) + '（' + cnt + '）</button>';
        }).join('') +
      '</div>';

      let bodyHtml = '';
      if (report._live && groups.all.length === 0) {
        bodyHtml = '<div class="so-section-sub">暂未收到发现项，其他检查仍在进行。</div>';
      } else if (groups.all.length === 0) {
        bodyHtml = '<div class="so-pass-notice">' +
          '<span>✓ 所有已执行签核阶段均未发现违规项。</span>' +
          '<span class="mono">0 阻断 · 0 警告</span>' +
        '</div>';
      } else if (totalFiltered === 0) {
        bodyHtml = EDS.EmptyState({
          title: '当前阶段筛选无发现',
          description: stageDisplayName(ui.stageFilter) + ' 未报告违规或警告项。',
          actionHtml: '<button type="button" class="btn btn-xs" id="btnSoClearFilter">显示全部发现</button>',
        });
      } else {
        if (blockers.length > 0) {
          bodyHtml += '<div class="so-finding-group">' +
            '<div class="so-group-label is-blocking">' +
              '<span>阻断项（必须修复）</span>' +
              '<span class="mono">' + blockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list">' +
              blockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
        if (nonBlockers.length > 0) {
          bodyHtml += '<div class="so-finding-group">' +
            '<div class="so-group-label is-nonblocking">' +
              '<span>非阻断发现与豁免项</span>' +
              '<span class="mono">' + nonBlockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list">' +
              nonBlockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
      }

      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">发现与阻断项清单</h3>' +
          filterBar +
        '</div>' +
        bodyHtml +
      '</section>';
    }

    function formatWorkflowTemplateMeta(wfPath, allPaths) {
      const raw = String(wfPath || '').replace(/\\/g, '/');
      const fileName = raw.split('/').pop() || 'eprjphys-ci.yml';
      const low = raw.toLowerCase();
      let platform = '';
      if (low.startsWith('.github/') || low.includes('/.github/') || low.includes('github')) {
        platform = 'GitHub Actions';
      } else if (low.startsWith('.gitea/') || low.includes('/.gitea/') || low.includes('gitea')) {
        platform = 'Gitea Actions';
      } else if (low.includes('gitlab')) {
        platform = 'GitLab CI';
      }
      if (platform) {
        return {
          label: '下载 ' + platform + ' (' + fileName + ')',
          title: '下载 ' + platform + ' 流水线配置：' + raw,
          ariaLabel: '下载 ' + platform + ' 配置模板（' + raw + '）',
        };
      }
      const dupCount = (allPaths || []).filter((p) => String(p || '').replace(/\\/g, '/').split('/').pop() === fileName).length;
      const display = dupCount > 1 ? raw : fileName;
      return {
        label: '下载 ' + display,
        title: '下载 CI 流水线配置：' + raw,
        ariaLabel: '下载 CI 配置模板（' + raw + '）',
      };
    }

    function renderTemplatesDrawer() {
      const tpl = state.vcs.ciTemplates;
      if (!state.vcs.ciTplOpen || !tpl) return '';
      const wfPaths = Object.keys(tpl.workflows || {});
      return '<section class="so-tpl-card">' +
        '<div class="so-tpl-head">' +
          '<h3 class="so-section-title">CI 流水线配置模板</h3>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnSoCloseTpl">收起</button>' +
        '</div>' +
        '<div class="so-tpl-actions">' +
          '<button type="button" class="btn btn-xs" id="btnSoCopyManifest">复制项目配置</button>' +
          '<button type="button" class="btn btn-xs" id="btnSoDlManifest">下载项目配置</button>' +
          wfPaths.map((wf) => {
            const meta = formatWorkflowTemplateMeta(wf, wfPaths);
            return '<button type="button" class="btn btn-xs so-dl-wf" data-wf="' + escapeHtml(wf) + '" title="' + escapeHtml(meta.title) + '" aria-label="' + escapeHtml(meta.ariaLabel) + '">' + escapeHtml(meta.label) + '</button>';
          }).join('') +
        '</div>' +
        '<pre class="so-tpl-pre">' + escapeHtml((tpl.manifest_yaml || '').slice(0, 3000)) + '</pre>' +
      '</section>';
    }

    const PROGRESS_STAGES = [
      { id: 'S6:netcheck', name: 'netcheck', status: 'pending' },
      { id: 'S0:integrity', name: 'integrity', status: 'pending' },
      { id: 'S1:bom_netlist', name: 'bom_netlist', status: 'pending' },
      { id: 'S2:semantic_diff', name: 'semantic_diff', status: 'pending' },
      { id: 'S3:physics', name: 'physics', status: 'pending' },
      { id: 'S4:constraints', name: 'constraints', status: 'pending' },
      { id: 'S5:native_drc', name: 'native_drc', status: 'pending' },
    ];

    function formatCiClock(prog) {
      const elapsed = Math.floor(Math.max(0, Number(prog.elapsed_ms) || 0) / 1000);
      const eta = Number.isFinite(prog.eta_ms) ? Math.ceil(prog.eta_ms / 1000) : null;
      const remaining = (eta == null || eta === 0) && !(prog.percent >= 99)
        ? '正在估算剩余时间…'
        : (eta > 0 ? '预计剩余 ~' + eta + 's' : '即将完成…');
      return '已耗时 ' + elapsed + 's · ' + remaining;
    }

    function renderLiveProgressBanner() {
      const prog = (state.vcs && state.vcs.ciProgress && typeof state.vcs.ciProgress === 'object')
        ? state.vcs.ciProgress
        : {};
      const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
      const pendingStages = selectedCheckStages().map(name =>
        PROGRESS_STAGES.find(stage => stage.name === name)).filter(Boolean);
      const total = Number(prog.total_stages) || pendingStages.length;
      const done = Math.min(total, Math.max(0, Number(prog.completed_stages) || 0));
      const curStageId = prog.current_stage_id || prog.current_stage || '';
      const curLabel = curStageId ? stageDisplayName(curStageId) : '准备中';
      const rawStages = Array.isArray(prog.stages) && prog.stages.length > 0
        ? prog.stages
        : pendingStages;

      const liveCards = Array.isArray(prog.partial_stages) && prog.partial_stages.length;
      const detail = sanitizeSignoffCopy(prog.current_detail_zh);
      const stepsHtml = liveCards ? '' : rawStages.map((st) => {
        const sid = String((st && (st.id || st.stage_id || st.name)) || '');
        const status = String((st && st.status) || 'pending').toLowerCase();
        const cls = status === 'running' ? 'is-running'
          : (status === 'pass' ? 'is-pass'
          : (status === 'warn' ? 'is-warn'
          : (status === 'fail' || status === 'error' ? 'is-fail'
          : (status === 'skipped' ? 'is-skipped' : 'is-pending'))));
        const icon = status === 'running' ? '◉'
          : (status === 'pass' ? '✓'
          : (status === 'warn' ? '!'
          : (status === 'fail' || status === 'error' ? '✕'
          : (status === 'skipped' ? '⊘' : '○'))));
        return '<span class="so-progress-step ' + cls + '" title="' + escapeHtml(stageDisplayName(sid) + ' · ' + status) + '">' +
          '<span aria-hidden="true">' + icon + '</span>' +
          '<span>' + escapeHtml(stageDisplayName(sid)) + '</span>' +
        '</span>';
      }).join('');

      return '<section class="so-progress-card" id="soLiveProgress" aria-live="polite">' +
        '<div class="so-progress-head">' +
          '<div class="so-progress-title">' +
            '<span class="so-progress-dot" aria-hidden="true"></span>' +
            '<span>正在执行签核（' + escapeHtml(checkTargetLabel(state.vcs.ciTarget)) + '）· 当前阶段：' + escapeHtml(curLabel) + '</span>' +
          '</div>' +
          '<span class="so-progress-pct mono">' + done + '/' + total + ' · ' + pct + '%</span>' +
        '</div>' +
        '<div class="so-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '">' +
          '<div class="so-progress-fill" style="width:' + Math.max(pct, 4) + '%"></div>' +
        '</div>' +
        '<div class="so-progress-meta">' +
          '<span>' + escapeHtml(detail) + '</span>' +
          '<span class="mono" id="soProgressClock">' + formatCiClock(prog) + '</span>' +
        '</div>' +
        (stepsHtml ? '<div class="so-progress-stages">' + stepsHtml + '</div>' : '') +
      '</section>';
    }

    const PIPELINE_FLOW_STEPS = [
      { code: 'S0', name: '文件完整性', desc: '校验工程与板卡数据完整可读', optional: false },
      { code: 'S1', name: '物料审核', desc: '检查 BOM、ERC、网络一致性', optional: false },
      { code: 'S2', name: '版图变更对比', desc: '与基线版本比对新增/删除/改动', optional: false },
      { code: 'S3', name: '物理求解', desc: '压降、温升、回流与阻抗阈值核验', optional: false },
      { code: 'S4', name: '项目规则校验', desc: '检查板框、线宽、禁布区、焊盘、BOM', optional: false },
      { code: 'S6', name: '网络一致性', desc: '逐引脚核对原理图到 PCB 的网络连接', optional: false },
      { code: 'S5', name: '原生 DRC', desc: '汇总设计规则违例并输出签核结论', optional: true },
    ];

    function renderPipelineGuideCard(collapsible) {
      const arrowSvg = '<span class="so-flow-arrow" aria-hidden="true">' +
        '<svg viewBox="0 0 16 16"><path d="M3 8h10M9.5 4.5L13 8l-3.5 3.5"/></svg>' +
        '</span>';
      const required = state.vcs.manifestGates?.required_stages;
      const steps = selectedCheckStages().map(name => {
        const code = PROGRESS_STAGES.find(st => st.name === name)?.id.split(':')[0];
        const step = PIPELINE_FLOW_STEPS.find(item => item.code === code);
        if (!step || !Array.isArray(required)) return step;
        return { ...step, optional: !required.some(id => [name, code, code + ':' + name].includes(id)) };
      }).filter(Boolean);
      const nodesHtml = steps.map((step, idx) =>
        '<div class="so-flow-node' + (step.optional ? ' is-optional' : '') + '">' +
          '<div class="so-flow-node-top">' +
            '<span class="so-flow-code">' + escapeHtml(step.code) + '</span>' +
            '<span class="so-flow-opt">' + (step.optional ? '可选' : '必选') + '</span>' +
          '</div>' +
          '<div class="so-flow-name">' + escapeHtml(step.name) + '</div>' +
          '<div class="so-flow-desc">' + escapeHtml(step.desc) + '</div>' +
        '</div>' +
        (idx < steps.length - 1 ? arrowSvg : '')
      ).join('');

      const cardHtml = '<div class="so-guide-card">' +
        '<div class="so-guide-head">' +
          '<h3 class="so-guide-title">本次检查 · ' + escapeHtml(checkTargetLabel(state.vcs.ciTarget)) + '</h3>' +
        '</div>' +
        '<p class="so-guide-desc">运行所选检查，查看阻断问题。版本管理可用检查结果判断是否允许合并。</p>' +
        '<div class="so-flow-track" role="list" aria-label="所选检查流程">' +
          nodesHtml +
        '</div>' +
      '</div>';

      if (collapsible) {
        return '<details class="so-guide-details">' +
          '<summary>流水线说明</summary>' +
          cardHtml +
        '</details>';
      }
      return cardHtml;
    }

    function renderLoadingState() {
      return '<div class="so-root">' + renderLiveProgressBanner() + '</div>';
    }

    function renderStageInspector(stage, report, ctx) {
      const sid = String(stage.id || stage.name || '');
      const executed = stage.executed !== undefined ? Boolean(stage.executed) : String(stage.status || '').toLowerCase() !== 'skipped';
      const required = stage.required !== undefined ? Boolean(stage.required) : true;
      const rawStatus = String(stage.status || (executed ? 'pass' : 'skipped')).toLowerCase();
      const verdictLvl = !executed ? 'skipped' : (rawStatus === 'pass' ? 'pass' : rawStatus);
      const prov = buildCiProvenance(report, ctx);
      const groups = collectFindings(report);
      const stageFindings = groups.all.filter((f) => String(f.stage || '') === sid);
      const stageMetrics = stage.metrics && typeof stage.metrics === 'object' ? stage.metrics : {};
      const isConstraintsStage = sid.includes('constraints');
      let defaultRulesActive = false;
      if (isConstraintsStage) {
        if (stageMetrics.default_base_rules_active !== undefined) {
          defaultRulesActive = Boolean(stageMetrics.default_base_rules_active);
        } else if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.getManifest === 'function') {
          const mf = ManifestRulesEditor.getManifest();
          const koOn = !mf || !mf.constraints || mf.constraints.forbidden_keepout_overlap !== false;
          const pcOn = !mf || !mf.gates || mf.gates.enable_padcheck !== false;
          defaultRulesActive = koOn || pcOn;
        } else {
          defaultRulesActive = executed;
        }
      }

      const rawNote = String(stage.note || '').trim();
      let humanNote = rawNote;
      if (!executed && rawNote.toLowerCase().includes('integrity parse failed')) {
        humanNote = '因板文件完整性解析未通过，本阶段已跳过。';
      } else if (!executed && sid.includes('native_drc') && !/[\u4e00-\u9fff]/.test(rawNote)) {
        humanNote = required
          ? '本次签核要求执行原生 DRC，当前未执行，无法通过签核。'
          : '本次未执行原生 DRC（可选阶段）。';
      } else if (rawNote && !/[\u4e00-\u9fff]/.test(rawNote)) {
        humanNote = '';
      }

      const headHtml =
        '<div class="so-verdict-top">' +
          EDS.VerdictBadge(verdictLvl, { label: !executed ? '未执行' : undefined }) +
          '<span class="eds-stage-req' + (required ? ' is-required' : '') + '">' + (required ? '必选阶段' : '可选阶段') + '</span>' +
          (isConstraintsStage && defaultRulesActive ? '<span class="so-verdict-chip">默认基础规则已启用</span>' : '') +
        '</div>' +
        '<dl class="eds-ins-kv">' +
          '<dt>阶段</dt><dd>' + escapeHtml(stageDisplayName(stage)) + '</dd>' +
          '<dt>执行耗时</dt><dd class="mono">' + escapeHtml(formatMs(stage.duration_ms)) + '</dd>' +
          '<dt>发现数</dt><dd class="mono">' + stageFindings.length + ' 项</dd>' +
          (isConstraintsStage
            ? ('<dt>默认基础规则</dt><dd>' +
                (defaultRulesActive
                  ? '已启用（禁止侵入禁布区 + 焊盘与阻焊多边形检查；未自定义配置时仍自动保护）'
                  : '已关闭（仅执行显式配置的几何与 BOM 规则）') +
              '</dd>')
            : '') +
          (humanNote ? '<dt>说明</dt><dd>' + escapeHtml(humanNote) + '</dd>' : '') +
        '</dl>';

      const metricAtoms = [];
      const techEntries = [
        { label: 'stage_id', value: sid },
        { label: 'required', value: String(required) },
        { label: 'executed', value: String(executed) },
        { label: 'status', value: rawStatus },
      ];
      if (rawNote && rawNote !== humanNote) {
        techEntries.push({ label: 'raw_note', value: rawNote });
      }
      const stageMetricLabels = {
        low_ecn: '低风险变更',
        medium_ecn: '中风险变更',
        high_ecn: '高风险变更',
        high_risk_changes: '高风险变更',
        critical_ecn: '高风险变更',
        layout_checks_count: '版图检查项数',
        layout_findings_count: '版图发现数',
        layout_skipped_count: '版图跳过项数',
        layout_unwaived_count: '未豁免发现数',
        constraint_violations: '项目规则违例',
        padcheck_errors: '焊盘检查错误',
        padcheck_warnings: '焊盘检查警告',
        dfm_score: '制造预检得分',
        dfm_errors: '制造预检错误',
        dfm_warnings: '制造预检警告',
        assertions_checked: '已检设计断言',
        assertions_skipped: '跳过设计断言',
        assertions_errors: '设计断言错误',
        drc_errors: '原生 DRC 错误',
        drc_warnings: '原生 DRC 警告',
        collision_3d_errors: '3D 干涉错误',
        collision_3d_warnings: '3D 干涉警告',
        collision_3d_coverage_ratio: '3D 模型覆盖率',
        parse_warnings_count: '解析告警数',
        rails_scanned: '扫描电源轨数',
        impedance_violations: '阻抗违例数',
        return_path_delta: '跨分割增量',
        traces: '走线段数',
        vias: '过孔数',
        pads: '焊盘数',
      };
      const seenMetricKeys = new Set();
      for (const key of Object.keys(stageMetrics)) {
        const val = stageMetrics[key];
        if (key.includes('sha') || key.includes('hash') || typeof val === 'boolean') {
          techEntries.push({ label: key, value: String(val != null ? val : '') });
          continue;
        }
        const num = edsNum(val);
        if (num == null) {
          if (val != null && val !== '') techEntries.push({ label: key, value: String(val) });
          continue;
        }
        // Deduplicate high_risk_changes when high_ecn is already rendered in the same stage
        if (key === 'high_risk_changes' && stageMetrics.high_ecn != null) continue;
        const spec = AppStore.getMetricSpec(key);
        if (!stageMetricLabels[key] && !spec && /^[a-z0-9_]+$/i.test(key)) {
          techEntries.push({ label: key, value: String(val) });
          continue;
        }
        const rawLabel = stageMetricLabels[key] || (spec ? spec.label_zh : key);
        const displayLabel = sanitizeSignoffCopy(rawLabel);
        if (seenMetricKeys.has(displayLabel)) continue;
        seenMetricKeys.add(displayLabel);
        metricAtoms.push(EDS.MetricAtom({
          metricKey: spec ? spec.key : undefined,
          label: displayLabel,
          unit: spec ? spec.unit : '',
          digits: spec && spec.digits != null ? spec.digits : (Number.isInteger(num) ? 0 : 2),
          kind: spec ? spec.kind : 'absolute',
          value: num,
          provenance: prov,
          compact: true,
        }));
      }

      if (report && report.source_sha256) {
        techEntries.push({ label: 'source_digest', value: report.source_sha256 });
      }
      if (report && report.conditions_hash) {
        techEntries.push({ label: 'conditions_hash', value: report.conditions_hash });
      }

      const actionsHtml = EDS.InspectorSection('阶段操作',
        '<div class="eds-ins-actions">' +
          '<button type="button" class="btn btn-xs" id="btnInsSoFilterStage">' +
            (ui.stageFilter === sid ? '显示全部阶段发现' : '仅筛选此阶段发现') +
          '</button>' +
          (sid.includes('constraints')
            ? '<button type="button" class="btn btn-xs btn-primary" id="btnInsSoEditConstraints">编辑项目规则</button>'
            : '') +
          (sid.includes('physics')
            ? '<button type="button" class="btn btn-xs" id="btnInsSoOpenPhysics">前往物理空间</button>'
            : (sid.includes('diff')
                ? '<button type="button" class="btn btn-xs" id="btnInsSoOpenReview">前往审查空间</button>'
                : '')) +
        '</div>'
      );

      const findingRows = stageFindings.slice(0, 5).map((finding) => {
        const rName = findingRuleName(finding);
        const rawH = String(finding.headline || '').trim();
        const detail = (rawH && rawH !== PLACEHOLDER_RULE_NAME && rawH !== rName)
          ? rawH
          : (finding.subject_zh
              ? (rName + '：' + finding.subject_zh + (finding.target_zh ? (' 侵入 ' + finding.target_zh) : ''))
              : (rName + (finding.measured_text ? (' · ' + finding.measured_text) : (parseFindingMessageAndLocation(finding).summary ? (' · ' + parseFindingMessageAndLocation(finding).summary) : ''))));
        const locBtn = canCrossProbeFinding(finding)
          ? ' <button type="button" class="btn btn-xs so-stage-locate-btn" data-stage-locate-fid="' + escapeHtml(finding._fid || '') + '">定位</button>'
          : '';
        return '<li style="display:flex;align-items:flex-start;justify-content:space-between;gap:var(--sp-1);">' +
          '<span>' + escapeHtml(sanitizeSignoffCopy(detail)) + '</span>' +
          locBtn +
        '</li>';
      }).join('');
      const extra = stageFindings.length > 5 ? '<li>其余 ' + (stageFindings.length - 5) + ' 项可通过阶段筛选查看。</li>' : '';
      return EDS.InspectorSection('阶段概要', headHtml) +
        (findingRows ? EDS.InspectorSection('阶段发现', '<ul class="so-ins-findings">' + findingRows + extra + '</ul>') : '') +
        (metricAtoms.length > 0 ? EDS.InspectorSection('阶段指标', metricAtoms.join('')) : '') +
        actionsHtml +
        EDS.TechDetails('技术详情', techEntries);
    }

    function renderFindingInspector(f, report, ctx) {
      const blocking = isFindingBlocking(f);
      const badgeLvl = f._waived ? 'waived' : (blocking ? 'fail' : 'warn');
      const badgeLabel = f._waived ? '已豁免' : (blocking ? '阻断签核' : '非阻断警告');
      const targetName = (report && report.target) || state.vcs.ciTarget || 'pr-fast';
      const reasonText = describeBlockingReason(f, targetName);
      const prov = buildCiProvenance(report, ctx);
      if (f.net) {
        prov.scope = 'net';
        prov.net = f.net;
      }
      const ridStr = String(f.rule_id || '');
      const ridUpper = ridStr.toUpperCase();
      const isS4Finding = String(f.stage || '').includes('constraints')
        || ridUpper.startsWith('CONSTRAINT_')
        || ridUpper.startsWith('PADCHECK_')
        || /^D\d{3}$/.test(ridUpper);
      const ruleSpec = AppStore.getRuleSpec(f.rule_id);
      const fixText = f.fix_hint || (ruleSpec && ruleSpec.fix_hint) || '';
      const whyText = f.why || (ruleSpec && ruleSpec.why) || '';
      const parsedInsMsg = parseFindingMessageAndLocation(f);
      const rawInsHeadline = String(f.headline || '').trim();
      const insHeadline = (rawInsHeadline && rawInsHeadline !== PLACEHOLDER_RULE_NAME)
        ? rawInsHeadline
        : (parsedInsMsg.summary || String(f.message || '').trim() || findingRuleName(f));

      const headHtml =
        '<div class="so-verdict-top">' +
          EDS.VerdictBadge(badgeLvl, { label: badgeLabel }) +
          '<strong class="mono">' + escapeHtml(findingRuleName(f)) + '</strong>' +
          (f.is_default_rule ? '<span class="so-verdict-chip">默认基础规则</span>' : '') +
        '</div>' +
        '<div class="so-ins-reason-box' + (f._waived ? ' is-waived' : (blocking ? ' is-blocking' : '')) + '">' +
          escapeHtml(reasonText) +
        '</div>' +
        '<div style="color:var(--text-primary);font-weight:var(--fw-strong);word-break:break-word;">' + escapeHtml(insHeadline) + '</div>' +
        (f.measured_text ? '<div class="mono" style="font-size:var(--fs-meta);color:var(--text-secondary);margin-top:var(--sp-1);">' + escapeHtml(f.measured_text) + '</div>' : '') +
        (fixText ? '<div class="cell-fix" style="margin-top:var(--sp-1);">' + escapeHtml(fixText) + '</div>' : '') +
        (whyText
          ? '<details' + ((blocking || isS4Finding) ? ' open' : '') + ' style="margin-top:var(--sp-1);"><summary style="cursor:pointer;font-weight:var(--fw-strong);color:var(--text-secondary);">为什么会报此项</summary><div style="margin-top:var(--sp-1);color:var(--text-secondary);line-height:var(--lh-body);">' + escapeHtml(whyText) + '</div></details>'
          : '');

      // Measured vs Limit as MetricAtoms
      const mSpec = inferMetricSpecForFinding(f);
      const hasMeasured = f.measured !== null && f.measured !== undefined && f.measured !== '';
      const hasLimit = f.limit !== null && f.limit !== undefined && f.limit !== '';
      let metricsSection = '';
      if (hasMeasured || hasLimit) {
        const mNum = edsNum(f.measured);
        const lNum = edsNum(f.limit);
        const limitLabel = f.limit_op === 'min'
          ? '要求下限（≥）'
          : (f.limit_op === 'max'
              ? '允许上限（≤）'
              : (f.limit_op === 'zero' ? '允许重叠（= 0）' : '判定线'));
        let measuredDisplay = mNum == null ? String(f.measured != null ? f.measured : '—') : undefined;
        if (ridUpper === 'CONSTRAINT_KEEPOUT_OVERLAP' && mNum != null) {
          if (mNum > 0 && mNum < 0.01) {
            measuredDisplay = '< 0.01';
          } else if (mNum === 0) {
            measuredDisplay = '擦边 < 0.01';
          }
        }
        const measuredAtom = EDS.MetricAtom({
          metricKey: mSpec.key || undefined,
          label: mSpec.label + '（实测）',
          unit: (mNum != null || ridUpper === 'CONSTRAINT_KEEPOUT_OVERLAP') ? mSpec.unit : '',
          digits: mSpec.digits,
          kind: mSpec.kind,
          value: mNum,
          displayValue: measuredDisplay,
          severity: blocking ? 'fail' : (f._waived ? undefined : 'warn'),
          provenance: prov,
          compact: true,
        });
        const limitAtom = EDS.MetricAtom({
          label: limitLabel,
          unit: lNum != null ? mSpec.unit : '',
          digits: mSpec.digits,
          value: lNum,
          displayValue: lNum == null ? String(f.limit != null ? f.limit : '—') : undefined,
          provenance: prov,
          compact: true,
        });
        metricsSection = EDS.InspectorSection('实测值与检查阈值',
          '<div class="so-ins-pair">' + measuredAtom + limitAtom + '</div>'
        );
      }

      const coord = (edsNum(f.x_mm) != null && edsNum(f.y_mm) != null)
        ? '(' + Number(f.x_mm).toFixed(2) + ', ' + Number(f.y_mm).toFixed(2) + ') mm'
        : '—';
      const targetLabel = ridUpper === 'CONSTRAINT_KEEPOUT_OVERLAP' ? '进入的禁止区域' : '受限区域';
      const insNearby = Array.isArray(f.nearby_refdes) ? f.nearby_refdes.filter(Boolean) : [];
      const locHtml = '<dl class="eds-ins-kv">' +
        '<dt>所属阶段</dt><dd>' + escapeHtml(stageDisplayName(f.stage || '')) + '</dd>' +
        (parsedInsMsg.fileLoc ? '<dt>文件位置</dt><dd class="mono">' + escapeHtml(parsedInsMsg.fileLoc) + '</dd>' : '') +
        (f.subject_zh ? '<dt>违规对象</dt><dd>' + escapeHtml(f.subject_zh) + '</dd>' : '') +
        (f.target_zh ? '<dt>' + targetLabel + '</dt><dd>' + escapeHtml(f.target_zh) + '</dd>' : '') +
        (insNearby.length > 0 ? '<dt>附近器件</dt><dd class="mono">' + escapeHtml(insNearby.join('、')) + '</dd>' : '') +
        (f.rule_source_zh ? '<dt>规则来源</dt><dd>' + escapeHtml(f.rule_source_zh) + '</dd>' : '') +
        (f.net ? '<dt>网络</dt><dd class="mono">' + escapeHtml(f.net) + '</dd>' : '') +
        (f.refdes ? '<dt>位号</dt><dd class="mono">' + escapeHtml(f.refdes) + '</dd>' : '') +
        (f.layer ? '<dt>铜层</dt><dd>' + escapeHtml(formatLayerDisplay(f.layer)) + '</dd>' : '') +
        '<dt>坐标</dt><dd class="mono">' + escapeHtml(coord) + '</dd>' +
      '</dl>';

      let waiverHtml = '';
      if (f._waived && f.waived_by) {
        const wb = f.waived_by;
        waiverHtml = EDS.InspectorSection('豁免记录',
          '<dl class="eds-ins-kv">' +
            '<dt>范围</dt><dd class="mono">' + escapeHtml(wb.scope || '*') + '</dd>' +
            '<dt>审批人</dt><dd>' + escapeHtml(EDS.formatOwnerShort(wb.approved_by || '')) + '</dd>' +
            '<dt>到期日</dt><dd class="mono">' + escapeHtml(wb.expires_on || '未设定') + '</dd>' +
            (wb.reason ? '<dt>理由</dt><dd>' + escapeHtml(wb.reason) + '</dd>' : '') +
          '</dl>'
        );
      }

      const link = getFindingDeepLink(f);
      const actionsHtml = EDS.InspectorSection('跨空间定位与豁免',
        '<div class="eds-ins-actions">' +
          (canCrossProbeFinding(f)
            ? '<button type="button" class="btn btn-xs btn-primary" id="btnInsSoLocateEda">画布交叉定位</button>'
            : '') +
          '<button type="button" class="btn btn-xs' + (canCrossProbeFinding(f) ? '' : ' btn-primary') + '" id="btnInsSoJump">' + escapeHtml(link.label) + '</button>' +
          (isS4Finding
            ? '<button type="button" class="btn btn-xs" id="btnInsSoEditRuleFromFinding">修改此项规则…</button>'
            : '') +
          (!f._waived && f.rule_id
            ? '<button type="button" class="btn btn-xs" id="btnInsSoWaiveFinding">豁免此项…</button>'
            : '') +
        '</div>'
      );

      const techHtml = EDS.TechDetails('技术详情', [
        { label: 'rule_id', value: f.rule_id || '' },
        { label: 'stage', value: f.stage || '' },
        { label: '检查原文', value: f.message || '' },
        { label: 'severity', value: f.severity || '' },
        { label: 'blocks_signoff', value: String(blocking) },
        { label: 'blocking_reason', value: f.blocking_reason || '' },
        { label: 'measured_raw', value: f.measured != null ? String(f.measured) : '' },
        { label: 'limit_raw', value: f.limit != null ? String(f.limit) : '' },
        { label: 'limit_op', value: f.limit_op || '' },
        { label: 'unit', value: f.unit || '' },
        { label: 'conditions_hash', value: (report && report.conditions_hash) || '' },
      ]);

      return EDS.InspectorSection('发现概要', headHtml) +
        metricsSection +
        EDS.InspectorSection('定位信息', locHtml) +
        waiverHtml +
        actionsHtml +
        techHtml;
    }

    function renderDefaultSignoffInspector(report, signoff, ctx) {
      if (!report || !signoff) {
        return EDS.EmptyState({
          title: '未运行签核',
          description: '点击工具条右侧「运行签核」执行 多阶段检查；点击任意阶段卡或发现条目在此查看详情。',
        });
      }
      const prov = buildCiProvenance(report, ctx);
      const summaryKv = '<dl class="eds-ins-kv">' +
        '<dt>签核等级</dt><dd>' + EDS.VerdictBadge(signoff.level) + '</dd>' +
        '<dt>检查方案</dt><dd class="mono">' + escapeHtml(checkTargetLabel(report.target || state.vcs.ciTarget)) + '</dd>' +
        '<dt>已执行阶段</dt><dd class="mono">' + signoff.stagesExecuted + ' / ' + signoff.stagesTotal + '</dd>' +
        '<dt>阻断策略</dt><dd class="mono">' + escapeHtml(signoff.blockingPolicy) + '</dd>' +
        '<dt>总耗时</dt><dd class="mono">' + escapeHtml(formatMs(report.duration_ms)) + '</dd>' +
      '</dl>';

      const m = report.metrics || {};
      const atoms = integrityMetrics(m, prov, true);
      if (edsNum(m.worst_ir_drop_mv) != null) {
        atoms.push(EDS.MetricAtom({ metricKey: 'worst_ir_drop_mv', value: m.worst_ir_drop_mv, provenance: prov, compact: true }));
      }
      if (edsNum(m.worst_temp_rise_c) != null) {
        atoms.push(EDS.MetricAtom({ metricKey: 'worst_temp_rise_c', label: '最大温升 ΔT', unit: 'K', kind: 'delta', value: m.worst_temp_rise_c, provenance: prov, compact: true }));
      }

      const techEntries = [
        { label: 'schema_version', value: report.schema_version || '' },
        { label: 'exit_code', value: report.exit_code != null ? String(report.exit_code) : '' },
        { label: 'signoff.level', value: signoff.level },
        { label: 'optional_skipped', value: signoff.optionalSkipped.join(', ') },
        { label: 'required_skipped', value: signoff.requiredSkipped.join(', ') },
        { label: 'source_integrity_verified', value: String(Boolean(report.source_integrity_verified)) },
        { label: 'source_sha256', value: report.source_sha256 || '' }, // eds-allow: term
        { label: 'conditions_hash', value: report.conditions_hash || '' },
      ];

      return EDS.InspectorSection('本次签核概要', summaryKv) +
        (atoms.length > 0 ? EDS.InspectorSection('全板物理摘要', atoms.join('')) : '') +
        EDS.EmptyState({
          title: '选择阶段或发现',
          description: '点击左侧任意阶段卡或发现条目，在此查看实测值与阈值对比及定位操作。',
        }) +
        EDS.TechDetails('技术详情', techEntries);
    }

    function closeMoreMenu(wrapEl) {
      ui.menuOpen = false;
      const wrap = wrapEl || (typeof document !== 'undefined' && typeof document.querySelector === 'function' ? document.querySelector('.so-menu-wrap') : null);
      if (!wrap) return;
      const pop = wrap.querySelector('.so-menu-pop');
      if (pop) pop.classList.remove('open');
      const btn = wrap.querySelector('#btnSoMoreMenu');
      if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    // Close secondary dropdown when clicking outside or pressing Escape
    document.addEventListener('click', (ev) => {
      if (!ui.menuOpen) return;
      const wrap = document.querySelector('.so-menu-wrap');
      if (wrap && !wrap.contains(ev.target)) {
        closeMoreMenu(wrap);
      }
    });
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && ui.menuOpen) {
        closeMoreMenu();
      }
    });

    Bus.on('vcs:ci-tick', (prog) => {
      if (!state.vcs.ciBusy || Router.current() !== 'signoff') return;
      const node = document.getElementById('soProgressClock');
      if (node) node.textContent = formatCiClock(prog);
    });

    Bus.on('vcs:updated', (event) => {
      if (event && event.reason === 'ci-start') {
        ui.stageFilter = null;
        ui.lastReportRef = null;
        if (AppStore.selection && AppStore.selection.ws === 'signoff') AppStore.selection = null;
      }
      if (Router.current() === 'signoff') {
        Router.refreshActive();
      } else {
        Router.updateBadges();
      }
    });

    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('signoff', ['manifest', 'design_rules', 'layout_limits', 'power_intent'], () => {
        Router.updateToolbar();
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        if (hasBoard && state.vcs.ciReport && !state.vcs.ciBusy) {
          vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
        } else if (Router.current() === 'signoff') {
          Router.refreshActive();
        }
      });
    }

    Router.register('signoff', {
      title: '硬件签核',
      getSubtitle(ctx) {
        if (state.vcs.ciBusy) return checkTargetLabel(state.vcs.ciTarget) + ' · 签核中';
        const rep = state.vcs.ciReport;
        if (!rep) {
          return ctx.board.displayName
            ? ('方案 ' + checkTargetLabel(state.vcs.ciTarget) + ' · 待运行签核')
            : '流水线阶段 · 分级签核判定 · 阻断项定位';
        }
        const so = deriveSignoffInfo(rep);
        return checkTargetLabel(rep.target || state.vcs.ciTarget) + ' · ' + so.stagesExecuted + '/' + so.stagesTotal + ' 阶段已执行';
      },
      getPrimaryAction(ctx) {
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        if (state.vcs.ciBusy) {
          const pct = state.vcs.ciProgress && Number.isFinite(Number(state.vcs.ciProgress.percent))
            ? Math.round(Number(state.vcs.ciProgress.percent))
            : null;
          return {
            label: '运行签核',
            busy: true,
            busyLabel: pct != null ? ('签核中 ' + pct + '%…') : '签核运行中…',
          };
        }
        const rep = state.vcs.ciReport;
        if (!rep) {
          return {
            label: '运行签核',
            disabled: !hasBoard,
            disabledReason: '请先在「连接工程」中指定板文件',
            title: '执行多阶段硬件签核流水线',
            onClick: () => {
              if (!hasBoard) EDS.openConnectWizard();
              else vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
            },
          };
        }
        const so = deriveSignoffInfo(rep);
        const groups = collectFindings(rep);
        if ((so.level === 'fail' || so.level === 'error') && groups.blockers.length > 0) {
          return {
            label: '定位首个阻断项',
            title: '高亮并检视首个阻断签核的违例项',
            onClick: () => focusFirstBlocker(),
          };
        }
        if (so.level === 'fail' || so.level === 'error') {
          return {
            label: '重新运行签核',
            disabled: !hasBoard,
            onClick: () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' }),
          };
        }
        return {
          label: '导出签核报告',
          title: '下载本次签核的 Markdown / JSON 报告',
          onClick: exportSignoffReport,
        };
      },
      getBadge() {
        if (state.vcs.ciBusy) return { text: '…', level: 'info' };
        const rep = state.vcs.ciReport;
        if (!rep) return null;
        const so = deriveSignoffInfo(rep);
        if (!so) return null;
        if (so.level === 'fail' || so.level === 'error') {
          return { text: so.blockingCount > 0 ? String(so.blockingCount) : '✕', level: 'fail' };
        }
        if (so.level === 'warn') return { text: '!', level: 'warn' };
        if (so.level === 'waived') return { text: '⚑', level: 'info' };
        if (so.level === 'conditional' || so.level === 'full') return { text: '✓', level: 'pass' };
        return null;
      },
      renderSecondaryActions(slotEl) {
        const rep = state.vcs.ciReport;
        const hasEmitters = !state.vcs.ciBusy && Boolean(state.vcs.ciEmitters);
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        const targetOptsHtml = getDynamicTargetOptions().map((o) =>
          '<option value="' + escapeHtml(o.value) + '"' + (state.vcs.ciTarget === o.value ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>'
        ).join('');

        slotEl.innerHTML =
          '<select id="soTargetSelect" class="so-target-select" aria-label="检查方案"' + (state.vcs.ciBusy ? ' disabled' : '') + '>' +
            targetOptsHtml +
          '</select>' +
          '<button type="button" class="btn btn-xs" id="btnSoCollision3d"' + (ui.collision3dBusy ? ' disabled' : '') + '>' + (ui.collision3dBusy ? '3D 核验中…' : '3D 实体干涉核验') + '</button>' +
          '<button type="button" class="btn btn-xs" id="btnSoEditRules">编辑项目规则</button>' +
          (rep
            ? '<button type="button" class="btn btn-xs" id="btnSoRerun"' + (state.vcs.ciBusy || !hasBoard ? ' disabled' : '') + '>重新签核</button>'
            : '') +
          '<div class="so-menu-wrap">' +
            '<button type="button" class="btn btn-xs" id="btnSoMoreMenu" aria-haspopup="menu" aria-expanded="' + (ui.menuOpen ? 'true' : 'false') + '">更多 ▾</button>' +
            '<div class="so-menu-pop' + (ui.menuOpen ? ' open' : '') + '" id="soMoreMenuPop" role="menu">' +
              '<div class="so-menu-heading">签核产物</div>' +
              '<button type="button" class="so-menu-item" id="btnSoCopyPrMd" role="menuitem"' + (!hasEmitters ? ' disabled' : '') + '><span>复制 PR 评审汇总</span><span class="mono">MD</span></button>' +
              '<button type="button" class="so-menu-item" id="btnSoDlSarif" role="menuitem"' + (!hasEmitters ? ' disabled' : '') + '><span>下载 SARIF 2.1.0</span><span class="mono">.sarif</span></button>' +
              '<button type="button" class="so-menu-item" id="btnSoDlJunit" role="menuitem"' + (!hasEmitters ? ' disabled' : '') + '><span>下载 JUnit XML</span><span class="mono">.xml</span></button>' +
              '<div class="so-menu-sep"></div>' +
              '<div class="so-menu-heading">流水线模板</div>' +
              '<button type="button" class="so-menu-item" id="btnSoGenTpl" role="menuitem"' + (state.vcs.ciTplBusy ? ' disabled' : '') + '><span>' + (state.vcs.ciTplBusy ? '正在生成模板…' : '生成 CI 配置模板') + '</span><span class="mono">配置</span></button>' +
            '</div>' +
          '</div>';

        const sel = slotEl.querySelector('#soTargetSelect');
        if (sel) {
          sel.addEventListener('change', () => {
            invalidateSignoff();
            state.vcs.ciTarget = sel.value;
            Router.updateToolbar();
          });
        }
        const btnCollision3d = slotEl.querySelector('#btnSoCollision3d');
        if (btnCollision3d) {
          const singleCheck = document.getElementById('wbCollision');
          if (singleCheck) {
            singleCheck.disabled = btnCollision3d.disabled;
            singleCheck.textContent = btnCollision3d.textContent;
          }
          btnCollision3d.addEventListener('click', () => {
            runCollision3DCheck();
          });
        }
        const btnEditRules = slotEl.querySelector('#btnSoEditRules');
        if (btnEditRules) {
          btnEditRules.addEventListener('click', () => {
            if (typeof openDesignRulesModal === 'function') openDesignRulesModal('mf_targets');
          });
        }
        const btnRerun = slotEl.querySelector('#btnSoRerun');
        if (btnRerun) {
          btnRerun.addEventListener('click', () => {
            vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
          });
        }
        const btnMenu = slotEl.querySelector('#btnSoMoreMenu');
        const pop = slotEl.querySelector('#soMoreMenuPop');
        if (btnMenu && pop) {
          btnMenu.addEventListener('click', (ev) => {
            ev.stopPropagation();
            ui.menuOpen = !ui.menuOpen;
            pop.classList.toggle('open', ui.menuOpen);
            btnMenu.setAttribute('aria-expanded', ui.menuOpen ? 'true' : 'false');
          });
        }
        const closeMenu = () => {
          ui.menuOpen = false;
          if (pop) pop.classList.remove('open');
          if (btnMenu) btnMenu.setAttribute('aria-expanded', 'false');
        };
        const btnCopyPr = slotEl.querySelector('#btnSoCopyPrMd');
        if (btnCopyPr) {
          btnCopyPr.addEventListener('click', async () => {
            closeMenu();
            if (!await confirmSignoffExport()) return;
            const md = state.vcs.ciEmitters && state.vcs.ciEmitters.pr_comment_md;
            if (!md) return;
            const ok = await copyTextToClipboard(md);
            showBanner(ok ? '已复制 PR 评审汇总（Markdown）到剪贴板。' : '复制失败，请检查剪贴板权限。', ok ? 'ok' : 'warn');
          });
        }
        const btnSarif = slotEl.querySelector('#btnSoDlSarif');
        if (btnSarif) {
          btnSarif.addEventListener('click', async () => {
            closeMenu();
            if (!await confirmSignoffExport()) return;
            const s = state.vcs.ciEmitters && state.vcs.ciEmitters.sarif_json;
            if (s) {
              downloadTextBlob(s, 'eprjphys-ci.sarif.json', 'application/json;charset=utf-8');
              showBanner('已下载 SARIF 2.1.0 报告（eprjphys-ci.sarif.json）。', 'ok');
            }
          });
        }
        const btnJunit = slotEl.querySelector('#btnSoDlJunit');
        if (btnJunit) {
          btnJunit.addEventListener('click', async () => {
            closeMenu();
            if (!await confirmSignoffExport()) return;
            const x = state.vcs.ciEmitters && state.vcs.ciEmitters.junit_xml;
            if (x) {
              downloadTextBlob(x, 'eprjphys-ci.junit.xml', 'application/xml;charset=utf-8');
              showBanner('已下载 JUnit XML 测试报告（eprjphys-ci.junit.xml）。', 'ok');
            }
          });
        }
        const btnGenTpl = slotEl.querySelector('#btnSoGenTpl');
        if (btnGenTpl) {
          btnGenTpl.addEventListener('click', async () => {
            closeMenu();
            await vcsGenerateCiTemplates();
            Router.refreshActive();
          });
        }
      },
      render(panel, ctx) {
        const rep = currentSignoffReport();
        if (state.vcs.ciBusy && !rep) {
          panel.innerHTML = renderLoadingState();
          return;
        }
        if (!rep) {
          const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
          panel.innerHTML = '<div class="so-root"><button class="btn" type="button" data-integrity-open="margins">供电电压裕量分析</button>' +
            EDS.EmptyState({
              title: hasBoard ? '尚未运行硬件签核' : '请先连接工程与板文件',
              description: hasBoard
                ? '点击「运行签核」执行所选检查。可在设计规则的「检查方案」中调整检查项。'
                : '在顶部上下文栏点击「连接工程…」，指定工程目录与板文件后即可运行硬件签核。',
              actionHtml: hasBoard
                ? '<button type="button" class="btn btn-primary" id="btnSoEmptyRun">运行签核</button>'
                : '<button type="button" class="btn btn-primary" id="btnSoEmptyConnect">连接工程…</button>',
            }) +
            renderGeometryGates() +
            renderCollision3DSection() +
            renderPipelineGuideCard(false) +
            renderTemplatesDrawer() +
          '</div>';

          const btnRun = panel.querySelector('#btnSoEmptyRun');
          if (btnRun) btnRun.addEventListener('click', () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' }));
          const btnConn = panel.querySelector('#btnSoEmptyConnect');
          if (btnConn) btnConn.addEventListener('click', () => EDS.openConnectWizard());
          bindCollision3DEvents(panel);
          bindTemplateDrawerEvents(panel);
          return;
        }

        const groups = collectFindings(rep);
        const byFindingId = new Map(groups.all.map((f) => [f._fid, f]));
        const stages = Array.isArray(rep.stages) ? rep.stages : [];
        const continuing = rep._live || (ui.lastReportRef && ui.lastReportRef._live);
        const previousRoot = continuing && panel.querySelector('.so-root');
        const rootTop = previousRoot ? previousRoot.scrollTop : 0;
        const panelTop = panel.scrollTop;
        const previous = AppStore.selection && AppStore.selection.ws === 'signoff' ? AppStore.selection : null;
        if (continuing && previous) {
          // Rebind to this frame, not an object from a previous poll.
          const item = previous.kind === 'finding'
            ? byFindingId.get(previous.id)
            : stages.find((s) => stageIsReady(s) && String(s.id || s.name) === previous.id);
          AppStore.selection = item ? Object.assign({}, previous, { item }) : null;
        }
        if (!rep._live && ui.lastReportRef !== rep && !(continuing && previous && AppStore.selection)) {
          if (!continuing) ui.stageFilter = null;
          if (groups.blockers.length > 0) {
            const firstB = groups.blockers[0];
            AppStore.selection = { ws: 'signoff', kind: 'finding', id: firstB._fid, item: firstB, label: findingRuleName(firstB) };
          } else {
            const skippedSt = stages.find((s) => s && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'));
            const pickSt = skippedSt || stages.find((s) => s && String(s.id || '').includes('physics')) || stages[0];
            if (pickSt) {
              AppStore.selection = { ws: 'signoff', kind: 'stage', id: String(pickSt.id || pickSt.name), item: pickSt, label: stageDisplayName(pickSt) };
            }
          }
        }

        ui.lastReportRef = rep;
        const sel = AppStore.selection && AppStore.selection.ws === 'signoff' ? AppStore.selection : null;
        const header = rep._live
          ? renderLiveProgressBanner()
          : '<button class="btn" type="button" data-integrity-open="margins">供电电压裕量分析</button>' +
            renderVerdictBanner(rep, deriveSignoffInfo(rep), groups) + renderPipelineGuideCard(true);
        panel.innerHTML = '<div class="so-root">' +
          header +
          renderStagePipeline(stages, sel) +
          (rep._live ? '' : renderGeometryGates() + renderCollision3DSection()) +
          renderReportMetricsStrip(rep, ctx) +
          renderFindingsSection(rep, groups, sel) +
          (rep._live ? '' : renderTemplatesDrawer()) +
        '</div>';
        if (continuing) {
          const root = panel.querySelector('.so-root');
          if (root) root.scrollTop = rootTop;
          panel.scrollTop = panelTop;
        }

        // StageCard selection (click & keyboard)
        panel.querySelectorAll('.so-stage-grid .eds-stage-card[data-stage-id]').forEach((card) => {
          const sid = card.getAttribute('data-stage-id');
          const st = stages.find((s) => String(s.id || s.name || '') === sid);
          if (!stageIsReady(st)) return;
          const pick = () => {
            AppStore.select({ ws: 'signoff', kind: 'stage', id: sid, item: st, label: stageDisplayName(st) });
            panel.querySelectorAll('.so-stage-grid .eds-stage-card').forEach((c) => c.classList.toggle('selected', c === card));
            panel.querySelectorAll('.so-finding-row').forEach((r) => r.classList.remove('selected'));
          };
          card.addEventListener('click', pick);
          card.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              pick();
            }
          });
        });

        // Stage filter pills
        panel.querySelectorAll('.so-filter-pill[data-stage-filter]').forEach((pill) => {
          pill.addEventListener('click', () => {
            const v = pill.getAttribute('data-stage-filter') || '';
            ui.stageFilter = v || null;
            Router.refreshActive();
          });
        });
        const btnClearFilter = panel.querySelector('#btnSoClearFilter');
        if (btnClearFilter) {
          btnClearFilter.addEventListener('click', () => {
            ui.stageFilter = null;
            Router.refreshActive();
          });
        }

        // Finding row selection + deep-link button
        panel.querySelectorAll('.so-finding-row[data-fid]').forEach((row) => {
          const fid = row.getAttribute('data-fid');
          const finding = byFindingId.get(fid);
          if (!finding) return;
          const pick = () => {
            AppStore.select({ ws: 'signoff', kind: 'finding', id: fid, item: finding, label: findingRuleName(finding) });
            panel.querySelectorAll('.so-finding-row').forEach((r) => r.classList.toggle('selected', r === row));
            panel.querySelectorAll('.so-stage-grid .eds-stage-card').forEach((c) => c.classList.remove('selected'));
          };
          row.addEventListener('click', (ev) => {
            if (ev.target && ev.target.closest('.so-jump-btn, .so-locate-btn')) return;
            pick();
          });
          row.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              pick();
            }
          });
        });

        panel.querySelectorAll('.so-locate-btn[data-fid]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const fid = btn.getAttribute('data-fid');
            const finding = byFindingId.get(fid);
            if (finding) locateSignoffFindingInEda(finding);
          });
        });

        panel.querySelectorAll('.so-jump-btn[data-fid]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const fid = btn.getAttribute('data-fid');
            const finding = byFindingId.get(fid);
            if (finding) navigateToFinding(finding);
          });
        });

        bindCollision3DEvents(panel);
        bindTemplateDrawerEvents(panel);
      },
      renderInspector(sel, ctx) {
        const rep = currentSignoffReport();
        // Router also replaces the inspector on the queued context refresh,
        // separately from the workspace render. Snapshot each replacement.
        const body = document.getElementById?.('edsInspectorBody');
        const key = sel && sel.ws === 'signoff' && sel.item ? sel.kind + ':' + sel.id : null;
        ui.inspectorView = key && body?.firstElementChild?.dataset.soSelection === key
          ? {
              top: body.scrollTop,
              open: Array.from(body.querySelectorAll('details'), (node) => node.open),
            }
          : null;
        if (state.vcs.ciBusy && (!rep || !sel || sel.ws !== 'signoff' || !sel.item)) {
          return EDS.EmptyState({
            title: '签核进行中',
            description: '点击已完成的阶段或发现项，即可查看详情。',
          });
        }
        if (sel && sel.ws === 'signoff' && sel.kind === 'finding' && sel.item) {
          return renderFindingInspector(sel.item, rep, ctx);
        }
        if (sel && sel.ws === 'signoff' && sel.kind === 'stage' && sel.item) {
          return renderStageInspector(sel.item, rep, ctx);
        }
        return renderDefaultSignoffInspector(rep, deriveSignoffInfo(rep), ctx);
      },
      bindInspector(body, sel) {
        if (body.firstElementChild && sel && sel.ws === 'signoff' && sel.item) {
          body.firstElementChild.dataset.soSelection = sel.kind + ':' + sel.id;
        }
        const view = ui.inspectorView;
        ui.inspectorView = null;
        if (view) {
          // Restore disclosure height before scrollTop; otherwise it is clamped.
          body.querySelectorAll('details').forEach((node, i) => {
            if (i < view.open.length) node.open = view.open[i];
          });
          body.scrollTop = view.top;
        }
        const btnLocateEda = body.querySelector('#btnInsSoLocateEda');
        if (btnLocateEda && sel && sel.item) {
          btnLocateEda.addEventListener('click', () => locateSignoffFindingInEda(sel.item));
        }
        const btnJump = body.querySelector('#btnInsSoJump');
        if (btnJump && sel && sel.item) {
          btnJump.addEventListener('click', () => navigateToFinding(sel.item));
        }
        const btnWaive = body.querySelector('#btnInsSoWaiveFinding');
        if (btnWaive && sel && sel.item) {
          btnWaive.addEventListener('click', () => {
            const f = sel.item;
            const parsedLoc = parseFindingMessageAndLocation(f);
            if (typeof openDesignRulesModal === 'function') {
              openDesignRulesModal('mf_waivers', {
                prefillWaiver: {
                  rule_id: findingCode(f),
                  scope: f.net || f.refdes || parsedLoc.fileLoc || '*',
                  reason: '',
                },
              });
            }
          });
        }
        const btnEditRule = body.querySelector('#btnInsSoEditRuleFromFinding');
        if (btnEditRule && sel && sel.item) {
          btnEditRule.addEventListener('click', () => {
            const rid = String((sel.item && sel.item.rule_id) || '');
            if (typeof openDesignRulesModal === 'function') {
              const routes = [
                [/PADCHECK/, 'mf_gate_pad'],
                [/DFM|^D\d{3}/, 'mf_gate_dfm'],
                [/MIN_TRACE_WIDTH/, 'mf_trace'],
                [/MIN_VIA_COUNT/, 'mf_vias'],
                [/KEEPOUT/, 'mf_keepout'],
                [/DNP_NET/, 'mf_dnp'],
                [/BOM/, 'mf_bom'],
                [/IR_DROP/, 'mf_gate_drop'],
                [/TEMP_RISE/, 'mf_gate_temp'],
                [/RETURN_SPLIT/, 'mf_gate_return'],
                [/IMPEDANCE/, 'mf_gate_impedance'],
                [/LAYOUT_FINDINGS/, 'mf_gate_layout'],
                [/ECN/, 'mf_gate_ecn'],
              ];
              openDesignRulesModal(routes.find(([pattern]) => pattern.test(rid))?.[1] || 'mf_constraints');
            }
          });
        }
        const btnEditC = body.querySelector('#btnInsSoEditConstraints');
        if (btnEditC) {
          btnEditC.addEventListener('click', () => {
            if (typeof openDesignRulesModal === 'function') openDesignRulesModal('mf_constraints');
          });
        }
        const btnFilter = body.querySelector('#btnInsSoFilterStage');
        if (btnFilter && sel && sel.kind === 'stage') {
          btnFilter.addEventListener('click', () => {
            ui.stageFilter = ui.stageFilter === sel.id ? null : sel.id;
            Router.refreshActive();
          });
        }
        const btnPhy = body.querySelector('#btnInsSoOpenPhysics');
        if (btnPhy) {
          btnPhy.addEventListener('click', () => Router.navigate('physics'));
        }
        const btnRev = body.querySelector('#btnInsSoOpenReview');
        if (btnRev) {
          btnRev.addEventListener('click', () => Router.navigate('review'));
        }
        const stageLocBtns = body.querySelectorAll('.so-stage-locate-btn[data-stage-locate-fid]');
        if (stageLocBtns && stageLocBtns.length > 0) {
          const rep = currentSignoffReport();
          const allFindings = collectFindings(rep).all;
          const byId = new Map(allFindings.map((item) => [item._fid, item]));
          stageLocBtns.forEach((btn) => {
            btn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              const fid = btn.getAttribute('data-stage-locate-fid');
              const finding = byId.get(fid);
              if (finding) locateSignoffFindingInEda(finding);
            });
          });
        }
      },
    });

    function bindTemplateDrawerEvents(panel) {
      const btnClose = panel.querySelector('#btnSoCloseTpl');
      if (btnClose) {
        btnClose.addEventListener('click', () => {
          state.vcs.ciTplOpen = false;
          Router.refreshActive();
        });
      }
      const btnCopy = panel.querySelector('#btnSoCopyManifest');
      if (btnCopy) {
        btnCopy.addEventListener('click', async () => {
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.manifest_yaml;
          if (!txt) return;
          const ok = await copyTextToClipboard(txt, { format: 'yaml', source: 'ci_template_manifest' });
          showBanner(ok ? '已复制 eprjphys.yaml 模板内容。' : '复制失败。', ok ? 'ok' : 'warn');
        });
      }
      const btnDl = panel.querySelector('#btnSoDlManifest');
      if (btnDl) {
        btnDl.addEventListener('click', () => {
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.manifest_yaml;
          if (txt) downloadTextBlob(txt, 'eprjphys.yaml', 'text/yaml;charset=utf-8');
        });
      }
      panel.querySelectorAll('.so-dl-wf[data-wf]').forEach((b) => {
        b.addEventListener('click', () => {
          const wfPath = b.getAttribute('data-wf');
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.workflows && state.vcs.ciTemplates.workflows[wfPath];
          if (txt) downloadTextBlob(txt, (wfPath || 'ci.yml').split('/').pop(), 'text/yaml;charset=utf-8');
        });
      });
    }
  })();
