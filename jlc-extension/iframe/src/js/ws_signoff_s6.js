  // ===== Sign-off S6 Schematic-to-PCB Diagnostics & CI Templates Drawer =====
  const WsSignoffS6 = (() => {
    let activeDeps = null;

    const S6_DIAG_CODE_ZH = {
      ok: '已读取原理图引脚',
      ok_from_persistent_cache: '已复用工程本地持久化快照',
      pcb_tab_active_schematic_api_inaccessible: 'PCB 标签页下宿主限制读取原理图',
      project_has_no_schematics: '当前工程仅含独立 PCB（无原理图图页）',
      pcb_only_export_without_schematics: '仅含独立 PCB 归档（未包含原理图图页）',
      standalone_pcb_file: '独立导出的纯 PCB 文件（不含原理图）',
      pcb_only_archive: '仅含独立 PCB 归档（不含原理图）',
      archive_has_no_schematic_sheets: '工程归档未包含原理图图页',
      archive_has_no_schematics: '工程归档未包含原理图图页',
      missing_schematic_in_archive: '工程归档未包含原理图图页',
      schematic_sheets_empty: '原理图图页未检出有效器件引脚',
      schematic_sheets_contain_zero_pins: '原理图图页未检出有效器件引脚',
      sch_pins_empty: '原理图图页未检出有效器件引脚',
      schematic_api_unavailable: '宿主未返回原理图网表或引脚数据',
      schematic_pinout_unavailable: '未获取到原理图器件引脚网表',
      schematic_pinout_read_failed: '宿主原理图引脚读取失败',
      host_pinout_exception: '宿主原理图读取接口调用异常',
      kicad_pcb_only: '独立 KiCad PCB 文件（未附带 .kicad_pro / .kicad_sch）',
      kicad_project_loaded: '已加载 KiCad 工程规则与原理图（.kicad_pro / .kicad_sch）',
      kicad_sch_loaded: '已加载 KiCad 原理图引脚与器件属性（.kicad_sch）',
      kicad_project_without_sch: '已加载 KiCad 工程规则（.kicad_pro），未附带原理图',
      board_path_missing: '未关联本地工程归档文件',
      board_file_not_found: '未找到本地工程归档文件',
      no_schematic_pins: '未读取到原理图器件引脚',
      skipped: '阶段未执行',
      error: '原理图读取异常',
      failed: '原理图读取失败',
      fail: '原理图读取失败',
    };

    const S6_DIAG_SOURCE_ZH = {
      board_archive: '本地工程归档',
      epro2_archive: '本地工程归档',
      host_project_archive: '宿主工程归档导出',
      host_sheets_source: '宿主多页原理图源码合并',
      sch_multi_sheet_pins: '宿主多页原理图逐页遍历合并',
      sch_primitive_pins: '宿主原理图图元引脚直读',
      host_eda_netlist: '宿主原理图网表接口',
      jlc_eda_netlist: '宿主嘉立创原理图网表',
      host_pinout: '宿主工程引脚读取通道',
      projectschematiccache: '工程持久化原理图缓存',
      kicad_project_bundle: 'KiCad 工程包（.kicad_pro / .kicad_sch）',
      kicad_sch_sidecar: 'KiCad 原理图附属文件（.kicad_sch）',
    };

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = deps;
        return deps;
      }
      if (activeDeps) return activeDeps;
      return {
        state: typeof state !== 'undefined' ? state : { vcs: {} },
        ui: { s6DiagCollapsed: false },
        EDS: typeof EDS !== 'undefined' ? EDS : {},
        Router: typeof Router !== 'undefined' ? Router : { refreshActive() {} },
        escapeHtml: typeof escapeHtml === 'function' ? escapeHtml : String,
        edsNum: typeof edsNum === 'function' ? edsNum : (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null),
        hasEda: typeof hasEda === 'function' ? hasEda : () => false,
        harvestHostProjectSchematicForSignoff: typeof harvestHostProjectSchematicForSignoff === 'function' ? harvestHostProjectSchematicForSignoff : null,
        vcsRunCiPipeline: typeof vcsRunCiPipeline === 'function' ? vcsRunCiPipeline : null,
        copyTextToClipboard: typeof copyTextToClipboard === 'function' ? copyTextToClipboard : null,
        downloadTextBlob: typeof downloadTextBlob === 'function' ? downloadTextBlob : null,
        showBanner: typeof showBanner === 'function' ? showBanner : () => {},
        sanitizeSignoffCopy: (s) => String(s || ''),
      };
    }

    function sanitize(val, d) {
      return typeof d.sanitizeSignoffCopy === 'function' ? d.sanitizeSignoffCopy(val) : String(val || '');
    }

    function findSkippedS6Stage(report) {
      const stages = Array.isArray(report && report.stages) ? report.stages : [];
      return stages.find((st) => {
        if (!st || typeof st !== 'object') return false;
        const sid = String(st.id || st.stage_id || st.name || '').toLowerCase();
        const isS6 = sid === 's6:netcheck' || sid === 'netcheck' || sid.includes('netcheck');
        if (!isS6) return false;
        const executed = st.executed !== undefined ? Boolean(st.executed) : String(st.status || '').toLowerCase() !== 'skipped';
        return !executed || String(st.status || '').toLowerCase() === 'skipped';
      }) || null;
    }

    function isRawAsciiDiagToken(val) {
      const s = String(val || '').trim();
      return Boolean(s) && !/[\u4e00-\u9fff]/.test(s) && /^[A-Za-z0-9_.:()[\]/\s>-]+$/.test(s);
    }

    function translateS6DiagCodeZh(raw, deps) {
      const d = resolveDeps(deps);
      const key = String(raw || '').trim();
      if (!key) return '';
      const lower = key.toLowerCase();
      if (S6_DIAG_CODE_ZH[lower]) return S6_DIAG_CODE_ZH[lower];
      if (/[\u4e00-\u9fff]/.test(key)) return sanitize(key, d);
      return '原理图引脚数据未就绪';
    }

    function translateS6DiagSourceZh(raw, deps) {
      const d = resolveDeps(deps);
      const key = String(raw || '').trim();
      if (!key) return '';
      const lower = key.toLowerCase();
      if (S6_DIAG_SOURCE_ZH[lower]) return S6_DIAG_SOURCE_ZH[lower];
      if (lower.endsWith('_via_sheet_tab')) return '宿主多页图纸自动切换采集';
      if (lower.includes('getnetlist') || lower.includes('netlist')) return '宿主原理图网表接口';
      if (lower.includes('getprojectfile') || lower.includes('filemanager')) return '宿主工程文件导出接口';
      if (lower.includes('primitivecomponent') || lower.includes('primitive')) return '宿主原理图图元读取接口';
      if (lower.includes('opendocument') || lower.includes('editorcontrol')) return '宿主多页原理图切换读取';
      if (/[\u4e00-\u9fff]/.test(key)) return sanitize(key, d);
      return '宿主原理图读取通道';
    }

    function formatS6AttemptTech(a, deps) {
      const d = resolveDeps(deps);
      if (typeof a === 'string') return a.trim();
      if (!a || typeof a !== 'object') return '';
      const step = String(a.step || a.method || a.source || 'step').trim();
      let outcome = '';
      if (a.status != null && String(a.status).trim() !== '') {
        outcome = String(a.status).trim();
      } else if (a.result != null && String(a.result).trim() !== '') {
        outcome = String(a.result).trim();
      } else if (typeof a.ok === 'boolean') {
        outcome = a.ok ? 'ok' : 'failed';
      } else if (a.error || a.reason) {
        outcome = 'error';
      } else {
        outcome = 'attempted';
      }
      const extras = [];
      if (a.sheet) extras.push('sheet=' + String(a.sheet));
      const pc = d.edsNum(a.pin_count != null ? a.pin_count : a.pins);
      if (pc != null) extras.push('pins=' + pc);
      if (a.detail || a.error || a.reason) {
        extras.push(String(a.detail || a.error || a.reason).trim());
      }
      return step + ':' + outcome + (extras.length > 0 ? ' (' + extras.join(', ') + ')' : '');
    }

    function formatBlockingPolicyZh(policy, deps) {
      const d = resolveDeps(deps);
      const raw = String(policy || '').trim();
      const lower = raw.toLowerCase().replace(/\s+/g, '');
      if (!lower || lower === 'severity>=error' || lower === 'error' || lower === 'error_only') {
        return '仅严重错误阻断';
      }
      if (lower === 'severity>=warning' || lower === 'severity>=warn' || lower === 'strict') {
        return '警告与严重错误均阻断';
      }
      if (lower === 'none' || lower === 'advisory') {
        return '仅提示不阻断';
      }
      if (/[\u4e00-\u9fff]/.test(raw)) return sanitize(raw, d);
      return '仅严重错误阻断';
    }

    function extractS6DiagnosticInfo(stage, report, deps) {
      const d = resolveDeps(deps);
      const st = stage && typeof stage === 'object' ? stage : {};
      const sm = st.metrics && typeof st.metrics === 'object' ? st.metrics : {};
      const rep = report && typeof report === 'object' ? report : {};
      const rm = rep.metrics && typeof rep.metrics === 'object' ? rep.metrics : {};
      const appState = d.state || null;

      const rawDiag = (st.schematic_fetch_diag && typeof st.schematic_fetch_diag === 'object' ? st.schematic_fetch_diag : null)
        || (sm.schematic_fetch_diag && typeof sm.schematic_fetch_diag === 'object' ? sm.schematic_fetch_diag : null)
        || (rep.schematic_fetch_diag && typeof rep.schematic_fetch_diag === 'object' ? rep.schematic_fetch_diag : null)
        || (rm.schematic_fetch_diag && typeof rm.schematic_fetch_diag === 'object' ? rm.schematic_fetch_diag : null)
        || (appState && appState.lastSchematicFetchDiag && typeof appState.lastSchematicFetchDiag === 'object' ? appState.lastSchematicFetchDiag : null)
        || st.schematic_fetch_diag
        || st.diagnostic_detail
        || sm.schematic_fetch_diag
        || sm.diagnostic_detail
        || rep.schematic_fetch_diag
        || rep.diagnostic_detail
        || rm.schematic_fetch_diag
        || rm.diagnostic_detail
        || (appState && appState.lastSchematicFetchDiag)
        || null;

      const reasonParts = [];
      const fallbackCodes = [];
      const techEntries = [];
      const pushTech = (label, val) => {
        const v = String(val == null ? '' : val).trim();
        if (v && !techEntries.some((e) => e.label === label && e.value === v)) {
          techEntries.push({ label, value: v });
        }
      };
      const pushReason = (val, techLabel) => {
        const txt = sanitize(String(val || '').trim(), d);
        if (!txt) return;
        if (isRawAsciiDiagToken(txt)) {
          fallbackCodes.push(txt);
          if (techLabel) pushTech(techLabel, txt);
          return;
        }
        if (!reasonParts.some((r) => r === txt || r.includes(txt))) {
          reasonParts.push(txt);
        }
      };
      pushReason(st.note, 'stage_note');
      if (typeof st.diagnostic_detail === 'string') {
        pushReason(st.diagnostic_detail, 'diagnostic_detail');
      }
      pushReason(st.reason, 'stage_reason');
      pushReason(st.skip_reason, 'skip_reason');
      pushReason(sm.skip_reason, 'metrics_skip_reason');

      const chips = [];
      const extraLines = [];
      if (typeof rawDiag === 'string') {
        pushReason(rawDiag, 'schematic_fetch_diag');
      } else if (Array.isArray(rawDiag)) {
        rawDiag.forEach((entry) => {
          if (typeof entry === 'string') {
            if (!isRawAsciiDiagToken(entry)) extraLines.push(sanitize(entry, d));
            else pushTech('diag_item', entry);
          } else if (entry && typeof entry === 'object') {
            pushReason(entry.reason_zh || entry.reason || entry.message || entry.detail, 'diag_entry');
          }
        });
      } else if (rawDiag && typeof rawDiag === 'object') {
        pushReason(
          rawDiag.reason_zh || rawDiag.message_zh || rawDiag.reason || rawDiag.message || rawDiag.detail || rawDiag.error,
          'diag_reason'
        );
        const rawCode = rawDiag.reason_code || rawDiag.code || rawDiag.status || (isRawAsciiDiagToken(st.reason) ? st.reason : '');
        if (rawCode) {
          pushTech('reason_code', rawCode);
          const codeZh = translateS6DiagCodeZh(rawCode, d);
          if (codeZh) chips.push('诊断结论：' + codeZh);
        }
        const rawSrc = rawDiag.source || rawDiag.api_path || rawDiag.method;
        if (rawSrc) {
          pushTech('source', rawSrc);
          const srcZh = translateS6DiagSourceZh(rawSrc, d);
          if (srcZh) chips.push('读取方式：' + srcZh);
        }
        if (rawDiag.project_name || rawDiag.project_title) {
          chips.push('当前工程：' + String(rawDiag.project_name || rawDiag.project_title));
        }
        if (rawDiag.project_uuid) {
          pushTech('project_uuid', rawDiag.project_uuid);
        }
        const sheetList = Array.isArray(rawDiag.sheets)
          ? rawDiag.sheets
          : (Array.isArray(rawDiag.sheet_names) ? rawDiag.sheet_names : (Array.isArray(rawDiag.pages) ? rawDiag.pages : null));
        const sheetCnt = d.edsNum(
          rawDiag.sheets_found != null
            ? rawDiag.sheets_found
            : (rawDiag.sheet_count != null ? rawDiag.sheet_count : (rawDiag.total_sheets != null ? rawDiag.total_sheets : (sheetList ? sheetList.length : null)))
        );
        if (sheetCnt != null) {
          chips.push('检出原理图页：' + sheetCnt + ' 页');
        }
        if (sheetList && sheetList.length > 0) {
          const names = sheetList.map((s) => {
            if (typeof s === 'string') return s;
            if (s && typeof s === 'object') {
              const nm = s.title || s.name || s.sheet_name || '图纸';
              const pc = d.edsNum(s.pin_count != null ? s.pin_count : s.pins);
              return pc != null ? (nm + '(' + pc + '引脚)') : nm;
            }
            return '';
          }).filter(Boolean);
          if (names.length > 0) {
            chips.push('图纸列表：' + names.slice(0, 8).join('、') + (names.length > 8 ? (' 等' + names.length + '页') : ''));
          }
        }
        const pinCnt = d.edsNum(rawDiag.pin_count != null ? rawDiag.pin_count : (rawDiag.pins_extracted != null ? rawDiag.pins_extracted : sm.schematic_pins_count));
        if (pinCnt != null) {
          chips.push('提取引脚数：' + pinCnt);
        }
        const hintRaw = rawDiag.hint_zh || rawDiag.hint || rawDiag.remedy;
        if (hintRaw) {
          if (!isRawAsciiDiagToken(hintRaw)) extraLines.push(sanitize(String(hintRaw), d));
          else pushTech('diag_hint', hintRaw);
        }
        if (Array.isArray(rawDiag.warnings)) {
          rawDiag.warnings.forEach((w) => {
            if (!w) return;
            if (!isRawAsciiDiagToken(w)) extraLines.push(sanitize(String(w), d));
            else pushTech('diag_warning', w);
          });
        }
        if (Array.isArray(rawDiag.attempts) && rawDiag.attempts.length > 0) {
          const attSummary = rawDiag.attempts.map((a) => formatS6AttemptTech(a, d)).filter(Boolean).join(' → ');
          if (attSummary) pushTech('attempts', attSummary);
        }
      }

      if (reasonParts.length === 0 && fallbackCodes.length > 0) {
        const translated = translateS6DiagCodeZh(fallbackCodes[0], d);
        if (translated) reasonParts.push(translated + '，S6「原理图到 PCB 网络一致性」阶段未能执行。');
      }

      const primaryReason = reasonParts[0] || '未读取到原理图器件引脚网表，S6「原理图到 PCB 网络一致性」阶段未能执行。';
      const dedupedExtra = [];
      for (const line of reasonParts.slice(1).concat(extraLines)) {
        if (line && line !== primaryReason && !primaryReason.includes(line) && !dedupedExtra.includes(line)) {
          dedupedExtra.push(line);
        }
      }
      return {
        rawDiag,
        primaryReason,
        extraReasons: dedupedExtra,
        chips,
        techEntries,
      };
    }

    async function rerunS6WithSchematicRefresh(report, deps) {
      const d = resolveDeps(deps);
      const st = d.state || {};
      if (st.vcs && st.vcs.ciBusy) return;
      const inEda = typeof d.hasEda === 'function' && d.hasEda();
      const hasBoard = Boolean(st.boardToken || String((st.vcs && st.vcs.boardPath) || st.filename || '').trim());
      if (!hasBoard && !inEda) {
        d.EDS?.openConnectWizard?.();
        return;
      }
      if (typeof d.harvestHostProjectSchematicForSignoff === 'function') {
        try {
          const harvested = await d.harvestHostProjectSchematicForSignoff({ force: true });
          if (harvested && harvested.diag && st) {
            st.lastSchematicFetchDiag = harvested.diag;
          }
        } catch (_schErr) {
          // Proceed to project re-sync via vcsRunCiPipeline
        }
      }
      if (typeof d.vcsRunCiPipeline === 'function') {
        const target = (report && report.target) || (st.vcs && st.vcs.ciTarget) || 'pr-fast'; // eds-allow: term
        const baseJobId = (!st.boardDirty && st.vcs && st.vcs.ciLastJobId && report && (!report.target || report.target === target))
          ? st.vcs.ciLastJobId
          : undefined;
        const runOpts = { target, triggerSource: 'manual', forceSchematicRefresh: true };
        if (baseJobId) {
          runOpts.stages = ['netcheck'];
          runOpts.baseJobId = baseJobId;
        }
        await d.vcsRunCiPipeline(runOpts);
      }
    }

    function renderS6SkippedDiagnosticCard(s6Stage, report, compact, deps) {
      const d = resolveDeps(deps);
      if (!s6Stage) return '';
      const esc = d.escapeHtml;
      const st = d.state || {};
      const ui = d.ui || {};
      const required = s6Stage.required !== undefined ? Boolean(s6Stage.required) : true;
      const diag = extractS6DiagnosticInfo(s6Stage, report, d);
      const canRerun = !(st.vcs && st.vcs.ciBusy);
      const techBlock = (!compact && diag.techEntries.length > 0 && d.EDS && typeof d.EDS.TechDetails === 'function')
        ? d.EDS.TechDetails('技术详情', diag.techEntries)
        : '';

      const isCollapsed = !compact && Boolean(ui.s6DiagCollapsed);
      const toggleBtnHtml = !compact
        ? '<button type="button" class="btn btn-xs btn-ghost" data-so-toggle-s6-diag aria-expanded="' + String(!isCollapsed) + '" title="' + (isCollapsed ? '展开 S6 排查指引' : '收起 S6 排查指引') + '">' +
            (isCollapsed ? '展开 ▾' : '收起 ▴') +
          '</button>'
        : '';

      return '<section class="so-s6-diag-card' + (required ? ' is-blocking' : '') + (isCollapsed ? ' is-collapsed' : '') + '" data-so-s6-diag>' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">S6「原理图到 PCB 网络一致性」未执行诊断指引</h3>' +
          '<div class="so-finding-links">' +
            d.EDS.VerdictBadge(required ? 'fail' : 'warn', { label: required ? '必选未执行（阻断签核）' : '可选未执行' }) +
            '<button type="button" class="btn btn-xs btn-primary" data-so-rerun-s6' + (!canRerun ? ' disabled' : '') + '>重新读取原理图并复检</button>' +
            toggleBtnHtml +
          '</div>' +
        '</div>' +
        '<div class="so-finding-msg"><strong>未执行原因：</strong>' + esc(diag.primaryReason) + '</div>' +
        '<div class="so-s6-diag-body">' +
          (diag.chips.length > 0
            ? '<div class="so-s6-diag-meta">' + diag.chips.map((c) => '<span class="so-verdict-chip mono">' + esc(c) + '</span>').join('') + '</div>'
            : '') +
          (diag.extraReasons.length > 0
            ? '<div class="so-s6-diag-meta">' + diag.extraReasons.map((line) => '<span>' + esc(line) + '</span>').join(' · ') + '</div>'
            : '') +
          '<div class="so-s6-diag-note">' +
            '<strong>S5 DRC 仅检查 PCB 自身规则，不核对原理图与 PCB 网表一致性。</strong>' +
            '若原理图修改后未执行「从原理图更新 PCB」，S5 仍可能 0 错误，需通过 S6 逐引脚比对。' +
          '</div>' +
          '<ul class="so-s6-diag-list">' +
            '<li><strong>工程关联：</strong>请确认 PCB 与原理图属于同一工程（或连接完整 <code>.epro2</code> 工程文件），纯 PCB 文件不含原理图引脚数据。</li>' +
            '<li><strong>多页原理图：</strong>自动合并同工程下全部原理图页；编辑或新建图纸后请先保存（<code>Ctrl+S</code>）。</li>' +
            (compact ? '' : '<li><strong>刷新复检：</strong>保存原理图后点击「重新读取原理图并复检」。</li>') +
          '</ul>' +
          techBlock +
        '</div>' +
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

    function renderTemplatesDrawer(deps) {
      const d = resolveDeps(deps);
      const st = d.state || {};
      const esc = d.escapeHtml;
      const tpl = st.vcs && st.vcs.ciTemplates;
      if (!(st.vcs && st.vcs.ciTplOpen) || !tpl) return '';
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
            return '<button type="button" class="btn btn-xs so-dl-wf" data-wf="' + esc(wf) + '" title="' + esc(meta.title) + '" aria-label="' + esc(meta.ariaLabel) + '">' + esc(meta.label) + '</button>';
          }).join('') +
        '</div>' +
        '<pre class="so-tpl-pre">' + esc((tpl.manifest_yaml || '').slice(0, 3000)) + '</pre>' +
      '</section>';
    }

    function bindTemplateDrawerEvents(panel, deps) {
      const d = resolveDeps(deps);
      if (!panel) return;
      const st = d.state || {};
      const btnClose = typeof panel.querySelector === 'function' ? panel.querySelector('#btnSoCloseTpl') : null;
      if (btnClose) {
        btnClose.addEventListener('click', () => {
          if (st.vcs) st.vcs.ciTplOpen = false;
          d.Router?.refreshActive?.();
        });
      }
      const btnCopy = typeof panel.querySelector === 'function' ? panel.querySelector('#btnSoCopyManifest') : null;
      if (btnCopy) {
        btnCopy.addEventListener('click', async () => {
          const txt = st.vcs && st.vcs.ciTemplates && st.vcs.ciTemplates.manifest_yaml;
          if (!txt || typeof d.copyTextToClipboard !== 'function') return;
          const ok = await d.copyTextToClipboard(txt, { format: 'yaml', source: 'ci_template_manifest' });
          d.showBanner?.(ok ? '已复制 eprjphys.yaml 模板内容。' : '复制失败。', ok ? 'ok' : 'warn');
        });
      }
      const btnDl = typeof panel.querySelector === 'function' ? panel.querySelector('#btnSoDlManifest') : null;
      if (btnDl) {
        btnDl.addEventListener('click', () => {
          const txt = st.vcs && st.vcs.ciTemplates && st.vcs.ciTemplates.manifest_yaml;
          if (txt && typeof d.downloadTextBlob === 'function') {
            d.downloadTextBlob(txt, 'eprjphys.yaml', 'text/yaml;charset=utf-8');
          }
        });
      }
      panel.querySelectorAll('.so-dl-wf[data-wf]').forEach((b) => {
        b.addEventListener('click', () => {
          const wfPath = b.getAttribute('data-wf');
          const txt = st.vcs && st.vcs.ciTemplates && st.vcs.ciTemplates.workflows && st.vcs.ciTemplates.workflows[wfPath];
          if (txt && typeof d.downloadTextBlob === 'function') {
            d.downloadTextBlob(txt, (wfPath || 'ci.yml').split('/').pop(), 'text/yaml;charset=utf-8');
          }
        });
      });
    }

    return {
      findSkippedS6Stage,
      S6_DIAG_CODE_ZH,
      S6_DIAG_SOURCE_ZH,
      isRawAsciiDiagToken,
      translateS6DiagCodeZh,
      translateS6DiagSourceZh,
      formatS6AttemptTech,
      formatBlockingPolicyZh,
      extractS6DiagnosticInfo,
      rerunS6WithSchematicRefresh,
      renderS6SkippedDiagnosticCard,
      formatWorkflowTemplateMeta,
      renderTemplatesDrawer,
      bindTemplateDrawerEvents,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports && (typeof globalThis === 'undefined' || module !== globalThis.module)) {
    Object.assign(module, { exports: WsSignoffS6 });
  }
  if (typeof globalThis !== 'undefined' && typeof process !== 'undefined' && process.versions && process.versions.node) {
    Object.assign(globalThis, { WsSignoffS6 });
  }
