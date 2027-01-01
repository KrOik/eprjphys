  // ===== About Workbench: 2D Panel Cutout Recognition & Classification =====
  const AboutPanelDrawingCutouts = (() => {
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

    const LIB = (typeof AboutPanelDrawingLibrary !== 'undefined' && AboutPanelDrawingLibrary)
      ? AboutPanelDrawingLibrary
      : null;

    // Re-export structured libraries from AboutPanelDrawingLibrary (with safe standalone fallbacks)
    const LED_CUTOUT_LIBRARY = LIB ? LIB.LED_CUTOUT_LIBRARY : [];
    const CONNECTOR_CUTOUT_LIBRARY = LIB ? LIB.CONNECTOR_CUTOUT_LIBRARY : [];
    const BUTTON_CUTOUT_LIBRARY = LIB ? LIB.BUTTON_CUTOUT_LIBRARY : [];
    const SWITCH_CUTOUT_LIBRARY = LIB ? LIB.SWITCH_CUTOUT_LIBRARY : [];
    const POT_ENCODER_LIBRARY = LIB ? LIB.POT_ENCODER_LIBRARY : [];
    const DISPLAY_CUTOUT_LIBRARY = LIB ? LIB.DISPLAY_CUTOUT_LIBRARY : [];
    const ACOUSTIC_SENSOR_LIBRARY = LIB ? LIB.ACOUSTIC_SENSOR_LIBRARY : [];
    const HOLE_CUTOUT_LIBRARY = LIB ? LIB.HOLE_CUTOUT_LIBRARY : [];

    function matchLibEntry(lib, text) {
      if (LIB && typeof LIB.matchLibraryEntry === 'function') {
        return LIB.matchLibraryEntry(lib, text);
      }
      if (!Array.isArray(lib)) return null;
      for (let i = 0; i < lib.length; i += 1) {
        const item = lib[i];
        if (item && item.test && item.test.test(text)) return item;
      }
      return null;
    }

    function isExcludedPkg(fp, fpUp, refUp, token) {
      if (LIB && typeof LIB.isExcludedComponent === 'function') {
        return LIB.isExcludedComponent(fp, fpUp, refUp, token);
      }
      if (/^(?:FID|MARK|NT|SJ)\d*$/i.test(refUp)) return true;
      if (/FIDUCIAL|NET[-_]?TIE|跳线焊盘|SOLDER[-_]?JUMPER|TOGO_MODE|18650|CR1220|CR2032|HFD4|散热片/i.test(token)) return true;
      if (/SENSORM-SMD|OPTO-SMD|RES-ADJ|SW-SMD|SW-TH|KEY-SMD|KEY-TH|LED-SEG|LED-SMD|LED-TH/i.test(fpUp)) return false;
      return /^(?:SOP|SOIC|SO-\d|ESOP|SSOP|TSSOP|MSOP|VSSOP|WSON|DFN|QFN|VQFN|TQFN|UQFN|SQFN|LQFN|UFQFPN|WQFN|HVQFN|LFCSP|QFP|LQFP|TQFP|BGA|FBGA|TFBGA|LGA|PLCC|WLCSP|SOT-\d|TSOT|SC-70|TO-220|TO-247|TO-252|TO-263|TO-92|DIP-\d+_L|SMD-\d+_L|CAP-TH|CAP-SMD|IND-SMD|IND-TH|OSC-SMD|OSC-TH|CRYSTAL|HC-49|XFMR|RELAY-|BAT-TH|BAT-SMD|ANT-SMD|FUSE-|F0402|F0603|F0805|F1206|F1812|F2410|\d+\*\d+\*\d+)/i.test(fp);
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

    function unwrapScenePayload(raw, fallbackBoardName) {
      if (!raw || typeof raw !== 'object') return null;
      const scene = (raw.scene && typeof raw.scene === 'object') ? raw.scene : raw;
      if (!Array.isArray(scene.bbox_mm) || scene.bbox_mm.length !== 4) return null;
      const b = scene.bbox_mm.map(Number);
      if (!b.every(Number.isFinite) || b[2] <= b[0] || b[3] <= b[1]) return null;

      const boardName = raw.boardName
        || raw.board_name
        || (raw.metadata && raw.metadata.name)
        || scene.board_name
        || fallbackBoardName
        || 'PCB_Board';

      return {
        boardName: String(boardName),
        scene,
        components3d: Array.isArray(raw.components3d) ? raw.components3d : null,
        panelCutouts: Array.isArray(raw.panelCutouts) ? raw.panelCutouts : null,
      };
    }

    function classifySideFromLayer(layerStr) {
      return LayerUtils.classifySideFromLayer(layerStr);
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

    function computeProportionalLedSizing(fpUp, valUp, compW, compH, padCount, drillCount, padStats) {
      const clampNum = AboutGeometryUtils.clampNum;
      const roundN = AboutGeometryUtils.roundN;
      const token = fpUp + ' ' + valUp;
      const fw = Math.max(1.0, Number(compW) || 2.2);
      const fh = Math.max(1.0, Number(compH) || 2.2);
      const padSpanMax = padStats && padStats.hasBounds ? Math.max(padStats.padW, padStats.padH) : 0;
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

      // Addressable & Multi-pad RGB SMD LEDs: check explicit SMALL sizes BEFORE generic WS2812/5050!
      if (/0404/.test(token)) {
        return { shape: 'circle', d: 1.8, w: 1.6, h: 1.6, heightMm: 0.6, desc: '微型 RGB 指示灯 (0404)' };
      }
      if (/1515|1615|0606|L1\.6[-_]W1\.5|L1\.5[-_]W1\.5/.test(token)) {
        return { shape: 'circle', d: 2.2, w: 2.0, h: 1.9, heightMm: 0.8, desc: '多脚 RGB 指示灯 (1515/1615)' };
      }
      if (/2020|L2\.0[-_]W2\.0/.test(token)) {
        return { shape: 'circle', d: 2.6, w: 2.4, h: 2.4, heightMm: 1.0, desc: 'RGB 指示灯 (2020)' };
      }
      if (/3528|2835|L3\.5[-_]W2\.8/.test(token)) {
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
      if (/3535|L3\.5[-_]W3\.5/.test(token)) {
        return { shape: 'rect', d: 3.7, w: 3.7, h: 3.7, heightMm: 1.5, desc: 'RGB 彩灯 (3535)' };
      }
      if (/5050|L5\.0[-_]W5\.0|WS2812|SK6812|APA102/.test(token)) {
        return { shape: 'rect', d: 5.2, w: 5.2, h: 5.2, heightMm: 1.6, desc: 'RGB 彩灯 (5050)' };
      }

      // Side-emitting SMD LED (elongated narrow package e.g. 99-218UMC 1.8x5.1 mm)
      if (/99-218|SIDE[-_]?LED/.test(token) || (padCount <= 2 && Math.max(fw, fh) >= 4.9 && Math.max(fw, fh) / Math.max(0.5, Math.min(fw, fh)) >= 2.6)) {
        const sw = clampNum(fw < fh ? fw + 0.2 : fw * 0.72, 1.8, 6.0);
        const sh = clampNum(fh > fw ? fh * 0.72 : fh + 0.2, 1.8, 6.0);
        return { shape: 'slot', d: roundN(Math.max(sw, sh), 2), w: roundN(sw, 2), h: roundN(sh, 2), heightMm: 1.4, desc: '侧发光指示灯' };
      }

      // Standard 2-pad SMD packages: ALWAYS match explicit package tokens BEFORE dimension fallback!
      if (padCount <= 2 || !/RGB|3P|4P|6P/.test(token)) {
        if (/0402|(?:^|[-_])L1\.0(?:\b|[-_])/.test(token)) {
          return { shape: 'circle', d: 1.8, w: 1.8, h: 1.4, heightMm: 0.6, desc: /RGB/.test(valUp) ? 'RGB 指示灯 (0402)' : '状态指示灯 (0402)' };
        }
        if (/0603|(?:^|[-_])L1\.6(?:\b|[-_])/.test(token)) {
          return { shape: 'circle', d: 2.2, w: 2.2, h: 1.8, heightMm: 0.8, desc: '状态指示灯 (0603)' };
        }
        if (/0805|(?:^|[-_])L2\.0(?:\b|[-_])/.test(token)) {
          return { shape: 'circle', d: 2.4, w: 2.4, h: 1.8, heightMm: 0.9, desc: '状态指示灯 (0805)' };
        }
        if (/1206|(?:^|[-_])L3\.2(?:\b|[-_])/.test(token)) {
          return { shape: 'circle', d: 3.0, w: 3.2, h: 2.0, heightMm: 1.1, desc: '状态指示灯 (1206)' };
        }
      }

      // Generic multi-pad (3p / 4p / 6p) SMD LED proportional to actual body size
      if (padCount >= 3) {
        if (Math.max(parsed.w, parsed.h) >= 1.9 && Math.max(parsed.w, parsed.h) <= 2.4) {
          return { shape: 'circle', d: 2.6, w: 2.4, h: 2.4, heightMm: 1.0, desc: 'RGB 指示灯 (2020)' };
        }
        if (Math.max(parsed.w, parsed.h) >= 1.4 && Math.max(parsed.w, parsed.h) < 1.9) {
          return { shape: 'circle', d: 2.2, w: 2.0, h: 1.9, heightMm: 0.8, desc: '多脚 RGB 指示灯' };
        }
        const refW = (padStats && padStats.hasBounds && padStats.padW > 0.5) ? padStats.padW : parsed.w;
        const refH = (padStats && padStats.hasBounds && padStats.padH > 0.5) ? padStats.padH : parsed.h;
        const mw = clampNum(refW + 0.3, 2.0, 10.0);
        const mh = clampNum(refH + 0.3, 2.0, 10.0);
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

      // Dimension fallback for untagged 2-pad SMD LEDs: prefer pad span over silkscreen-inflated comp bbox
      const dimBasis = padSpanMax > 0.4 ? padSpanMax : Math.max(parsed.w, parsed.h);
      if (dimBasis >= 3.6) {
        return { shape: 'circle', d: 3.0, w: 3.2, h: 2.0, heightMm: 1.1, desc: '状态指示灯 (1206)' };
      }
      if (dimBasis >= 2.75) {
        return { shape: 'circle', d: 2.4, w: 2.4, h: 1.8, heightMm: 0.9, desc: '状态指示灯 (0805)' };
      }
      if (dimBasis <= 1.65) {
        return { shape: 'circle', d: 1.8, w: 1.8, h: 1.4, heightMm: 0.6, desc: '状态指示灯 (0402)' };
      }
      return { shape: 'circle', d: 2.2, w: 2.2, h: 1.8, heightMm: 0.8, desc: '状态指示灯 (0603)' };
    }

    function classifyConnectorGender(fpUp, valUp) {
      const token = (fpUp + ' ' + valUp).trim();
      // Note: TYPE-C-31-M-12 / TYPE-C-31-M-16 are standard mid-mount/SMT female receptacles (-M- != male)
      const isTypeCReceptacleCode = /TYPE[-_]?C[-_](?:31|16|6|24)[-_]M[-_]\d+/i.test(token) && !/M[-_]180|PLUG|公头|MALE/i.test(token);
      if (isTypeCReceptacleCode) return 'female';

      if (/[-_]F(?:[-_.\s]|\d|$)|FEMALE|PINSOCKET|SOCKET|AF90|AF180|U221|U231|U264|XUBF|GT-USB-2020|10\.0-QTJ6\.3|USB-301WD|排母|母座|母头/i.test(token)) {
        return 'female';
      }
      if (/[-_]M(?:[-_.\s]|\d|$)|MALE|AM180|U-G-04WS|PIN[-_]?HDR|PINHEADER|PLUG|排针|公座|公头/i.test(token)) {
        return 'male';
      }
      return 'neutral';
    }

    function classifyConnectorOrientation(fpUp, valUp, padStats, compX, compY) {
      const token = (fpUp + ' ' + valUp).trim();
      if (/STRADDLE|2X\d+_SMT/i.test(token)) return 'straddle';
      if (/[-_]V(?:[-_\s]|$)|WV(?:[-_\s]|$)|VERTICAL|立式|竖直|直立|UPRIGHT|AF180|180D|180°|直插|立贴/i.test(token)) {
        return 'vertical';
      }
      if (/[-_]H(?:[-_\s]|$)|-R-|RIGHT[-_]?ANGLE|卧贴|卧式|弯针|弯角|横向|WRS|PWB(?:[-_\s]|$)|PW-[MF]|AF90|AM180|U-G-04WS|Z-231012810106|90D/i.test(token)) {
        return 'right-angle';
      }
      // Geometric inference: if component silkscreen center is offset >= 2.0 mm from pad center
      // along one axis (typical of right-angle IDC/box headers or shrouded plugs), treat as right-angle.
      if (padStats && padStats.hasBounds && Number.isFinite(compX) && Number.isFinite(compY)) {
        const refCx = Number.isFinite(padStats.worldCx) ? padStats.worldCx : padStats.padCx;
        const refCy = Number.isFinite(padStats.worldCy) ? padStats.worldCy : padStats.padCy;
        const shift = Math.hypot(compX - refCx, compY - refCy);
        if (shift >= 2.0) return 'right-angle';
      }
      return 'vertical';
    }

    function detectComponentCutoutProfile(comp, comp3d, padStats, edaAttr) {
      const clampNum = AboutGeometryUtils.clampNum;
      const roundN = AboutGeometryUtils.roundN;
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

      // 0. Exclude fiducials, net ties, and solder-bridge jumpers early
      if (/^(FID|MARK|NT|SJ)\d*$/.test(refUp) || /FIDUCIAL|NET[-_]?TIE|跳线焊盘|SOLDER[-_]?JUMPER|TOGO_MODE/.test(token)) {
        return null;
      }

      // 1a. Explicit Test-Point probe holes (must run BEFORE mounting holes/buttons for explicit TP footprints)
      if (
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

      // 1b. Mounting Hole components (including M2/M2.5/M3/M4/M5, SMTSO standoffs, M2铜柱, TH_BD4.0-D2.0, 螺钉孔)
      // Exclude giant multi-hole mounting-frame footprints (e.g. M2孔位 with 52 drills spanning the whole board)
      if (/孔位/.test(fpUp) && drillCount >= 8 && Math.max(Number(comp.w) || 0, Number(comp.h) || 0) >= 20) {
        return null;
      }
      const isDisplayToken = /OLED|TFT|LCD|IPS|135X240|240X240|LED[-_]?SEG|SSD1306/.test(fpUp);
      const isSwitchOrButtonFp = /^(?:SW|KEY|BTN)[-_]/i.test(fpUp) || /HANDSWITCH|DSHP|DSWB|KH-BM2\.54/.test(fpUp);
      const isHeaderOrConnFp = !isDisplayToken && /HDR|HEADER|PIN[-_]?HDR|PINSOCKET|CONN|IDC|SWD|JTAG|USB|FPC|XH|PH|GH125|JST|SOCKET|RJ45|RJP-|LPJ\d|XT30|XT60|MR30|KF301|KF128|KF2510|WJ500|HT396|J_2\.54|排针|排母|牛角/.test(fpUp);
      const holeLibHit = (!isHeaderOrConnFp && !isSwitchOrButtonFp) ? matchLibEntry(HOLE_CUTOUT_LIBRARY, fpUp) : null;
      if (
        c3Cat === 'hole' ||
        c3Cat === 'mounting_hole' ||
        (!isHeaderOrConnFp && !isSwitchOrButtonFp && (
          /^(MH|HOLE|MP|SCREW)\d*$/.test(refUp) ||
          Boolean(holeLibHit) ||
          /^M[23456](?:[-_.]|螺丝|定位|圆|VIA|孔|铜柱|$)|MOUNT.*HOLE|MOUNTINGHOLE|NPTH|^HOLE|螺丝孔|机械孔|定位孔|螺钉孔|孔位|SMTSO|TH_BD[\d.]+-D[\d.]+/.test(fpUp)
        ))
      ) {
        const mDrillFp = /-D(\d+(?:\.\d+)?)/i.exec(fpUp);
        const parsedFpDrill = mDrillFp ? parseFloat(mDrillFp[1]) : 0;
        let hd = maxDrill >= 1.6 ? maxDrill : (parsedFpDrill >= 1.6 ? parsedFpDrill : Math.min(Number(comp.w) || 3.2, Number(comp.h) || 3.2));
        if (holeLibHit && holeLibHit.d != null) {
          hd = holeLibHit.d;
        } else if (/(?:^|[^A-Za-z0-9])M2\.5/.test(token)) hd = 2.7;
        else if (/(?:^|[^A-Za-z0-9])M2(?:[^0-9.]|$)|TH_BD4\.0-D2\.0/.test(token)) hd = 2.2;
        else if (/(?:^|[^A-Za-z0-9])M3(?:[^0-9.]|$)|螺钉孔|SMTSO30/.test(token)) hd = 3.2;
        else if (/(?:^|[^A-Za-z0-9])M4(?:[^0-9.]|$)/.test(token)) hd = 4.3;
        else if (/(?:^|[^A-Za-z0-9])M5(?:[^0-9.]|$)/.test(token)) hd = 5.3;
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
          desc: val || (holeLibHit ? holeLibHit.desc : '安装通孔'),
        };
      }

      // 1c. Generic TP* ref probe holes (runs AFTER mounting holes so TP1=M2.5螺丝孔 / TP1=M3_圆 stays mounting hole!)
      if (/^TP\d+$/.test(refUp)) {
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

      // 2. OLED / TFT / LCD / IPS / 7-Segment Display Windows (Active Area calibrated via DISPLAY_CUTOUT_LIBRARY)
      const dispHit = !isHeaderOrConnFp ? matchLibEntry(DISPLAY_CUTOUT_LIBRARY, token) : null;
      const isDisplay =
        !isHeaderOrConnFp &&
        padCount >= 4 && (
          Boolean(dispHit) ||
          /OLED|TFT|LCD|LED[-_]?SEG|SEG[-_]?TH|GC9D01|ST7735|ST7789|ILI9341|SSD1306|12864|135X240|240X240|\d\.\d{1,2}\s*(?:寸|''|IN)|\d\.\d{1,2}[-_]?IPS/.test(token) ||
          /^(OLED|TFT|LCD|DISP)\d*[-_]?\d*$/.test(refUp)
        );
      if (isDisplay) {
        const compWVal = Math.max(1.5, Number(comp.w) || 24.0);
        const compHVal = Math.max(1.5, Number(comp.h) || 14.0);
        const isFpcOnlyFootprint = Math.min(compWVal, compHVal) < 10.0 && Math.max(compWVal, compHVal) < 21.0;
        const isHoriz = isFpcOnlyFootprint && padStats && padStats.hasBounds
          ? (padStats.padW >= padStats.padH)
          : (compWVal >= compHVal);

        let dw = compWVal;
        let dh = compHVal;
        let dispH = 2.0;
        let dispLabel = '显示屏观察窗';

        if (dispHit && dispHit.aaW && dispHit.aaH) {
          dw = dispHit.fixedOrientation ? dispHit.aaW : (isHoriz ? Math.max(dispHit.aaW, dispHit.aaH) : Math.min(dispHit.aaW, dispHit.aaH));
          dh = dispHit.fixedOrientation ? dispHit.aaH : (isHoriz ? Math.min(dispHit.aaW, dispHit.aaH) : Math.max(dispHit.aaW, dispHit.aaH));
          dispH = dispHit.heightMm || 7.2;
          dispLabel = dispHit.desc;
        } else if (dispHit && dispHit.aaLong && dispHit.aaShort) {
          dw = isHoriz ? dispHit.aaLong : dispHit.aaShort;
          dh = isHoriz ? dispHit.aaShort : dispHit.aaLong;
          dispH = dispHit.heightMm || 1.8;
          dispLabel = dispHit.desc;
        } else {
          if (Math.min(dw, dh) < 4.5 && /0\.96|0\.99|1\.14|1\.3|1\.47|TFT|IPS|OLED/.test(token)) {
            dw = isHoriz ? 21.7 : 10.9;
            dh = isHoriz ? 10.9 : 21.7;
          } else {
            const parsedDisp = parseFootprintBodyDims(fp, dw, dh);
            if (parsedDisp.w >= 8.0 && parsedDisp.h >= 6.0) {
              dw = parsedDisp.w;
              dh = parsedDisp.h;
            }
          }
          if (dispHit) {
            dispH = dispHit.heightMm || dispH;
            dispLabel = dispHit.desc;
          }
        }
        return {
          cat: 'led',
          defaultShape: 'rect',
          baseD: roundN(Math.max(dw, dh), 2),
          baseW: roundN(dw, 2),
          baseH: roundN(dh, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : dispH,
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: true,
          isSideEntryPort: false,
          sideOverride: null,
          desc: val && !/^(LCD|OLED|TFT)$/i.test(val) ? (dispLabel + ' · ' + val) : dispLabel,
        };
      }

      // 3. Acoustic & Environmental / Optical Sensors (Buzzers, MEMS Mics, ToF/ALS/IR, Barometric/Humidity)
      const acouHit = matchLibEntry(ACOUSTIC_SENSOR_LIBRARY, token + ' ' + refUp);
      if (acouHit) {
        if (acouHit.cat === 'hole') {
          let ventD = acouHit.d || 2.4;
          if (acouHit.proportionalVent) {
            const buzSpan = Math.min(Number(comp.w) || 5.0, Number(comp.h) || 5.0);
            ventD = roundN(clampNum(buzSpan * 0.42, 2.0, 4.5), 2);
          }
          return {
            cat: 'hole',
            defaultShape: 'circle',
            baseD: ventD,
            baseW: ventD,
            baseH: ventD,
            heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : (acouHit.heightMm || 3.5),
            defaultChecked: true,
            exemptFromHeightFilter: true,
            applyTolerance: false,
            isSideEntryPort: false,
            sideOverride: null,
            desc: acouHit.desc,
          };
        }
        const optIsHoriz = (Number(comp.w) || 0) >= (Number(comp.h) || 0);
        let ow;
        let oh;
        if (acouHit.aaLong && acouHit.aaShort) {
          ow = optIsHoriz ? acouHit.aaLong : acouHit.aaShort;
          oh = optIsHoriz ? acouHit.aaShort : acouHit.aaLong;
        } else {
          const optBody = parseFootprintBodyDims(fp, comp.w, comp.h);
          ow = clampNum(optBody.w, 2.0, 12.0);
          oh = clampNum(optBody.h, 2.0, 12.0);
        }
        return {
          cat: 'led',
          defaultShape: 'rect',
          baseD: roundN(Math.max(ow, oh), 2),
          baseW: roundN(ow, 2),
          baseH: roundN(oh, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : (acouHit.heightMm || 1.2),
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: true,
          isSideEntryPort: false,
          sideOverride: null,
          desc: acouHit.desc,
        };
      }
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
      if (/^BUZ[-_]|BUZZER|^BUZ\d*$|蜂鸣器/.test(fpUp + ' ' + refUp + ' ' + valUp)) {
        const buzSpan = Math.min(Number(comp.w) || 5.0, Number(comp.h) || 5.0);
        const ventD = roundN(clampNum(buzSpan * 0.42, 2.0, 4.5), 2);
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

      // 4. Rotary Encoders (EC11 / EC12) & Potentiometers (RK09 rotary shaft / 3296W / 3296X trimpot)
      const potHit = matchLibEntry(POT_ENCODER_LIBRARY, token);
      if (potHit || /EC11|EC12|ROTARY[-_]?ENC|RES-ADJ|RK09|RV09|WH148|3296|3362|3224W|POTENTIOMETER|电位器/.test(token)) {
        const isSidePot = potHit ? Boolean(potHit.isSideEntryPort) : /EC11B|RK097|3296X/.test(token);
        const potD = potHit && potHit.d ? potHit.d : (/EC11|EC12|RK09|RV09|WH148/.test(token) ? 7.2 : 2.8);
        const potW = potHit && potHit.w ? potHit.w : (Number(comp.w) || potD);
        const potH = potHit && potHit.h ? potHit.h : (Number(comp.h) || potD);
        const potHeight = potHit && potHit.heightMm ? potHit.heightMm : (/EC11|EC12/.test(token) ? 15.0 : (/RK09|RV09|WH148/.test(token) ? 12.0 : 10.0));
        return {
          cat: 'switch',
          defaultShape: potHit ? potHit.shape : (isSidePot ? 'rect' : 'circle'),
          baseD: roundN(potD, 2),
          baseW: roundN(potW, 2),
          baseH: roundN(potH, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : potHeight,
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: isSidePot,
          sideOverride: null,
          desc: potHit ? potHit.desc : (isSidePot ? '卧式电位器/编码器' : '电位器/编码器孔'),
        };
      }

      // 5. Exclude non-panel IC / magnetics / transistor / passive / crystal / battery / relay packages BEFORE switch/button/connector!
      if (isExcludedPkg(fp, fpUp, refUp, token)) {
        return null;
      }

      // 6a. Square self-locking / cap switches (MUST run BEFORE generic 6-pin DIP switch fallback!)
      if (/SW-TH_6P-L7\.0-W7\.0|L7\.0-W7\.0|5\.8ZSPT/i.test(token)) {
        const capHit = matchLibEntry(BUTTON_CUTOUT_LIBRARY, token);
        const capSize = capHit ? capHit.w : (/5\.8/.test(token) ? 5.8 : 7.0);
        return {
          cat: 'button',
          defaultShape: 'rect',
          baseD: capSize,
          baseW: capSize,
          baseH: capSize,
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : 6.5,
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: false,
          sideOverride: null,
          desc: capHit ? capHit.desc : '自锁/方形帽按键',
        };
      }

      // 6b. Slide / Toggle / DIP / Thumbwheel / 5-Way Switches (check BEFORE generic tactile buttons!)
      const swHit = matchLibEntry(SWITCH_CUTOUT_LIBRARY, token);
      const isSlideOrDip =
        c3Cat === 'switch' ||
        Boolean(swHit) ||
        /SLIDE|TOGGLE|ROCKER|DIP[-_]?SW|DSHP\d+|DSWB\d+|SIQ-02|SKRH|TM-2023|MSK|SS-?12|SK-?12|SK-?22|UK-H\d+|UK-G\d+|MK-12|MST22|BDKG-3P|K1-1502SA|MR5-111|SM_MED-06S|PCM12|HANDSWITCH|拨动|拨码|船型|波轮/.test(token) ||
        (/^SW\d+$/.test(refUp) && padCount >= 6) ||
        (/^(K|S)\d+$/.test(refUp) && !/KEY|TACT|BTN|RESET|BOOT/.test(token));
      if (isSlideOrDip) {
        const swBody = parseFootprintBodyDims(fp, comp.w, comp.h);
        const isSideSw = swHit ? Boolean(swHit.isSideEntryPort) : /SS-?12|SK-?12|SK-?22|UK-H|MK-12|MST22|TM-2023|SIQ-02|BDKG-3P|K1-1502SA|MSK|SLIDE|拨动|波轮/.test(token);
        let swW = swHit && swHit.w ? swHit.w : swBody.w;
        let swH = swHit && swHit.h ? swHit.h : swBody.h;
        let swShape = swHit ? swHit.shape : (isSideSw ? 'rect' : 'rect');
        if (swShape === 'slot') {
          const minDim = Math.min(swW, swH);
          const maxDim = Math.max(swW, swH);
          if (minDim > 4.5) {
            const slotThick = clampNum(minDim * 0.55, 2.4, 4.2);
            const slotLen = clampNum(maxDim * 0.72, 4.5, 10.0);
            if (swW >= swH) {
              swW = slotLen;
              swH = slotThick;
            } else {
              swW = slotThick;
              swH = slotLen;
            }
          }
        }
        const swHeight = swHit && swHit.heightMm ? swHit.heightMm : (padCount >= 8 ? 3.0 : 4.2);
        const swDesc = swHit ? swHit.desc : (/DSHP|DSWB|DIP/.test(token) || padCount >= 8 ? 'DIP 拨码开关' : (val || '拨动/功能开关'));
        return {
          cat: 'switch',
          defaultShape: swShape,
          baseD: roundN(Math.max(swW, swH), 2),
          baseW: roundN(swW, 2),
          baseH: roundN(swH, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : swHeight,
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: isSideSw,
          sideOverride: null,
          desc: swDesc,
        };
      }

      // 7. Tactile Push Buttons (micro SMD plunger bores, side-actuated buttons, 7x7/5.8x5.8 square caps)
      const isButtonCandidate =
        c3Cat === 'button' ||
        /^(SW|KEY|BTN|RST|RESET)\d*$/.test(refUp) ||
        /KEY[_-]|TACT|PUSH[-_]?BTN|SW[-_]?SMD|SW[-_]?TH|B3F|EVQ|TS-[A-Z0-9]|K2-|YTSB|TS24CA|ST-1133|ST-0-102|TC-1102|5\.8ZSPT/.test(fpUp);
      const btnHit = isButtonCandidate ? matchLibEntry(BUTTON_CUTOUT_LIBRARY, token) : null;
      if (isButtonCandidate) {
        const btnBody = parseFootprintBodyDims(fp, comp.w, comp.h);
        const isSideBtn = btnHit ? Boolean(btnHit.isSideEntryPort) : /SIDE|卧贴|侧按|W2\.5-LS9|YTSB|TS24CA|ST-1133|K2-1102BQ|TC-1102N|ST-0-102/.test(token);
        let bw = btnBody.w;
        let bh = btnBody.h;
        let bShape = isSideBtn ? 'rect' : 'circle';
        let bHeight = isSideBtn ? 2.6 : 2.5;
        let bDesc = isSideBtn ? '侧按轻触开关' : '轻触按键';
        let plungerD = clampNum(Math.min(btnBody.w, btnBody.h) * 0.56, 1.8, 3.6);

        if (btnHit) {
          bShape = btnHit.shape;
          bHeight = btnHit.heightMm || bHeight;
          bDesc = btnHit.desc;
          if (btnHit.useCompDims) {
            bw = Math.max(2.0, Number(comp.w) || btnBody.w);
            bh = Math.max(2.0, Number(comp.h) || btnBody.h);
          } else if (btnHit.w && btnHit.h) {
            bw = btnHit.w;
            bh = btnHit.h;
          }
          if (btnHit.d) plungerD = btnHit.d;
        }
        return {
          cat: 'button',
          defaultShape: bShape,
          baseD: roundN(bShape === 'circle' ? plungerD : Math.max(bw, bh), 2),
          baseW: roundN(bw, 2),
          baseH: roundN(bh, 2),
          heightMm: Number.isFinite(explicitH) && explicitH > 0 ? explicitH : bHeight,
          defaultChecked: true,
          exemptFromHeightFilter: false,
          applyTolerance: true,
          isSideEntryPort: isSideBtn,
          sideOverride: null,
          desc: val && !/=\{/.test(val) ? (bDesc + ' · ' + val) : bDesc,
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
        const ledSpec = computeProportionalLedSizing(fpUp, valUp, comp.w, comp.h, padCount, drillCount, padStats);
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

      // 9. Connectors & Interfaces (structured library rules; most-specific first)
      const isDcBarrel = /DC[-_]?IN|DC[-_]?0\d{2}|DC-02IB|BARREL/i.test(token);
      const isAvRca = /AV-\d|AV3-|AV同芯|莲花座|\bRCA\b/i.test(token);
      const isOpticalAudio = /PLT133|TOSLINK|SPDIF/i.test(token);
      const isAudioOrVideo = !isDcBarrel && /HDMI|DISPLAYPORT|AUDIO-SMD|AUDIO-TH|PJ-3\d+|PJ3\d+/i.test(token);
      const isUsbConn = /USB|TYPE[-_]?C|AM180|AF90|AF180|U-G-04WS|U221|U231|U264|XUBF|GT-USB-2020|10\.0-QTJ6\.3/i.test(refUp + ' ' + token) || c3Cat === 'usb';
      const isRj45OrSfp =
        /RJ45|8P8C|HR91\d+|LPJ\d+|RJP-\d+|RJ-064|RCH56|HANRUN|MAGJACK|SFP/i.test(token) ||
        (/^(RJ|LAN_CON)\d*$/.test(refUp) && padCount >= 8);
      const isRfConn =
        /SMA-SMD|SMA-TH|SMA-KE|BWSMA|BNC|IPEX|BWIPX|U\.FL|MMCX/i.test(token) ||
        (/^RF\d+$/.test(refUp) && padCount >= 3);
      const isCardSlot =
        /TF-SMD|TF-PUSH|MICRO[-_]?SD|SD[-_]?CARD|SIM-SMD|SIMCARD|SMN-\d+/i.test(token) ||
        (/^(CARD|TF|SD|SIM|SIMCARD)\d*$/i.test(ref) && padCount >= 6);
      const isXtOrMrPower = /XT30|XT60|XT90|MR30/i.test(token);
      const isTermBlock =
        /KF301|KF128|KF2EDG|KF260|KF7\.62|XY118|WJ500|WJ15EDG|HT396|VH3\.96|B\d+P-VH|BH\d+P-VH|2EDG|DB2ERC|DG301|MKDS|PHOENIX|2060-453|接线端子|CONN-TH_(?:\d+P-)?P(?:5\.0[08]?|3\.96|3\.81|3\.50|7\.62)/i.test(token);
      const isFpc = /FPC[-_]|FFC/i.test(token);
      const isWaferJst = !isFpc &&
        /XH2\.?54|XH-\d+A|(?:^|[-_])PH2\.?0|B\d+B-PH|GH1\.?25|GH125|SH1\.?0|ZH1\.?5|MX1\.?25|KF2510|WAFER|MOLEX|JST|53261-|53047-|A1002|A1257|A1251|A2001|A2541|HX250\d+|2501S-\d+P|X1251WRS|HDGC\d*|1\.0K-BH|1\.25T-\d+|SM0\dB|BM0\dB/i.test(token);
      const isFpcOrCarrier = isFpc || (!isWaferJst && /EC200M|CARRIERPADS|\bB2B[-_]|BTB[-_]|MEZZ/i.test(token));
      const isIdcBoxHeader = /IDC[-_]|DC3[-_]|BOX[-_]?HDR|牛角|简牛/i.test(token);
      const isPinOrWireHeader =
        c3Cat === 'header' ||
        c3Cat === 'connector' ||
        isIdcBoxHeader ||
        isWaferJst ||
        /HDR[-_]|HDR2\.54|HDR2\.0|HDR1\.27|HEADER|PIN[-_]?HDR|PINSOCKET|SWD|JTAG|J_2\.54|排针|排母|CONN-TH_|CONN-SMD_/i.test(fpUp) ||
        (/^(CN|CON|J|P|HDR|XS|DC)\d*$/.test(refUp) && padCount >= 1);

      if (
        isDcBarrel || isAvRca || isOpticalAudio || isAudioOrVideo || isUsbConn || isRj45OrSfp ||
        isRfConn || isCardSlot || isXtOrMrPower || isTermBlock || isWaferJst ||
        isFpcOrCarrier || isPinOrWireHeader
      ) {
        let cw = Math.max(2.0, Number(comp.w) || 6.0);
        let ch = Math.max(2.0, Number(comp.h) || 5.0);
        const gender = classifyConnectorGender(fpUp, valUp);
        const orient = classifyConnectorOrientation(fpUp, valUp, padStats, Number(comp.x), Number(comp.y));
        const isUsbA = isUsbConn && !/TYPE[-_]?C|USB[-_]?C|MICRO[-_]?USB|MINI[-_]?USB|USB[-_]?B[-_]/i.test(token) && (
          /USB[-_]?3\.0[-_]?A|USB[-_]?A[-_]|USB[-_]?M-|AM180|AF90|AF180|U-G-04WS|U221|U231|U264|XUBF|GT-USB-2020|10\.0-QTJ6\.3|USB-301WD/i.test(token) ||
          (/^USB\d*$/i.test(refUp) && (cw >= 10 || ch >= 10 || (Number.isFinite(explicitH) && explicitH >= 10)))
        );
        const isVerticalUsbA = Boolean(
          isUsbA && gender !== 'male' && (
            /[-_]V(?:[-_\s]|$)|VERTICAL|立式|竖直|直立|UPRIGHT|AF180|180D|180°/i.test(token) ||
            (Number.isFinite(explicitH) && explicitH >= 10.0)
          )
        );
        if (isVerticalUsbA) {
          const longCand = Math.max(cw, ch);
          const shortCand = Math.min(cw, ch);
          const hasRectBody = longCand >= 11.5 && longCand <= 17.0 && shortCand >= 4.5 && shortCand <= 8.5 && (longCand / shortCand) >= 1.4;
          if (!hasRectBody) {
            const longDim = (longCand >= 12.0 && longCand <= 16.0) ? longCand : 14.2;
            const shortDim = 6.6;
            const padW = padStats && padStats.hasBounds ? Number(padStats.padW) || 0 : 0;
            const padH = padStats && padStats.hasBounds ? Number(padStats.padH) || 0 : 0;
            const padLong = Math.max(padW, padH);
            const padShort = Math.min(padW, padH);
            let horizontalLong;
            if (padLong >= 7.0 && padLong / Math.max(0.5, padShort) >= 1.35) {
              horizontalLong = padW >= padH;
            } else {
              const rot = (((Number(comp.rotation) || 0) % 180) + 180) % 180;
              horizontalLong = !(rot >= 45 && rot < 135);
            }
            cw = horizontalLong ? longDim : shortDim;
            ch = horizontalLong ? shortDim : longDim;
          }
        }
        const isVerticalRf = isRfConn && /SMA-TH|Z001|[-_]V[-_]/i.test(token) && !/BNC|P001|347|SMD/i.test(token);
        const isIpex = isRfConn && /IPEX|BWIPX|U\.FL/i.test(token);
        const isSideEntryPort = Boolean(
          isDcBarrel || isAvRca || isOpticalAudio || isAudioOrVideo || (isUsbConn && !isVerticalUsbA) || isRj45OrSfp ||
          isCardSlot || isXtOrMrPower || isTermBlock ||
          (isRfConn && !isIpex && !isVerticalRf) ||
          orient === 'right-angle' || orient === 'straddle'
        );
        const isBothSidesHeader = !isUsbConn && !isCardSlot && !isAudioOrVideo && (
          orient === 'straddle' ||
          (Boolean(padStats && padStats.hasTop && padStats.hasBottom) && !padStats.hasMulti)
        );

        let estH = 6.5;
        let connDesc = val && !/=\{/.test(val) ? val : '连接器';
        if (isDcBarrel) {
          estH = 10.5;
          connDesc = 'DC 电源插座 (母座)';
        } else if (isAvRca) {
          estH = 10.5;
          connDesc = 'RCA/AV 同芯插座';
        } else if (isOpticalAudio) {
          estH = 10.0;
          connDesc = '光纤音频接口';
        } else if (isRj45OrSfp) {
          estH = /SFP/i.test(token) ? 9.8 : 13.5;
          connDesc = /SFP/i.test(token) ? 'SFP 光模块笼' : 'RJ45 网络接口';
        } else if (isUsbConn) {
          if (/TYPE[-_]?C|USB[-_]?C/i.test(token)) {
            estH = gender === 'male' ? 3.3 : 3.26;
            connDesc = gender === 'male' ? 'Type-C 公头' : 'Type-C 母座';
          } else if (/MICRO[-_]?USB/i.test(token)) {
            estH = 3.0;
            connDesc = 'Micro-USB 母座';
          } else if (/MINI[-_]?USB/i.test(token)) {
            estH = 4.0;
            connDesc = 'Mini-USB 母座';
          } else if (/USB[-_]?B[-_]/i.test(token)) {
            estH = 11.0;
            connDesc = 'USB-B 母座';
          } else if (isVerticalUsbA) {
            estH = 13.7;
            connDesc = gender === 'male' ? 'USB-A 立式公头' : 'USB-A 立式母座';
          } else if (/USB[-_]?3\.0[-_]?A|USB[-_]?A[-_]|USB[-_]?M-|AM180|AF90|AF180|U-G-04WS|U221|U231|U264|XUBF|GT-USB-2020|10\.0-QTJ6\.3|USB-301WD/i.test(token)) {
            estH = gender === 'male' ? 4.5 : 7.0;
            connDesc = gender === 'male' ? 'USB-A 公头' : 'USB-A 母座';
          } else {
            estH = 3.26;
            connDesc = 'USB 接口';
          }
        } else if (isAudioOrVideo) {
          estH = /HDMI/i.test(token) ? 6.2 : (/DISPLAYPORT/i.test(token) ? 7.5 : 5.0);
          connDesc = /HDMI/i.test(token) ? 'HDMI 接口 (母座)' : (/DISPLAYPORT/i.test(token) ? 'DisplayPort 接口 (母座)' : '音频接口 (母座)');
        } else if (isRfConn) {
          if (/BNC/i.test(token)) {
            estH = 12.0;
            connDesc = 'BNC 射频接口';
          } else if (isIpex) {
            estH = 1.6;
            connDesc = 'IPEX/U.FL 射频座';
          } else if (/MMCX/i.test(token)) {
            estH = 4.5;
            connDesc = 'MMCX 射频接口';
          } else {
            estH = 6.5;
            connDesc = 'SMA 射频接口';
          }
        } else if (isCardSlot) {
          estH = 1.9;
          connDesc = /SIM/i.test(token + refUp) ? 'SIM 卡槽' : 'TF/SD 存储卡槽';
        } else if (isXtOrMrPower) {
          estH = 10.5;
          const pPrefix = /MR30/i.test(token) ? 'MR30' : (/XT90/i.test(token) ? 'XT90' : (/XT30/i.test(token) ? 'XT30' : 'XT60'));
          connDesc = gender === 'male' ? (pPrefix + ' 电源公座') : (gender === 'female' ? (pPrefix + ' 电源母座') : (pPrefix + ' 电源接口'));
        } else if (isTermBlock) {
          estH = 10.5;
          connDesc = '接线端子';
        } else if (isWaferJst) {
          estH = orient === 'right-angle' ? 4.5 : 6.5;
          connDesc = orient === 'right-angle' ? '线对板插座 (卧贴)' : '线对板插座 (直插)';
        } else if (isFpcOrCarrier) {
          estH = /FPC|FFC/i.test(token) ? 2.2 : 2.5;
          connDesc = /FPC|FFC/i.test(token) ? 'FPC 排线座' : '板对板接口';
        } else if (isIdcBoxHeader) {
          estH = orient === 'right-angle' ? 8.8 : 9.0;
          if (gender === 'female') {
            connDesc = orient === 'right-angle' ? 'IDC 母座 (弯角)' : 'IDC 母座 (直插)';
          } else {
            connDesc = orient === 'right-angle' ? 'IDC 牛角座 (弯角公座)' : 'IDC 牛角座 (直插公座)';
          }
        } else {
          // Pin header / Female socket with explicit gender & orientation
          const isDualRow = /R2|2X\d|2\*\d/i.test(token);
          if (orient === 'right-angle' || orient === 'straddle') {
            estH = isDualRow ? 5.8 : 3.8;
            if (gender === 'male') connDesc = '弯角排针 (公座)';
            else if (gender === 'female') connDesc = '弯角排母 (母座)';
            else connDesc = '弯角排针/排母';
          } else {
            estH = /P1\.27/i.test(token) ? 4.2 : (/P2\.0/i.test(token) ? 6.3 : 8.5);
            if (gender === 'male') connDesc = '直插排针 (公座)';
            else if (gender === 'female') connDesc = '直插排母 (母座)';
            else connDesc = '直插排针/排母';
          }
        }

        if (Number.isFinite(explicitH) && explicitH > 0) {
          estH = explicitH;
        }

        return {
          cat: 'connector',
          defaultShape: 'rect',
          baseD: roundN(Math.max(cw, ch), 2),
          baseW: roundN(cw, 2),
          baseH: roundN(ch, 2),
          heightMm: estH,
          defaultChecked: true,
          exemptFromHeightFilter: isCardSlot || isIpex,
          applyTolerance: true,
          isSideEntryPort,
          sideOverride: isBothSidesHeader ? 'both' : null,
          gender,
          orientation: orient,
          desc: connDesc,
        };
      }

      return null;
    }

    function evaluateEdgeOverhang(localX, localY, w, h, boardW, boardH, cat, isSideEntryPort, padStats) {
      const roundN = AboutGeometryUtils.roundN;
      if (cat !== 'connector' && cat !== 'switch' && cat !== 'button') {
        return { isEdgeNotch: false, edge: null, overhangMm: 0 };
      }
      const candidates = [
        { edge: 'left', gap: localX - w * 0.5, padDist: padStats && padStats.hasBounds ? padStats.padCx : localX },
        { edge: 'right', gap: boardW - (localX + w * 0.5), padDist: padStats && padStats.hasBounds ? (boardW - padStats.padCx) : (boardW - localX) },
        { edge: 'bottom', gap: localY - h * 0.5, padDist: padStats && padStats.hasBounds ? padStats.padCy : localY },
        { edge: 'top', gap: boardH - (localY + h * 0.5), padDist: padStats && padStats.hasBounds ? (boardH - padStats.padCy) : (boardH - localY) },
      ];
      candidates.sort((a, b) => {
        if (Math.abs(a.gap - b.gap) > 0.25) return a.gap - b.gap;
        return a.padDist - b.padDist;
      });
      const best = candidates[0];

      const spanRatio = (best.edge === 'top' || best.edge === 'bottom')
        ? (w / Math.max(1, boardW))
        : (h / Math.max(1, boardH));
      let threshold = -0.15;
      if (cat === 'connector') {
        if (isSideEntryPort !== false) {
          threshold = spanRatio > 0.85 ? 0.35 : 1.2;
        } else {
          // Vertical through-hole headers/sockets stay interior rect unless genuinely overhanging past edge
          threshold = -0.15;
        }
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

    // Clip overhanging edge-notch connectors to the actual in-board panel area and bound inflated
    // silkscreen spans using pad extents so cutouts never spill past board edges or into thin air.
    function sanitizeCutoutBoxForBoard(localX, localY, baseW, baseH, boardW, boardH, padStats, ovInfo, cat) {
      const clampNum = AboutGeometryUtils.clampNum;
      const roundN = AboutGeometryUtils.roundN;
      let cx = localX;
      let cy = localY;
      let w = baseW;
      let h = baseH;

      const rawX0 = cx - w * 0.5;
      const rawX1 = cx + w * 0.5;
      const rawY0 = cy - h * 0.5;
      const rawY1 = cy + h * 0.5;
      const hasPads = Boolean(padStats && padStats.hasBounds);

      if (ovInfo && ovInfo.isEdgeNotch && ovInfo.edge) {
        const edge = ovInfo.edge;
        const marginParallel = boardW > 4 && boardH > 4 ? 0.6 : 0.3;

        if (edge === 'left' || edge === 'right') {
          // Perpendicular (X): clip to in-board notch depth (minimum 1.2 mm so carveOneEdgeNotch works cleanly)
          let x0 = rawX0;
          let x1 = rawX1;
          if (edge === 'left') {
            x0 = 0;
            let innerX = Math.min(boardW - 0.6, rawX1);
            if (hasPads && innerX < 1.2) innerX = Math.min(boardW - 0.6, Math.max(innerX, padStats.padMaxX + 0.5));
            x1 = clampNum(innerX, Math.min(1.2, boardW * 0.5), Math.max(1.2, boardW - 0.6));
          } else {
            x1 = boardW;
            let innerX = Math.max(0.6, rawX0);
            if (hasPads && (boardW - innerX) < 1.2) innerX = Math.max(0.6, Math.min(innerX, padStats.padMinX - 0.5));
            x0 = clampNum(innerX, 0.6, Math.max(0.6, boardW - 1.2));
          }
          // Parallel (Y): prevent silkscreen latches/shrouds from exceeding board height
          let y0 = rawY0;
          let y1 = rawY1;
          if (y0 < marginParallel || y1 > boardH - marginParallel) {
            if (hasPads && padStats.padH < boardH - 1.6) {
              const padY0 = Math.max(marginParallel, padStats.padMinY - 1.5);
              const padY1 = Math.min(boardH - marginParallel, padStats.padMaxY + 1.5);
              y0 = Math.max(rawY0, padY0);
              y1 = Math.min(rawY1, padY1);
            } else {
              y0 = clampNum(y0, marginParallel, Math.max(marginParallel, boardH - marginParallel - 1.0));
              y1 = clampNum(y1, Math.min(boardH - marginParallel, y0 + 1.0), boardH - marginParallel);
            }
          }
          w = Math.max(1.0, x1 - x0);
          h = Math.max(1.0, y1 - y0);
          cx = (x0 + x1) * 0.5;
          cy = (y0 + y1) * 0.5;
        } else {
          // Perpendicular (Y): clip to in-board notch depth
          let y0 = rawY0;
          let y1 = rawY1;
          if (edge === 'bottom') {
            y0 = 0;
            let innerY = Math.min(boardH - 0.6, rawY1);
            if (hasPads && innerY < 1.2) innerY = Math.min(boardH - 0.6, Math.max(innerY, padStats.padMaxY + 0.5));
            y1 = clampNum(innerY, Math.min(1.2, boardH * 0.5), Math.max(1.2, boardH - 0.6));
          } else {
            y1 = boardH;
            let innerY = Math.max(0.6, rawY0);
            if (hasPads && (boardH - innerY) < 1.2) innerY = Math.max(0.6, Math.min(innerY, padStats.padMinY - 0.5));
            y0 = clampNum(innerY, 0.6, Math.max(0.6, boardH - 1.2));
          }
          // Parallel (X): prevent silkscreen from exceeding board width
          let x0 = rawX0;
          let x1 = rawX1;
          if (x0 < marginParallel || x1 > boardW - marginParallel) {
            if (hasPads && padStats.padW < boardW - 1.6) {
              const padX0 = Math.max(marginParallel, padStats.padMinX - 1.5);
              const padX1 = Math.min(boardW - marginParallel, padStats.padMaxX + 1.5);
              x0 = Math.max(rawX0, padX0);
              x1 = Math.min(rawX1, padX1);
            } else {
              x0 = clampNum(x0, marginParallel, Math.max(marginParallel, boardW - marginParallel - 1.0));
              x1 = clampNum(x1, Math.min(boardW - marginParallel, x0 + 1.0), boardW - marginParallel);
            }
          }
          w = Math.max(1.0, x1 - x0);
          h = Math.max(1.0, y1 - y0);
          cx = (x0 + x1) * 0.5;
          cy = (y0 + y1) * 0.5;
        }
      } else if (cat === 'connector') {
        // Interior connector whose silkscreen courtyard exceeds board width/height
        if (w > boardW - 0.6 && boardW > 2.4) {
          const x0 = clampNum(rawX0, 0.4, boardW - 1.4);
          const x1 = clampNum(rawX1, x0 + 1.0, boardW - 0.4);
          w = Math.max(1.0, x1 - x0);
          cx = (x0 + x1) * 0.5;
        }
        if (h > boardH - 0.6 && boardH > 2.4) {
          const y0 = clampNum(rawY0, 0.4, boardH - 1.4);
          const y1 = clampNum(rawY1, y0 + 1.0, boardH - 0.4);
          h = Math.max(1.0, y1 - y0);
          cy = (y0 + y1) * 0.5;
        }
      }

      return {
        localX: roundN(cx, 3),
        localY: roundN(cy, 3),
        baseW: roundN(w, 2),
        baseH: roundN(h, 2),
        baseD: roundN(Math.max(w, h), 2),
      };
    }

    function measureDrillSlot(pad, minX, minY) {
      const { dedupePolygon, roundN } = AboutGeometryUtils;
      const points = dedupePolygon(pad.drill_outline);
      if (points.length < 3) return null;

      const centerX = points.reduce((sum, p) => sum + p[0], 0) / points.length;
      const centerY = points.reduce((sum, p) => sum + p[1], 0) / points.length;
      let xx = 0;
      let xy = 0;
      let yy = 0;
      for (const [x, y] of points) {
        const dx = x - centerX;
        const dy = y - centerY;
        xx += dx * dx;
        xy += dx * dy;
        yy += dy * dy;
      }
      // The major axis is independent of the board axes and of where the contour starts.
      const angle = 0.5 * Math.atan2(2 * xy, xx - yy);
      const cos = Math.cos(angle);
      const sin = Math.sin(angle);
      let minU = Infinity;
      let maxU = -Infinity;
      let minV = Infinity;
      let maxV = -Infinity;
      for (const [x, y] of points) {
        const dx = x - centerX;
        const dy = y - centerY;
        const u = dx * cos + dy * sin;
        const v = -dx * sin + dy * cos;
        minU = Math.min(minU, u);
        maxU = Math.max(maxU, u);
        minV = Math.min(minV, v);
        maxV = Math.max(maxV, v);
      }
      const width = maxU - minU;
      const height = maxV - minV;
      const diameter = Number(pad.drill) || 0;
      // Scene vertices are rounded to micrometers. A circular drill does not extend past
      // its nominal diameter, even when its sampled width and height differ slightly.
      if (height <= 0 || width - Math.max(height, diameter) <= 0.005) return null;

      const midU = (maxU + minU) * 0.5;
      const midV = (maxV + minV) * 0.5;
      const angleDeg = roundN(angle * 180 / Math.PI, 1);
      return {
        localX: centerX + midU * cos - midV * sin - minX,
        localY: centerY + midU * sin + midV * cos - minY,
        width,
        height,
        angleDeg: angleDeg === -90 ? 90 : angleDeg || 0,
        outline: points.map(([x, y]) => [x - minX, y - minY]),
      };
    }

    function recognizeCutouts(payloadOrSource, edaAttrByRef) {
      const roundN = AboutGeometryUtils.roundN;
      const ensureCCW = AboutGeometryUtils.ensureCCW;
      const payload = (payloadOrSource && payloadOrSource.scene && Array.isArray(payloadOrSource.scene.bbox_mm))
        ? payloadOrSource
        : unwrapScenePayload(payloadOrSource, '');
      if (!payload) return null;

      const attrMap = edaAttrByRef || Object.create(null);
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
          padStatsByRef[pRef] = {
            hasTop: false,
            hasBottom: false,
            hasMulti: false,
            count: 0,
            drillCount: 0,
            maxDrill: 0,
            hasBounds: false,
            padMinX: Infinity,
            padMaxX: -Infinity,
            padMinY: Infinity,
            padMaxY: -Infinity,
            padW: 0,
            padH: 0,
            padCx: 0,
            padCy: 0,
            worldCx: 0,
            worldCy: 0,
          };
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
        const pxW = Number(pad.x);
        const pyW = Number(pad.y);
        if (Number.isFinite(pxW) && Number.isFinite(pyW)) {
          const pw = Math.max(0, Number(pad.w) || 0);
          const ph = Math.max(0, Number(pad.h) || 0);
          const lx0 = (pxW - pw * 0.5) - minX;
          const lx1 = (pxW + pw * 0.5) - minX;
          const ly0 = (pyW - ph * 0.5) - minY;
          const ly1 = (pyW + ph * 0.5) - minY;
          if (lx0 < ps.padMinX) ps.padMinX = lx0;
          if (lx1 > ps.padMaxX) ps.padMaxX = lx1;
          if (ly0 < ps.padMinY) ps.padMinY = ly0;
          if (ly1 > ps.padMaxY) ps.padMaxY = ly1;
          ps.hasBounds = true;
        }
      }
      const padStatRefs = Object.keys(padStatsByRef);
      for (let psi = 0; psi < padStatRefs.length; psi += 1) {
        const ps = padStatsByRef[padStatRefs[psi]];
        if (ps.hasBounds) {
          ps.padW = roundN(Math.max(0, ps.padMaxX - ps.padMinX), 3);
          ps.padH = roundN(Math.max(0, ps.padMaxY - ps.padMinY), 3);
          ps.padCx = roundN((ps.padMinX + ps.padMaxX) * 0.5, 3);
          ps.padCy = roundN((ps.padMinY + ps.padMaxY) * 0.5, 3);
          ps.worldCx = roundN(minX + ps.padCx, 3);
          ps.worldCy = roundN(minY + ps.padCy, 3);
        }
      }

      function buildCutoutRecord(rec) {
        const slot = rec.drillSlot;
        const bD = slot ? roundN(Number(rec.baseD) || slot.height, 3) : roundN(Math.max(0.8, Number(rec.baseD) || 2.2), 2);
        const bW = slot ? roundN(slot.width, 3) : roundN(Math.max(0.8, Number(rec.baseW) || bD), 2);
        const bH = slot ? roundN(slot.height, 3) : roundN(Math.max(0.8, Number(rec.baseH) || bD), 2);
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
          drillSlot: slot || null,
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
      for (let ci = 0; ci < compsList.length; ci += 1) {
        const comp = compsList[ci];
        if (!comp) continue;
        const ref = String(comp.ref || comp.refdes || '').trim();
        if (!ref || seenRefs[ref]) continue;
        const c3d = c3dByRef[ref] || null;
        const edaAttr = attrMap[ref] || null;
        const pStats = padStatsByRef[ref] || null;
        const prof = detectComponentCutoutProfile(comp, c3d, pStats, edaAttr);
        if (!prof) continue;

        const lx = Number(comp.x) - minX;
        const ly = Number(comp.y) - minY;
        if (!Number.isFinite(lx) || !Number.isFinite(ly)) continue;

        const ovCheckW = prof.defaultShape === 'circle' ? prof.baseD : prof.baseW;
        const ovCheckH = prof.defaultShape === 'circle' ? prof.baseD : prof.baseH;
        const ovInfo = evaluateEdgeOverhang(lx, ly, ovCheckW, ovCheckH, boardW, boardH, prof.cat, prof.isSideEntryPort, pStats);
        const defShape = ovInfo.isEdgeNotch ? 'notch' : prof.defaultShape;
        const side = prof.sideOverride || classifySideFromLayer(comp.layer || (c3d && c3d.layer));
        const geomBox = (prof.cat === 'connector' || ovInfo.isEdgeNotch)
          ? sanitizeCutoutBoxForBoard(lx, ly, prof.baseW, prof.baseH, boardW, boardH, pStats, ovInfo, prof.cat)
          : { localX: lx, localY: ly, baseW: prof.baseW, baseH: prof.baseH, baseD: prof.baseD };

        let descText = prof.desc;
        if (ovInfo.isEdgeNotch) {
          const eName = EDGE_NAMES[ovInfo.edge] || '板边';
          descText += ' · ' + (ovInfo.overhangMm > 0.05 ? (eName + '外伸 ' + ovInfo.overhangMm.toFixed(1) + ' mm') : (eName + '贴边豁口'));
        }

        seenRefs[ref] = true;
        if (prof.cat === 'hole' && prof.defaultChecked !== false) {
          if (!addHoleDedupeCheck(geomBox.localX, geomBox.localY)) continue;
        }

        cutouts.push(buildCutoutRecord({
          id: 'cut_' + ref,
          ref,
          cat: prof.cat,
          side,
          localX: geomBox.localX,
          localY: geomBox.localY,
          baseD: prof.cat === 'connector' || ovInfo.isEdgeNotch ? geomBox.baseD : prof.baseD,
          baseW: geomBox.baseW,
          baseH: geomBox.baseH,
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

      // 4. Standalone mechanical slots and large round drills (>= 2.0 mm drill)
      let holeIdx = 1;
      for (let dpi = 0; dpi < pads.length; dpi += 1) {
        const dpad = pads[dpi];
        if (!dpad) continue;
        const pref = String(dpad.ref || '').trim();
        if (pref && seenRefs[pref]) continue;
        if (pref && compByRef[pref]) {
          const ownerComp = compByRef[pref];
          const ownerPs = padStatsByRef[pref];
          const ownerFp = String(ownerComp.footprint_name || ownerComp.footprint || '').toUpperCase();
          const isMultiHoleFrame = /孔位/.test(ownerFp) && ownerPs && ownerPs.drillCount >= 4;
          if (!isMultiHoleFrame && ((ownerPs && ownerPs.count >= 2) || /TO-220|TO-247|BAT-|CAP-|IND-|RELAY|XFMR|CONN|USB|RJ45|XT30|XT60/.test(ownerFp))) {
            continue;
          }
        }
        const drillD = Number(dpad.drill);
        const drillSlot = measureDrillSlot(dpad, minX, minY);
        if (!drillSlot && !(drillD >= 2.0)) continue;
        const dlx = drillSlot ? drillSlot.localX : Number(dpad.x) - minX;
        const dly = drillSlot ? drillSlot.localY : Number(dpad.y) - minY;
        if (!Number.isFinite(dlx) || !Number.isFinite(dly)) continue;
        if (!addHoleDedupeCheck(dlx, dly)) continue;
        const mRef = (!pref || /^PAD\d*$/i.test(pref)) ? ('MH' + holeIdx) : pref;
        holeIdx += 1;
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
          defaultShape: drillSlot ? 'slot' : 'circle',
          drillSlot,
          defaultChecked: true,
          exemptFromHeightFilter: true,
          applyTolerance: false,
          heightMm: null,
          isEdgeOverhang: false,
          overhangEdge: null,
          overhangMm: 0,
          desc: drillSlot ? '机械安装槽' : '机械安装孔',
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

    return {
      FORMATS,
      CAT_ORDER,
      CAT_NAMES,
      SHAPE_OPTIONS,
      SHAPE_NAMES,
      EDGE_NAMES,
      LED_CUTOUT_LIBRARY,
      CONNECTOR_CUTOUT_LIBRARY,
      BUTTON_CUTOUT_LIBRARY,
      SWITCH_CUTOUT_LIBRARY,
      POT_ENCODER_LIBRARY,
      DISPLAY_CUTOUT_LIBRARY,
      ACOUSTIC_SENSOR_LIBRARY,
      HOLE_CUTOUT_LIBRARY,
      normalizeFormat,
      getFormatSpec,
      unwrapScenePayload,
      classifySideFromLayer,
      parseFootprintBodyDims,
      computeProportionalLedSizing,
      classifyConnectorGender,
      classifyConnectorOrientation,
      detectComponentCutoutProfile,
      evaluateEdgeOverhang,
      sanitizeCutoutBoxForBoard,
      recognizeCutouts,
    };
  })();
