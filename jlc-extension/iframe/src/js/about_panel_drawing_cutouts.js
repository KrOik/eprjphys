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
      const clampNum = AboutGeometryUtils.clampNum;
      const roundN = AboutGeometryUtils.roundN;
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
      if (/0805/.test(token) || (/(?:^|[-_])L2\.0/.test(fpUp))) {
        return { shape: 'circle', d: 2.4, w: 2.4, h: 1.8, heightMm: 0.9, desc: '状态指示灯 (0805)' };
      }
      if (/0402/.test(token) || (/(?:^|[-_])L1\.0/.test(fpUp))) {
        return { shape: 'circle', d: 1.8, w: 1.8, h: 1.4, heightMm: 0.6, desc: /RGB/.test(valUp) ? 'RGB 指示灯 (0402)' : '状态指示灯 (0402)' };
      }
      return { shape: 'circle', d: 2.2, w: 2.2, h: 1.8, heightMm: 0.8, desc: '状态指示灯' };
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

      // 10. Connectors & Interfaces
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
      const roundN = AboutGeometryUtils.roundN;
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
      for (let ci = 0; ci < compsList.length; ci += 1) {
        const comp = compsList[ci];
        if (!comp) continue;
        const ref = String(comp.ref || comp.refdes || '').trim();
        if (!ref || seenRefs[ref]) continue;
        const c3d = c3dByRef[ref] || null;
        const edaAttr = attrMap[ref] || null;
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

      // 4. Standalone large mechanical drill pads (>= 2.0 mm drill)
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

    return {
      FORMATS,
      CAT_ORDER,
      CAT_NAMES,
      SHAPE_OPTIONS,
      SHAPE_NAMES,
      EDGE_NAMES,
      normalizeFormat,
      getFormatSpec,
      unwrapScenePayload,
      classifySideFromLayer,
      parseFootprintBodyDims,
      computeProportionalLedSizing,
      detectComponentCutoutProfile,
      evaluateEdgeOverhang,
      recognizeCutouts,
    };
  })();
