  // ===== 2D Top/Bottom Panel Planar Drawing Export Modal =====
  const AboutPanelDrawing = (() => {
    const FORMATS = [
      {
        id: 'DXF',
        ext: '.dxf',
        mime: 'application/dxf;charset=utf-8',
        label: 'DXF (.dxf) - CAD / 激光切割',
        shortLabel: 'DXF (.dxf)',
      },
      {
        id: 'SVG',
        ext: '.svg',
        mime: 'image/svg+xml;charset=utf-8',
        label: 'SVG (.svg) - 1:1 矢量线框',
        shortLabel: 'SVG (.svg)',
      },
      {
        id: 'PDF',
        ext: '.pdf',
        mime: 'application/pdf',
        label: 'PDF (.pdf) - 1:1 打印孔位核对',
        shortLabel: 'PDF (.pdf)',
      },
      {
        id: 'GKO',
        ext: '.gko',
        mime: 'application/vnd.gerber;charset=utf-8',
        label: 'Gerber (.gko) - 嘉立创 FR-4 面板打样',
        shortLabel: 'Gerber (.gko)',
      },
      {
        id: 'CSV',
        ext: '.csv',
        mime: 'text/csv;charset=utf-8',
        label: 'CSV (.csv) - CNC 钻铣坐标表',
        shortLabel: 'CSV (.csv)',
      },
    ];

    const CAT_ORDER = ['button', 'led', 'switch', 'connector', 'hole'];
    const CAT_NAMES = {
      button: '按钮',
      led: '指示灯',
      switch: '开关',
      connector: '接口',
      hole: '安装孔',
    };

    const SHAPE_OPTIONS = [
      { id: 'circle', label: '圆孔' },
      { id: 'rect', label: '矩形' },
      { id: 'slot', label: '腰圆槽' },
      { id: 'notch', label: '板边豁口' },
    ];
    const SHAPE_NAMES = {
      circle: '圆孔',
      rect: '矩形',
      slot: '腰圆槽',
      notch: '板边豁口',
    };

    const EDGE_NAMES = {
      left: '左边',
      right: '右边',
      top: '上边',
      bottom: '下边',
    };

    const moduleState = {
      initialized: false,
      customBoardSource: null,
      edaAttrByRef: Object.create(null),
      edaProbeInFlight: false,
      boardSig: '',
      boardModel: null,
      side: 'top',
      origin: 'bottom-left',
      toleranceMm: 0.2,
      clearanceHeightMm: 2.0,
      format: 'DXF',
      wireframeExpanded: false,
      enabledCats: {
        button: true,
        led: true,
        switch: true,
        connector: true,
        hole: true,
      },
      rowOverrides: Object.create(null),
    };

    function clampNum(v, lo, hi) {
      const n = Number(v);
      if (!Number.isFinite(n)) return lo;
      return Math.max(lo, Math.min(hi, n));
    }

    function roundN(v, digits) {
      const p = Math.pow(10, digits);
      return Math.round((Number(v) || 0) * p) / p;
    }

    function normalizeFormat(fmt) {
      const s = String(fmt || '').trim().toUpperCase().replace(/^\./, '');
      if (s === 'GERBER' || s === 'GKO' || s === 'GBR') return 'GKO';
      if (s === 'DXF') return 'DXF';
      if (s === 'SVG') return 'SVG';
      if (s === 'PDF') return 'PDF';
      if (s === 'CSV') return 'CSV';
      return 'DXF';
    }

    function getFormatSpec(fmt) {
      const id = normalizeFormat(fmt);
      for (let i = 0; i < FORMATS.length; i += 1) {
        if (FORMATS[i].id === id) return FORMATS[i];
      }
      return FORMATS[0];
    }

    function sanitizeAsciiText(str) {
      return String(str == null ? '' : str).replace(/[^\x20-\x7E]/g, '').trim();
    }

    function sanitizeFileStem(name) {
      const raw = String(name || 'PCB_Board').trim().replace(/\.(epcb2|epro2|eprj3|kicad_pcb|json)$/i, '');
      const cleaned = raw.replace(/[<>:"/\\|?*\x00-\x1F]+/g, '_').replace(/\s+/g, '_');
      return cleaned || 'PCB_Board';
    }

    function escHtml(str) {
      if (typeof escapeHtml === 'function') return escapeHtml(String(str == null ? '' : str));
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function escXml(str) {
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&apos;');
    }

    function polygonSignedArea(pts) {
      if (!Array.isArray(pts) || pts.length < 3) return 0;
      let sum = 0;
      for (let i = 0; i < pts.length; i += 1) {
        const a = pts[i];
        const b = pts[(i + 1) % pts.length];
        sum += a[0] * b[1] - b[0] * a[1];
      }
      return sum * 0.5;
    }

    function dedupePolygon(pts, eps) {
      const tol = eps || 1e-4;
      if (!Array.isArray(pts)) return [];
      const out = [];
      for (let i = 0; i < pts.length; i += 1) {
        const p = pts[i];
        if (!Array.isArray(p) || p.length < 2) continue;
        const x = Number(p[0]);
        const y = Number(p[1]);
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        if (out.length > 0) {
          const prev = out[out.length - 1];
          if (Math.hypot(x - prev[0], y - prev[1]) <= tol) continue;
        }
        out.push([x, y]);
      }
      while (
        out.length > 2 &&
        Math.hypot(out[0][0] - out[out.length - 1][0], out[0][1] - out[out.length - 1][1]) <= tol
      ) {
        out.pop();
      }
      return out;
    }

    function ensureCCW(pts) {
      let clean = dedupePolygon(pts, 1e-4);
      if (clean.length < 3) return clean;
      if (polygonSignedArea(clean) < 0) {
        clean = clean.slice().reverse();
      }
      return clean;
    }

    function getLiveBoardPayload(explicitSource) {
      if (explicitSource && typeof explicitSource === 'object') {
        return unwrapScenePayload(explicitSource);
      }
      if (moduleState.customBoardSource && typeof moduleState.customBoardSource === 'object') {
        return unwrapScenePayload(moduleState.customBoardSource);
      }
      let sc = null;
      if (typeof currentPcbScene === 'function') {
        sc = currentPcbScene();
      }
      if (!sc && typeof state !== 'undefined' && state && state.pcbScene) {
        sc = state.pcbScene;
      }
      if (!sc && typeof window !== 'undefined' && window.state && window.state.pcbScene) {
        sc = window.state.pcbScene;
      }
      if (!sc || typeof sc !== 'object' || !Array.isArray(sc.bbox_mm) || sc.bbox_mm.length !== 4) {
        return null;
      }
      return unwrapScenePayload(sc);
    }

    function unwrapScenePayload(raw) {
      if (!raw || typeof raw !== 'object') return null;
      const scene = (raw.scene && typeof raw.scene === 'object') ? raw.scene : raw;
      if (!Array.isArray(scene.bbox_mm) || scene.bbox_mm.length !== 4) return null;
      const b = scene.bbox_mm.map(Number);
      if (!b.every(Number.isFinite) || b[2] <= b[0] || b[3] <= b[1]) return null;

      let fallbackName = '';
      if (typeof state !== 'undefined' && state) {
        fallbackName = state.boardName
          || (state.boardSummary && state.boardSummary.board_name)
          || state.filename
          || '';
      }
      const boardName = raw.boardName
        || raw.board_name
        || (raw.metadata && raw.metadata.name)
        || scene.board_name
        || fallbackName
        || 'PCB_Board';

      return {
        boardName: String(boardName),
        scene,
        components3d: Array.isArray(raw.components3d) ? raw.components3d : null,
        panelCutouts: Array.isArray(raw.panelCutouts) ? raw.panelCutouts : null,
      };
    }

    // Optional live EasyEDA Pro component attribute probe for footprint / 3D height enrichment
    async function probeHostEdaComponentAttrs() {
      if (moduleState.edaProbeInFlight) return;
      const edaObj = (typeof window !== 'undefined' && window.eda) ? window.eda : null;
      if (!edaObj || !edaObj.pcb_PrimitiveComponent || typeof edaObj.pcb_PrimitiveComponent.getAll !== 'function') {
        return;
      }
      moduleState.edaProbeInFlight = true;
      try {
        const list = (await edaObj.pcb_PrimitiveComponent.getAll()) || [];
        const map = Object.create(null);
        for (let i = 0; i < list.length; i += 1) {
          const c = list[i];
          if (!c) continue;
          const ref = String(
            typeof c.getState_Designator === 'function' ? c.getState_Designator() : (c.designator || '')
          ).trim();
          if (!ref) continue;
          const other = typeof c.getState_OtherProperty === 'function'
            ? (c.getState_OtherProperty() || {})
            : (c.otherProperty || {});
          const modelTitle = String(other['3D Model Title'] || c.model3dTitle || '');
          let parsedH = null;
          const mH = /(?:^|[-_])H(\d+(?:\.\d+)?)/i.exec(modelTitle);
          if (mH) {
            const hv = parseFloat(mH[1]);
            if (hv > 0.1 && hv < 80) parsedH = hv;
          }
          map[ref] = {
            footprint: String(other.FootprintName || other.Package || c.footprintName || ''),
            value: String(other.Value || other.Comment || c.value || ''),
            heightMm: parsedH,
          };
        }
        moduleState.edaAttrByRef = map;
        moduleState.boardSig = '';
        if (isOpen()) {
          ensureBoardModel(true);
          renderModalUi();
        }
      } catch (_e) {
        // Host SDK unavailable or read restricted; scene geometry alone remains authoritative
      } finally {
        moduleState.edaProbeInFlight = false;
      }
    }

    function classifySideFromLayer(layerStr) {
      const s = String(layerStr || '').trim().toLowerCase();
      if (!s) return 'top';
      if (s.indexOf('multi') >= 0 || s.indexOf('both') >= 0 || s.indexOf('all') >= 0 || s.indexOf('through') >= 0) {
        return 'both';
      }
      if (s.indexOf('bottom') >= 0 || s === 'b.cu' || s.indexOf('底') >= 0 || s === 'back' || s === '2') {
        return 'bottom';
      }
      return 'top';
    }

    function parseFootprintBodyDims(fpStr, fallbackW, fallbackH) {
      const s = String(fpStr || '');
      let bl = 0;
      let bw = 0;
      const mL = /(?:^|[-_])L(\d+(?:\.\d+)?)/i.exec(s);
      const mW = /(?:^|[-_])W(\d+(?:\.\d+)?)/i.exec(s);
      if (mL && mW) {
        bl = parseFloat(mL[1]);
        bw = parseFloat(mW[1]);
      } else {
        const mDim = /(?:^|[_-])(\d+(?:\.\d+)?)[xX×](\d+(?:\.\d+)?)(?:[xX×_-]|$)/.exec(s);
        if (mDim) {
          bl = parseFloat(mDim[1]);
          bw = parseFloat(mDim[2]);
        }
      }
      if (bl > 0.4 && bw > 0.4 && bl < 180 && bw < 180) {
        const fw = Number(fallbackW) || bl;
        const fh = Number(fallbackH) || bw;
        if ((fw >= fh && bl >= bw) || (fw < fh && bl < bw)) {
          return { w: bl, h: bw };
        }
        return { w: bw, h: bl };
      }
      return {
        w: Math.max(1.0, Number(fallbackW) || 2.4),
        h: Math.max(1.0, Number(fallbackH) || 2.4),
      };
    }

    function computeProportionalLedSizing(fpUp, valUp, compW, compH, padCount, drillCount) {
      const token = fpUp + ' ' + valUp;
      const fw = Math.max(1.0, Number(compW) || 2.2);
      const fh = Math.max(1.0, Number(compH) || 2.2);
      const parsed = parseFootprintBodyDims(fpUp, fw, fh);

      // THT multi-pin LED bar / array (e.g. 4-pin THT bi-color / status bar 5.4 x 12.2 mm)
      if (drillCount >= 3 && Math.max(fw, fh) >= 7.5) {
        return {
          shape: 'rect',
          d: roundN(Math.max(fw, fh), 2),
          w: roundN(clampNum(fw * 0.92, 3.0, 24.0), 2),
          h: roundN(clampNum(fh * 0.92, 3.0, 24.0), 2),
          heightMm: 6.5,
          desc: '多脚直插指示灯组',
        };
      }

      // Standard round THT 3mm / 5mm LEDs (2-pin, 3-pin, 4-pin RGB THT)
      if (/5MM|BD5\.0|D5\.0/.test(token)) {
        return { shape: 'circle', d: 5.2, w: 5.2, h: 5.2, heightMm: 8.5, desc: '5mm 直插指示灯' };
      }
      if (/3MM|BD3\.0|D3\.0|LED-TH/.test(token) || drillCount >= 2) {
        return { shape: 'circle', d: 3.2, w: 3.2, h: 3.2, heightMm: 5.5, desc: '3mm 直插指示灯' };
      }

      // Addressable & Multi-pad RGB SMD LEDs (5050 / WS2812 / SK6812 / APA102 / 3535 / 3528 / 2835 / 2020 / 1615 / 0606 / 0404)
      if (/5050|WS2812|SK6812|APA102/.test(token)) {
        return { shape: 'rect', d: 5.2, w: 5.2, h: 5.2, heightMm: 1.6, desc: 'RGB 彩灯 (5050)' };
      }
      if (/3535/.test(token)) {
        return { shape: 'rect', d: 3.7, w: 3.7, h: 3.7, heightMm: 1.5, desc: 'RGB 彩灯 (3535)' };
      }
      if (/3528|2835/.test(token)) {
        const isHoriz = fw >= fh;
        return {
          shape: 'rect',
          d: 3.6,
          w: isHoriz ? 3.7 : 3.0,
          h: isHoriz ? 3.0 : 3.7,
          heightMm: 1.5,
          desc: padCount >= 4 ? 'RGB 指示灯 (3528)' : '贴片指示灯 (3528)',
        };
      }
      if (/2020/.test(token) || (padCount >= 4 && Math.max(parsed.w, parsed.h) >= 1.9 && Math.max(parsed.w, parsed.h) <= 2.4)) {
        return { shape: 'circle', d: 2.6, w: 2.4, h: 2.4, heightMm: 1.0, desc: 'RGB 指示灯 (2020)' };
      }
      if (/1615|0606/.test(token) || (padCount >= 3 && Math.max(parsed.w, parsed.h) >= 1.4 && Math.max(parsed.w, parsed.h) < 1.9)) {
        return { shape: 'circle', d: 2.2, w: 2.0, h: 1.9, heightMm: 0.8, desc: '多脚 RGB 指示灯' };
      }
      if (/0404/.test(token)) {
        return { shape: 'circle', d: 1.8, w: 1.6, h: 1.6, heightMm: 0.6, desc: '微型 RGB 指示灯' };
      }

      // Generic multi-pad (3p / 4p / 6p) SMD LED proportional to actual body size
      if (padCount >= 3) {
        const mw = clampNum(parsed.w + 0.3, 2.0, 10.0);
        const mh = clampNum(parsed.h + 0.3, 2.0, 10.0);
        const useRect = Math.max(mw, mh) >= 3.0;
        return {
          shape: useRect ? 'rect' : 'circle',
          d: roundN(Math.max(mw, mh), 2),
          w: roundN(mw, 2),
          h: roundN(mh, 2),
          heightMm: 1.2,
          desc: '多脚 RGB/双色指示灯',
        };
      }

      // Side-emitting SMD LED (elongated narrow package e.g. 99-218UMC 1.8x5.1 mm)
      if (/99-218|SIDE[-_]?LED/.test(token) || (Math.max(fw, fh) >= 4.9 && Math.max(fw, fh) / Math.max(0.5, Math.min(fw, fh)) >= 2.6)) {
        const sw = clampNum(fw < fh ? fw + 0.2 : fw * 0.72, 1.8, 6.0);
        const sh = clampNum(fh > fw ? fh * 0.72 : fh + 0.2, 1.8, 6.0);
        return { shape: 'slot', d: roundN(Math.max(sw, sh), 2), w: roundN(sw, 2), h: roundN(sh, 2), heightMm: 1.4, desc: '侧发光指示灯' };
      }

      // Standard 2-pad SMD packages (1206 / 0805 / 0603 / 0402)
      if (/1206/.test(token) || Math.max(parsed.w, parsed.h) >= 3.0) {
        return { shape: 'circle', d: 3.0, w: 3.2, h: 2.0, heightMm: 1.1, desc: '状态指示灯 (1206)' };
      }
      if (/0805/.test(token) || ( /(?:^|[-_])L2\.0/.test(fpUp) )) {
        return { shape: 'circle', d: 2.4, w: 2.4, h: 1.8, heightMm: 0.9, desc: '状态指示灯 (0805)' };
      }
      if (/0402/.test(token) || ( /(?:^|[-_])L1\.0/.test(fpUp) )) {
        return { shape: 'circle', d: 1.8, w: 1.8, h: 1.4, heightMm: 0.6, desc: /RGB/.test(valUp) ? 'RGB 指示灯 (0402)' : '状态指示灯 (0402)' };
      }
      return { shape: 'circle', d: 2.2, w: 2.2, h: 1.8, heightMm: 0.8, desc: '状态指示灯' };
    }

    function detectComponentCutoutProfile(comp, comp3d, padStats, edaAttr) {
      const ref = String(comp.ref || comp.refdes || '').trim();
      const refUp = ref.toUpperCase();
      const fp = String(
        comp.footprint_name || comp.footprint || (comp3d && comp3d.footprint) || (edaAttr && edaAttr.footprint) || ''
      ).trim();
      const fpUp = fp.toUpperCase();
      const val = String(comp.value || (comp3d && comp3d.value) || (edaAttr && edaAttr.value) || '').trim();
      const valUp = val.toUpperCase();
      const token = fpUp + ' ' + valUp;
      const c3Cat = String((comp3d && comp3d.category) || '').trim().toLowerCase();
      const rawH = comp.estimatedHeightMm
        || (comp3d && (comp3d.estimatedHeightMm || comp3d.heightMm || comp3d.height))
        || (edaAttr && edaAttr.heightMm);
      const explicitH = Number(rawH);
      const padCount = padStats ? padStats.count : 0;
      const drillCount = padStats ? padStats.drillCount : 0;
      const maxDrill = padStats ? padStats.maxDrill : 0;

      // Exclude fiducials, net ties, and tiny solder-bridge jumper pads
      if (/^(FID|MARK|NT)\d*/.test(refUp) || /FIDUCIAL|NET[-_]?TIE|跳线焊盘|SOLDER[-_]?JUMPER/.test(token)) {
        return null;
      }

      // Optional test-point probe holes (must run BEFORE button/hole rules so fp="测试点" on SW1 stays unchecked!)
      if (
        /^TP\d+$/.test(refUp) ||
        /TEST[-_]?POINT|测试点|GEN_TP/.test(fpUp) ||
        (padCount === 1 && /^BOOT\d*$/i.test(refUp) && Math.max(Number(comp.w) || 0, Number(comp.h) || 0) <= 2.2)
      ) {
        return {
          cat: 'hole',
          defaultShape: 'circle',
          baseD: 1.5,
          baseW: 1.5,
          baseH: 1.5,
          heightMm: 0.15,
          defaultChecked: false,
          exemptFromHeightFilter: true,
          applyTolerance: false,
          isSideEntryPort: false,
          sideOverride: null,
          desc: '测试点探针孔 (按需勾选)',
        };
      }

      // 1. Mounting Hole components (including Chinese M2/M3/M4 screw & M3Via/M4Via footprints)
      const isHeaderOrConnFp = /HDR|HEADER|PIN|CONN|IDC|SWD|JTAG|USB|FPC|XH|PH|GH125|JST|SOCKET|RJ45|RJP-|LPJ\d|XT30|XT60|KF301|KF2510|WJ500|HT396|J_2\.54/.test(fpUp);
      if (
        c3Cat === 'hole' ||
        c3Cat === 'mounting_hole' ||
        (!isHeaderOrConnFp && (
          /^(MH|HOLE|MP|SCREW)\d*$/.test(refUp) ||
          /MOUNT.*HOLE|MOUNTINGHOLE|NPTH|^HOLE|^M[23456](?:[-_.]|螺丝|定位|圆|VIA|$)|螺丝孔|机械孔|定位孔/.test(fpUp)
        ))
      ) {
        let hd = maxDrill >= 1.6 ? maxDrill : Math.min(Number(comp.w) || 3.2, Number(comp.h) || 3.2);
        if (/M2\.5/.test(token)) hd = 2.7;
        else if (/M2(?:[^0-9.]|$)/.test(token)) hd = 2.2;
        else if (/M3/.test(token)) hd = 3.2;
        else if (/M4/.test(token)) hd = 4.3;
        else if (/M5/.test(token)) hd = 5.3;
        else hd = clampNum(hd, 1.8, 6.5);
        return {
          cat: 'hole',
          defaultShape: 'circle',
          baseD: roundN(hd, 2),
          baseW: roundN(hd, 2),
          baseH: roundN(hd, 2),
          heightMm: null,
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: false,
          isSideEntryPort: false,
          sideOverride: 'both',
          desc: val || '安装通孔',
        };
      }

      // 2. OLED / TFT / LCD / IPS / 7-Segment Display Windows (MUST run BEFORE generic LED rule!)
      const isDisplay =
        padCount >= 4 && (
          /OLED|TFT|LCD|LED[-_]?SEG|SEG[-_]?TH|GC9D01|ST7735|ST7789|ILI9341|SSD1306|12864|135X240|240X240|\d\.\d{1,2}\s*寸|\d\.\d{1,2}[-_]?IPS/.test(token) ||
          /^(OLED|TFT|LCD|DISP)\d*[-_]?\d*$/.test(refUp)
        );
      if (isDisplay) {
        let dw = Math.max(2.0, Number(comp.w) || 24.0);
        let dh = Math.max(2.0, Number(comp.h) || 14.0);
        // If soldered FPC TFT footprint only captured the narrow FPC pad strip, expand minor axis to screen window
        if (Math.min(dw, dh) < 4.5 && /0\.96|0\.99|1\.14|1\.3|1\.47|TFT|IPS|OLED/.test(token)) {
          if (dw < dh) dw = 14.0;
          else dh = 14.0;
          if (Math.max(dw, dh) < 18.0) {
            if (dh >= dw) dh = 24.0;
            else dw = 24.0;
          }
        } else {
          const parsedDisp = parseFootprintBodyDims(fp, dw, dh);
          if (parsedDisp.w >= 8.0 && parsedDisp.h >= 6.0) {
            dw = parsedDisp.w;
            dh = parsedDisp.h;
          }
        }
        return {
          cat: 'led',
          defaultShape: 'rect',
          baseD: roundN(Math.max(dw, dh), 2),
          baseW: roundN(dw, 2),
          baseH: roundN(dh, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : 2.2,
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: true,
          isSideEntryPort: false,
          sideOverride: null,
          desc: val ? ('显示屏视窗 · ' + val) : '显示屏观察窗',
        };
      }

      // 3. Optical ToF / IR / Ambient Light Sensors (e.g. VL53L0X / APDS-9960 / VEML7700)
      if (/OPTO[-_]|VL53L\d|VL6180|APDS[-_]?99|VEML\d|BH1750|TSOP\d|IRM[-_]/.test(token)) {
        const optBody = parseFootprintBodyDims(fp, comp.w, comp.h);
        return {
          cat: 'led',
          defaultShape: 'rect',
          baseD: roundN(Math.max(optBody.w, optBody.h), 2),
          baseW: roundN(clampNum(optBody.w, 2.0, 12.0), 2),
          baseH: roundN(clampNum(optBody.h, 2.0, 12.0), 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : 1.2,
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: true,
          isSideEntryPort: false,
          sideOverride: null,
          desc: '光学传感器视窗',
        };
      }

      // 4. Rotary Encoders (EC11 / EC12) & Potentiometers (RK09 rotary shaft / 3296W trimpot)
      if (/EC11|EC12|ROTARY[-_]?ENC/.test(token)) {
        return {
          cat: 'switch',
          defaultShape: 'circle',
          baseD: 7.4,
          baseW: 12.0,
          baseH: 12.5,
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : 15.0,
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: false,
          sideOverride: null,
          desc: 'EC11 旋转编码器轴孔',
        };
      }
      if (/RES-ADJ|RK09|RV09|WH148|3296W|3362P|POTENTIOMETER|电位器/.test(token)) {
        const isRotaryShaft = /RK09|RV09|WH148/.test(token) || Math.max(Number(comp.w) || 0, Number(comp.h) || 0) >= 16.0;
        const potD = isRotaryShaft ? 7.2 : 2.8;
        return {
          cat: 'switch',
          defaultShape: 'circle',
          baseD: potD,
          baseW: roundN(Number(comp.w) || potD, 2),
          baseH: roundN(Number(comp.h) || potD, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : (isRotaryShaft ? 12.0 : 9.5),
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: isRotaryShaft,
          sideOverride: null,
          desc: isRotaryShaft ? '旋转电位器轴孔' : '微调电位器调校孔',
        };
      }

      // 5. Buzzers & Acoustic Ports (acoustic sound vent hole centered on buzzer)
      if (/^BUZ[-_]|BUZZER|^BUZ\d*$|蜂鸣器/.test(fpUp + ' ' + refUp + ' ' + valUp)) {
        const buzSpan = Math.min(Number(comp.w) || 5.0, Number(comp.h) || 5.0);
        const ventD = roundN(clampNum(buzSpan * 0.42, 2.4, 4.8), 2);
        return {
          cat: 'hole',
          defaultShape: 'circle',
          baseD: ventD,
          baseW: ventD,
          baseH: ventD,
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : 3.5,
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: false,
          isSideEntryPort: false,
          sideOverride: null,
          desc: '蜂鸣器透音孔',
        };
      }

      // 6. Slide / Toggle / DIP / Thumbwheel / 5-Way Switches (check BEFORE tactile buttons!)
      const isSlideOrDip =
        c3Cat === 'switch' ||
        /SLIDE|TOGGLE|ROCKER|DIP[-_]?SW|DSHP\d+|SIQ-02|TM-2023|MSK|SS-12|SK12|PCM12|拨动|拨码|船型|波轮/.test(token) ||
        (/^SW\d+$/.test(refUp) && padCount >= 6) ||
        (/^(K|S)\d+$/.test(refUp) && !/KEY|TACT|BTN|RESET|BOOT/.test(token));
      if (isSlideOrDip) {
        const swBody = parseFootprintBodyDims(fp, comp.w, comp.h);
        return {
          cat: 'switch',
          defaultShape: 'rect',
          baseD: roundN(Math.max(swBody.w, swBody.h), 2),
          baseW: roundN(swBody.w, 2),
          baseH: roundN(swBody.h, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : 4.2,
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: /SS-12|SK12|MSK|SIQ-02|SLIDE|拨动|波轮/.test(token),
          sideOverride: null,
          desc: /DSHP|DIP/.test(token) || padCount >= 6 ? 'DIP 拨码开关' : (val || '拨动/功能开关'),
        };
      }

      // 7. Tactile Push Buttons (Top & Side-actuated Reset / Boot / IAP / Key)
      const isButton =
        c3Cat === 'button' ||
        /^(SW|KEY|BTN|RST|RESET)\d*$/.test(refUp) ||
        /KEY[_-]|TACT|PUSH[-_]?BTN|SW[-_]?SMD|SW[-_]?TH|B3F|EVQ|TS-[A-Z0-9]|K2-|YTSB|TOGO_MODE/.test(fpUp);
      if (isButton) {
        const btnBody = parseFootprintBodyDims(fp, comp.w, comp.h);
        const isSideBtn = /SIDE|卧贴|侧按|W2\.5-LS9|YTSB/.test(token);
        const plungerD = clampNum(Math.min(btnBody.w, btnBody.h) * 0.96, 2.8, 4.8);
        return {
          cat: 'button',
          defaultShape: isSideBtn ? 'rect' : 'circle',
          baseD: roundN(plungerD, 2),
          baseW: roundN(btnBody.w, 2),
          baseH: roundN(btnBody.h, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : 2.6,
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: isSideBtn,
          sideOverride: null,
          desc: val ? ('按键 · ' + val) : (isSideBtn ? '侧按轻触开关' : '轻触按键'),
        };
      }

      // 8. Status & Multi-Pad RGB LEDs (package-proportional sizing; exclude TVS / Schottky / DO-214 diodes)
      const isPowerOrTvsDiode = /TVS|ESD|SCHOTTKY|SS1[246]|SS2[24]|SS3[24]|1N4148|1N400|1N581|B5819|BAT54|USBLC|SRV05|PESD|SMBJ|SMAJ|SMF\d|BZT|ZENER|MMBD|SOD-123|SOD-323|SMA[_-]L\d|SMB[_-]L\d|SMC[_-]L\d/.test(
        token
      );
      const isLed =
        !isPowerOrTvsDiode &&
        (c3Cat === 'led' ||
          /^LED\d*$/.test(refUp) ||
          /LED|WS2812|SK6812|APA102|RGB/.test(token) ||
          (/^D\d+$/.test(refUp) && /(RED|GRN|GREEN|BLU|BLUE|YEL|PWR|ACT|RUN|STAT|CON|TX|RX)/.test(valUp)));
      if (isLed) {
        const ledSpec = computeProportionalLedSizing(fpUp, valUp, comp.w, comp.h, padCount, drillCount);
        return {
          cat: 'led',
          defaultShape: ledSpec.shape,
          baseD: ledSpec.d,
          baseW: ledSpec.w,
          baseH: ledSpec.h,
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : ledSpec.heightMm,
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: true,
          isSideEntryPort: false,
          sideOverride: null,
          desc: val && !/=\{/.test(val) ? (ledSpec.desc + ' · ' + val) : ledSpec.desc,
        };
      }

      // 9. Exclude non-connector IC / transistor / passive / crystal / battery / relay packages before connector rules
      if (
        /^(SOP|SOIC|SO-\d|ESOP|SSOP|TSSOP|MSOP|VSSOP|WSON|DFN|QFN|QFP|LQFP|TQFP|BGA|LGA|SOT-\d|TSOT|SC-70|TO-220|TO-252|TO-263|TO-92|DIP-\d+_L|CAP-TH|CAP-SMD|IND-SMD|IND-TH|OSC-SMD|OSC-TH|CRYSTAL|HC-49|XFMR|RELAY-|BAT-TH|BAT-SMD|ANT-SMD|F0402|F0603|F0805|F1206|F1812|F2410)/i.test(fp) ||
        /^SMA[_-]L\d/i.test(fp)
      ) {
        return null;
      }

      // 10. Connectors & Interfaces (USB-A/B/C, RJ45/MagJack/SFP, HDMI/DP, Audio, SMA/BNC/IPEX/U.FL, TF/SD/SIM, XT30/60/DC/Terminal Blocks, FPC, Headers/JST/IDC)
      const isRfConn =
        /SMA-SMD|SMA-TH|SMA-KE|BWSMA|BNC|IPEX|BWIPX|U\.FL|MMCX/.test(token) ||
        (/^RF\d+$/.test(refUp) && padCount >= 3);
      const isRj45OrSfp =
        /RJ45|8P8C|HR911|HR913|LPJ\d+|RJP-\d+|MAGJACK|SFP/.test(token) ||
        (/^(RJ|LAN_CON)\d*$/.test(refUp) && padCount >= 8);
      const isCardSlot =
        /TF-SMD|TF-PUSH|MICRO[-_]?SD|SD[-_]?CARD|SIM-SMD|SIMCARD|SMN-\d+/.test(token) ||
        (/^(CARD|TF|SD|SIM|SIMCARD)\d*$/i.test(ref) && padCount >= 6);
      const isPowerOrTerm =
        /XT30|XT60|XT90|DC-IN|DC-005|DC-0920|BARREL|KF301|WJ500V|HT396|VH3\.96|B\d+P-VH|PHOENIX|MKDS|CONN-TH_P5\.0|CONN-TH_P3\.96|CONN-TH_P3\.81|CONN-TH_P7\.62/.test(token);
      const isAudioOrVideo = /HDMI|DISPLAYPORT|AUDIO-SMD|AUDIO-TH|PJ-3\d+/.test(token);
      const isUsbConn = /USB|TYPE[-_]?C/.test(refUp + ' ' + token) || c3Cat === 'usb';
      const isFpcOrCarrier = /FPC-SMD|FPC-TH|FFC|EC200M|CARRIERPADS|B2B-/.test(token);
      const isPinOrWireHeader =
        c3Cat === 'header' ||
        c3Cat === 'connector' ||
        /HDR[-_]|HEADER|PIN[-_]?HDR|IDC[-_]|SWD|JTAG|WAFER|XH2\.54|PH2\.0|GH125|GH1\.25|SH1\.0|ZH1\.5|KF2510|A1002|A1257|53261-|HX25035|J_2\.54|CONN-TH_|CONN-SMD_/.test(fpUp) ||
        (/^(CN|CON|J|P|HDR|XS|DC)\d*$/.test(refUp) && padCount >= 1);

      if (isRfConn || isRj45OrSfp || isCardSlot || isPowerOrTerm || isAudioOrVideo || isUsbConn || isFpcOrCarrier || isPinOrWireHeader) {
        const cw = Math.max(2.0, Number(comp.w) || 6.0);
        const ch = Math.max(2.0, Number(comp.h) || 5.0);
        const isSideEntryPort = Boolean(
          isUsbConn || isRj45OrSfp || isCardSlot || isPowerOrTerm || isAudioOrVideo || isRfConn ||
          /[-_]H[-_]|-R-|RIGHT[-_]?ANGLE|卧贴|弯针|弯角|STRADDLE|2X\d+_SMT/.test(token)
        );
        const isBothSidesHeader = !isUsbConn && !isCardSlot && !isAudioOrVideo && (
          /STRADDLE|2X\d+_SMT/.test(token) ||
          (Boolean(padStats && padStats.hasTop && padStats.hasBottom) && !padStats.hasMulti)
        );

        let estH = 5.0;
        let connDesc = val && !/=\{/.test(val) ? val : '连接器';
        if (Number.isFinite(explicitH) && explicitH > 0) {
          estH = explicitH;
        } else if (isRj45OrSfp) {
          estH = 13.5;
          connDesc = 'RJ45 网络接口';
        } else if (isUsbConn) {
          estH = /USB[-_]?A|USB3|U264|AF90/.test(token) ? 7.0 : 3.26;
          connDesc = /TYPE[-_]?C|USB[-_]?C/.test(token) ? 'Type-C 接口' : (/MICRO/.test(token) ? 'Micro-USB 接口' : 'USB 接口');
        } else if (isAudioOrVideo) {
          estH = /HDMI/.test(token) ? 6.2 : 5.0;
          connDesc = /HDMI/.test(token) ? 'HDMI 接口' : '音频接口';
        } else if (isRfConn) {
          estH = /IPEX|BWIPX|U\.FL/.test(token) ? 1.6 : 6.5;
          connDesc = /IPEX|BWIPX|U\.FL/.test(token) ? 'IPEX/U.FL 射频座' : 'SMA 射频接口';
        } else if (isCardSlot) {
          estH = 1.9;
          connDesc = /SIM/.test(token + refUp) ? 'SIM 卡槽' : 'TF/SD 存储卡槽';
        } else if (isPowerOrTerm) {
          estH = 10.5;
          connDesc = /XT60|XT30/.test(token) ? 'XT 电源接口' : (/DC-/.test(token) ? 'DC 电源插座' : '接线端子');
        } else if (isFpcOrCarrier) {
          estH = 2.2;
          connDesc = /FPC|FFC/.test(token) ? 'FPC 排线座' : '板对板接口';
        } else {
          estH = 6.5;
          connDesc = /IDC/.test(token) ? 'IDC 牛角座' : (/XH|PH|GH|SH|WAFER|KF2510|53261|A1002|A1257|HX25035/.test(token) ? '线对板插座' : '排针/排母接口');
        }

        return {
          cat: 'connector',
          defaultShape: 'rect',
          baseD: roundN(Math.max(cw, ch), 2),
          baseW: roundN(cw, 2),
          baseH: roundN(ch, 2),
          heightMm: estH,
          defaultChecked: true,
          exemptFromHeightFilter: isCardSlot || (/IPEX|BWIPX|U\.FL/.test(token)),
          applyTolerance: true,
          isSideEntryPort,
          sideOverride: isBothSidesHeader ? 'both' : null,
          desc: connDesc,
        };
      }

      return null;
    }

    function evaluateEdgeOverhang(localX, localY, w, h, boardW, boardH, cat, isSideEntryPort) {
      if (cat !== 'connector' && cat !== 'switch' && cat !== 'button') {
        return { isEdgeNotch: false, edge: null, overhangMm: 0 };
      }
      const candidates = [
        { edge: 'left', gap: localX - w * 0.5 },
        { edge: 'right', gap: boardW - (localX + w * 0.5) },
        { edge: 'bottom', gap: localY - h * 0.5 },
        { edge: 'top', gap: boardH - (localY + h * 0.5) },
      ];
      candidates.sort((a, b) => a.gap - b.gap);
      const best = candidates[0];

      const spanRatio = (best.edge === 'top' || best.edge === 'bottom')
        ? (w / Math.max(1, boardW))
        : (h / Math.max(1, boardH));
      let threshold = 0.25;
      if (cat === 'connector') {
        if (spanRatio > 0.72) threshold = -0.05;
        else if (isSideEntryPort !== false) threshold = 1.2;
        else threshold = 0.15;
      } else if (isSideEntryPort) {
        threshold = 0.85;
      }

      if (best.gap <= threshold) {
        return {
          isEdgeNotch: true,
          edge: best.edge,
          overhangMm: roundN(Math.max(0, -best.gap), 2),
          edgeGapMm: roundN(best.gap, 2),
        };
      }
      return { isEdgeNotch: false, edge: null, overhangMm: 0 };
    }

    function recognizeCutouts(boardSource) {
      const payload = getLiveBoardPayload(boardSource);
      if (!payload) return null;

      const sc = payload.scene;
      const bbox = sc.bbox_mm.map(Number);
      const minX = bbox[0];
      const minY = bbox[1];
      const maxX = bbox[2];
      const maxY = bbox[3];
      const boardW = roundN(maxX - minX, 3);
      const boardH = roundN(maxY - minY, 3);

      const rawExt = (sc.outline && Array.isArray(sc.outline.exterior) && sc.outline.exterior.length >= 3)
        ? sc.outline.exterior.map((pt) => [Number(pt[0]) - minX, Number(pt[1]) - minY])
        : [[0, 0], [boardW, 0], [boardW, boardH], [0, boardH]];
      let exteriorLocal = ensureCCW(rawExt);
      if (exteriorLocal.length < 3) {
        exteriorLocal = [[0, 0], [boardW, 0], [boardW, boardH], [0, boardH]];
      }

      const c3dByRef = Object.create(null);
      if (Array.isArray(payload.components3d)) {
        for (let i = 0; i < payload.components3d.length; i += 1) {
          const c3 = payload.components3d[i];
          const r3 = c3 && String(c3.ref || c3.refdes || '').trim();
          if (r3) c3dByRef[r3] = c3;
        }
      }

      // Track per-component pad layer occupancy, total pad count, and drill sizes
      const padStatsByRef = Object.create(null);
      const compByRef = Object.create(null);
      const compsList = Array.isArray(sc.components) ? sc.components : [];
      for (let ci0 = 0; ci0 < compsList.length; ci0 += 1) {
        const c0 = compsList[ci0];
        const r0 = c0 && String(c0.ref || c0.refdes || '').trim();
        if (r0) compByRef[r0] = c0;
      }

      const pads = Array.isArray(sc.pads) ? sc.pads : [];
      for (let pi = 0; pi < pads.length; pi += 1) {
        const pad = pads[pi];
        if (!pad || !pad.ref) continue;
        const pRef = String(pad.ref).trim();
        if (!padStatsByRef[pRef]) {
          padStatsByRef[pRef] = { hasTop: false, hasBottom: false, hasMulti: false, count: 0, drillCount: 0, maxDrill: 0 };
        }
        const ps = padStatsByRef[pRef];
        ps.count += 1;
        const dVal = Number(pad.drill) || 0;
        if (dVal > 0 || (pad.drill_outline && pad.drill_outline.length >= 3)) {
          ps.drillCount += 1;
          if (dVal > ps.maxDrill) ps.maxDrill = dVal;
        }
        const lSide = classifySideFromLayer(pad.layer);
        if (dVal > 0 || (pad.drill_outline && pad.drill_outline.length >= 3) || lSide === 'both') {
          ps.hasMulti = true;
        } else if (lSide === 'top') {
          ps.hasTop = true;
        } else if (lSide === 'bottom') {
          ps.hasBottom = true;
        }
      }

      function buildCutoutRecord(rec) {
        const bD = roundN(Math.max(0.8, Number(rec.baseD) || 2.2), 2);
        const bW = roundN(Math.max(0.8, Number(rec.baseW) || bD), 2);
        const bH = roundN(Math.max(0.8, Number(rec.baseH) || bD), 2);
        const lxVal = roundN(rec.localX, 3);
        const lyVal = roundN(rec.localY, 3);
        const shapeCompat = rec.defaultShape === 'notch' ? 'edge_notch' : rec.defaultShape;
        return {
          id: rec.id,
          ref: rec.ref,
          label: rec.ref,
          cat: rec.cat,
          side: rec.side,
          localX: lxVal,
          localY: lyVal,
          x: roundN(minX + lxVal, 3),
          y: roundN(minY + lyVal, 3),
          baseD: bD,
          baseW: bW,
          baseH: bH,
          d: bD,
          r: roundN(bD * 0.5, 3),
          w: bW,
          h: bH,
          shape: shapeCompat,
          defaultShape: rec.defaultShape,
          defaultChecked: rec.defaultChecked !== false,
          exemptFromHeightFilter: Boolean(rec.exemptFromHeightFilter),
          applyTolerance: rec.applyTolerance !== false,
          heightMm: rec.heightMm == null ? null : Number(rec.heightMm),
          isEdgeOverhang: Boolean(rec.isEdgeOverhang),
          overhangEdge: rec.overhangEdge || null,
          overhangMm: rec.overhangMm || 0,
          desc: rec.desc,
        };
      }

      const cutouts = [];
      const seenRefs = Object.create(null);
      const holeCenters = [];

      function addHoleDedupeCheck(lx, ly) {
        for (let hi = 0; hi < holeCenters.length; hi += 1) {
          if (Math.hypot(lx - holeCenters[hi][0], ly - holeCenters[hi][1]) < 0.6) return false;
        }
        holeCenters.push([lx, ly]);
        return true;
      }

      // 1. Honor explicit panelCutouts metadata when provided alongside scene
      if (Array.isArray(payload.panelCutouts) && payload.panelCutouts.length > 0) {
        for (let pci = 0; pci < payload.panelCutouts.length; pci += 1) {
          const pc = payload.panelCutouts[pci];
          if (!pc || typeof pc !== 'object') continue;
          const pcRef = String(pc.ref || pc.refdes || pc.id || pc.label || ('CUT' + (pci + 1))).trim();
          const rawCat = String(pc.cat || pc.category || 'connector').toLowerCase();
          const normCat = (rawCat === 'usb' || rawCat === 'header') ? 'connector'
            : ((rawCat === 'mounting_hole' || rawCat === 'drill') ? 'hole'
            : (CAT_NAMES[rawCat] ? rawCat : 'connector'));
          const pcLocalX = Number(pc.localX != null ? pc.localX : (Number(pc.x) - minX));
          const pcLocalY = Number(pc.localY != null ? pc.localY : (Number(pc.y) - minY));
          if (!Number.isFinite(pcLocalX) || !Number.isFinite(pcLocalY)) continue;
          const pcW = Number(pc.w || pc.width || (pc.r ? pc.r * 2 : pc.d) || 3.2);
          const pcH = Number(pc.h || pc.height || (pc.r ? pc.r * 2 : pc.d) || 3.2);
          const pcD = Number(pc.d || pc.diameter || (pc.r ? pc.r * 2 : Math.min(pcW, pcH)));
          const c3Match = c3dByRef[pcRef] || null;
          const pcHeight = pc.heightMm !== undefined ? pc.heightMm
            : (pc.estimatedHeightMm !== undefined ? pc.estimatedHeightMm
            : (c3Match && c3Match.estimatedHeightMm !== undefined ? c3Match.estimatedHeightMm
            : (normCat === 'hole' ? null : (normCat === 'led' ? 0.8 : 3.5))));

          const ov = evaluateEdgeOverhang(pcLocalX, pcLocalY, pcW, pcH, boardW, boardH, normCat);
          const effEdge = pc.edge || pc.overhangEdge || ov.edge || null;
          const effOverhangMm = roundN(Math.max(ov.overhangMm || 0, Number(pc.overhangMm) || 0), 2);
          const rawShape = String(pc.shape || '').toLowerCase();
          const normShape = (
            rawShape === 'notch' || rawShape === 'edge_notch' || rawShape === 'edge-notch' ||
            pc.isEdgeOverhang || pc.edgeOverhang || ov.isEdgeNotch
          ) ? 'notch'
            : (rawShape === 'slot' || rawShape === 'oval' ? 'slot'
            : (rawShape === 'circle' || rawShape === 'round' ? 'circle'
            : (rawShape === 'rect' || rawShape === 'rectangle' ? 'rect'
            : (normCat === 'hole' || normCat === 'led' || normCat === 'button' ? 'circle' : 'rect'))));

          let pcSide = String(pc.side || '').toLowerCase();
          if (pcSide !== 'top' && pcSide !== 'bottom' && pcSide !== 'both') {
            pcSide = normCat === 'hole' ? 'both' : classifySideFromLayer(pc.layer || (c3Match && c3Match.layer));
          }

          const noteParts = [];
          if (pc.label && pc.label !== pcRef) {
            noteParts.push(String(pc.label).replace(new RegExp('^' + pcRef + '\\s*'), ''));
          } else if (pc.desc) {
            noteParts.push(String(pc.desc));
          }
          if (ov.isEdgeNotch || normShape === 'notch') {
            const edgeTag = EDGE_NAMES[effEdge || 'left'] || '板边';
            noteParts.push(effOverhangMm > 0.05 ? (edgeTag + '外伸 ' + effOverhangMm.toFixed(1) + ' mm') : (edgeTag + '贴边豁口'));
          }

          seenRefs[pcRef] = true;
          if (normCat === 'hole') addHoleDedupeCheck(pcLocalX, pcLocalY);
          cutouts.push(buildCutoutRecord({
            id: String(pc.id || ('cut_' + pcRef + '_' + pci)),
            ref: pcRef,
            cat: normCat,
            side: pcSide,
            localX: pcLocalX,
            localY: pcLocalY,
            baseD: pcD,
            baseW: pcW,
            baseH: pcH,
            defaultShape: normShape,
            defaultChecked: pc.defaultChecked !== false,
            exemptFromHeightFilter: pc.exemptFromHeightFilter !== undefined
              ? Boolean(pc.exemptFromHeightFilter)
              : (normCat === 'hole' || normCat === 'led'),
            applyTolerance: pc.applyTolerance !== undefined
              ? Boolean(pc.applyTolerance)
              : (normCat !== 'hole'),
            heightMm: pcHeight == null ? null : Number(pcHeight),
            isEdgeOverhang: Boolean(ov.isEdgeNotch || normShape === 'notch'),
            overhangEdge: effEdge,
            overhangMm: effOverhangMm,
            desc: noteParts.filter(Boolean).join(' · ') || CAT_NAMES[normCat],
          }));
        }
      }

      // 2. Dynamic component recognition from build_pcb_scene() components[]
      const comps = compsList;
      for (let ci = 0; ci < comps.length; ci += 1) {
        const comp = comps[ci];
        if (!comp) continue;
        const ref = String(comp.ref || comp.refdes || '').trim();
        if (!ref || seenRefs[ref]) continue;
        const c3d = c3dByRef[ref] || null;
        const edaAttr = moduleState.edaAttrByRef[ref] || null;
        const prof = detectComponentCutoutProfile(comp, c3d, padStatsByRef[ref] || null, edaAttr);
        if (!prof) continue;

        const lx = Number(comp.x) - minX;
        const ly = Number(comp.y) - minY;
        if (!Number.isFinite(lx) || !Number.isFinite(ly)) continue;

        const ovInfo = evaluateEdgeOverhang(lx, ly, prof.baseW, prof.baseH, boardW, boardH, prof.cat, prof.isSideEntryPort);
        const defShape = ovInfo.isEdgeNotch ? 'notch' : prof.defaultShape;
        const side = prof.sideOverride || classifySideFromLayer(comp.layer || (c3d && c3d.layer));

        let descText = prof.desc;
        if (ovInfo.isEdgeNotch) {
          const eName = EDGE_NAMES[ovInfo.edge] || '板边';
          descText += ' · ' + (ovInfo.overhangMm > 0.05 ? (eName + '外伸 ' + ovInfo.overhangMm.toFixed(1) + ' mm') : (eName + '贴边豁口'));
        }

        seenRefs[ref] = true;
        if (prof.cat === 'hole' && prof.defaultChecked !== false) {
          if (!addHoleDedupeCheck(lx, ly)) continue;
        }

        cutouts.push(buildCutoutRecord({
          id: 'cut_' + ref,
          ref,
          cat: prof.cat,
          side,
          localX: lx,
          localY: ly,
          baseD: prof.baseD,
          baseW: prof.baseW,
          baseH: prof.baseH,
          defaultShape: defShape,
          defaultChecked: prof.defaultChecked !== false,
          exemptFromHeightFilter: Boolean(prof.exemptFromHeightFilter),
          applyTolerance: prof.applyTolerance !== false,
          heightMm: prof.heightMm,
          isEdgeOverhang: ovInfo.isEdgeNotch,
          overhangEdge: ovInfo.edge,
          overhangMm: ovInfo.overhangMm,
          desc: descText,
        }));
      }

      // 3. Board Outline Internal Cutouts / Slots (scene.outline.cutouts)
      const ringCutouts = (sc.outline && Array.isArray(sc.outline.cutouts)) ? sc.outline.cutouts : [];
      for (let ri = 0; ri < ringCutouts.length; ri += 1) {
        const ring = ringCutouts[ri];
        if (!Array.isArray(ring) || ring.length < 3) continue;
        let rx0 = Infinity;
        let ry0 = Infinity;
        let rx1 = -Infinity;
        let ry1 = -Infinity;
        for (let k = 0; k < ring.length; k += 1) {
          const px = Number(ring[k][0]) - minX;
          const py = Number(ring[k][1]) - minY;
          if (px < rx0) rx0 = px;
          if (py < ry0) ry0 = py;
          if (px > rx1) rx1 = px;
          if (py > ry1) ry1 = py;
        }
        if (!Number.isFinite(rx0) || rx1 <= rx0 || ry1 <= ry0) continue;
        const rcx = (rx0 + rx1) * 0.5;
        const rcy = (ry0 + ry1) * 0.5;
        const rw = rx1 - rx0;
        const rh = ry1 - ry0;
        if (!addHoleDedupeCheck(rcx, rcy)) continue;
        const isCircleRing = Math.abs(rw - rh) <= 0.35 && ring.length >= 8;
        const isSlotRing = !isCircleRing && (Math.max(rw, rh) / Math.max(0.2, Math.min(rw, rh)) >= 1.55);
        const holeRef = isCircleRing ? ('MH' + (ri + 1)) : ('SLOT' + (ri + 1));
        cutouts.push(buildCutoutRecord({
          id: 'cut_outline_' + ri,
          ref: holeRef,
          cat: 'hole',
          side: 'both',
          localX: rcx,
          localY: rcy,
          baseD: (rw + rh) * 0.5,
          baseW: rw,
          baseH: rh,
          defaultShape: isCircleRing ? 'circle' : (isSlotRing ? 'slot' : 'rect'),
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: false,
          heightMm: null,
          isEdgeOverhang: false,
          overhangEdge: null,
          overhangMm: 0,
          desc: isCircleRing ? '板内安装孔' : '板内机械铣槽',
        }));
      }

      // 4. Standalone large mechanical drill pads (>= 2.0 mm drill, excluding pins of known multi-pad or electronic components)
      let holeIdx = 1;
      for (let dpi = 0; dpi < pads.length; dpi += 1) {
        const dpad = pads[dpi];
        if (!dpad || !(Number(dpad.drill) >= 2.0)) continue;
        const pref = String(dpad.ref || '').trim();
        if (pref && seenRefs[pref]) continue;
        if (pref && compByRef[pref]) {
          const ownerComp = compByRef[pref];
          const ownerPs = padStatsByRef[pref];
          const ownerFp = String(ownerComp.footprint_name || ownerComp.footprint || '').toUpperCase();
          // Skip mounting tabs / pins of multi-pad packages, battery holders, TO-220 heatsinks, relays, etc.
          if ((ownerPs && ownerPs.count >= 2) || /TO-220|TO-247|BAT-|CAP-|IND-|RELAY|XFMR|CONN|USB|RJ45|XT30|XT60/.test(ownerFp)) {
            continue;
          }
        }
        const dlx = Number(dpad.x) - minX;
        const dly = Number(dpad.y) - minY;
        if (!addHoleDedupeCheck(dlx, dly)) continue;
        const mRef = (!pref || /^PAD\d*$/i.test(pref)) ? ('MH' + holeIdx) : pref;
        holeIdx += 1;
        const drillD = roundN(Number(dpad.drill), 2);
        cutouts.push(buildCutoutRecord({
          id: 'cut_padhole_' + dpi,
          ref: mRef,
          cat: 'hole',
          side: 'both',
          localX: dlx,
          localY: dly,
          baseD: drillD,
          baseW: drillD,
          baseH: drillD,
          defaultShape: 'circle',
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: false,
          heightMm: null,
          isEdgeOverhang: false,
          overhangEdge: null,
          overhangMm: 0,
          desc: '机械安装孔',
        }));
      }

      cutouts.sort((a, b) => {
        const ca = CAT_ORDER.indexOf(a.cat);
        const cb = CAT_ORDER.indexOf(b.cat);
        if (ca !== cb) return ca - cb;
        return a.ref.localeCompare(b.ref, undefined, { numeric: true });
      });

      return {
        boardName: payload.boardName,
        minX,
        minY,
        maxX,
        maxY,
        widthMm: boardW,
        heightMm: boardH,
        exteriorLocal,
        cutouts,
      };
    }

    function ensureBoardModel(forceRefresh) {
      const payload = getLiveBoardPayload(null);
      if (!payload) {
        moduleState.boardModel = null;
        moduleState.boardSig = '';
        return null;
      }
      const sc = payload.scene;
      const bbox = sc.bbox_mm.join(',');
      const compCount = Array.isArray(sc.components) ? sc.components.length : 0;
      const pcCount = Array.isArray(payload.panelCutouts) ? payload.panelCutouts.length : 0;
      const edaCount = Object.keys(moduleState.edaAttrByRef).length;
      const sig = [payload.boardName, bbox, compCount, pcCount, edaCount].join('|');
      if (forceRefresh || !moduleState.boardModel || moduleState.boardSig !== sig) {
        moduleState.boardModel = recognizeCutouts(payload);
        moduleState.boardSig = sig;
      }
      return moduleState.boardModel;
    }

    function getRowEffectiveConfig(item) {
      const ov = moduleState.rowOverrides[item.id] || null;
      const shape = (ov && ov.shape && SHAPE_NAMES[ov.shape]) ? ov.shape : item.defaultShape;
      const defChecked = item.defaultChecked !== false;
      const rowChecked = (ov && typeof ov.enabled === 'boolean') ? ov.enabled : defChecked;
      return { shape, rowChecked };
    }

    function passesHeightFilter(item, clearanceHeightMm) {
      if (item.exemptFromHeightFilter || item.cat === 'hole' || item.cat === 'led') return true;
      if (item.heightMm == null || !Number.isFinite(item.heightMm)) return true;
      if (clearanceHeightMm <= 0) return true;
      return item.heightMm + 1e-6 >= clearanceHeightMm;
    }

    function clipSegmentToRect(ax, ay, bx, by, rx0, ry0, rx1, ry1) {
      const dx = bx - ax;
      const dy = by - ay;
      const p = [-dx, dx, -dy, dy];
      const q = [ax - rx0, rx1 - ax, ay - ry0, ry1 - ay];
      let u0 = 0;
      let u1 = 1;
      for (let i = 0; i < 4; i += 1) {
        if (Math.abs(p[i]) < 1e-12) {
          if (q[i] <= 1e-9) return null;
        } else {
          const t = q[i] / p[i];
          if (p[i] < 0) {
            if (t > u1) return null;
            if (t > u0) u0 = t;
          } else {
            if (t < u0) return null;
            if (t < u1) u1 = t;
          }
        }
      }
      if (u1 - u0 <= 1e-7) return null;
      return [u0, u1];
    }

    function pointStrictlyInsideRect(pt, rx0, ry0, rx1, ry1) {
      return pt[0] > rx0 + 1e-6 && pt[0] < rx1 - 1e-6 && pt[1] > ry0 + 1e-6 && pt[1] < ry1 - 1e-6;
    }

    function rectCwParam(rx0, ry0, rx1, ry1, pt) {
      const w = Math.max(1e-6, rx1 - rx0);
      const h = Math.max(1e-6, ry1 - ry0);
      const faces = [
        { d: Math.abs(pt[1] - ry1), t: 0 + clampNum((pt[0] - rx0) / w, 0, 1) },
        { d: Math.abs(pt[0] - rx1), t: 1 + clampNum((ry1 - pt[1]) / h, 0, 1) },
        { d: Math.abs(pt[1] - ry0), t: 2 + clampNum((rx1 - pt[0]) / w, 0, 1) },
        { d: Math.abs(pt[0] - rx0), t: 3 + clampNum((pt[1] - ry0) / h, 0, 1) },
      ];
      faces.sort((a, b) => a.d - b.d);
      return faces[0].t;
    }

    function cwInnerCornersBetween(rx0, ry0, rx1, ry1, pEnter, pExit) {
      const corners = [
        [rx0, ry1],
        [rx1, ry1],
        [rx1, ry0],
        [rx0, ry0],
      ];
      const t0 = rectCwParam(rx0, ry0, rx1, ry1, pEnter);
      let t1 = rectCwParam(rx0, ry0, rx1, ry1, pExit);
      if (t1 <= t0 + 1e-6) t1 += 4;
      const kStart = Math.ceil(t0 + 1e-6);
      const kEnd = Math.floor(t1 - 1e-6);
      const res = [];
      for (let k = kStart; k <= kEnd; k += 1) {
        res.push(corners[((k % 4) + 4) % 4]);
      }
      return res;
    }

    // Pre-merge overlapping or sub-0.35mm-sliver adjacent edge notches on the same panel edge
    function mergeEdgeNotchesForCarving(edgeNotches, boardW, boardH) {
      if (!Array.isArray(edgeNotches) || edgeNotches.length <= 1) return edgeNotches || [];
      const buckets = { left: [], right: [], bottom: [], top: [] };
      for (let i = 0; i < edgeNotches.length; i += 1) {
        const n = edgeNotches[i];
        const dists = [
          { edge: 'left', d: n.panelX - n.effW * 0.5 },
          { edge: 'right', d: (boardW - n.panelX) - n.effW * 0.5 },
          { edge: 'bottom', d: n.panelY - n.effH * 0.5 },
          { edge: 'top', d: (boardH - n.panelY) - n.effH * 0.5 },
        ];
        dists.sort((a, b) => a.d - b.d);
        const edge = dists[0].edge;
        const isVertEdge = (edge === 'left' || edge === 'right');
        const s0 = isVertEdge ? (n.panelY - n.effH * 0.5) : (n.panelX - n.effW * 0.5);
        const s1 = isVertEdge ? (n.panelY + n.effH * 0.5) : (n.panelX + n.effW * 0.5);
        const inner = edge === 'left' ? (n.panelX + n.effW * 0.5)
          : (edge === 'right' ? (boardW - (n.panelX - n.effW * 0.5))
          : (edge === 'bottom' ? (n.panelY + n.effH * 0.5)
          : (boardH - (n.panelY - n.effH * 0.5))));
        buckets[edge].push({ edge, s0, s1, inner, raw: n });
      }

      const merged = [];
      const edgeKeys = ['left', 'right', 'bottom', 'top'];
      for (let ei = 0; ei < edgeKeys.length; ei += 1) {
        const edge = edgeKeys[ei];
        const list = buckets[edge];
        if (!list.length) continue;
        list.sort((a, b) => a.s0 - b.s0);
        let cur = list[0];
        for (let k = 1; k < list.length; k += 1) {
          const nxt = list[k];
          if (nxt.s0 <= cur.s1 + 0.35) {
            cur = {
              edge,
              s0: Math.min(cur.s0, nxt.s0),
              s1: Math.max(cur.s1, nxt.s1),
              inner: Math.max(cur.inner, nxt.inner),
              raw: {
                id: cur.raw.id + '+' + nxt.raw.id,
                ref: cur.raw.ref + '+' + nxt.raw.ref,
              },
            };
          } else {
            merged.push(cur);
            cur = nxt;
          }
        }
        merged.push(cur);
      }

      return merged.map((m) => {
        const span = Math.max(1.0, m.s1 - m.s0);
        const mid = (m.s0 + m.s1) * 0.5;
        const depth = Math.max(1.0, m.inner);
        if (m.edge === 'left') {
          return { id: m.raw.id, ref: m.raw.ref, panelX: depth * 0.5, panelY: mid, effW: depth, effH: span };
        }
        if (m.edge === 'right') {
          return { id: m.raw.id, ref: m.raw.ref, panelX: boardW - depth * 0.5, panelY: mid, effW: depth, effH: span };
        }
        if (m.edge === 'bottom') {
          return { id: m.raw.id, ref: m.raw.ref, panelX: mid, panelY: depth * 0.5, effW: span, effH: depth };
        }
        return { id: m.raw.id, ref: m.raw.ref, panelX: mid, panelY: boardH - depth * 0.5, effW: span, effH: depth };
      });
    }

    function carveOneEdgeNotch(polyCCW, notch, boardW, boardH) {
      if (!Array.isArray(polyCCW) || polyCCW.length < 3) {
        return { poly: polyCCW, throat: null };
      }
      const px = notch.panelX;
      const py = notch.panelY;
      const ew = notch.effW;
      const eh = notch.effH;

      const dists = [
        { edge: 'left', d: px - ew * 0.5 },
        { edge: 'right', d: (boardW - px) - ew * 0.5 },
        { edge: 'bottom', d: py - eh * 0.5 },
        { edge: 'top', d: (boardH - py) - eh * 0.5 },
      ];
      dists.sort((a, b) => a.d - b.d);
      const edge = dists[0].edge;
      const OUT_PAD = 6.0;
      let rx0;
      let ry0;
      let rx1;
      let ry1;
      if (edge === 'left') {
        rx0 = -OUT_PAD;
        rx1 = clampNum(px + ew * 0.5, 1.0, Math.max(1.2, boardW - 0.8));
        ry0 = clampNum(py - eh * 0.5, 0.3, Math.max(0.5, boardH - 1.0));
        ry1 = clampNum(py + eh * 0.5, Math.min(boardH - 0.3, ry0 + 1.0), Math.max(1.0, boardH - 0.3));
      } else if (edge === 'right') {
        rx0 = clampNum(px - ew * 0.5, 0.8, Math.max(1.0, boardW - 1.0));
        rx1 = boardW + OUT_PAD;
        ry0 = clampNum(py - eh * 0.5, 0.3, Math.max(0.5, boardH - 1.0));
        ry1 = clampNum(py + eh * 0.5, Math.min(boardH - 0.3, ry0 + 1.0), Math.max(1.0, boardH - 0.3));
      } else if (edge === 'bottom') {
        rx0 = clampNum(px - ew * 0.5, 0.3, Math.max(0.5, boardW - 1.0));
        rx1 = clampNum(px + ew * 0.5, Math.min(boardW - 0.3, rx0 + 1.0), Math.max(1.0, boardW - 0.3));
        ry0 = -OUT_PAD;
        ry1 = clampNum(py + eh * 0.5, 1.0, Math.max(1.2, boardH - 0.8));
      } else {
        rx0 = clampNum(px - ew * 0.5, 0.3, Math.max(0.5, boardW - 1.0));
        rx1 = clampNum(px + ew * 0.5, Math.min(boardW - 0.3, rx0 + 1.0), Math.max(1.0, boardW - 0.3));
        ry0 = clampNum(py - eh * 0.5, 0.8, Math.max(1.0, boardH - 1.0));
        ry1 = boardH + OUT_PAD;
      }

      let startIdx = -1;
      for (let s = 0; s < polyCCW.length; s += 1) {
        if (!pointStrictlyInsideRect(polyCCW[s], rx0, ry0, rx1, ry1)) {
          startIdx = s;
          break;
        }
      }
      if (startIdx < 0) return { poly: polyCCW, throat: null };

      const ordered = [];
      for (let j = 0; j < polyCCW.length; j += 1) {
        ordered.push(polyCCW[(startIdx + j) % polyCCW.length]);
      }

      const out = [];
      let pendingEnter = null;
      let throat = null;

      for (let i = 0; i < ordered.length; i += 1) {
        const a = ordered[i];
        const b = ordered[(i + 1) % ordered.length];
        const aIn = pointStrictlyInsideRect(a, rx0, ry0, rx1, ry1);
        const clip = clipSegmentToRect(a[0], a[1], b[0], b[1], rx0, ry0, rx1, ry1);

        if (!clip) {
          if (!aIn) out.push(a);
          continue;
        }

        const u0 = clip[0];
        const u1 = clip[1];
        if (!aIn) {
          out.push(a);
        }
        if (u0 > 1e-7 || (!aIn && !pendingEnter)) {
          const pEnter = [a[0] + (b[0] - a[0]) * u0, a[1] + (b[1] - a[1]) * u0];
          out.push(pEnter);
          pendingEnter = pEnter;
        }
        if (u1 < 1 - 1e-7 && pendingEnter) {
          const pExit = [a[0] + (b[0] - a[0]) * u1, a[1] + (b[1] - a[1]) * u1];
          const innerCorners = cwInnerCornersBetween(rx0, ry0, rx1, ry1, pendingEnter, pExit);
          for (let ci = 0; ci < innerCorners.length; ci += 1) {
            out.push(innerCorners[ci]);
          }
          out.push(pExit);
          throat = {
            id: notch.id,
            ref: notch.ref,
            edge,
            points: [pendingEnter].concat(innerCorners, [pExit]),
            ghostBox: [px - ew * 0.5, py - eh * 0.5, px + ew * 0.5, py + eh * 0.5],
          };
          pendingEnter = null;
        }
      }

      const cleaned = dedupePolygon(out, 1e-4);
      if (cleaned.length < 3) return { poly: polyCCW, throat: null };
      return { poly: ensureCCW(cleaned), throat };
    }

    function buildSlotPolygon(cx, cy, w, h, arcSegments) {
      const segs = arcSegments || 16;
      const pts = [];
      if (w >= h) {
        const r = h * 0.5;
        const dx = (w - h) * 0.5;
        for (let i = 0; i <= segs; i += 1) {
          const theta = -Math.PI * 0.5 + (Math.PI * i) / segs;
          pts.push([cx + dx + r * Math.cos(theta), cy + r * Math.sin(theta)]);
        }
        for (let i = 0; i <= segs; i += 1) {
          const theta = Math.PI * 0.5 + (Math.PI * i) / segs;
          pts.push([cx - dx + r * Math.cos(theta), cy + r * Math.sin(theta)]);
        }
      } else {
        const rv = w * 0.5;
        const dy = (h - w) * 0.5;
        for (let i = 0; i <= segs; i += 1) {
          const theta = (Math.PI * i) / segs;
          pts.push([cx + rv * Math.cos(theta), cy + dy + rv * Math.sin(theta)]);
        }
        for (let i = 0; i <= segs; i += 1) {
          const theta = Math.PI + (Math.PI * i) / segs;
          pts.push([cx + rv * Math.cos(theta), cy - dy + rv * Math.sin(theta)]);
        }
      }
      return dedupePolygon(pts, 1e-5);
    }

    function formatCutoutSizeDisplay(c) {
      if (c.shape === 'circle') return 'Ø' + c.effD.toFixed(2) + ' mm';
      if (c.shape === 'slot') return '槽 ' + c.effW.toFixed(2) + ' × ' + c.effH.toFixed(2);
      if (c.shape === 'notch') return '豁口 ' + c.effW.toFixed(2) + ' × ' + c.effH.toFixed(2);
      return c.effW.toFixed(2) + ' × ' + c.effH.toFixed(2) + ' mm';
    }

    function formatCutoutSizeCsv(c) {
      if (c.shape === 'circle') return 'D' + c.effD.toFixed(2);
      return c.effW.toFixed(2) + 'x' + c.effH.toFixed(2);
    }

    function computePanelGeometry(overrideOpts) {
      const opts = (overrideOpts && typeof overrideOpts === 'object') ? overrideOpts : {};
      const model = opts.boardSource ? recognizeCutouts(opts.boardSource) : ensureBoardModel(false);
      const side = (opts.side === 'bottom' || opts.side === 'top') ? opts.side : moduleState.side;
      const origin = (opts.origin === 'center' || opts.origin === 'bottom-left') ? opts.origin : moduleState.origin;
      const tol = opts.toleranceMm !== undefined ? clampNum(opts.toleranceMm, 0, 0.5) : moduleState.toleranceMm;
      const clearH = opts.clearanceHeightMm !== undefined ? clampNum(opts.clearanceHeightMm, 0, 20) : moduleState.clearanceHeightMm;
      const enabledCats = opts.enabledCats || moduleState.enabledCats;

      if (!model) {
        return {
          hasBoard: false,
          boardName: '未加载板卡',
          side,
          origin,
          toleranceMm: tol,
          clearanceHeightMm: clearH,
          widthMm: 0,
          heightMm: 0,
          originOffset: [0, 0],
          stampText: '',
          stampTextCn: '',
          rawOutline: [],
          notchedOutline: [],
          notchThroats: [],
          candidateRows: [],
          activeCutouts: [],
          interiorCutouts: [],
          edgeNotches: [],
        };
      }

      const W = model.widthMm;
      const H = model.heightMm;
      const ox = origin === 'center' ? W * 0.5 : 0;
      const oy = origin === 'center' ? H * 0.5 : 0;

      const baseOutline = side === 'bottom'
        ? ensureCCW(model.exteriorLocal.map((p) => [W - p[0], p[1]]))
        : ensureCCW(model.exteriorLocal.slice());

      const candidateRows = [];
      const activeCutouts = [];
      const interiorCutouts = [];
      const edgeNotches = [];

      for (let i = 0; i < model.cutouts.length; i += 1) {
        const item = model.cutouts[i];
        if (item.side !== side && item.side !== 'both') continue;
        if (!enabledCats[item.cat]) continue;
        if (!passesHeightFilter(item, clearH)) continue;

        const cfg = getRowEffectiveConfig(item);
        const effTol = (item.cat === 'hole' || item.applyTolerance === false) ? 0 : tol;
        const panelX = side === 'bottom' ? (W - item.localX) : item.localX;
        const panelY = item.localY;
        const coordX = roundN(panelX - ox, 3);
        const coordY = roundN(panelY - oy, 3);

        const effD = roundN(item.baseD + effTol * 2, 3);
        let effW = roundN(item.baseW + effTol * 2, 3);
        const effH = roundN(item.baseH + effTol * 2, 3);
        if (cfg.shape === 'slot' && Math.abs(effW - effH) < 0.35) {
          effW = roundN(effW + 1.2, 3);
        }

        const rowObj = {
          id: item.id,
          ref: item.ref,
          cat: item.cat,
          catLabel: CAT_NAMES[item.cat] || item.cat,
          side: item.side,
          activeSideLabel: side === 'bottom' ? '背板' : '顶板',
          shape: cfg.shape,
          shapeLabel: SHAPE_NAMES[cfg.shape] || '矩形',
          enabled: cfg.rowChecked,
          panelX: roundN(panelX, 3),
          panelY: roundN(panelY, 3),
          coordX,
          coordY,
          effTol,
          effD,
          effR: roundN(effD * 0.5, 4),
          effW,
          effH,
          heightMm: item.heightMm,
          heightLabel: item.cat === 'hole' ? '贯穿' : (item.cat === 'led' ? '透光' : ((item.heightMm || 0).toFixed(1) + ' mm')),
          isEdgeOverhang: item.isEdgeOverhang,
          desc: item.desc,
          sizeDisplay: '',
          sizeCsv: '',
        };
        rowObj.sizeDisplay = formatCutoutSizeDisplay(rowObj);
        rowObj.sizeCsv = formatCutoutSizeCsv(rowObj);

        candidateRows.push(rowObj);
        if (rowObj.enabled) {
          activeCutouts.push(rowObj);
          if (rowObj.shape === 'notch') {
            edgeNotches.push(rowObj);
          } else {
            interiorCutouts.push(rowObj);
          }
        }
      }

      let notchedOutline = baseOutline;
      const notchThroats = [];
      const carvingNotches = mergeEdgeNotchesForCarving(edgeNotches, W, H);
      for (let ni = 0; ni < carvingNotches.length; ni += 1) {
        const carved = carveOneEdgeNotch(notchedOutline, carvingNotches[ni], W, H);
        notchedOutline = carved.poly;
        if (carved.throat) {
          notchThroats.push(carved.throat);
        }
      }

      return {
        hasBoard: true,
        boardName: model.boardName,
        side,
        origin,
        toleranceMm: tol,
        clearanceHeightMm: clearH,
        widthMm: W,
        heightMm: H,
        originOffset: [ox, oy],
        stampText: side === 'bottom'
          ? '[BOTTOM PANEL - MIRROR / EXTERIOR VIEW / X-MIRRORED]'
          : '[TOP PANEL - EXTERIOR VIEW]',
        stampTextCn: side === 'bottom'
          ? 'BOTTOM PANEL - MIRROR (背板外视镜像 · 防反切校验)'
          : 'TOP PANEL (顶板正面视向 1:1)',
        rawOutline: baseOutline,
        notchedOutline,
        notchThroats,
        candidateRows,
        activeCutouts,
        interiorCutouts,
        edgeNotches,
      };
    }

    // 1. AutoCAD R12 (AC1009) ASCII DXF Generator
    function generateDXF(overrideOpts) {
      const geom = computePanelGeometry(overrideOpts);
      if (!geom.hasBoard) return '';
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const W = geom.widthMm;
      const H = geom.heightMm;
      const minExtX = -ox - 8;
      const minExtY = -oy - 10;
      const maxExtX = (W - ox) + 12;
      const maxExtY = (H - oy) + 10;

      const lines = [];
      function pushPair(code, val) {
        lines.push(String(code));
        lines.push(String(val));
      }
      function fmtDxfNum(n) {
        return Number(n || 0).toFixed(4);
      }

      pushPair(0, 'SECTION');
      pushPair(2, 'HEADER');
      pushPair(9, '$ACADVER');
      pushPair(1, 'AC1009');
      pushPair(9, '$INSUNITS');
      pushPair(70, 4);
      pushPair(9, '$MEASUREMENT');
      pushPair(70, 1);
      pushPair(9, '$EXTMIN');
      pushPair(10, fmtDxfNum(minExtX));
      pushPair(20, fmtDxfNum(minExtY));
      pushPair(30, '0.0000');
      pushPair(9, '$EXTMAX');
      pushPair(10, fmtDxfNum(maxExtX));
      pushPair(20, fmtDxfNum(maxExtY));
      pushPair(30, '0.0000');
      pushPair(0, 'ENDSEC');

      pushPair(0, 'SECTION');
      pushPair(2, 'TABLES');

      pushPair(0, 'TABLE');
      pushPair(2, 'LTYPE');
      pushPair(70, 1);
      pushPair(0, 'LTYPE');
      pushPair(2, 'CONTINUOUS');
      pushPair(70, 0);
      pushPair(3, 'Solid line');
      pushPair(72, 65);
      pushPair(73, 0);
      pushPair(40, '0.0');
      pushPair(0, 'ENDTAB');

      const dxfLayers = [
        { name: 'OUTLINE', color: 7 },
        { name: 'CUTOUTS', color: 1 },
        { name: 'EDGE_NOTCHES', color: 5 },
        { name: 'LABELS', color: 2 },
        { name: 'DIMENSIONS', color: 6 },
      ];
      pushPair(0, 'TABLE');
      pushPair(2, 'LAYER');
      pushPair(70, dxfLayers.length);
      for (let li = 0; li < dxfLayers.length; li += 1) {
        pushPair(0, 'LAYER');
        pushPair(2, dxfLayers[li].name);
        pushPair(70, 0);
        pushPair(62, dxfLayers[li].color);
        pushPair(6, 'CONTINUOUS');
      }
      pushPair(0, 'ENDTAB');

      pushPair(0, 'TABLE');
      pushPair(2, 'STYLE');
      pushPair(70, 1);
      pushPair(0, 'STYLE');
      pushPair(2, 'STANDARD');
      pushPair(70, 0);
      pushPair(40, '0.0');
      pushPair(41, '1.0');
      pushPair(50, '0.0');
      pushPair(71, 0);
      pushPair(42, '2.0');
      pushPair(3, 'txt');
      pushPair(4, '');
      pushPair(0, 'ENDTAB');

      pushPair(0, 'ENDSEC');

      pushPair(0, 'SECTION');
      pushPair(2, 'BLOCKS');
      pushPair(0, 'ENDSEC');

      pushPair(0, 'SECTION');
      pushPair(2, 'ENTITIES');

      function emitClosedPolyline(layerName, ptsPanel) {
        if (!Array.isArray(ptsPanel) || ptsPanel.length < 3) return;
        pushPair(0, 'POLYLINE');
        pushPair(8, layerName);
        pushPair(66, 1);
        pushPair(10, '0.0000');
        pushPair(20, '0.0000');
        pushPair(30, '0.0000');
        pushPair(70, 1);
        for (let k = 0; k < ptsPanel.length; k += 1) {
          pushPair(0, 'VERTEX');
          pushPair(8, layerName);
          pushPair(10, fmtDxfNum(ptsPanel[k][0] - ox));
          pushPair(20, fmtDxfNum(ptsPanel[k][1] - oy));
          pushPair(30, '0.0000');
        }
        pushPair(0, 'SEQEND');
        pushPair(8, layerName);
      }

      function emitLine(layerName, x1, y1, x2, y2) {
        pushPair(0, 'LINE');
        pushPair(8, layerName);
        pushPair(10, fmtDxfNum(x1));
        pushPair(20, fmtDxfNum(y1));
        pushPair(30, '0.0000');
        pushPair(11, fmtDxfNum(x2));
        pushPair(21, fmtDxfNum(y2));
        pushPair(31, '0.0000');
      }

      function emitText(layerName, x, y, height, str) {
        const safe = sanitizeAsciiText(str);
        if (!safe) return;
        pushPair(0, 'TEXT');
        pushPair(8, layerName);
        pushPair(10, fmtDxfNum(x));
        pushPair(20, fmtDxfNum(y));
        pushPair(30, '0.0000');
        pushPair(40, fmtDxfNum(height));
        pushPair(1, safe);
        pushPair(7, 'STANDARD');
      }

      emitClosedPolyline('OUTLINE', geom.notchedOutline);

      for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
        const en = geom.edgeNotches[ni];
        emitLine('EDGE_NOTCHES', en.coordX - 0.8, en.coordY, en.coordX + 0.8, en.coordY);
        emitLine('EDGE_NOTCHES', en.coordX, en.coordY - 0.8, en.coordX, en.coordY + 0.8);
        emitText('LABELS', en.coordX - 1.5, en.coordY + 1.1, 1.3, en.ref + ' NOTCH ' + en.sizeCsv);
      }

      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        if (c.shape === 'circle') {
          pushPair(0, 'CIRCLE');
          pushPair(8, 'CUTOUTS');
          pushPair(10, fmtDxfNum(c.coordX));
          pushPair(20, fmtDxfNum(c.coordY));
          pushPair(30, '0.0000');
          pushPair(40, fmtDxfNum(c.effR));
        } else if (c.shape === 'slot') {
          emitClosedPolyline('CUTOUTS', buildSlotPolygon(c.panelX, c.panelY, c.effW, c.effH, 16));
        } else {
          const x0 = c.panelX - c.effW * 0.5;
          const y0 = c.panelY - c.effH * 0.5;
          const x1 = c.panelX + c.effW * 0.5;
          const y1 = c.panelY + c.effH * 0.5;
          emitClosedPolyline('CUTOUTS', [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]);
        }
        emitText('LABELS', c.coordX + 0.6, c.coordY + 0.6, 1.2, c.ref + ' ' + c.sizeCsv);
      }

      const leftX = -ox;
      const rightX = W - ox;
      const botY = -oy;
      const topY = H - oy;
      const dimY = topY + 4.0;
      const dimX = rightX + 4.0;

      emitLine('DIMENSIONS', leftX, topY + 1.0, leftX, dimY + 1.0);
      emitLine('DIMENSIONS', rightX, topY + 1.0, rightX, dimY + 1.0);
      emitLine('DIMENSIONS', leftX, dimY, rightX, dimY);
      emitText('DIMENSIONS', (leftX + rightX) * 0.5 - 5.5, dimY + 0.8, 1.6, W.toFixed(2) + ' mm');

      emitLine('DIMENSIONS', rightX + 1.0, botY, dimX + 1.0, botY);
      emitLine('DIMENSIONS', rightX + 1.0, topY, dimX + 1.0, topY);
      emitLine('DIMENSIONS', dimX, botY, dimX, topY);
      emitText('DIMENSIONS', dimX + 1.0, (botY + topY) * 0.5 - 0.8, 1.6, H.toFixed(2) + ' mm');

      emitLine('DIMENSIONS', -1.2, 0, 1.2, 0);
      emitLine('DIMENSIONS', 0, -1.2, 0, 1.2);
      emitText('DIMENSIONS', 0.5, -2.0, 1.1, '(0,0)');

      const boardSafe = sanitizeAsciiText(geom.boardName) || 'BOARD';
      emitText(
        'LABELS',
        leftX,
        botY - 4.8,
        1.7,
        boardSafe + ' ' + geom.stampText + ' TOL:+' + geom.toleranceMm.toFixed(2) + 'mm'
      );

      pushPair(0, 'ENDSEC');
      pushPair(0, 'EOF');
      return lines.join('\n') + '\n';
    }

    // 2. 1:1 Physical Millimeter SVG (.svg) Generator (uses rgb() colors and scale(0.1) text >= 16)
    function generateSVG(overrideOpts) {
      const geom = computePanelGeometry(overrideOpts);
      if (!geom.hasBoard) return '';
      const W = geom.widthMm;
      const H = geom.heightMm;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const padLeft = 12;
      const padTop = 13;
      const padRight = 18;
      const padBottom = 16;
      const totalW = W + padLeft + padRight;
      const totalH = H + padTop + padBottom;

      function sx(px) { return px; }
      function sy(py) { return H - py; }

      function polyToSvgPath(pts) {
        if (!pts || !pts.length) return '';
        const parts = [];
        for (let i = 0; i < pts.length; i += 1) {
          parts.push((i === 0 ? 'M ' : 'L ') + sx(pts[i][0]).toFixed(3) + ' ' + sy(pts[i][1]).toFixed(3));
        }
        parts.push('Z');
        return parts.join(' ');
      }

      function svgTextScaled(xMm, yMm, sizeMmTimes10, extraAttrs, content) {
        return (
          '    <text transform="translate(' + xMm.toFixed(3) + ' ' + yMm.toFixed(3) + ') scale(0.1)" font-size="' +
          String(sizeMmTimes10) + '"' + (extraAttrs ? (' ' + extraAttrs) : '') + '>' +
          escXml(content) + '</text>'
        );
      }

      const out = [];
      out.push('<?xml version="1.0" encoding="UTF-8"?>');
      out.push(
        '<svg xmlns="http://www.w3.org/2000/svg" width="' +
        totalW.toFixed(3) + 'mm" height="' +
        totalH.toFixed(3) + 'mm" viewBox="' +
        (-padLeft).toFixed(3) + ' ' + (-padTop).toFixed(3) + ' ' +
        totalW.toFixed(3) + ' ' + totalH.toFixed(3) + '">'
      );
      out.push('  <title>' + escXml(geom.boardName + ' - ' + geom.stampText) + '</title>');
      out.push('  <desc>1:1 Physical Millimeter Panel Drawing generated by EprjPhys</desc>');

      out.push('  <g id="OUTLINE" fill="none" stroke="rgb(17, 17, 17)" stroke-width="0.22" stroke-linejoin="round">');
      out.push('    <path d="' + polyToSvgPath(geom.notchedOutline) + '"/>');
      out.push('  </g>');

      out.push('  <g id="EDGE_NOTCHES" fill="none" stroke="rgb(9, 88, 217)" stroke-width="0.14" stroke-dasharray="0.8 0.6">');
      for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
        const en = geom.edgeNotches[ni];
        const gx = sx(en.panelX) - en.effW * 0.5;
        const gy = sy(en.panelY) - en.effH * 0.5;
        out.push('    <rect x="' + gx.toFixed(3) + '" y="' + gy.toFixed(3) + '" width="' + en.effW.toFixed(3) + '" height="' + en.effH.toFixed(3) + '"/>');
      }
      out.push('  </g>');

      out.push('  <g id="CUTOUTS" fill="none" stroke="rgb(17, 17, 17)" stroke-width="0.18">');
      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        const cxSvg = sx(c.panelX);
        const cySvg = sy(c.panelY);
        if (c.shape === 'circle') {
          out.push('    <circle cx="' + cxSvg.toFixed(3) + '" cy="' + cySvg.toFixed(3) + '" r="' + c.effR.toFixed(3) + '"/>');
        } else if (c.shape === 'slot') {
          const rSlot = Math.min(c.effW, c.effH) * 0.5;
          out.push(
            '    <rect x="' + (cxSvg - c.effW * 0.5).toFixed(3) +
            '" y="' + (cySvg - c.effH * 0.5).toFixed(3) +
            '" width="' + c.effW.toFixed(3) +
            '" height="' + c.effH.toFixed(3) +
            '" rx="' + rSlot.toFixed(3) + '" ry="' + rSlot.toFixed(3) + '"/>'
          );
        } else {
          out.push(
            '    <rect x="' + (cxSvg - c.effW * 0.5).toFixed(3) +
            '" y="' + (cySvg - c.effH * 0.5).toFixed(3) +
            '" width="' + c.effW.toFixed(3) +
            '" height="' + c.effH.toFixed(3) + '"/>'
          );
        }
      }
      out.push('  </g>');

      const orgSvgX = sx(ox);
      const orgSvgY = sy(oy);
      out.push('  <g id="DIMENSIONS" fill="none" stroke="rgb(89, 89, 89)" stroke-width="0.12">');
      out.push('    <line x1="0" y1="-1.2" x2="0" y2="-5.8"/>');
      out.push('    <line x1="' + W.toFixed(3) + '" y1="-1.2" x2="' + W.toFixed(3) + '" y2="-5.8"/>');
      out.push('    <line x1="0" y1="-4.6" x2="' + W.toFixed(3) + '" y2="-4.6"/>');
      out.push('    <line x1="' + (W + 1.2).toFixed(3) + '" y1="0" x2="' + (W + 5.8).toFixed(3) + '" y2="0"/>');
      out.push('    <line x1="' + (W + 1.2).toFixed(3) + '" y1="' + H.toFixed(3) + '" x2="' + (W + 5.8).toFixed(3) + '" y2="' + H.toFixed(3) + '"/>');
      out.push('    <line x1="' + (W + 4.6).toFixed(3) + '" y1="0" x2="' + (W + 4.6).toFixed(3) + '" y2="' + H.toFixed(3) + '"/>');
      out.push('    <line x1="' + (orgSvgX - 1.6).toFixed(3) + '" y1="' + orgSvgY.toFixed(3) + '" x2="' + (orgSvgX + 1.6).toFixed(3) + '" y2="' + orgSvgY.toFixed(3) + '" stroke="rgb(9, 88, 217)" stroke-width="0.16"/>');
      out.push('    <line x1="' + orgSvgX.toFixed(3) + '" y1="' + (orgSvgY - 1.6).toFixed(3) + '" x2="' + orgSvgX.toFixed(3) + '" y2="' + (orgSvgY + 1.6).toFixed(3) + '" stroke="rgb(9, 88, 217)" stroke-width="0.16"/>');
      out.push('  </g>');

      out.push('  <g id="LABELS" font-family="Consolas, Microsoft YaHei, sans-serif" fill="rgb(38, 38, 38)">');
      out.push(svgTextScaled(W * 0.5, -5.6, 21, 'text-anchor="middle"', W.toFixed(2) + ' mm'));
      out.push(svgTextScaled(W + 5.8, H * 0.5 + 0.7, 21, '', H.toFixed(2) + ' mm'));
      out.push(svgTextScaled(orgSvgX + 0.8, orgSvgY - 0.8, 16, 'fill="rgb(9, 88, 217)"', '(0,0)'));

      for (let li = 0; li < geom.activeCutouts.length; li += 1) {
        const ac = geom.activeCutouts[li];
        const lxSvg = sx(ac.panelX);
        const lySvg = sy(ac.panelY);
        const dyLbl = ac.shape === 'circle' ? -(ac.effR + 0.7) : -(ac.effH * 0.5 + 0.7);
        out.push(svgTextScaled(lxSvg, lySvg + dyLbl, 16, 'text-anchor="middle"', ac.ref + ' (' + ac.sizeCsv + ')'));
      }

      const stampColor = geom.side === 'bottom' ? 'rgb(173, 78, 0)' : 'rgb(24, 45, 65)';
      out.push(svgTextScaled(0, H + 5.2, 22, 'font-weight="bold" fill="' + stampColor + '"', geom.boardName + ' · ' + geom.stampTextCn));
      out.push(
        svgTextScaled(
          0,
          H + 8.4,
          18,
          'fill="rgb(89, 89, 89)"',
          '原点: ' + (geom.origin === 'center' ? '板中心 (0,0)' : '左下角 (0,0)') +
          ' | 割缝公差: +' + geom.toleranceMm.toFixed(2) + ' mm' +
          ' | 离板净空: >= ' + geom.clearanceHeightMm.toFixed(1) + ' mm'
        )
      );
      out.push('  </g>');
      out.push('</svg>');
      return out.join('\n') + '\n';
    }

    // 3. Pure JS Minimal Vector PDF 1.4 Generator
    function pdfEscapeText(str) {
      return sanitizeAsciiText(str)
        .replace(/\\/g, '\\\\')
        .replace(/\(/g, '\\(')
        .replace(/\)/g, '\\)');
    }

    function generatePDF(overrideOpts) {
      const geom = computePanelGeometry(overrideOpts);
      if (!geom.hasBoard) return '';
      const PT_PER_MM = 72 / 25.4;
      const W = geom.widthMm;
      const H = geom.heightMm;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];

      let pageWMm = 210;
      let pageHMm = 297;
      if (W > 164 && W <= 255 && H <= 155) {
        pageWMm = 297;
        pageHMm = 210;
      } else if (W > 164 || H > 210) {
        pageWMm = Math.max(210, Math.ceil(W + 56));
        pageHMm = Math.max(297, Math.ceil(H + 96));
      }

      const pageWPt = pageWMm * PT_PER_MM;
      const pageHPt = pageHMm * PT_PER_MM;
      const boardOriginXMm = (pageWMm - W) * 0.5;
      const boardOriginYMm = Math.max(76, pageHMm - H - 46);

      function ptX(panelXMm) { return ((boardOriginXMm + panelXMm) * PT_PER_MM).toFixed(3); }
      function ptY(panelYMm) { return ((boardOriginYMm + panelYMm) * PT_PER_MM).toFixed(3); }
      function pagePtX(mmX) { return (mmX * PT_PER_MM).toFixed(3); }
      function pagePtY(mmY) { return (mmY * PT_PER_MM).toFixed(3); }

      const cmds = [];
      function pushText(fontKey, sizePt, xPt, yPt, text) {
        const safe = pdfEscapeText(text);
        if (!safe) return;
        cmds.push('BT /' + fontKey + ' ' + sizePt.toFixed(2) + ' Tf ' + xPt + ' ' + yPt + ' Td (' + safe + ') Tj ET');
      }

      function pushCirclePath(cxMm, cyMm, rMm) {
        const k = 0.552284749831;
        const cx = (boardOriginXMm + cxMm) * PT_PER_MM;
        const cy = (boardOriginYMm + cyMm) * PT_PER_MM;
        const r = rMm * PT_PER_MM;
        const kr = k * r;
        cmds.push(
          (cx + r).toFixed(3) + ' ' + cy.toFixed(3) + ' m ' +
          (cx + r).toFixed(3) + ' ' + (cy + kr).toFixed(3) + ' ' + (cx + kr).toFixed(3) + ' ' + (cy + r).toFixed(3) + ' ' + cx.toFixed(3) + ' ' + (cy + r).toFixed(3) + ' c ' +
          (cx - kr).toFixed(3) + ' ' + (cy + r).toFixed(3) + ' ' + (cx - r).toFixed(3) + ' ' + (cy + kr).toFixed(3) + ' ' + (cx - r).toFixed(3) + ' ' + cy.toFixed(3) + ' c ' +
          (cx - r).toFixed(3) + ' ' + (cy - kr).toFixed(3) + ' ' + (cx - kr).toFixed(3) + ' ' + (cy - r).toFixed(3) + ' ' + cx.toFixed(3) + ' ' + (cy - r).toFixed(3) + ' c ' +
          (cx + kr).toFixed(3) + ' ' + (cy - r).toFixed(3) + ' ' + (cx + r).toFixed(3) + ' ' + (cy - kr).toFixed(3) + ' ' + (cx + r).toFixed(3) + ' ' + cy.toFixed(3) + ' c S'
        );
      }

      function pushPolygonPath(ptsPanel) {
        if (!ptsPanel || ptsPanel.length < 3) return;
        const segs = [ptX(ptsPanel[0][0]) + ' ' + ptY(ptsPanel[0][1]) + ' m'];
        for (let i = 1; i < ptsPanel.length; i += 1) {
          segs.push(ptX(ptsPanel[i][0]) + ' ' + ptY(ptsPanel[i][1]) + ' l');
        }
        segs.push('h S');
        cmds.push(segs.join(' '));
      }

      const safeBoardName = sanitizeAsciiText(geom.boardName) || 'PCB_Board';
      cmds.push('0.12 0.16 0.22 RG 0.8 w');
      cmds.push(pagePtX(14) + ' ' + pagePtY(14) + ' ' + ((pageWMm - 28) * PT_PER_MM).toFixed(3) + ' ' + ((pageHMm - 28) * PT_PER_MM).toFixed(3) + ' re S');

      pushText('F2', 11, pagePtX(18), pagePtY(pageHMm - 22), 'EprjPhys 1:1 Panel Verification Drawing - ' + safeBoardName);
      pushText('F2', 9.5, pagePtX(18), pagePtY(pageHMm - 27.5), geom.stampText);
      pushText(
        'F1',
        8,
        pagePtX(18),
        pagePtY(pageHMm - 32.5),
        'Board: ' + W.toFixed(2) + ' x ' + H.toFixed(2) + ' mm | Origin: ' +
        (geom.origin === 'center' ? 'CENTER (0,0)' : 'BOTTOM-LEFT (0,0)') +
        ' | Kerf Tolerance: +' + geom.toleranceMm.toFixed(2) + ' mm | Print at 100% Actual Size'
      );

      const barX0 = 18;
      const barY = pageHMm - 40;
      cmds.push('0 0 0 RG 0.7 w');
      cmds.push(pagePtX(barX0) + ' ' + pagePtY(barY) + ' m ' + pagePtX(barX0 + 50) + ' ' + pagePtY(barY) + ' l S');
      for (let tm = 0; tm <= 50; tm += 10) {
        const tickH = (tm === 0 || tm === 50) ? 2.8 : 1.8;
        cmds.push(pagePtX(barX0 + tm) + ' ' + pagePtY(barY) + ' m ' + pagePtX(barX0 + tm) + ' ' + pagePtY(barY + tickH) + ' l S');
        pushText('F1', 6.5, pagePtX(barX0 + tm - 1.2), pagePtY(barY - 2.8), String(tm));
      }
      pushText('F2', 7.5, pagePtX(barX0 + 54), pagePtY(barY - 0.5), '1:1 PRINT SCALE CHECK = 50.0 mm');

      cmds.push('0 0 0 RG 0.75 w [] 0 d');
      pushPolygonPath(geom.notchedOutline);

      if (geom.edgeNotches.length > 0) {
        cmds.push('0.05 0.35 0.75 RG 0.45 w [2.5 2] 0 d');
        for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
          const en = geom.edgeNotches[ni];
          const nx0 = en.panelX - en.effW * 0.5;
          const ny0 = en.panelY - en.effH * 0.5;
          cmds.push(
            ptX(nx0) + ' ' + ptY(ny0) + ' ' +
            (en.effW * PT_PER_MM).toFixed(3) + ' ' + (en.effH * PT_PER_MM).toFixed(3) + ' re S'
          );
        }
        cmds.push('[] 0 d');
      }

      cmds.push('0 0 0 RG 0.65 w [] 0 d');
      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        if (c.shape === 'circle') {
          pushCirclePath(c.panelX, c.panelY, c.effR);
        } else if (c.shape === 'slot') {
          pushPolygonPath(buildSlotPolygon(c.panelX, c.panelY, c.effW, c.effH, 16));
        } else {
          const rx0 = c.panelX - c.effW * 0.5;
          const ry0 = c.panelY - c.effH * 0.5;
          cmds.push(
            ptX(rx0) + ' ' + ptY(ry0) + ' ' +
            (c.effW * PT_PER_MM).toFixed(3) + ' ' + (c.effH * PT_PER_MM).toFixed(3) + ' re S'
          );
        }
      }

      cmds.push('0.35 0.35 0.35 RG 0.35 w');
      for (let li = 0; li < geom.activeCutouts.length; li += 1) {
        const ac = geom.activeCutouts[li];
        cmds.push(ptX(ac.panelX - 0.9) + ' ' + ptY(ac.panelY) + ' m ' + ptX(ac.panelX + 0.9) + ' ' + ptY(ac.panelY) + ' l S');
        cmds.push(ptX(ac.panelX) + ' ' + ptY(ac.panelY - 0.9) + ' m ' + ptX(ac.panelX) + ' ' + ptY(ac.panelY + 0.9) + ' l S');
        const lblOffset = ac.shape === 'circle' ? (ac.effR + 0.8) : (ac.effH * 0.5 + 0.8);
        pushText('F1', 6.5, ptX(ac.panelX - 2.5), ptY(ac.panelY + lblOffset), ac.ref + ' ' + ac.sizeCsv);
      }

      cmds.push('0.3 0.3 0.3 RG 0.4 w');
      cmds.push(ptX(0) + ' ' + ptY(H + 1.2) + ' m ' + ptX(0) + ' ' + ptY(H + 5.5) + ' l S');
      cmds.push(ptX(W) + ' ' + ptY(H + 1.2) + ' m ' + ptX(W) + ' ' + ptY(H + 5.5) + ' l S');
      cmds.push(ptX(0) + ' ' + ptY(H + 4.2) + ' m ' + ptX(W) + ' ' + ptY(H + 4.2) + ' l S');
      pushText('F1', 7.5, ptX(W * 0.5 - 6), ptY(H + 5.0), W.toFixed(2) + ' mm');

      cmds.push(ptX(W + 1.2) + ' ' + ptY(0) + ' m ' + ptX(W + 5.5) + ' ' + ptY(0) + ' l S');
      cmds.push(ptX(W + 1.2) + ' ' + ptY(H) + ' m ' + ptX(W + 5.5) + ' ' + ptY(H) + ' l S');
      cmds.push(ptX(W + 4.2) + ' ' + ptY(0) + ' m ' + ptX(W + 4.2) + ' ' + ptY(H) + ' l S');
      pushText('F1', 7.5, ptX(W + 5.2), ptY(H * 0.5 - 1.0), H.toFixed(2) + ' mm');

      cmds.push('0.05 0.35 0.75 RG 0.6 w');
      cmds.push(ptX(ox - 1.8) + ' ' + ptY(oy) + ' m ' + ptX(ox + 1.8) + ' ' + ptY(oy) + ' l S');
      cmds.push(ptX(ox) + ' ' + ptY(oy - 1.8) + ' m ' + ptX(ox) + ' ' + ptY(oy + 1.8) + ' l S');
      pushText('F2', 6.5, ptX(ox + 0.8), ptY(oy - 2.6), '(0,0)');

      const schedStartY = Math.min(62, boardOriginYMm - 12);
      pushText('F2', 8, pagePtX(18), pagePtY(schedStartY), 'CUTOUT SCHEDULE (X, Y in mm relative to selected origin):');
      const maxSchedRows = Math.min(geom.activeCutouts.length, 10);
      for (let si = 0; si < maxSchedRows; si += 1) {
        const sr = geom.activeCutouts[si];
        const rowY = schedStartY - 4.2 * (si + 1);
        if (rowY < 17) break;
        const lineStr =
          (si + 1) + '. ' + sr.ref +
          ' [' + sr.cat.toUpperCase() + ' / ' + sr.shape.toUpperCase() + ']' +
          '  X=' + sr.coordX.toFixed(2) + ' mm, Y=' + sr.coordY.toFixed(2) + ' mm' +
          '  Size=' + sr.sizeCsv + ' mm';
        pushText('F1', 7.2, pagePtX(20), pagePtY(rowY), lineStr);
      }

      const streamBody = cmds.join('\n') + '\n';
      const objects = [
        '1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
        '2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n',
        '3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ' + pageWPt.toFixed(2) + ' ' + pageHPt.toFixed(2) + '] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n',
        '4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n',
        '5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n',
        '6 0 obj\n<< /Length ' + streamBody.length + ' >>\nstream\n' + streamBody + 'endstream\nendobj\n',
      ];

      let pdf = '%PDF-1.4\n';
      const offsets = [0];
      for (let oi = 0; oi < objects.length; oi += 1) {
        offsets.push(pdf.length);
        pdf += objects[oi];
      }
      const xrefPos = pdf.length;
      pdf += 'xref\n0 ' + (objects.length + 1) + '\n';
      pdf += '0000000000 65535 f \n';
      for (let xi = 1; xi < offsets.length; xi += 1) {
        pdf += String(offsets[xi]).padStart(10, '0') + ' 00000 n \n';
      }
      pdf += 'trailer\n<< /Size ' + (objects.length + 1) + ' /Root 1 0 R >>\n';
      pdf += 'startxref\n' + xrefPos + '\n%%EOF\n';
      return pdf;
    }

    // 4. RS-274X Gerber Mechanical Outline & Cutouts (.gko) Generator
    function generateGerber(overrideOpts) {
      const geom = computePanelGeometry(overrideOpts);
      if (!geom.hasBoard) return '';
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const SCALE = 100000;

      function gCoord(mmVal) { return String(Math.round(Number(mmVal || 0) * SCALE)); }
      function gXY(xMm, yMm) { return 'X' + gCoord(xMm) + 'Y' + gCoord(yMm); }

      const safeBoard = sanitizeAsciiText(geom.boardName) || 'PCB_Board';
      const lines = [
        'G04 EprjPhys 2D Panel Mechanical Outline & Cutouts (RS-274X .gko)*',
        'G04 Board: ' + safeBoard + ' | Size: ' + geom.widthMm.toFixed(3) + 'x' + geom.heightMm.toFixed(3) + ' mm*',
        'G04 View: ' + sanitizeAsciiText(geom.stampText) + '*',
        'G04 Origin: ' + (geom.origin === 'center' ? 'BOARD_CENTER' : 'BOTTOM_LEFT') + ' | Tolerance: +' + geom.toleranceMm.toFixed(2) + ' mm*',
        '%FSLAX45Y45*%',
        '%MOMM*%',
        '%TF.FileFunction,Profile,NP*%',
        '%TF.Part,Single*%',
        '%LPD*%',
        '%ADD10C,0.10000*%',
        'D10*',
        'G75*',
      ];

      function plotClosedLoop(ptsPanel) {
        if (!Array.isArray(ptsPanel) || ptsPanel.length < 3) return;
        lines.push('G01*');
        const startXY = gXY(ptsPanel[0][0] - ox, ptsPanel[0][1] - oy);
        lines.push(startXY + 'D02*');
        for (let i = 1; i < ptsPanel.length; i += 1) {
          lines.push(gXY(ptsPanel[i][0] - ox, ptsPanel[i][1] - oy) + 'D01*');
        }
        lines.push(startXY + 'D01*');
      }

      function plotClosedCircle(cx, cy, r) {
        const xRight = gCoord(cx + r);
        const xLeft = gCoord(cx - r);
        const yMid = gCoord(cy);
        const halfSpan = Math.round((Number(xRight) - Number(xLeft)) * 0.5);
        const xStart = Number(xLeft) + halfSpan * 2;
        lines.push('G01*');
        lines.push('X' + xStart + 'Y' + yMid + 'D02*');
        lines.push('G03*');
        lines.push('X' + xLeft + 'Y' + yMid + 'I-' + halfSpan + 'J0D01*');
        lines.push('X' + xStart + 'Y' + yMid + 'I' + halfSpan + 'J0D01*');
        lines.push('G01*');
      }

      lines.push('G04 --- Outer Panel Profile (with Edge Notches Merged) ---*');
      plotClosedLoop(geom.notchedOutline);

      if (geom.interiorCutouts.length > 0) {
        lines.push('G04 --- Interior Cutout Loops ---*');
        for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
          const c = geom.interiorCutouts[ci];
          if (c.shape === 'circle') {
            plotClosedCircle(c.coordX, c.coordY, c.effR);
          } else if (c.shape === 'slot') {
            plotClosedLoop(buildSlotPolygon(c.panelX, c.panelY, c.effW, c.effH, 20));
          } else {
            const x0 = c.panelX - c.effW * 0.5;
            const y0 = c.panelY - c.effH * 0.5;
            const x1 = c.panelX + c.effW * 0.5;
            const y1 = c.panelY + c.effH * 0.5;
            plotClosedLoop([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]);
          }
        }
      }

      lines.push('M02*');
      return lines.join('\n') + '\n';
    }

    // 5. UTF-8 BOM CNC / Drilling Coordinate CSV (.csv) Generator
    function csvCell(val) {
      const s = String(val == null ? '' : val);
      if (/[",\r\n]/.test(s)) {
        return '"' + s.replace(/"/g, '""') + '"';
      }
      return s;
    }

    function generateCSV(overrideOpts) {
      const geom = computePanelGeometry(overrideOpts);
      if (!geom.hasBoard) return '';
      const rows = ['类别,位号,形状,X(mm),Y(mm),尺寸(mm),所在面'];
      const sideLabel = geom.side === 'bottom' ? '背板(X镜像)' : '顶板';
      for (let i = 0; i < geom.activeCutouts.length; i += 1) {
        const c = geom.activeCutouts[i];
        rows.push([
          csvCell(c.catLabel),
          csvCell(c.ref),
          csvCell(c.shapeLabel),
          c.coordX.toFixed(2),
          c.coordY.toFixed(2),
          csvCell(c.sizeCsv),
          csvCell(sideLabel),
        ].join(','));
      }
      return '\uFEFF' + rows.join('\r\n') + '\r\n';
    }

    function generateFilePayload(format, overrideOpts) {
      const spec = getFormatSpec(format || moduleState.format);
      const geom = computePanelGeometry(overrideOpts);
      if (!geom.hasBoard) return null;

      let content = '';
      if (spec.id === 'DXF') content = generateDXF(overrideOpts);
      else if (spec.id === 'SVG') content = generateSVG(overrideOpts);
      else if (spec.id === 'PDF') content = generatePDF(overrideOpts);
      else if (spec.id === 'GKO') content = generateGerber(overrideOpts);
      else if (spec.id === 'CSV') content = generateCSV(overrideOpts);

      const sideSuffix = geom.side === 'bottom' ? 'bottom-mirror' : 'top';
      const filename = sanitizeFileStem(geom.boardName) + '-panel-' + sideSuffix + spec.ext;
      const byteLength = typeof TextEncoder !== 'undefined'
        ? new TextEncoder().encode(content).byteLength
        : content.length;

      return {
        format: spec.id,
        ext: spec.ext,
        mime: spec.mime,
        filename,
        content,
        bytes: byteLength,
        side: geom.side,
        cutoutCount: geom.activeCutouts.length,
      };
    }

    // Monochrome 1:1 CAD Wireframe inside modal (collapsed by default; uses scale(0.1) text >= 17)
    function buildModalWireframeSvg(geom) {
      if (!geom.hasBoard) return '';
      const W = geom.widthMm;
      const H = geom.heightMm;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const padL = 8;
      const padT = 8;
      const padR = 13;
      const padB = 9;
      const vbW = W + padL + padR;
      const vbH = H + padT + padB;

      function sx(px) { return px; }
      function sy(py) { return H - py; }
      function pathFromPoly(pts) {
        if (!pts || !pts.length) return '';
        const d = [];
        for (let i = 0; i < pts.length; i += 1) {
          d.push((i === 0 ? 'M' : 'L') + sx(pts[i][0]).toFixed(2) + ',' + sy(pts[i][1]).toFixed(2));
        }
        d.push('Z');
        return d.join(' ');
      }
      function wfText(x, y, szTimes10, cls, extra, txt) {
        return (
          '<text transform="translate(' + x.toFixed(2) + ' ' + y.toFixed(2) + ') scale(0.1)" font-size="' +
          String(szTimes10) + '" class="' + cls + '"' + (extra ? (' ' + extra) : '') + '>' +
          escXml(txt) + '</text>'
        );
      }

      const parts = [];
      parts.push(
        '<svg class="ep-panel-wf-svg" viewBox="' +
        (-padL).toFixed(2) + ' ' + (-padT).toFixed(2) + ' ' + vbW.toFixed(2) + ' ' + vbH.toFixed(2) +
        '" role="img" aria-label="面板 1:1 单色 CAD 线框预览">'
      );

      const orgX = sx(ox);
      const orgY = sy(oy);
      parts.push('<line x1="' + (-padL + 1).toFixed(2) + '" y1="' + orgY.toFixed(2) + '" x2="' + (W + 2).toFixed(2) + '" y2="' + orgY.toFixed(2) + '" class="ep-wf-axis"/>');
      parts.push('<line x1="' + orgX.toFixed(2) + '" y1="-2" x2="' + orgX.toFixed(2) + '" y2="' + (H + 2).toFixed(2) + '" class="ep-wf-axis"/>');

      parts.push('<path d="' + pathFromPoly(geom.notchedOutline) + '" class="ep-wf-outline"/>');

      for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
        const en = geom.edgeNotches[ni];
        parts.push(
          '<rect x="' + (sx(en.panelX) - en.effW * 0.5).toFixed(2) +
          '" y="' + (sy(en.panelY) - en.effH * 0.5).toFixed(2) +
          '" width="' + en.effW.toFixed(2) +
          '" height="' + en.effH.toFixed(2) + '" class="ep-wf-notch-ghost"/>'
        );
      }

      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        const cx = sx(c.panelX);
        const cy = sy(c.panelY);
        if (c.shape === 'circle') {
          parts.push('<circle cx="' + cx.toFixed(2) + '" cy="' + cy.toFixed(2) + '" r="' + c.effR.toFixed(2) + '" class="ep-wf-cutout"/>');
        } else if (c.shape === 'slot') {
          const rCap = Math.min(c.effW, c.effH) * 0.5;
          parts.push(
            '<rect x="' + (cx - c.effW * 0.5).toFixed(2) + '" y="' + (cy - c.effH * 0.5).toFixed(2) +
            '" width="' + c.effW.toFixed(2) + '" height="' + c.effH.toFixed(2) +
            '" rx="' + rCap.toFixed(2) + '" class="ep-wf-cutout"/>'
          );
        } else {
          parts.push(
            '<rect x="' + (cx - c.effW * 0.5).toFixed(2) + '" y="' + (cy - c.effH * 0.5).toFixed(2) +
            '" width="' + c.effW.toFixed(2) + '" height="' + c.effH.toFixed(2) + '" class="ep-wf-cutout"/>'
          );
        }
      }

      for (let li = 0; li < geom.activeCutouts.length; li += 1) {
        const ac = geom.activeCutouts[li];
        const ax = sx(ac.panelX);
        const ay = sy(ac.panelY);
        parts.push('<line x1="' + (ax - 0.7).toFixed(2) + '" y1="' + ay.toFixed(2) + '" x2="' + (ax + 0.7).toFixed(2) + '" y2="' + ay.toFixed(2) + '" class="ep-wf-cross"/>');
        parts.push('<line x1="' + ax.toFixed(2) + '" y1="' + (ay - 0.7).toFixed(2) + '" x2="' + ax.toFixed(2) + '" y2="' + (ay + 0.7).toFixed(2) + '" class="ep-wf-cross"/>');
        const lblY = ay - (ac.shape === 'circle' ? ac.effR + 0.5 : ac.effH * 0.5 + 0.5);
        parts.push(wfText(ax, lblY, 17, 'ep-wf-lbl', 'text-anchor="middle"', ac.ref));
      }

      parts.push('<line x1="0" y1="-3.4" x2="' + W.toFixed(2) + '" y2="-3.4" class="ep-wf-dim"/>');
      parts.push('<line x1="0" y1="-1.2" x2="0" y2="-4.4" class="ep-wf-dim"/>');
      parts.push('<line x1="' + W.toFixed(2) + '" y1="-1.2" x2="' + W.toFixed(2) + '" y2="-4.4" class="ep-wf-dim"/>');
      parts.push(wfText(W * 0.5, -4.3, 19, 'ep-wf-dim-txt', 'text-anchor="middle"', W.toFixed(1) + ' mm'));

      parts.push('<line x1="' + (W + 3.4).toFixed(2) + '" y1="0" x2="' + (W + 3.4).toFixed(2) + '" y2="' + H.toFixed(2) + '" class="ep-wf-dim"/>');
      parts.push('<line x1="' + (W + 1.2).toFixed(2) + '" y1="0" x2="' + (W + 4.4).toFixed(2) + '" y2="0" class="ep-wf-dim"/>');
      parts.push('<line x1="' + (W + 1.2).toFixed(2) + '" y1="' + H.toFixed(2) + '" x2="' + (W + 4.4).toFixed(2) + '" y2="' + H.toFixed(2) + '"/>');
      parts.push(wfText(W + 4.4, H * 0.5 + 0.6, 19, 'ep-wf-dim-txt', '', H.toFixed(1) + ' mm'));

      parts.push('<circle cx="' + orgX.toFixed(2) + '" cy="' + orgY.toFixed(2) + '" r="0.65" class="ep-wf-origin"/>');
      parts.push(wfText(0, H + 5.2, 18, 'ep-wf-stamp', '', geom.stampText));
      parts.push('</svg>');
      return parts.join('');
    }

    function injectStyles() {
      if (typeof document === 'undefined') return;
      if (document.getElementById('eprjphys-panel-drawing-css')) return;
      const style = document.createElement('style');
      style.id = 'eprjphys-panel-drawing-css';
      style.textContent = [
        '#panelExportModal { z-index: 960; }',
        '#panelExportModal .jlc-rules-dialog {',
        '  width: min(760px, 95vw);',
        '  height: auto;',
        '  min-width: min(340px, 95vw);',
        '  min-height: 0;',
        '  max-height: 88vh;',
        '  resize: none;',
        '}',
        '#panelExportModal .ep-panel-head-left {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  gap: var(--sp-2);',
        '  min-width: 0;',
        '}',
        '#panelExportModal .ep-panel-board-pill {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  height: 20px;',
        '  padding: 0 6px;',
        '  border: 1px solid var(--border-control);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-control);',
        '  color: var(--text-secondary);',
        '  font-family: var(--font-mono);',
        '  font-size: var(--fs-meta);',
        '  white-space: nowrap;',
        '  overflow: hidden;',
        '  text-overflow: ellipsis;',
        '}',
        '#panelExportModal .ep-wf-toggle.active {',
        '  background: var(--int-selected-bg);',
        '  color: var(--accent-fg);',
        '  border-color: var(--accent);',
        '  font-weight: var(--fw-strong);',
        '}',
        '#panelExportModal .jlc-rules-tabs {',
        '  display: flex;',
        '  align-items: center;',
        '  gap: 2px;',
        '}',
        '#panelExportModal .ep-mirror-badge {',
        '  margin-left: auto;',
        '  margin-bottom: 4px;',
        '  display: inline-flex;',
        '  align-items: center;',
        '  height: 20px;',
        '  padding: 0 6px;',
        '  border-radius: var(--radius);',
        '  border: 1px solid var(--border-control);',
        '  background: var(--bg-recessed);',
        '  color: var(--text-secondary);',
        '  font-size: var(--fs-meta);',
        '  white-space: nowrap;',
        '}',
        '#panelExportModal .ep-mirror-badge.is-mirror {',
        '  background: var(--verdict-warn-bg);',
        '  color: var(--verdict-warn-fg);',
        '  border-color: var(--verdict-warn-border);',
        '  font-weight: var(--fw-strong);',
        '}',
        '#panelExportModal .about-modal-body {',
        '  padding: var(--sp-3);',
        '  display: flex;',
        '  flex-direction: column;',
        '  gap: var(--sp-2);',
        '  overflow-y: auto;',
        '  min-height: 0;',
        '}',
        '#panelExportModal .about-modal-toolbar {',
        '  display: flex;',
        '  align-items: center;',
        '  justify-content: space-between;',
        '  gap: var(--sp-2);',
        '  flex-wrap: wrap;',
        '}',
        '#panelExportModal .about-chk-row {',
        '  display: flex;',
        '  flex-wrap: wrap;',
        '  gap: var(--sp-1) var(--sp-3);',
        '  font-size: var(--fs-meta);',
        '  color: var(--text-primary);',
        '}',
        '#panelExportModal .about-chk-row label {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  gap: var(--sp-1);',
        '  cursor: pointer;',
        '}',
        '#panelExportModal .ep-count-summary {',
        '  font-size: var(--fs-meta);',
        '  color: var(--text-secondary);',
        '}',
        '#panelExportModal .ep-param-bar {',
        '  display: flex;',
        '  flex-wrap: wrap;',
        '  align-items: center;',
        '  gap: var(--sp-2) var(--sp-3);',
        '  padding: 6px var(--sp-2);',
        '  background: var(--bg-header);',
        '  border: 1px solid var(--border-seam);',
        '  border-radius: var(--radius);',
        '  font-size: var(--fs-meta);',
        '  color: var(--text-secondary);',
        '}',
        '#panelExportModal .ep-param-item {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  gap: 5px;',
        '  white-space: nowrap;',
        '}',
        '#panelExportModal .ep-tol-slider {',
        '  width: 76px;',
        '  accent-color: var(--accent);',
        '}',
        '#panelExportModal .ep-tol-val {',
        '  color: var(--text-primary);',
        '  min-width: 54px;',
        '}',
        '#panelExportModal .ep-param-select,',
        '#panelExportModal .ep-param-num {',
        '  height: 22px;',
        '  padding: 0 6px;',
        '  font-size: var(--fs-meta);',
        '  border: 1px solid var(--border-control);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-control);',
        '  color: var(--text-primary);',
        '}',
        '#panelExportModal .ep-param-num {',
        '  width: 56px;',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-wf-box {',
        '  border: 1px solid var(--border-seam);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-recessed);',
        '  padding: var(--sp-2);',
        '}',
        '#panelExportModal .ep-wf-box[hidden] { display: none !important; }',
        '#panelExportModal .ep-panel-wf-svg {',
        '  display: block;',
        '  width: 100%;',
        '  max-height: 186px;',
        '}',
        '#panelExportModal .ep-wf-outline {',
        '  fill: none;',
        '  stroke: var(--text-primary);',
        '  stroke-width: 0.32;',
        '  stroke-linejoin: round;',
        '}',
        '#panelExportModal .ep-wf-cutout {',
        '  fill: var(--accent-subtle);',
        '  stroke: var(--text-primary);',
        '  stroke-width: 0.24;',
        '}',
        '#panelExportModal .ep-wf-notch-ghost {',
        '  fill: none;',
        '  stroke: var(--accent);',
        '  stroke-width: 0.2;',
        '  stroke-dasharray: 0.9 0.7;',
        '}',
        '#panelExportModal .ep-wf-axis {',
        '  stroke: var(--border-subtle);',
        '  stroke-width: 0.14;',
        '  stroke-dasharray: 1.2 1.0;',
        '}',
        '#panelExportModal .ep-wf-cross {',
        '  stroke: var(--text-muted);',
        '  stroke-width: 0.16;',
        '}',
        '#panelExportModal .ep-wf-dim {',
        '  stroke: var(--text-secondary);',
        '  stroke-width: 0.16;',
        '}',
        '#panelExportModal .ep-wf-origin {',
        '  fill: none;',
        '  stroke: var(--accent);',
        '  stroke-width: 0.22;',
        '}',
        '#panelExportModal .ep-wf-lbl {',
        '  fill: var(--text-primary);',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-wf-dim-txt {',
        '  fill: var(--text-secondary);',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-wf-stamp {',
        '  fill: var(--text-secondary);',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-table-scroll {',
        '  width: 100%;',
        '  overflow-x: auto;',
        '  border: 1px solid var(--border-seam);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-recessed);',
        '}',
        '#panelExportModal .about-cutout-table {',
        '  width: 100%;',
        '  border: none;',
        '  border-collapse: collapse;',
        '  font-size: var(--fs-meta);',
        '}',
        '#panelExportModal .about-cutout-table th,',
        '#panelExportModal .about-cutout-table td {',
        '  text-align: left;',
        '  padding: 5px 6px;',
        '  border-bottom: 1px solid var(--border-subtle);',
        '  vertical-align: middle;',
        '  white-space: nowrap;',
        '}',
        '#panelExportModal .about-cutout-table th {',
        '  background: var(--bg-header);',
        '  color: var(--text-secondary);',
        '  font-weight: var(--fw-strong);',
        '}',
        '#panelExportModal .about-cutout-table tr:last-child td { border-bottom: none; }',
        '#panelExportModal .ep-col-chk { width: 28px; text-align: center !important; }',
        '#panelExportModal .ep-col-cat { width: 54px; }',
        '#panelExportModal .ep-col-shape { width: 88px; }',
        '#panelExportModal .ep-col-coord { width: 104px; }',
        '#panelExportModal .ep-col-size { width: 108px; }',
        '#panelExportModal .ep-col-height { width: 56px; color: var(--text-secondary); }',
        '#panelExportModal .ep-empty-cell {',
        '  text-align: center !important;',
        '  color: var(--text-muted);',
        '  padding: 16px var(--sp-2) !important;',
        '}',
        '#panelExportModal .ep-ref-strong { font-weight: var(--fw-strong); }',
        '#panelExportModal .ep-desc-muted { color: var(--text-secondary); }',
        '#panelExportModal .ep-row-muted td { opacity: 0.52; }',
        '#panelExportModal .ep-shape-select {',
        '  height: 22px;',
        '  padding: 0 4px;',
        '  font-size: var(--fs-meta);',
        '  border: 1px solid var(--border-control);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-control);',
        '  color: var(--text-primary);',
        '}',
        '#panelExportModal .ep-tag-notch {',
        '  display: inline-block;',
        '  margin-left: 4px;',
        '  padding: 0 4px;',
        '  line-height: 16px;',
        '  border-radius: var(--radius);',
        '  border: 1px solid var(--info-border);',
        '  background: var(--accent-subtle);',
        '  color: var(--accent-fg);',
        '  font-size: var(--fs-meta);',
        '}',
        '#panelExportModal .jlc-rules-foot { flex-wrap: wrap; }',
        '#panelExportModal #aboutPanelFmt { min-width: 210px; max-width: 100%; }',
      ].join('\n');
      document.head.appendChild(style);
    }

    function ensureModalDom() {
      if (typeof document === 'undefined' || !document.body) return null;
      injectStyles();

      let modal = document.getElementById('panelExportModal');
      if (!modal) {
        modal = document.createElement('div');
        modal.id = 'panelExportModal';
        modal.className = 'jlc-rules-backdrop';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-labelledby', 'panelModalTitle');
        document.body.appendChild(modal);
      } else if (modal.parentElement !== document.body) {
        document.body.appendChild(modal);
      }

      if (modal.dataset.eprjPanelUpgraded === '1') {
        return modal;
      }

      const fmtOptsHtml = FORMATS.map((f) => {
        const sel = f.id === moduleState.format ? ' selected' : '';
        return '<option value="' + f.id + '"' + sel + '>' + escHtml(f.label) + '</option>';
      }).join('');

      modal.innerHTML = [
        '<div class="jlc-rules-dialog" tabindex="-1">',
        '  <div class="jlc-rules-head">',
        '    <div class="ep-panel-head-left">',
        '      <span id="panelModalTitle" class="jlc-rules-title">导出顶/背板图纸</span>',
        '      <span id="panelBoardBadge" class="ep-panel-board-pill">未加载板卡</span>',
        '    </div>',
        '    <div class="jlc-rules-head-actions">',
        '      <button class="btn btn-xs ep-wf-toggle" id="btnTogglePanelWireframe" type="button" aria-expanded="false">预览线框</button>',
        '      <button class="btn btn-xs btn-ghost" id="btnClosePanelModalX" type="button" aria-label="关闭">×</button>',
        '    </div>',
        '  </div>',
        '  <div class="jlc-rules-tabs" role="tablist">',
        '    <button class="jlc-rules-tab active" id="btnAboutSideTop" type="button" role="tab" aria-selected="true">顶板</button>',
        '    <button class="jlc-rules-tab" id="btnAboutSideBottom" type="button" role="tab" aria-selected="false">背板</button>',
        '    <span id="panelMirrorBadge" class="ep-mirror-badge">正面视向 (1:1)</span>',
        '  </div>',
        '  <div class="about-modal-body">',
        '    <div class="about-modal-toolbar">',
        '      <div class="about-chk-row" aria-label="开口类别">',
        '        <label><input type="checkbox" checked data-about-cat="button" />按钮</label>',
        '        <label><input type="checkbox" checked data-about-cat="led" />指示灯</label>',
        '        <label><input type="checkbox" checked data-about-cat="switch" />开关</label>',
        '        <label><input type="checkbox" checked data-about-cat="connector" />接口</label>',
        '        <label><input type="checkbox" checked data-about-cat="hole" />安装孔</label>',
        '      </div>',
        '      <span id="panelSelectedCountText" class="mono num ep-count-summary">已选 0 项</span>',
        '    </div>',
        '    <div class="ep-param-bar">',
        '      <label class="ep-param-item" title="对按钮、指示灯、开关、接口叠加单边扩孔公差；安装孔保持标称孔径">',
        '        <span>割缝公差</span>',
        '        <input id="aboutTolSlider" class="ep-tol-slider" type="range" min="0" max="0.5" step="0.05" value="0.20" />',
        '        <span id="aboutTolVal" class="mono num ep-tol-val">+0.20 mm</span>',
        '      </label>',
        '      <label class="ep-param-item">',
        '        <span>坐标原点</span>',
        '        <select id="panelOriginSelect" class="ep-param-select" aria-label="坐标原点">',
        '          <option value="bottom-left">左下角原点</option>',
        '          <option value="center">板中心原点</option>',
        '        </select>',
        '      </label>',
        '      <label class="ep-param-item" title="过滤低于面板离板净空高度的扁平器件；指示灯透光孔与贯穿安装孔自动保留">',
        '        <span>离板高度 ≥</span>',
        '        <input id="panelHeightInput" class="ep-param-num num" type="number" min="0" max="15" step="0.5" value="2.0" aria-label="面板离板高度过滤" />',
        '        <span class="mono">mm</span>',
        '      </label>',
        '    </div>',
        '    <div id="panelWireframeWrap" class="ep-wf-box" hidden>',
        '      <div id="panelWireframeHost"></div>',
        '    </div>',
        '    <div class="ep-table-scroll">',
        '      <table class="about-cutout-table" aria-label="开口清单">',
        '        <thead>',
        '          <tr>',
        '            <th class="ep-col-chk"><input type="checkbox" id="chkPanelAllRows" checked aria-label="全选当前开口" /></th>',
        '            <th class="ep-col-cat">类别</th>',
        '            <th>位号 / 识别说明</th>',
        '            <th class="ep-col-shape">开孔形状</th>',
        '            <th class="ep-col-coord">坐标 (mm)</th>',
        '            <th class="ep-col-size">开孔尺寸</th>',
        '            <th class="ep-col-height">高度</th>',
        '          </tr>',
        '        </thead>',
        '        <tbody id="aboutCutoutTableBody"></tbody>',
        '      </table>',
        '    </div>',
        '  </div>',
        '  <div class="jlc-rules-foot">',
        '    <div class="jlc-rules-foot-left">',
        '      <select id="aboutPanelFmt" class="jlc-rules-preset-select" aria-label="导出格式">',
        fmtOptsHtml,
        '      </select>',
        '    </div>',
        '    <div class="jlc-rules-foot-right">',
        '      <button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelPanelModal" type="button">取消</button>',
        '      <button class="jlc-rules-btn jlc-rules-btn-primary" id="btnConfirmPanelExport" type="button">导出图纸</button>',
        '    </div>',
        '  </div>',
        '</div>',
      ].join('\n');

      modal.dataset.eprjPanelUpgraded = '1';
      bindModalEvents(modal);
      return modal;
    }

    function renderModalUi() {
      if (typeof document === 'undefined') return;
      const modal = document.getElementById('panelExportModal');
      if (!modal || modal.dataset.eprjPanelUpgraded !== '1') return;

      const geom = computePanelGeometry();
      const badge = document.getElementById('panelBoardBadge');
      if (badge) {
        badge.textContent = geom.hasBoard
          ? (geom.boardName + ' · ' + geom.widthMm.toFixed(1) + ' × ' + geom.heightMm.toFixed(1) + ' mm')
          : '未加载板卡';
      }

      const topBtn = document.getElementById('btnAboutSideTop');
      const botBtn = document.getElementById('btnAboutSideBottom');
      if (topBtn) {
        topBtn.classList.toggle('active', moduleState.side === 'top');
        topBtn.setAttribute('aria-selected', moduleState.side === 'top' ? 'true' : 'false');
      }
      if (botBtn) {
        botBtn.classList.toggle('active', moduleState.side === 'bottom');
        botBtn.setAttribute('aria-selected', moduleState.side === 'bottom' ? 'true' : 'false');
      }

      const mirrorBadge = document.getElementById('panelMirrorBadge');
      if (mirrorBadge) {
        if (moduleState.side === 'bottom') {
          mirrorBadge.textContent = '外视镜像 (X 轴翻转防反切)';
          mirrorBadge.classList.add('is-mirror');
        } else {
          mirrorBadge.textContent = '正面视向 (1:1)';
          mirrorBadge.classList.remove('is-mirror');
        }
      }

      const tolSlider = document.getElementById('aboutTolSlider');
      const tolVal = document.getElementById('aboutTolVal');
      if (tolSlider) tolSlider.value = String(moduleState.toleranceMm);
      if (tolVal) tolVal.textContent = '+' + moduleState.toleranceMm.toFixed(2) + ' mm';

      const originSel = document.getElementById('panelOriginSelect');
      if (originSel) originSel.value = moduleState.origin;

      const heightInput = document.getElementById('panelHeightInput');
      if (heightInput && document.activeElement !== heightInput) {
        heightInput.value = moduleState.clearanceHeightMm.toFixed(1);
      }

      const fmtSel = document.getElementById('aboutPanelFmt');
      if (fmtSel) fmtSel.value = moduleState.format;

      modal.querySelectorAll('input[data-about-cat]').forEach((chk) => {
        const cat = chk.dataset.aboutCat;
        chk.checked = Boolean(moduleState.enabledCats[cat]);
      });

      const countText = document.getElementById('panelSelectedCountText');
      if (countText) {
        countText.textContent = geom.hasBoard
          ? ('已选 ' + geom.activeCutouts.length + ' / ' + geom.candidateRows.length + ' 项')
          : '--';
      }

      const masterChk = document.getElementById('chkPanelAllRows');
      if (masterChk) {
        masterChk.disabled = !geom.hasBoard || geom.candidateRows.length === 0;
        masterChk.checked = geom.hasBoard && geom.candidateRows.length > 0 && geom.activeCutouts.length === geom.candidateRows.length;
        masterChk.indeterminate = geom.hasBoard && geom.activeCutouts.length > 0 && geom.activeCutouts.length < geom.candidateRows.length;
      }

      const confirmBtn = document.getElementById('btnConfirmPanelExport');
      if (confirmBtn) {
        confirmBtn.disabled = !geom.hasBoard;
      }

      const wfBtn = document.getElementById('btnTogglePanelWireframe');
      const wfWrap = document.getElementById('panelWireframeWrap');
      const wfHost = document.getElementById('panelWireframeHost');
      const showWf = Boolean(geom.hasBoard && moduleState.wireframeExpanded);
      if (wfBtn) {
        wfBtn.disabled = !geom.hasBoard;
        wfBtn.classList.toggle('active', showWf);
        wfBtn.setAttribute('aria-expanded', showWf ? 'true' : 'false');
      }
      if (wfWrap) {
        wfWrap.hidden = !showWf;
        if (showWf && wfHost) {
          wfHost.innerHTML = buildModalWireframeSvg(geom);
        }
      }

      const tbody = document.getElementById('aboutCutoutTableBody');
      if (!tbody) return;

      if (!geom.hasBoard) {
        tbody.innerHTML = '<tr><td colspan="7" class="ep-empty-cell">请先加载板卡后再导出面板图纸</td></tr>';
        return;
      }

      if (geom.candidateRows.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" class="ep-empty-cell">当前筛选条件下无匹配开口</td></tr>';
        return;
      }

      tbody.innerHTML = geom.candidateRows.map((r) => {
        const shapeOpts = SHAPE_OPTIONS.map((so) => {
          const sel = so.id === r.shape ? ' selected' : '';
          return '<option value="' + so.id + '"' + sel + '>' + so.label + '</option>';
        }).join('');
        const notchTag = r.shape === 'notch' ? '<span class="ep-tag-notch">板边豁口</span>' : '';
        const trCls = r.enabled ? '' : ' class="ep-row-muted"';
        return [
          '<tr' + trCls + ' data-row-id="' + escHtml(r.id) + '">',
          '  <td class="ep-col-chk"><input type="checkbox" class="ep-row-chk" data-cutout-id="' + escHtml(r.id) + '"' + (r.enabled ? ' checked' : '') + ' aria-label="选择 ' + escHtml(r.ref) + '" /></td>',
          '  <td>' + escHtml(r.catLabel) + '</td>',
          '  <td><span class="mono ep-ref-strong">' + escHtml(r.ref) + '</span> <span class="ep-desc-muted">' + escHtml(r.desc) + '</span>' + notchTag + '</td>',
          '  <td><select class="ep-shape-select" data-cutout-id="' + escHtml(r.id) + '" aria-label="' + escHtml(r.ref) + ' 开孔形状">' + shapeOpts + '</select></td>',
          '  <td class="mono num">(' + r.coordX.toFixed(2) + ', ' + r.coordY.toFixed(2) + ')</td>',
          '  <td class="mono num">' + escHtml(r.sizeDisplay) + '</td>',
          '  <td class="mono num ep-col-height">' + escHtml(r.heightLabel) + '</td>',
          '</tr>',
        ].join('');
      }).join('');
    }

    function notifyStatus(msg, level) {
      if (typeof showBanner === 'function' && level === 'warn') {
        showBanner(msg, 'warn');
        return;
      }
      if (typeof document !== 'undefined') {
        const pill = document.getElementById('connPill');
        if (pill && level !== 'warn') pill.textContent = msg;
      }
    }

    function triggerBrowserDownload(payload) {
      if (!payload || typeof document === 'undefined' || typeof Blob === 'undefined') return false;
      try {
        const blob = new Blob([payload.content], { type: payload.mime });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = payload.filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1200);
        return true;
      } catch (_e) {
        return false;
      }
    }

    function exportFile(format, overrideOpts) {
      const payload = generateFilePayload(format || moduleState.format, overrideOpts);
      if (!payload) {
        notifyStatus('请先加载板卡后再导出面板图纸', 'warn');
        return null;
      }
      triggerBrowserDownload(payload);
      if (typeof showBanner === 'function') {
        showBanner(
          '已导出' + (payload.side === 'bottom' ? '背板(X镜像)' : '顶板') +
          '图纸：' + payload.filename + '（' + payload.cutoutCount + ' 处开口）',
          'info'
        );
      } else {
        notifyStatus('已导出 ' + payload.filename, 'info');
      }
      return payload;
    }

    function bindModalEvents(modal) {
      const closeBtn = modal.querySelector('#btnClosePanelModalX');
      const cancelBtn = modal.querySelector('#btnCancelPanelModal');
      if (closeBtn) closeBtn.addEventListener('click', close);
      if (cancelBtn) cancelBtn.addEventListener('click', close);
      modal.addEventListener('click', (ev) => {
        if (ev.target === modal) close();
      });

      const topTab = modal.querySelector('#btnAboutSideTop');
      const botTab = modal.querySelector('#btnAboutSideBottom');
      if (topTab) topTab.addEventListener('click', () => setSide('top'));
      if (botTab) botTab.addEventListener('click', () => setSide('bottom'));

      const wfToggle = modal.querySelector('#btnTogglePanelWireframe');
      if (wfToggle) {
        wfToggle.addEventListener('click', () => setWireframeExpanded(!moduleState.wireframeExpanded));
      }

      modal.querySelectorAll('input[data-about-cat]').forEach((chk) => {
        chk.addEventListener('change', () => {
          moduleState.enabledCats[chk.dataset.aboutCat] = Boolean(chk.checked);
          renderModalUi();
        });
      });

      const tolSlider = modal.querySelector('#aboutTolSlider');
      if (tolSlider) {
        tolSlider.addEventListener('input', () => setTolerance(parseFloat(tolSlider.value)));
      }

      const originSel = modal.querySelector('#panelOriginSelect');
      if (originSel) {
        originSel.addEventListener('change', () => setOrigin(originSel.value));
      }

      const heightInput = modal.querySelector('#panelHeightInput');
      if (heightInput) {
        heightInput.addEventListener('input', () => {
          const v = parseFloat(heightInput.value);
          if (Number.isFinite(v)) setClearanceHeight(v);
        });
        heightInput.addEventListener('change', () => {
          setClearanceHeight(parseFloat(heightInput.value) || 0);
        });
      }

      const masterChk = modal.querySelector('#chkPanelAllRows');
      if (masterChk) {
        masterChk.addEventListener('change', () => {
          const checked = Boolean(masterChk.checked);
          const geom = computePanelGeometry();
          for (let i = 0; i < geom.candidateRows.length; i += 1) {
            const id = geom.candidateRows[i].id;
            if (!moduleState.rowOverrides[id]) moduleState.rowOverrides[id] = {};
            moduleState.rowOverrides[id].enabled = checked;
          }
          renderModalUi();
        });
      }

      const tbody = modal.querySelector('#aboutCutoutTableBody');
      if (tbody) {
        tbody.addEventListener('change', (ev) => {
          const t = ev.target;
          if (!t || !t.dataset || !t.dataset.cutoutId) return;
          const id = t.dataset.cutoutId;
          if (!moduleState.rowOverrides[id]) moduleState.rowOverrides[id] = {};
          if (t.classList.contains('ep-row-chk')) {
            moduleState.rowOverrides[id].enabled = Boolean(t.checked);
            renderModalUi();
          } else if (t.classList.contains('ep-shape-select')) {
            moduleState.rowOverrides[id].shape = t.value;
            renderModalUi();
          }
        });
      }

      const fmtSel = modal.querySelector('#aboutPanelFmt');
      if (fmtSel) {
        fmtSel.addEventListener('change', () => setFormat(fmtSel.value));
      }

      const confirmBtn = modal.querySelector('#btnConfirmPanelExport');
      if (confirmBtn) {
        confirmBtn.addEventListener('click', () => {
          const res = exportFile(moduleState.format);
          if (res) close();
        });
      }
    }

    function open(opts) {
      if (opts && opts.boardSource) {
        setBoardData(opts.boardSource);
      } else {
        ensureBoardModel(true);
      }
      if (opts && opts.side) {
        moduleState.side = opts.side === 'bottom' ? 'bottom' : 'top';
      }
      if (!opts || opts.expandWireframe !== true) {
        moduleState.wireframeExpanded = false;
      }
      probeHostEdaComponentAttrs();
      const modal = ensureModalDom();
      if (modal) {
        renderModalUi();
        modal.classList.add('open');
      }
      return api;
    }

    function close() {
      if (typeof document === 'undefined') return api;
      const modal = document.getElementById('panelExportModal');
      if (modal) modal.classList.remove('open');
      return api;
    }

    function isOpen() {
      if (typeof document === 'undefined') return false;
      const modal = document.getElementById('panelExportModal');
      return Boolean(modal && modal.classList.contains('open'));
    }

    function setSide(side) {
      moduleState.side = side === 'bottom' ? 'bottom' : 'top';
      renderModalUi();
      return moduleState.side;
    }

    function getSide() { return moduleState.side; }

    function setOrigin(origin) {
      moduleState.origin = origin === 'center' ? 'center' : 'bottom-left';
      renderModalUi();
      return moduleState.origin;
    }

    function getOrigin() { return moduleState.origin; }

    function setTolerance(mm) {
      moduleState.toleranceMm = roundN(clampNum(mm, 0, 0.5), 2);
      renderModalUi();
      return moduleState.toleranceMm;
    }

    function getTolerance() { return moduleState.toleranceMm; }

    function setClearanceHeight(mm) {
      moduleState.clearanceHeightMm = roundN(clampNum(mm, 0, 20), 2);
      renderModalUi();
      return moduleState.clearanceHeightMm;
    }

    function getClearanceHeight() { return moduleState.clearanceHeightMm; }

    function setWireframeExpanded(expanded) {
      moduleState.wireframeExpanded = Boolean(expanded);
      renderModalUi();
      return moduleState.wireframeExpanded;
    }

    function isWireframeExpanded() { return moduleState.wireframeExpanded; }

    function setFormat(fmt) {
      moduleState.format = normalizeFormat(fmt);
      renderModalUi();
      return moduleState.format;
    }

    function getFormat() { return moduleState.format; }

    function setBoardData(boardSource) {
      moduleState.customBoardSource = boardSource || null;
      moduleState.rowOverrides = Object.create(null);
      ensureBoardModel(true);
      renderModalUi();
      return moduleState.boardModel;
    }

    function refreshFromScene() {
      ensureBoardModel(true);
      renderModalUi();
      return moduleState.boardModel;
    }

    function bind() {
      if (typeof document === 'undefined') return api;
      ensureModalDom();

      const openBtn = document.getElementById('btnOpenPanelModal');
      if (openBtn && !openBtn.dataset.eprjPanelBound) {
        openBtn.dataset.eprjPanelBound = '1';
        openBtn.addEventListener('click', (ev) => {
          ev.preventDefault();
          open();
        });
      }

      if (!moduleState.initialized) {
        document.addEventListener('keydown', (ev) => {
          if (ev.key === 'Escape' && isOpen()) {
            ev.stopPropagation();
            close();
          }
        });
        if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
          Bus.on('context', () => {
            if (isOpen()) refreshFromScene();
          });
        }
        moduleState.initialized = true;
      }

      return api;
    }

    const api = {
      FORMATS,
      CAT_NAMES,
      SHAPE_NAMES,
      bind,
      init: bind,
      open,
      close,
      isOpen,
      setSide,
      getSide,
      setOrigin,
      getOrigin,
      setTolerance,
      getTolerance,
      setClearanceHeight,
      getClearanceHeight,
      setWireframeExpanded,
      isWireframeExpanded,
      setFormat,
      getFormat,
      setBoardData,
      getActiveBoardData: () => ensureBoardModel(false),
      refreshFromScene,
      recognizeCutouts,
      computePanelGeometry,
      generateDXF,
      buildDxf: generateDXF,
      generateSVG,
      buildSvg: generateSVG,
      generatePDF,
      buildPdf: generatePDF,
      generateGerber,
      generateGKO: generateGerber,
      buildGerberGko: generateGerber,
      generateCSV,
      buildCsv: generateCSV,
      generateExport: generateFilePayload,
      generateFilePayload,
      exportFile,
    };

    if (typeof window !== 'undefined') {
      window.AboutPanelDrawing = api;
      window.__EPRJ_PANEL_DRAWING__ = api;
    } else if (typeof globalThis !== 'undefined') {
      globalThis.AboutPanelDrawing = api;
      globalThis.__EPRJ_PANEL_DRAWING__ = api;
    }
    return api;
  })();
