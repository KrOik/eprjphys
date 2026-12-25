  // ===== 1:1 Physical Scale Preview & Auto-Adaptive Screen Calibration =====
  const AboutScalePreview = (() => {
    const MM_PER_INCH = 25.4;
    const MM_PER_CM = 10.0;
    const MM_PER_MIL = 0.0254;
    const DEFAULT_PPI = 96.0;
    const MIN_PPI = 72.0;
    const MAX_PPI = 220.0;
    const MIN_BOARD_MM = 5.0;
    const MAX_BOARD_MM = 1000.0;
    const DEFAULT_EMPTY_W_MM = 50.0;
    const DEFAULT_EMPTY_H_MM = 50.0;

    // Exact metrological physical constants (ISO/IEC 7810 ID-1, RMB 1-Yuan coin, USB-A plug)
    const ISO_CARD_W_MM = 85.60;
    const ISO_CARD_H_MM = 53.98;
    const ISO_CARD_R_MM = 3.18;
    const RMB_COIN_D_MM = 25.00;
    const RULER_SPAN_MM = 50.00;
    const RULER_HEIGHT_MM = 18.00;
    const USBA_W_MM = 12.00;
    const USBA_H_MM = 16.00;

    const CAL_STORAGE_KEY = 'eprjphys_scale_preview_ppi';
    const CAL_META_STORAGE_KEY = 'eprjphys_scale_preview_cal_meta';

    const CAL_REFS = {
      card_h: {
        key: 'card_h',
        label: '银行卡横放',
        specText: 'ISO/IEC 7810 ID-1（85.60 × 53.98 mm）横放贴合屏幕边缘',
        badgeText: '85.60 × 53.98 mm',
        wMm: ISO_CARD_W_MM,
        hMm: ISO_CARD_H_MM,
        shape: 'card_h',
      },
      card_v: {
        key: 'card_v',
        label: '银行卡竖放',
        specText: 'ISO/IEC 7810 ID-1（53.98 × 85.60 mm）竖放贴合屏幕边缘',
        badgeText: '53.98 × 85.60 mm',
        wMm: ISO_CARD_H_MM,
        hMm: ISO_CARD_W_MM,
        shape: 'card_v',
      },
      coin: {
        key: 'coin',
        label: '1元硬币',
        specText: '第四/五套人民币 1 元硬币（直径 25.00 mm）贴合圆环外缘',
        badgeText: '直径 25.00 mm',
        wMm: RMB_COIN_D_MM,
        hMm: RMB_COIN_D_MM,
        shape: 'coin',
      },
      ruler50: {
        key: 'ruler50',
        label: '50mm标尺',
        specText: '标准毫米直尺 0–50.00 mm 刻度段对齐屏幕标尺两端',
        badgeText: '50.00 mm',
        wMm: RULER_SPAN_MM,
        hMm: RULER_HEIGHT_MM,
        shape: 'ruler',
      },
    };

    const PHYSICS_HEAT_STOPS = [
      [68, 104, 214], [98, 88, 216], [134, 72, 206],
      [168, 62, 180], [198, 62, 142], [224, 78, 102],
      [242, 112, 64], [250, 168, 48], [254, 244, 152],
    ];

    function sampleHeatRamp(t) {
      const c = Math.max(0, Math.min(1, Number.isFinite(t) ? t : 0)) * (PHYSICS_HEAT_STOPS.length - 1);
      const i = Math.min(PHYSICS_HEAT_STOPS.length - 2, Math.floor(c));
      const u = c - i;
      const a = PHYSICS_HEAT_STOPS[i];
      const b = PHYSICS_HEAT_STOPS[i + 1];
      return [
        Math.round(a[0] + (b[0] - a[0]) * u),
        Math.round(a[1] + (b[1] - a[1]) * u),
        Math.round(a[2] + (b[2] - a[2]) * u),
      ];
    }

    // Strict ruler & overflow formatting rule:
    // - <= 100 mm -> mm
    // - > 100 mm  -> cm (value / 10)
    // - Floor-truncate toward zero to 1 decimal place (never round)
    function formatPhysicalLength(mmValue) {
      const n = Number(mmValue);
      if (!Number.isFinite(n)) return '0.0 mm';
      const sign = n < 0 ? '-' : '';
      const absMm = Math.abs(n);
      const EPS = 1e-9;
      if (absMm > 100) {
        const truncatedCm = Math.floor(absMm + EPS) / 10;
        return sign + truncatedCm.toFixed(1) + ' cm';
      }
      const truncatedMm = Math.floor(absMm * 10 + EPS) / 10;
      return sign + truncatedMm.toFixed(1) + ' mm';
    }

    function normalizeUnitToken(rawUnit, fallbackUnit) {
      const fb = fallbackUnit || 'mm';
      if (!rawUnit) return fb;
      const u = String(rawUnit).trim().toLowerCase();
      if (u === 'mm' || u === '毫米') return 'mm';
      if (u === 'cm' || u === '厘米') return 'cm';
      if (u === 'mil' || u === 'mils' || u === 'th' || u === 'thou') return 'mil';
      if (u === 'in' || u === 'inch' || u === 'inches' || u === '"' || u === '″' || u === '英寸') return 'in';
      return fb;
    }

    function convertToMm(value, unit) {
      const v = Number(value);
      if (!Number.isFinite(v)) return NaN;
      const u = normalizeUnitToken(unit, 'mm');
      if (u === 'cm') return v * MM_PER_CM;
      if (u === 'mil') return v * MM_PER_MIL;
      if (u === 'in') return v * MM_PER_INCH;
      return v;
    }

    function convertFromMm(mmValue, unit) {
      const mm = Number(mmValue);
      if (!Number.isFinite(mm)) return NaN;
      const u = normalizeUnitToken(unit, 'mm');
      if (u === 'cm') return mm / MM_PER_CM;
      if (u === 'mil') return mm / MM_PER_MIL;
      if (u === 'in') return mm / MM_PER_INCH;
      return mm;
    }

    function formatInUnit(mmValue, unit) {
      const u = normalizeUnitToken(unit, 'mm');
      const v = convertFromMm(mmValue, u);
      if (!Number.isFinite(v)) return '0';
      if (u === 'mil') {
        const rounded = Math.round(v * 10) / 10;
        return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
      }
      if (u === 'in') {
        return Number(v.toFixed(3)).toString();
      }
      return Number(v.toFixed(2)).toString();
    }

    function parseDimensionInput(rawText, defaultUnit) {
      const fallback = normalizeUnitToken(defaultUnit, 'mm');
      if (rawText == null) return null;
      const s = String(rawText).trim();
      if (!s) return null;

      const pairRe = /^\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*(mm|cm|mils?|th(?:ou)?|inch(?:es)?|in|"|″|毫米|厘米|英寸)?\s*(?:[xX×*,/]|by)\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*(mm|cm|mils?|th(?:ou)?|inch(?:es)?|in|"|″|毫米|厘米|英寸)?\s*$/i;
      const pm = pairRe.exec(s);
      if (pm) {
        const num1 = Number(pm[1]);
        const num2 = Number(pm[3]);
        if (!Number.isFinite(num1) || !Number.isFinite(num2) || num1 <= 0 || num2 <= 0) return null;
        const sharedRaw = pm[4] || pm[2] || null;
        const u1 = normalizeUnitToken(pm[2] || sharedRaw, fallback);
        const u2 = normalizeUnitToken(pm[4] || sharedRaw, fallback);
        return {
          kind: 'pair',
          wMm: convertToMm(num1, u1),
          hMm: convertToMm(num2, u2),
          unit: normalizeUnitToken(sharedRaw, fallback),
          explicitUnit: Boolean(sharedRaw),
        };
      }

      const singleRe = /^\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*(mm|cm|mils?|th(?:ou)?|inch(?:es)?|in|"|″|毫米|厘米|英寸)?\s*$/i;
      const sm = singleRe.exec(s);
      if (sm) {
        const num = Number(sm[1]);
        if (!Number.isFinite(num) || num <= 0) return null;
        const explicit = Boolean(sm[2]);
        const unit = normalizeUnitToken(sm[2], fallback);
        return {
          kind: 'single',
          mm: convertToMm(num, unit),
          unit,
          explicitUnit: explicit,
        };
      }
      return null;
    }

    function selectAutoCalibrationRef(innerWidthPx, stageWidthPx, stageHeightPx, ppi) {
      const effPpi = Number.isFinite(Number(ppi)) && Number(ppi) > 0 ? Number(ppi) : DEFAULT_PPI;
      const scale = effPpi / MM_PER_INCH;
      const innerW = Number.isFinite(Number(innerWidthPx)) && Number(innerWidthPx) > 0 ? Number(innerWidthPx) : 500;
      const stageW = Number.isFinite(Number(stageWidthPx)) && Number(stageWidthPx) > 0 ? Number(stageWidthPx) : innerW;
      const stageH = Number.isFinite(Number(stageHeightPx)) && Number(stageHeightPx) > 0 ? Number(stageHeightPx) : 340;
      const margin = 20;
      const availW = Math.max(80, stageW - margin);
      const availH = Math.max(80, stageH - margin);

      const fits = (ref) => (ref.wMm * scale <= availW) && (ref.hMm * scale <= availH);

      if (innerW >= 440 && fits(CAL_REFS.card_h)) {
        return 'card_h';
      }
      if (innerW >= 290 && fits(CAL_REFS.card_v)) {
        return 'card_v';
      }
      if (innerW >= 440 && fits(CAL_REFS.card_v)) {
        return 'card_v';
      }
      if (innerW >= 220 && fits(CAL_REFS.ruler50)) {
        return 'ruler50';
      }
      return 'coin';
    }

    function classifyLayerRole(layerName) {
      const low = String(layerName || '').trim().toLowerCase();
      const compact = low.replace(/[\s_-]+/g, '');
      if (!compact || compact === 'top' || compact === 'toplayer' || compact === 'f.cu' || compact === 'l1' || low === '顶层') {
        return 'top';
      }
      if (compact === 'bottom' || compact === 'bottomlayer' || compact === 'b.cu' || low === '底层') {
        return 'bottom';
      }
      return 'inner';
    }

    function getSceneBbox(scene, fallbackW, fallbackH) {
      if (scene && Array.isArray(scene.bbox_mm) && scene.bbox_mm.length === 4) {
        const b = scene.bbox_mm.map(Number);
        if (b.every(Number.isFinite) && b[2] > b[0] && b[3] > b[1]) {
          return b;
        }
      }
      return [0, 0, Math.max(1, Number(fallbackW) || DEFAULT_EMPTY_W_MM), Math.max(1, Number(fallbackH) || DEFAULT_EMPTY_H_MM)];
    }

    function transformSceneForOrientation(rawScene, rotationDeg, viewSide) {
      if (!rawScene || typeof rawScene !== 'object') return null;
      const rot90 = Number(rotationDeg) === 90;
      const isBottom = viewSide === 'bottom';
      const [minX, minY, maxX, maxY] = getSceneBbox(rawScene, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);
      const W = Math.max(0.1, maxX - minX);
      const H = Math.max(0.1, maxY - minY);

      if (!rot90 && !isBottom && Math.abs(minX) < 1e-6 && Math.abs(minY) < 1e-6) {
        return rawScene;
      }

      const outW = rot90 ? H : W;
      const outH = rot90 ? W : H;

      const mapPt = (x, y) => {
        let lx = Number(x) - minX;
        let ly = Number(y) - minY;
        if (isBottom) {
          lx = W - lx;
        }
        if (rot90) {
          return [ly, W - lx];
        }
        return [lx, ly];
      };

      const mapRing = (ring, closed) => {
        if (!Array.isArray(ring)) return [];
        const out = new Array(ring.length);
        for (let i = 0; i < ring.length; i += 1) {
          const pt = ring[i];
          out[i] = Array.isArray(pt) && pt.length >= 2 ? mapPt(pt[0], pt[1]) : [0, 0];
        }
        if (closed !== false && isBottom && out.length >= 3) {
          out.reverse();
        }
        return out;
      };

      const outline = rawScene.outline && typeof rawScene.outline === 'object'
        ? {
            exterior: Array.isArray(rawScene.outline.exterior) ? mapRing(rawScene.outline.exterior, true) : [],
            cutouts: Array.isArray(rawScene.outline.cutouts)
              ? rawScene.outline.cutouts.map((c) => mapRing(c, true))
              : [],
          }
        : {
            exterior: [[0, 0], [outW, 0], [outW, outH], [0, outH]],
            cutouts: [],
          };

      const pours = Array.isArray(rawScene.pours)
        ? rawScene.pours.map((p) => {
            if (!p) return null;
            return {
              layer: p.layer,
              net: p.net,
              ext: mapRing(p.ext, true),
              holes: Array.isArray(p.holes) ? p.holes.map((h) => mapRing(h, true)) : [],
            };
          }).filter(Boolean)
        : [];

      const traces = Array.isArray(rawScene.traces)
        ? rawScene.traces.map((tr) => {
            if (!tr) return null;
            const [x1, y1] = mapPt(tr.x1, tr.y1);
            const [x2, y2] = mapPt(tr.x2, tr.y2);
            return {
              layer: tr.layer,
              net: tr.net,
              x1,
              y1,
              x2,
              y2,
              w: tr.w,
            };
          }).filter(Boolean)
        : [];

      const pads = Array.isArray(rawScene.pads)
        ? rawScene.pads.map((pad) => {
            if (!pad) return null;
            const [nx, ny] = mapPt(pad.x, pad.y);
            const nw = rot90 ? pad.h : pad.w;
            const nh = rot90 ? pad.w : pad.h;
            const next = {
              layer: pad.layer,
              net: pad.net,
              ref: pad.ref,
              pin: pad.pin,
              x: nx,
              y: ny,
              w: nw,
              h: nh,
              drill: pad.drill,
            };
            if (Array.isArray(pad.copper) && pad.copper.length > 0) {
              next.copper = pad.copper.map((poly) => ({
                ext: mapRing(poly.ext, true),
                holes: Array.isArray(poly.holes) ? poly.holes.map((h) => mapRing(h, true)) : [],
              }));
            }
            if (Array.isArray(pad.drill_outline) && pad.drill_outline.length >= 3) {
              next.drill_outline = mapRing(pad.drill_outline, true);
            }
            return next;
          }).filter(Boolean)
        : [];

      const vias = Array.isArray(rawScene.vias)
        ? rawScene.vias.map((v) => {
            if (!v) return null;
            const [nx, ny] = mapPt(v.x, v.y);
            return {
              net: v.net,
              x: nx,
              y: ny,
              pad: v.pad,
              drill: v.drill,
              start_layer: v.start_layer,
              end_layer: v.end_layer,
            };
          }).filter(Boolean)
        : [];

      const components = Array.isArray(rawScene.components)
        ? rawScene.components.map((c) => {
            if (!c) return null;
            const [nx, ny] = mapPt(c.x, c.y);
            const rawAng = Number(c.angle) || 0;
            const isOrtho = Math.abs(rawAng % 90) < 0.1;
            let nextW = Number(c.w) || 0;
            let nextH = Number(c.h) || 0;
            let nextAng = rawAng;
            if (isOrtho) {
              if (rot90) {
                nextW = Number(c.h) || 0;
                nextH = Number(c.w) || 0;
              }
              nextAng = 0;
            } else {
              if (isBottom) nextAng = (360 - nextAng) % 360;
              if (rot90) nextAng = (nextAng + 270) % 360;
            }
            const next = {
              ref: c.ref,
              layer: c.layer,
              x: nx,
              y: ny,
              w: nextW,
              h: nextH,
              angle: nextAng,
              footprint_name: c.footprint_name,
              value: c.value,
            };
            if (Array.isArray(c.graphics) && c.graphics.length > 0) {
              next.graphics = c.graphics.map((g) => {
                if (!g) return null;
                return {
                  layer: g.layer,
                  fill: Boolean(g.fill),
                  w: g.w,
                  paths: Array.isArray(g.paths)
                    ? g.paths.map((path) => mapRing(path, Boolean(g.fill)))
                    : [],
                };
              }).filter(Boolean);
            }
            return next;
          }).filter(Boolean)
        : [];

      return {
        board_name: rawScene.board_name,
        bbox_mm: [0, 0, outW, outH],
        layers: Array.isArray(rawScene.layers) && rawScene.layers.length > 0
          ? rawScene.layers.slice()
          : [{ name: 'TopLayer' }, { name: 'BottomLayer' }],
        outline,
        pours,
        traces,
        pads,
        vias,
        components,
        counts: rawScene.counts ? Object.assign({}, rawScene.counts) : undefined,
      };
    }

    function resolvePanelDrawingRecognizer() {
      if (typeof AboutPanelDrawing !== 'undefined' && AboutPanelDrawing && typeof AboutPanelDrawing.recognizeCutouts === 'function') {
        return AboutPanelDrawing;
      }
      if (typeof window !== 'undefined') {
        const wInst = window.AboutPanelDrawing || window.__EPRJ_PANEL_DRAWING__;
        if (wInst && typeof wInst.recognizeCutouts === 'function') return wInst;
      }
      if (typeof globalThis !== 'undefined') {
        const gInst = globalThis.AboutPanelDrawing || globalThis.__EPRJ_PANEL_DRAWING__;
        if (gInst && typeof gInst.recognizeCutouts === 'function') return gInst;
      }
      return null;
    }

    function extractPanelCutoutsFromScene(scene) {
      if (!scene || typeof scene !== 'object') return [];
      const [minX, minY, maxX, maxY] = getSceneBbox(scene, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);

      // Single source of truth: delegate directly to 40-project calibrated AboutPanelDrawing.recognizeCutouts(scene)
      const recognizer = resolvePanelDrawingRecognizer();
      if (recognizer) {
        try {
          const recognized = recognizer.recognizeCutouts(scene);
          const list = Array.isArray(recognized)
            ? recognized
            : (recognized && Array.isArray(recognized.cutouts) ? recognized.cutouts : null);
          if (list) {
            const rMinX = (recognized && Number.isFinite(Number(recognized.minX))) ? Number(recognized.minX) : minX;
            const rMinY = (recognized && Number.isFinite(Number(recognized.minY))) ? Number(recognized.minY) : minY;
            return list
              .filter((c) => c && c.defaultChecked !== false)
              .map((c) => {
                const rawShape = String(c.shape || c.defaultShape || '').toLowerCase();
                const isNotch = Boolean(
                  c.isEdgeOverhang || c.overhang || c.isEdgeNotch || c.edgeNotch
                  || rawShape === 'notch' || rawShape === 'edge_notch'
                );
                const w = Number(c.w != null ? c.w : (c.baseW != null ? c.baseW : (c.d || c.baseD || 3.2)));
                const h = Number(c.h != null ? c.h : (c.baseH != null ? c.baseH : (c.d || c.baseD || 3.2)));
                const rVal = Number(c.r != null && c.r > 0 ? c.r : ((c.d || c.baseD) ? Number(c.d || c.baseD) * 0.5 : 0));
                const wx = Number.isFinite(Number(c.x))
                  ? Number(c.x)
                  : (Number.isFinite(Number(c.localX)) ? Number(c.localX) + rMinX : rMinX);
                const wy = Number.isFinite(Number(c.y))
                  ? Number(c.y)
                  : (Number.isFinite(Number(c.localY)) ? Number(c.localY) + rMinY : rMinY);
                const shape = rawShape === 'circle'
                  ? 'circle'
                  : (rawShape === 'slot' ? 'slot' : (isNotch ? 'edge_notch' : 'rect'));
                const safeW = Number.isFinite(w) && w > 0 ? w : 3.2;
                const safeH = Number.isFinite(h) && h > 0 ? h : 3.2;
                return {
                  id: c.id || '',
                  ref: c.ref || c.refdes || '',
                  label: c.ref || c.refdes || c.label || '',
                  cat: c.cat || 'connector',
                  side: c.side || 'top',
                  shape,
                  x: wx,
                  y: wy,
                  w: Math.max(0.8, safeW),
                  h: Math.max(0.8, safeH),
                  r: shape === 'circle' ? Math.max(0.4, rVal || Math.min(safeW, safeH) * 0.5) : 0,
                  isEdgeOverhang: isNotch,
                };
              });
          }
        } catch (_e) {
          // Fall back cleanly if standalone recognizer call fails
        }
      }

      const out = [];
      const seenRefs = new Set();

      // 1. Explicit board outline cutouts
      const cutouts = (scene.outline && Array.isArray(scene.outline.cutouts)) ? scene.outline.cutouts : [];
      for (let i = 0; i < cutouts.length; i += 1) {
        const ring = cutouts[i];
        if (!Array.isArray(ring) || ring.length < 3) continue;
        let x0 = Infinity;
        let y0 = Infinity;
        let x1 = -Infinity;
        let y1 = -Infinity;
        for (let j = 0; j < ring.length; j += 1) {
          const pt = ring[j];
          if (!Array.isArray(pt) || pt.length < 2) continue;
          if (pt[0] < x0) x0 = pt[0];
          if (pt[0] > x1) x1 = pt[0];
          if (pt[1] < y0) y0 = pt[1];
          if (pt[1] > y1) y1 = pt[1];
        }
        if (Number.isFinite(x0) && x1 > x0 && y1 > y0) {
          const cw = x1 - x0;
          const ch = y1 - y0;
          const isCircle = Math.abs(cw - ch) <= Math.max(0.25, cw * 0.12) && ring.length >= 10;
          out.push({
            label: '开槽' + (i + 1),
            side: 'both',
            shape: isCircle ? 'circle' : 'rect',
            x: (x0 + x1) * 0.5,
            y: (y0 + y1) * 0.5,
            w: cw,
            h: ch,
            r: isCircle ? (cw + ch) * 0.25 : 0,
            isEdgeOverhang: false,
          });
        }
      }

      // 2. Interactive components (USB / connectors / headers / buttons / switches / LEDs)
      const comps = Array.isArray(scene.components) ? scene.components : [];
      for (let i = 0; i < comps.length; i += 1) {
        const c = comps[i];
        if (!c) continue;
        const ref = String(c.ref || '').trim();
        const fp = String(c.footprint_name || c.footprint || '').trim();
        const val = String(c.value || '').trim();
        const token = (ref + ' ' + fp + ' ' + val).toUpperCase();

        let kind = null;
        if (/^(USB|CN|CON|J\d|P\d|HDR)/.test(ref.toUpperCase()) || /USB|TYPE-?C|HDR|HEADER|CONN|RJ45|HDMI|BARREL|DC-?JACK|FPC|XT30|XT60/.test(token)) {
          kind = 'connector';
        } else if (/^(SW|KEY|BTN|K\d)/.test(ref.toUpperCase()) || /TACT|SWITCH|BUTTON|DIP-?SW|SLIDE/.test(token)) {
          kind = 'switch';
        } else if (/^LED/.test(ref.toUpperCase()) || (/^D\d/.test(ref.toUpperCase()) && /LED/.test(token))) {
          kind = 'led';
        } else if (/^(MH|H\d|M\d)/.test(ref.toUpperCase()) || /MOUNT|HOLE/.test(token)) {
          kind = 'hole';
        }
        if (!kind) continue;

        if (ref) seenRefs.add(ref);
        const cx = Number(c.x) || 0;
        const cy = Number(c.y) || 0;
        const cw = Math.max(1.6, Number(c.w) || 3.0);
        const ch = Math.max(1.6, Number(c.h) || 3.0);
        const nearLeft = (cx - cw * 0.5) <= minX + 1.0;
        const nearRight = (cx + cw * 0.5) >= maxX - 1.0;
        const nearBottom = (cy - ch * 0.5) <= minY + 1.0;
        const nearTop = (cy + ch * 0.5) >= maxY - 1.0;
        const isEdge = kind === 'connector' && (nearLeft || nearRight || nearBottom || nearTop);
        const role = classifyLayerRole(c.layer);
        const side = (kind === 'hole' || /STRADDLE|2X\d+_SMT/.test(token)) ? 'both' : (role === 'bottom' ? 'bottom' : 'top');

        if (kind === 'led' || kind === 'hole') {
          const rad = kind === 'led' ? Math.max(1.1, Math.min(2.0, Math.max(cw, ch) * 0.55)) : Math.max(1.1, Math.min(cw, ch) * 0.5);
          out.push({
            label: ref || '开孔',
            side,
            shape: 'circle',
            x: cx,
            y: cy,
            w: rad * 2,
            h: rad * 2,
            r: rad,
            isEdgeOverhang: false,
          });
        } else {
          out.push({
            label: ref || '接口',
            side,
            shape: isEdge ? 'edge_notch' : 'rect',
            x: cx,
            y: cy,
            w: cw,
            h: ch,
            r: 0,
            isEdgeOverhang: isEdge,
          });
        }
      }

      // 3. Large mounting drills (>= 2.0 mm) not already covered by component refs
      const pads = Array.isArray(scene.pads) ? scene.pads : [];
      for (let i = 0; i < pads.length; i += 1) {
        const p = pads[i];
        if (!p || !(Number(p.drill) >= 2.0)) continue;
        if (p.ref && seenRefs.has(String(p.ref).trim())) continue;
        const r = Number(p.drill) * 0.5;
        out.push({
          label: p.ref || '安装孔',
          side: 'both',
          shape: 'circle',
          x: Number(p.x) || 0,
          y: Number(p.y) || 0,
          w: r * 2,
          h: r * 2,
          r,
          isEdgeOverhang: false,
        });
      }

      return out;
    }

    function transformCutoutsForOrientation(cutouts, rawBbox, rotationDeg, viewSide) {
      if (!Array.isArray(cutouts) || cutouts.length === 0) return [];
      const rot90 = Number(rotationDeg) === 90;
      const isBottom = viewSide === 'bottom';
      const [minX, minY, maxX, maxY] = Array.isArray(rawBbox) && rawBbox.length === 4
        ? rawBbox.map(Number)
        : [0, 0, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM];
      const W = Math.max(0.1, maxX - minX);
      return cutouts
        .filter((c) => {
          if (!c) return false;
          const side = String(c.side || c.layer || 'top').toLowerCase();
          if (side === 'both' || side === 'all' || side === 'through' || side === 'multilayer') return true;
          if (isBottom) return side.includes('bottom') || side.includes('b.cu') || side === '底层';
          return side.includes('top') || side.includes('f.cu') || side === '顶层';
        })
        .map((c) => {
          const cx = Number(c.x != null ? c.x : c.cx) || 0;
          const cy = Number(c.y != null ? c.y : c.cy) || 0;
          let lx = cx - minX;
          let ly = cy - minY;
          if (isBottom) lx = W - lx;
          const [nx, ny] = rot90 ? [ly, W - lx] : [lx, ly];
          const rawW = Number(c.w != null ? c.w : (c.d || (c.r ? c.r * 2 : 3.2)));
          const rawH = Number(c.h != null ? c.h : (c.d || (c.r ? c.r * 2 : 3.2)));
          const rawShape = String(c.shape || '').toLowerCase();
          const isNotch = Boolean(c.isEdgeOverhang || c.overhang || c.isEdgeNotch || c.edgeNotch || c.notch || rawShape === 'edge_notch' || rawShape === 'notch');
          const shape = rawShape === 'circle' || (!isNotch && rawShape !== 'slot' && rawShape !== 'rect' && ((c.r || 0) > 0 || (c.d || 0) > 0))
            ? 'circle'
            : (rawShape === 'slot' ? 'slot' : 'rect');
          return {
            label: c.ref || c.refdes || c.label || c.name || '',
            shape,
            x: nx,
            y: ny,
            w: rot90 ? rawH : rawW,
            h: rot90 ? rawW : rawH,
            r: (c.r || 0) > 0 ? Number(c.r) : ((c.d || 0) > 0 ? Number(c.d) * 0.5 : null),
            isNotch,
          };
        });
    }

    /**
     * Clean minimal 1:1 vector PCB frame for unloaded state or custom W×H size comparison.
     * Contains only the true FR-4 substrate outline and optional corner reference holes (zero fake demo ICs).
     */
    function buildBlankVectorFrameScene(label, wMm, hMm) {
      const w = Math.max(MIN_BOARD_MM, Number(wMm) || DEFAULT_EMPTY_W_MM);
      const h = Math.max(MIN_BOARD_MM, Number(hMm) || DEFAULT_EMPTY_H_MM);
      const r = Math.min(1.6, w * 0.04, h * 0.04);
      const segs = 5;
      const exterior = [];
      const corners = [
        [w - r, r, -Math.PI / 2, 0],
        [w - r, h - r, 0, Math.PI / 2],
        [r, h - r, Math.PI / 2, Math.PI],
        [r, r, Math.PI, Math.PI * 1.5],
      ];
      for (let ci = 0; ci < corners.length; ci += 1) {
        const [cx, cy, a0, a1] = corners[ci];
        for (let s = 0; s <= segs; s += 1) {
          const a = a0 + ((a1 - a0) * s) / segs;
          exterior.push([
            Number((cx + Math.cos(a) * r).toFixed(3)),
            Number((cy + Math.sin(a) * r).toFixed(3)),
          ]);
        }
      }
      const pourInset = Math.min(0.8, w * 0.03, h * 0.03);
      const pourRing = [
        [pourInset, pourInset],
        [w - pourInset, pourInset],
        [w - pourInset, h - pourInset],
        [pourInset, h - pourInset],
      ];
      return {
        board_name: label || '自定义尺寸',
        bbox_mm: [0, 0, w, h],
        layers: [
          { name: 'TopLayer', color: 'rgb(238, 42, 42)' },
          { name: 'BottomLayer', color: 'rgb(42, 122, 255)' },
        ],
        outline: {
          exterior,
          cutouts: [],
        },
        pours: [
          { layer: 'TopLayer', net: 'GND', ext: pourRing, holes: [] },
          { layer: 'BottomLayer', net: 'GND', ext: pourRing, holes: [] },
        ],
        traces: [],
        pads: [],
        vias: [],
        components: [],
        counts: { pads: 0, traces: 0, vias: 0, components: 0 },
      };
    }

    function detectGndNetName(scene) {
      if (!scene) return 'GND';
      const counts = new Map();
      const bump = (net) => {
        if (!net) return;
        const s = String(net).trim();
        if (!s) return;
        if (/gnd|vss|agnd|dgnd|pgnd/i.test(s)) {
          counts.set(s, (counts.get(s) || 0) + 1);
        }
      };
      (scene.pours || []).forEach((p) => p && bump(p.net));
      (scene.pads || []).forEach((p) => p && bump(p.net));
      (scene.vias || []).forEach((v) => v && bump(v.net));
      let best = 'GND';
      let bestN = 0;
      for (const [k, n] of counts.entries()) {
        if (n > bestN) {
          best = k;
          bestN = n;
        }
      }
      return best;
    }

    function synthesizeFieldOverlay(orientedScene, activeLayer, mode) {
      const [minX, minY, maxX, maxY] = getSceneBbox(orientedScene, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);
      const W = Math.max(1, maxX - minX);
      const H = Math.max(1, maxY - minY);
      const nx = 44;
      const ny = Math.max(18, Math.min(44, Math.round((H / W) * 44)));
      const dx = W / nx;
      const dy = H / ny;
      const arr = new Float32Array(nx * ny);

      const comps = Array.isArray(orientedScene && orientedScene.components) ? orientedScene.components : [];
      const anchors = [];
      for (let i = 0; i < comps.length; i += 1) {
        const c = comps[i];
        if (!c || !c.ref) continue;
        if (/^(U|IC|Q|VR|D|J|CN|USB)/i.test(c.ref)) {
          const weight = /^U4|^U2|^VR/i.test(c.ref) ? 1.0 : (/^U1|^U/i.test(c.ref) ? 0.84 : 0.58);
          anchors.push({ x: c.x - minX, y: c.y - minY, weight, radius: Math.max(4.5, Math.min(W, H) * 0.24) });
        }
      }
      if (anchors.length === 0) {
        anchors.push(
          { x: W * 0.30, y: H * 0.52, weight: 0.94, radius: Math.min(W, H) * 0.28 },
          { x: W * 0.58, y: H * 0.48, weight: 0.76, radius: Math.min(W, H) * 0.30 }
        );
      }

      let vmin = Infinity;
      let vmax = -Infinity;
      for (let row = 0; row < ny; row += 1) {
        const y = (row + 0.5) * dy;
        for (let col = 0; col < nx; col += 1) {
          const x = (col + 0.5) * dx;
          let e = 0;
          for (let k = 0; k < anchors.length; k += 1) {
            const a = anchors[k];
            const d2 = ((x - a.x) * (x - a.x) + (y - a.y) * (y - a.y)) / (a.radius * a.radius);
            e += a.weight * Math.exp(-d2 * 1.45);
          }
          const val = mode === 'return'
            ? 0.2 + Math.min(6.8, e * 4.6 + (1 - x / W) * 0.85)
            : 27.5 + Math.min(36.0, e * 24.5 + (1 - Math.abs(y / H - 0.5)) * 2.4);
          arr[row * nx + col] = val;
          if (val < vmin) vmin = val;
          if (val > vmax) vmax = val;
        }
      }
      if (!(vmax > vmin)) {
        vmin = 0;
        vmax = 1;
      }
      return {
        hm: {
          layer: activeLayer,
          nx,
          ny,
          origin_mm: [minX, minY],
          dx_mm: dx,
          dy_mm: dy,
          extent_mm: [W, H],
          logScale: false,
        },
        mode: mode === 'return' ? 'j_a_mm2' : 'temp_c',
        fieldArr: arr,
        vmin,
        vmax,
        unit: mode === 'return' ? 'A/mm2' : 'C',
        contours: mode === 'physics',
        visible: true,
        opacity: mode === 'return' ? 0.82 : 0.88,
      };
    }

    // Pure EDS-token CSS rules (zero raw hex literals, all font-sizes >= 11px)
    const MODULE_CSS = `
#scalePreviewBackdrop { z-index: 960; }
#calModal { z-index: 980; }
#scalePreviewBackdrop .sp-window {
  width: min(668px, 95vw);
  height: min(504px, 90vh);
  min-width: 0;
  min-height: min(390px, 84vh);
  max-width: calc(100vw - 12px);
  max-height: calc(100vh - 12px);
  display: flex;
  flex-direction: column;
}
#scalePreviewBackdrop .jlc-rules-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  min-width: 0;
}
#scalePreviewBackdrop .sp-head-title-group {
  min-width: 0;
  flex: 1 1 auto;
  overflow: hidden;
}
#scalePreviewBackdrop .sp-board-name-pill {
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
#scalePreviewBackdrop .sp-toolbar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  padding: 5px var(--sp-3);
  background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
  flex-shrink: 0;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  min-width: 0;
}
#scalePreviewBackdrop .sp-cal-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  padding: 5px var(--sp-3);
  background: var(--bg-dialog);
  border-bottom: 1px solid var(--border-seam);
  flex-shrink: 0;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  min-width: 0;
}
#scalePreviewBackdrop .sp-group {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  min-width: 0;
  flex-wrap: wrap;
}
#scalePreviewBackdrop .sp-seg {
  display: inline-flex;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  overflow: hidden;
}
#scalePreviewBackdrop .sp-seg .btn {
  border: none;
  border-right: 1px solid var(--border-control);
  border-radius: 0;
  height: 22px;
  padding: 0 7px;
  font-size: var(--fs-meta);
}
#scalePreviewBackdrop .sp-seg .btn:last-child { border-right: none; }
#scalePreviewBackdrop .sp-seg .btn.active,
#scalePreviewBackdrop .sp-group .btn.active {
  background: var(--int-selected-bg);
  color: var(--accent-fg);
  border-color: var(--accent);
  font-weight: var(--fw-strong);
}
#scalePreviewBackdrop .sp-num-input {
  width: 68px;
  height: 22px;
  padding: 0 5px;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  background: var(--bg-control);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: var(--fs-meta);
  font-variant-numeric: var(--num-variant);
  text-align: right;
}
#scalePreviewBackdrop .sp-num-input:focus,
#scalePreviewBackdrop .sp-select:focus {
  outline: none;
  border-color: var(--accent);
}
#scalePreviewBackdrop .sp-select {
  height: 22px;
  padding: 0 4px;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  background: var(--bg-control);
  color: var(--text-primary);
  font-size: var(--fs-meta);
  cursor: pointer;
}
#scalePreviewBackdrop .sp-cal-slider {
  width: 112px;
  accent-color: var(--accent);
  cursor: pointer;
}
#scalePreviewBackdrop .sp-ppi-readout {
  color: var(--text-primary);
  min-width: 112px;
}
#scalePreviewBackdrop .sp-viewport-shell {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: 58px minmax(0, 1fr);
  grid-template-rows: 24px minmax(0, 1fr);
  grid-template-areas:
    "corner topRuler"
    "leftRuler canvasWrap";
  background: var(--pcb-bg);
  user-select: none;
}
#scalePreviewBackdrop .sp-ruler-corner {
  grid-area: corner;
  background: var(--bg-header);
  border-right: 1px solid var(--border-seam);
  border-bottom: 1px solid var(--border-seam);
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--font-mono);
  font-size: var(--fs-meta);
  color: var(--text-secondary);
}
#scalePreviewBackdrop .sp-ruler-top {
  grid-area: topRuler;
  background: var(--bg-header);
  border-bottom: 1px solid var(--border-seam);
  overflow: hidden;
}
#scalePreviewBackdrop .sp-ruler-left {
  grid-area: leftRuler;
  background: var(--bg-header);
  border-right: 1px solid var(--border-seam);
  overflow: hidden;
}
#scalePreviewBackdrop .sp-ruler-canvas,
#scalePreviewBackdrop #previewCanvas {
  display: block;
  width: 100%;
  height: 100%;
}
#scalePreviewBackdrop .sp-canvas-wrap {
  grid-area: canvasWrap;
  position: relative;
  overflow: hidden;
  background: var(--pcb-bg);
  cursor: grab;
}
#scalePreviewBackdrop .sp-canvas-wrap.is-dragging { cursor: grabbing; }
#scalePreviewBackdrop .sp-overflow {
  position: absolute;
  z-index: 8;
  display: none;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  padding: 3px 6px;
  background: var(--bg-header);
  border: 1px solid var(--border-control-hi);
  border-radius: var(--radius);
  color: var(--text-primary);
  pointer-events: none;
  line-height: 1.15;
}
#scalePreviewBackdrop .sp-overflow.visible,
#scalePreviewBackdrop .sp-overflow.show { display: flex; }
#scalePreviewBackdrop .sp-overflow svg {
  width: 14px;
  height: 14px;
  stroke: var(--accent-fg);
  fill: none;
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}
#scalePreviewBackdrop .sp-overflow-val {
  font-family: var(--font-mono);
  font-size: var(--fs-meta);
  font-variant-numeric: var(--num-variant);
  font-weight: var(--fw-strong);
  white-space: nowrap;
}
#scalePreviewBackdrop .sp-ov-right { right: 6px; top: 50%; transform: translateY(-50%); }
#scalePreviewBackdrop .sp-ov-bottom { bottom: 6px; left: 50%; transform: translateX(-50%); }
#scalePreviewBackdrop .sp-ov-left { left: 6px; top: 50%; transform: translateY(-50%); }
#scalePreviewBackdrop .sp-ov-top { top: 6px; left: 50%; transform: translateX(-50%); }
#scalePreviewBackdrop .sp-win-status {
  height: var(--status-h);
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: 0 var(--sp-3);
  background: var(--bg-header);
  border-top: 1px solid var(--border-seam);
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  flex-shrink: 0;
}
.sp-icon-btn {
  width: 24px;
  height: 24px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.sp-icon-btn svg {
  width: 14px;
  height: 14px;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}
#scalePreviewBackdrop .sp-drift-pill {
  cursor: pointer;
  border: 1px solid var(--verdict-warn-border);
  background: var(--verdict-warn-bg);
  color: var(--verdict-warn-fg);
  font-size: var(--fs-meta);
  height: 20px;
  padding: 0 7px;
  border-radius: var(--radius);
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
}
#scalePreviewBackdrop .sp-drift-pill[hidden] {
  display: none !important;
}
#calModal .sp-cal-dialog {
  width: min(680px, 95vw);
  height: auto;
  max-width: calc(100vw - 16px);
  max-height: calc(100vh - 16px);
  min-width: 0;
  min-height: 0;
  resize: none;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-sizing: border-box;
}
#calModal .sp-cal-head-group {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
  overflow: hidden;
}
#calModal .sp-cal-body {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  padding: 10px var(--sp-3);
  overflow-y: auto;
  overflow-x: hidden;
  min-width: 0;
  flex: 1 1 auto;
  box-sizing: border-box;
}
#calModal .sp-cal-topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}
#calModal .sp-cal-modes {
  display: inline-flex;
  flex-wrap: wrap;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  overflow: hidden;
  max-width: 100%;
}
#calModal .sp-cal-modes .btn {
  border: none;
  border-right: 1px solid var(--border-control);
  border-radius: 0;
  height: 22px;
  padding: 0 7px;
  font-size: var(--fs-meta);
  white-space: nowrap;
}
#calModal .sp-cal-modes .btn:last-child { border-right: none; }
#calModal .sp-cal-modes .btn.active {
  background: var(--int-selected-bg);
  color: var(--accent-fg);
  font-weight: var(--fw-strong);
}
#calModal .sp-cal-spec-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 8px;
  margin-top: 6px;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  min-width: 0;
}
#calModal .sp-cal-hint-muted {
  color: var(--text-muted);
}
#calModal .sp-cal-stage {
  position: relative;
  width: 100%;
  min-height: 210px;
  height: clamp(220px, 53vh, 410px);
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-recessed);
  border: 1px dashed var(--border-control-hi);
  border-radius: var(--radius);
  overflow: hidden;
  margin-top: var(--sp-2);
  box-sizing: border-box;
  user-select: none;
  touch-action: none;
}
#calModal .sp-cal-ref-box {
  position: relative;
  box-sizing: border-box;
  border: 1.5px solid var(--accent);
  background: var(--int-selected-bg);
  color: var(--text-primary);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  touch-action: none;
}
#calModal .sp-cal-ref-box.is-card {
  justify-content: space-between;
  align-items: stretch;
  padding: 10px var(--sp-3);
}
#calModal .sp-cal-ref-box.is-coin {
  border-radius: 50%;
  padding: 4px;
}
#calModal .sp-cal-ref-box.is-ruler {
  border-radius: var(--radius);
  justify-content: flex-end;
  padding: 4px 0 0 0;
}
#calModal .sp-bank-chip {
  width: 26px;
  height: 18px;
  border-radius: var(--radius);
  border: 1px solid var(--accent);
  background: var(--accent-subtle);
  flex-shrink: 0;
}
#calModal .sp-cal-dim-text {
  text-align: center;
  color: var(--accent-fg);
  font-weight: var(--fw-strong);
  font-size: var(--fs-body);
}
#calModal .sp-cal-ref-box.is-coin .sp-cal-dim-text {
  font-size: var(--fs-meta);
}
#calModal .sp-cal-px-label {
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  text-align: center;
}
#calModal .sp-cal-ruler-svg {
  display: block;
  overflow: visible;
  color: var(--accent-fg);
}
#calModal .sp-cal-handle-r {
  position: absolute;
  top: 0;
  right: -5px;
  width: 10px;
  height: 100%;
  background: transparent;
  cursor: ew-resize;
  display: flex;
  align-items: center;
  justify-content: center;
}
#calModal .sp-cal-handle-r::after {
  content: "";
  width: 3px;
  height: 24px;
  max-height: 50%;
  border-radius: 1px;
  background: var(--accent);
}
#calModal .sp-cal-handle-b {
  position: absolute;
  left: 0;
  bottom: -5px;
  width: 100%;
  height: 10px;
  background: transparent;
  cursor: ns-resize;
  display: flex;
  align-items: center;
  justify-content: center;
}
#calModal .sp-cal-handle-b::after {
  content: "";
  height: 3px;
  width: 24px;
  max-width: 50%;
  border-radius: 1px;
  background: var(--accent);
}
#calModal .sp-cal-handle-br {
  position: absolute;
  right: -5px;
  bottom: -5px;
  width: 12px;
  height: 12px;
  background: transparent;
  cursor: nwse-resize;
  border-right: 2px solid var(--accent);
  border-bottom: 2px solid var(--accent);
}
#calModal .sp-cal-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  width: 100%;
  margin-top: var(--sp-2);
  min-width: 0;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
}
#calModal .sp-cal-controls input[type="range"] {
  flex: 1 1 90px;
  min-width: 72px;
  accent-color: var(--accent);
  cursor: pointer;
}
#calModal .sp-cal-ppi-label {
  min-width: 68px;
  text-align: right;
  color: var(--text-primary);
}
#calModal .sp-cal-dpr-info {
  font-size: var(--fs-meta);
  color: var(--text-secondary);
}
@media (max-width: 520px) {
  #scalePreviewBackdrop .sp-board-name-pill { max-width: 128px; }
  #scalePreviewBackdrop .sp-window { width: 96vw; height: 94vh; }
  #calModal .sp-cal-dialog { width: calc(100vw - 12px); max-width: calc(100vw - 12px); }
  #calModal .sp-cal-body { padding: 8px 10px; }
  #calModal .sp-cal-modes .btn { padding: 0 5px; height: 22px; }
}
`;

    function buildScalePreviewHtml() {
      return (
        '<section class="jlc-rules-dialog sp-window" role="dialog" aria-label="真实尺寸预览">' +
          '<header class="jlc-rules-head">' +
            '<div class="sp-group sp-head-title-group">' +
              '<span class="jlc-rules-title">真实尺寸预览</span>' +
              '<span class="pill mono num sp-board-name-pill" id="boardTitleLabel">未加载板卡</span>' +
              '<span class="badge info mono num" id="boardDimBadge">--</span>' +
            '</div>' +
            '<div class="jlc-rules-head-actions">' +
              '<button type="button" class="btn btn-xs btn-ghost sp-icon-btn" id="btnResetOrigin" title="复位原点" aria-label="复位原点">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="6"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/></svg>' +
              '</button>' +
              '<button type="button" class="btn btn-xs btn-ghost sp-icon-btn" id="btnCloseScalePreview" title="关闭" aria-label="关闭">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>' +
              '</button>' +
            '</div>' +
          '</header>' +

          '<div class="sp-toolbar-row">' +
            '<div class="sp-group" role="group" aria-label="板卡来源">' +
              '<span>板卡</span>' +
              '<button type="button" class="btn btn-xs active" data-preset="current" id="btnPresetCurrent">当前板卡</button>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group" role="group" aria-label="板卡尺寸">' +
              '<span>尺寸</span>' +
              '<input type="text" inputmode="decimal" class="sp-num-input" id="inputWidthMm" value="50.0" aria-label="板宽" title="支持输入数值或带单位规格，如 2000mil、2.05in、52.4x20.3mm" />' +
              '<span>×</span>' +
              '<input type="text" inputmode="decimal" class="sp-num-input" id="inputHeightMm" value="50.0" aria-label="板高" title="支持输入数值或带单位规格，如 800mil、0.80in、52.4x20.3mm" />' +
              '<select class="sp-select mono" id="spUnitSelect" aria-label="尺寸单位">' +
                '<option value="mm">mm</option>' +
                '<option value="cm">cm</option>' +
                '<option value="mil">mil</option>' +
                '<option value="in">in</option>' +
              '</select>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group">' +
              '<span>参照</span>' +
              '<select class="sp-select" id="spRefOverlaySelect" aria-label="实物参照轮廓">' +
                '<option value="none">无参照</option>' +
                '<option value="card">银行卡</option>' +
                '<option value="coin">1元硬币</option>' +
                '<option value="usba">USB-A</option>' +
              '</select>' +
            '</div>' +
          '</div>' +

          '<div class="sp-cal-strip">' +
            '<div class="sp-group" role="group" aria-label="板卡视角">' +
              '<div class="sp-seg" role="group" aria-label="旋转角度">' +
                '<button type="button" class="btn btn-xs active" data-rot="0" id="btnRot0">0°</button>' +
                '<button type="button" class="btn btn-xs" data-rot="90" id="btnRot90">90°</button>' +
              '</div>' +
              '<div class="sp-seg" role="group" aria-label="顶底面视角">' +
                '<button type="button" class="btn btn-xs active" data-side="top" id="btnSideTop">顶视</button>' +
                '<button type="button" class="btn btn-xs" data-side="bottom" id="btnSideBottom">底视镜像</button>' +
              '</div>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group" role="group" aria-label="图层">' +
              '<span>图层</span>' +
              '<div class="sp-seg">' +
                '<button type="button" class="btn btn-xs active" data-layer="base">常规</button>' +
                '<button type="button" class="btn btn-xs" data-layer="physics">物理场</button>' +
                '<button type="button" class="btn btn-xs" data-layer="return">地回流</button>' +
                '<button type="button" class="btn btn-xs" data-layer="panel">面板开口</button>' +
              '</div>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group">' +
              '<span>比例</span>' +
              '<input type="range" class="sp-cal-slider" id="ppiSlider" min="72" max="220" step="0.5" value="96" aria-label="比例校准" />' +
              '<span class="mono num sp-ppi-readout" id="ppiReadout">96.0 PPI / 3.78 px/mm</span>' +
              '<span class="badge mono" id="calStatusBadge">未校准</span>' +
              '<button type="button" class="sp-drift-pill" id="btnDriftRecal" hidden>缩放已变更，请重校</button>' +
              '<button type="button" class="btn btn-xs" id="btnOpenCal">银行卡校准</button>' +
              '<button type="button" class="btn btn-xs btn-ghost" id="btnResetPpi">重置</button>' +
            '</div>' +
          '</div>' +

          '<div class="sp-viewport-shell" id="viewportShell">' +
            '<div class="sp-ruler-corner" id="rulerCorner">mm</div>' +
            '<div class="sp-ruler-top">' +
              '<canvas class="sp-ruler-canvas" id="topRulerCanvas"></canvas>' +
            '</div>' +
            '<div class="sp-ruler-left">' +
              '<canvas class="sp-ruler-canvas" id="leftRulerCanvas"></canvas>' +
            '</div>' +
            '<div class="sp-canvas-wrap" id="canvasWrap">' +
              '<canvas id="previewCanvas"></canvas>' +
              '<div class="sp-overflow sp-ov-right" id="ovRight" aria-label="右侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>' +
                '<span class="sp-overflow-val" id="ovRightVal">0.0 mm</span>' +
              '</div>' +
              '<div class="sp-overflow sp-ov-bottom" id="ovBottom" aria-label="下侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M6 13l6 6 6-6"/></svg>' +
                '<span class="sp-overflow-val" id="ovBottomVal">0.0 mm</span>' +
              '</div>' +
              '<div class="sp-overflow sp-ov-left" id="ovLeft" aria-label="左侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>' +
                '<span class="sp-overflow-val" id="ovLeftVal">0.0 mm</span>' +
              '</div>' +
              '<div class="sp-overflow sp-ov-top" id="ovTop" aria-label="上侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>' +
                '<span class="sp-overflow-val" id="ovTopVal">0.0 mm</span>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<footer class="sp-win-status">' +
            '<span class="mono num" id="statusViewportSize">--</span>' +
            '<div class="v-sep v-sep-sm"></div>' +
            '<span id="statusOverflowWrap">板外 <span class="mono num" id="statusOverflowSummary">无</span></span>' +
            '<div class="v-sep v-sep-sm"></div>' +
            '<span class="mono" id="statusOrientationInfo">0° · 顶视</span>' +
            '<span class="spacer"></span>' +
            '<span class="mono num" id="statusCursorCoord">X --  Y --</span>' +
          '</footer>' +
        '</section>'
      );
    }

    function buildCalModalHtml() {
      return (
        '<div class="jlc-rules-dialog sp-cal-dialog">' +
          '<div class="jlc-rules-head">' +
            '<div class="sp-cal-head-group">' +
              '<span class="jlc-rules-title" id="calModalTitle">屏幕比例校准</span>' +
              '<span class="badge info mono" id="calAutoAdaptBadge">自动适配：银行卡横放</span>' +
            '</div>' +
            '<div class="jlc-rules-head-actions">' +
              '<button type="button" class="btn btn-xs btn-ghost sp-icon-btn" id="btnCloseCal" title="关闭" aria-label="关闭">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>' +
              '</button>' +
            '</div>' +
          '</div>' +
          '<div class="jlc-rules-body sp-cal-body" id="calModalBody">' +
            '<div class="sp-cal-topbar">' +
              '<div class="sp-cal-modes" role="group" aria-label="校准参照物">' +
                '<button type="button" class="btn btn-xs active" data-cal-mode="auto">自动适配</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="card_h">银行卡横放</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="card_v">银行卡竖放</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="coin">1元硬币</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="ruler50">50mm标尺</button>' +
              '</div>' +
            '</div>' +
            '<div class="sp-cal-spec-line">' +
              '<span id="calRefSpecText">ISO/IEC 7810 ID-1（85.60 × 53.98 mm）横放贴合屏幕边缘</span>' +
              '<span class="mono sp-cal-hint-muted">可拖拽蓝框右/下边缘或调节滑块</span>' +
            '</div>' +
            '<div class="sp-cal-stage" id="calStage">' +
              '<div class="sp-cal-ref-box is-card" id="bankCardBox">' +
                '<div id="calRefGraphicTop" class="sp-bank-chip"></div>' +
                '<div class="mono num sp-cal-dim-text" id="calRefDimText">85.60 × 53.98 mm</div>' +
                '<div class="mono num sp-cal-px-label" id="calCardPxLabel">-- px</div>' +
                '<div class="sp-cal-handle-r" data-cal-drag="right" title="拖拽右边缘调整比例"></div>' +
                '<div class="sp-cal-handle-b" data-cal-drag="bottom" title="拖拽下边缘调整比例"></div>' +
                '<div class="sp-cal-handle-br" data-cal-drag="corner" title="拖拽边角调整比例"></div>' +
              '</div>' +
            '</div>' +
            '<div class="sp-cal-controls">' +
              '<span>缩小</span>' +
              '<input type="range" id="calModalSlider" min="72" max="220" step="0.2" value="96" aria-label="校准滑块" />' +
              '<span>放大</span>' +
              '<span class="mono num sp-cal-ppi-label" id="calModalPpiLabel">96.0 PPI</span>' +
              '<button type="button" class="btn btn-xs btn-ghost" id="btnResetCalModal">重置</button>' +
            '</div>' +
          '</div>' +
          '<div class="jlc-rules-foot">' +
            '<div class="jlc-rules-foot-left">' +
              '<span class="mono num sp-cal-dpr-info" id="calFootDprInfo">DPR 1.00</span>' +
            '</div>' +
            '<div class="jlc-rules-foot-right">' +
              '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelCal">取消</button>' +
              '<button type="button" class="jlc-rules-btn jlc-rules-btn-primary" id="btnApplyCal">应用校准</button>' +
            '</div>' +
          '</div>' +
        '</div>'
      );
    }

    function createController() {
      const hasDom = typeof document !== 'undefined' && typeof document.getElementById === 'function';

      function loadSavedCalibration() {
        try {
          if (typeof localStorage === 'undefined') return null;
          const rawPpi = Number(localStorage.getItem(CAL_STORAGE_KEY));
          if (!Number.isFinite(rawPpi) || rawPpi < MIN_PPI || rawPpi > MAX_PPI) return null;
          let meta = null;
          const rawMeta = localStorage.getItem(CAL_META_STORAGE_KEY);
          if (rawMeta) {
            try { meta = JSON.parse(rawMeta); } catch (_e) { meta = null; }
          }
          return {
            ppi: rawPpi,
            dpr: meta && Number.isFinite(Number(meta.dpr)) ? Number(meta.dpr) : null,
            screenW: meta && Number.isFinite(Number(meta.screenW)) ? Number(meta.screenW) : null,
            screenH: meta && Number.isFinite(Number(meta.screenH)) ? Number(meta.screenH) : null,
          };
        } catch (_e) {
          return null;
        }
      }

      const savedCal = loadSavedCalibration();
      const curDpr = () => (typeof window !== 'undefined' && Number(window.devicePixelRatio)) || 1;
      const curScreenW = () => (typeof window !== 'undefined' && window.screen && Number(window.screen.width)) || 0;
      const curScreenH = () => (typeof window !== 'undefined' && window.screen && Number(window.screen.height)) || 0;

      const previewState = {
        mounted: false,
        busBound: false,
        preset: 'current',
        boardName: '未加载板卡',
        hasLiveBoard: false,
        rawW: DEFAULT_EMPTY_W_MM,
        rawH: DEFAULT_EMPTY_H_MM,
        rawBbox: [0, 0, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM],
        rawScene: null,
        rawCutouts: [],
        isCustomDims: false,
        unit: 'mm',
        refOverlay: 'none',
        rotation: 0,
        viewSide: 'top',
        layer: 'base',
        ppi: savedCal ? savedCal.ppi : DEFAULT_PPI,
        isCalibrated: Boolean(savedCal),
        calibratedDpr: savedCal && savedCal.dpr ? savedCal.dpr : curDpr(),
        calibratedScreenW: savedCal && savedCal.screenW ? savedCal.screenW : curScreenW(),
        calibratedScreenH: savedCal && savedCal.screenH ? savedCal.screenH : curScreenH(),
        mockDprOverride: null,
        zoomDrifted: false,
        offsetX: 18,
        offsetY: 18,
        dragging: false,
        dragStartX: 0,
        dragStartY: 0,
        originStartX: 0,
        originStartY: 0,
        modalPpi: savedCal ? savedCal.ppi : DEFAULT_PPI,
        calMode: 'auto',
        effectiveCalRef: 'card_h',
        calEdgeDrag: null,
      };

      let pcbEngine = null;
      let sceneTransformCache = { rawScene: null, rotation: -1, viewSide: '', orientedScene: null };
      let fieldOverlayCache = { key: '', spec: null };
      let viewportRo = null;
      let calBodyRo = null;
      let dprMql = null;
      let dprMqlHandler = null;

      function resolveLiveScene() {
        if (typeof currentPcbScene === 'function') {
          const cur = currentPcbScene();
          if (cur && typeof cur === 'object' && !cur.gridOnly) return cur;
        }
        if (typeof state !== 'undefined' && state && state.pcbScene && typeof state.pcbScene === 'object' && !state.pcbScene.gridOnly) {
          return state.pcbScene;
        }
        if (typeof window !== 'undefined' && window.state && window.state.pcbScene && typeof window.state.pcbScene === 'object') {
          return window.state.pcbScene;
        }
        return null;
      }

      function resolveLiveBoardName(sc) {
        if (typeof state !== 'undefined' && state && state.boardName && String(state.boardName).trim()) {
          return String(state.boardName).trim();
        }
        if (sc && sc.board_name && String(sc.board_name).trim()) {
          return String(sc.board_name).trim();
        }
        return '当前板卡';
      }

      function getEffectiveDpr() {
        if (previewState.mockDprOverride != null && Number.isFinite(Number(previewState.mockDprOverride))) {
          return Number(previewState.mockDprOverride);
        }
        return curDpr();
      }

      function pxPerMm() {
        return previewState.ppi / MM_PER_INCH;
      }

      function orientedDims() {
        return previewState.rotation === 90
          ? { w: previewState.rawH, h: previewState.rawW }
          : { w: previewState.rawW, h: previewState.rawH };
      }

      function getOrientedScene() {
        const base = previewState.rawScene
          || buildBlankVectorFrameScene(
            previewState.isCustomDims ? '自定义尺寸' : '未加载板卡',
            previewState.rawW,
            previewState.rawH
          );
        if (
          sceneTransformCache.rawScene === base
          && sceneTransformCache.rotation === previewState.rotation
          && sceneTransformCache.viewSide === previewState.viewSide
          && sceneTransformCache.orientedScene
        ) {
          return sceneTransformCache.orientedScene;
        }
        const oriented = transformSceneForOrientation(base, previewState.rotation, previewState.viewSide);
        sceneTransformCache = {
          rawScene: base,
          rotation: previewState.rotation,
          viewSide: previewState.viewSide,
          orientedScene: oriented,
        };
        return oriented;
      }

      function ensurePcbEngine() {
        if (pcbEngine) {
          if (typeof state !== 'undefined' && state && state.edaLayerColors && typeof pcbEngine.setLayerColors === 'function') {
            pcbEngine.setLayerColors(state.edaLayerColors);
          }
          return pcbEngine;
        }
        const EngineCtor = (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine)
          || (typeof window !== 'undefined' && (window.PcbCanvasEngine || window.EprjPcbCanvasEngine))
          || (typeof globalThis !== 'undefined' && globalThis.PcbCanvasEngine)
          || null;
        if (!EngineCtor || typeof EngineCtor.create !== 'function') return null;
        pcbEngine = EngineCtor.create({ minScale: 0.25, maxScale: 140 });
        pcbEngine._drawRulers = function () {};
        if (typeof pcbEngine._computeLod === 'function') {
          const origComputeLod = pcbEngine._computeLod.bind(pcbEngine);
          pcbEngine._computeLod = function (cw, ch, nativeDpr) {
            const lod = origComputeLod(cw, ch, nativeDpr);
            if (!this._interacting && lod) {
              const hi = Math.max(1, Number(nativeDpr) || 1);
              lod.dpr = hi;
              lod.baseDpr = hi;
              lod.polyMinStepPx = Math.min(lod.polyMinStepPx, 0.45);
              lod.padRectThresholdPx = Math.min(lod.padRectThresholdPx, 1.8);
            }
            return lod;
          };
        }
        if (typeof state !== 'undefined' && state && state.edaLayerColors && typeof pcbEngine.setLayerColors === 'function') {
          pcbEngine.setLayerColors(state.edaLayerColors);
        }
        return pcbEngine;
      }

      function pickActiveCopperLayer(orientedScene) {
        const layers = (orientedScene && Array.isArray(orientedScene.layers)) ? orientedScene.layers : [];
        if (layers.length === 0) return previewState.viewSide === 'bottom' ? 'BottomLayer' : 'TopLayer';
        const wantRole = previewState.viewSide === 'bottom' ? 'bottom' : 'top';
        for (let i = 0; i < layers.length; i += 1) {
          if (layers[i] && classifyLayerRole(layers[i].name) === wantRole) {
            return layers[i].name;
          }
        }
        return previewState.viewSide === 'bottom'
          ? (layers[layers.length - 1].name || 'BottomLayer')
          : (layers[0].name || 'TopLayer');
      }

      function getCssVar(name, fallback) {
        if (!hasDom || typeof getComputedStyle !== 'function') return fallback;
        const v = getComputedStyle(document.documentElement).getPropertyValue(name);
        return v && v.trim() ? v.trim() : fallback;
      }

      function syncCanvasSize(canvas) {
        const parent = canvas.parentElement;
        const rect = parent ? parent.getBoundingClientRect() : { width: 300, height: 200 };
        const cw = Math.max(10, Math.floor(rect.width || 300));
        const ch = Math.max(10, Math.floor(rect.height || 200));
        const dpr = getEffectiveDpr();
        const pw = Math.max(1, Math.floor(cw * dpr));
        const ph = Math.max(1, Math.floor(ch * dpr));
        if (canvas.width !== pw || canvas.height !== ph) {
          canvas.width = pw;
          canvas.height = ph;
        }
        const ctx = canvas.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        return { ctx, cw, ch, dpr };
      }

      function worldToScreen(xMm, yMm) {
        const scale = pxPerMm();
        const { h } = orientedDims();
        return [previewState.offsetX + xMm * scale, previewState.offsetY + (h - yMm) * scale];
      }

      function screenToWorld(px, py) {
        const scale = pxPerMm();
        const { h } = orientedDims();
        return [(px - previewState.offsetX) / scale, h - (py - previewState.offsetY) / scale];
      }

      function drawRulers() {
        if (!hasDom) return;
        const topRulerCanvas = document.getElementById('topRulerCanvas');
        const leftRulerCanvas = document.getElementById('leftRulerCanvas');
        if (!topRulerCanvas || !leftRulerCanvas) return;

        const scale = pxPerMm();
        const { w: boardW, h: boardH } = orientedDims();
        const bg = getCssVar('--bg-header', 'rgb(234, 234, 234)');
        const ink = getCssVar('--text-primary', 'rgb(38, 38, 38)');
        const tickMajor = getCssVar('--text-secondary', 'rgb(89, 89, 89)');
        const tickMinor = getCssVar('--border-control-hi', 'rgb(191, 191, 191)');
        const accent = getCssVar('--accent', 'rgb(24, 144, 255)');

        const majorMm = [5, 10, 20, 25, 50, 100].find((s) => s * scale >= 50) || 100;
        const subMm = majorMm <= 10 ? 1 : (majorMm <= 25 ? 5 : 10);

        const formatTickLabel = (mm) => {
          if (Math.abs(mm) > 100) return formatPhysicalLength(mm);
          return Number.isInteger(mm) ? String(mm) : formatPhysicalLength(mm);
        };

        // Top Ruler (24px tall)
        {
          const { ctx, cw, ch } = syncCanvasSize(topRulerCanvas);
          ctx.fillStyle = bg;
          ctx.fillRect(0, 0, cw, ch);
          const bx0 = previewState.offsetX;
          const bx1 = previewState.offsetX + boardW * scale;
          ctx.fillStyle = 'rgba(24, 144, 255, 0.16)';
          ctx.fillRect(Math.max(0, bx0), ch - 5, Math.max(0, Math.min(cw, bx1) - Math.max(0, bx0)), 5);

          if (bx1 >= 0 && bx1 <= cw) {
            ctx.strokeStyle = accent;
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(bx1, 0);
            ctx.lineTo(bx1, ch);
            ctx.stroke();
            ctx.lineWidth = 1;
          }

          const startMm = Math.floor((-previewState.offsetX / scale) / subMm) * subMm;
          const endMm = Math.ceil(((cw - previewState.offsetX) / scale) / subMm) * subMm;
          ctx.font = '11px Consolas, monospace';
          ctx.textBaseline = 'top';
          ctx.textAlign = 'left';
          const majorLabels = [];
          for (let mm = startMm; mm <= endMm; mm += subMm) {
            const x = Math.floor(previewState.offsetX + mm * scale) + 0.5;
            if (x < -2 || x > cw + 2) continue;
            const isMajor = Math.abs(mm % majorMm) < 1e-6;
            const isMid = !isMajor && Math.abs(mm % (majorMm / 2)) < 1e-6;
            const tickH = isMajor ? 11 : (isMid ? 7 : 4);
            ctx.strokeStyle = isMajor ? tickMajor : tickMinor;
            ctx.beginPath();
            ctx.moveTo(x, ch);
            ctx.lineTo(x, ch - tickH);
            ctx.stroke();
            if (isMajor && x >= 0 && x < cw - 34) {
              majorLabels.push([x + 3, formatTickLabel(Math.round(mm * 100) / 100)]);
            }
          }
          for (let i = 0; i < majorLabels.length; i += 1) {
            const [lx, text] = majorLabels[i];
            const tw = ctx.measureText(text).width;
            ctx.fillStyle = bg;
            ctx.fillRect(lx - 1, 1, tw + 2, 12);
            ctx.fillStyle = ink;
            ctx.fillText(text, lx, 1);
          }
        }

        // Left Ruler (58px wide)
        {
          const { ctx, cw, ch } = syncCanvasSize(leftRulerCanvas);
          ctx.fillStyle = bg;
          ctx.fillRect(0, 0, cw, ch);
          const by0 = previewState.offsetY;
          const by1 = previewState.offsetY + boardH * scale;
          ctx.fillStyle = 'rgba(24, 144, 255, 0.16)';
          ctx.fillRect(cw - 5, Math.max(0, by0), 5, Math.max(0, Math.min(ch, by1) - Math.max(0, by0)));

          if (by1 >= 0 && by1 <= ch) {
            ctx.strokeStyle = accent;
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(0, by1);
            ctx.lineTo(cw, by1);
            ctx.stroke();
            ctx.lineWidth = 1;
          }

          const startMm = Math.floor((-previewState.offsetY / scale) / subMm) * subMm;
          const endMm = Math.ceil(((ch - previewState.offsetY) / scale) / subMm) * subMm;
          ctx.font = '11px Consolas, monospace';
          ctx.textBaseline = 'middle';
          ctx.textAlign = 'right';
          const majorLabels = [];
          for (let mm = startMm; mm <= endMm; mm += subMm) {
            const y = Math.floor(previewState.offsetY + mm * scale) + 0.5;
            if (y < -2 || y > ch + 2) continue;
            const isMajor = Math.abs(mm % majorMm) < 1e-6;
            const isMid = !isMajor && Math.abs(mm % (majorMm / 2)) < 1e-6;
            const tickW = isMajor ? 8 : (isMid ? 5 : 3);
            ctx.strokeStyle = isMajor ? tickMajor : tickMinor;
            ctx.beginPath();
            ctx.moveTo(cw, y);
            ctx.lineTo(cw - tickW, y);
            ctx.stroke();
            if (isMajor && y >= 8 && y < ch - 8) {
              majorLabels.push([cw - tickW - 3, y, formatTickLabel(Math.round(mm * 100) / 100)]);
            }
          }
          for (let i = 0; i < majorLabels.length; i += 1) {
            const [rx, ry, text] = majorLabels[i];
            const tw = ctx.measureText(text).width;
            ctx.fillStyle = bg;
            ctx.fillRect(rx - tw - 1, ry - 6, tw + 2, 12);
            ctx.fillStyle = ink;
            ctx.fillText(text, rx, ry);
          }
        }
      }

      function drawVectorFallbackScene(ctx, cw, ch, orientedScene, scale) {
        const { w: boardW, h: boardH } = orientedDims();
        ctx.fillStyle = getCssVar('--pcb-bg', 'rgb(20, 20, 20)');
        ctx.fillRect(0, 0, cw, ch);

        const gridStepPx = 10 * scale;
        if (gridStepPx >= 12) {
          ctx.strokeStyle = getCssVar('--pcb-grid', 'rgb(38, 38, 38)');
          ctx.lineWidth = 1;
          ctx.beginPath();
          for (let x = ((previewState.offsetX % gridStepPx) + gridStepPx) % gridStepPx; x < cw; x += gridStepPx) {
            ctx.moveTo(Math.floor(x) + 0.5, 0);
            ctx.lineTo(Math.floor(x) + 0.5, ch);
          }
          for (let y = ((previewState.offsetY % gridStepPx) + gridStepPx) % gridStepPx; y < ch; y += gridStepPx) {
            ctx.moveTo(0, Math.floor(y) + 0.5);
            ctx.lineTo(cw, Math.floor(y) + 0.5);
          }
          ctx.stroke();
        }

        const bx0 = previewState.offsetX;
        const by0 = previewState.offsetY;
        const bwPx = boardW * scale;
        const bhPx = boardH * scale;
        ctx.fillStyle = previewState.layer === 'panel' ? 'rgba(42, 52, 64, 0.92)' : 'rgb(54, 86, 74)';
        ctx.fillRect(bx0, by0, bwPx, bhPx);

        if (previewState.layer === 'physics') {
          const gx = 28;
          const gy = 18;
          const cellW = bwPx / gx;
          const cellH = bhPx / gy;
          for (let j = 0; j < gy; j += 1) {
            for (let i = 0; i < gx; i += 1) {
              const u = (i + 0.5) / gx;
              const v = (j + 0.5) / gy;
              const d1 = Math.hypot((u - 0.28) * 1.3, v - 0.52);
              const d2 = Math.hypot(u - 0.56, v - 0.48);
              const val = Math.max(0, Math.min(1, Math.exp(-d1 * d1 * 11) * 0.92 + Math.exp(-d2 * d2 * 10) * 0.75));
              const [r, g, b] = sampleHeatRamp(val);
              ctx.fillStyle = 'rgba(' + r + ',' + g + ',' + b + ',0.76)';
              ctx.fillRect(bx0 + i * cellW, by0 + j * cellH, cellW + 0.6, cellH + 0.6);
            }
          }
        }

        const activeRole = previewState.viewSide === 'bottom' ? 'bottom' : 'top';
        const traceCol = activeRole === 'bottom' ? 'rgba(42, 122, 255, 0.90)' : 'rgba(238, 62, 62, 0.90)';
        const traces = (orientedScene && orientedScene.traces) || [];
        ctx.strokeStyle = traceCol;
        ctx.lineCap = 'round';
        for (let i = 0; i < traces.length; i += 1) {
          const tr = traces[i];
          const role = classifyLayerRole(tr.layer);
          if (role !== activeRole && role !== 'inner') continue;
          const [x1, y1] = worldToScreen(tr.x1, tr.y1);
          const [x2, y2] = worldToScreen(tr.x2, tr.y2);
          ctx.lineWidth = Math.max(1, (tr.w || 0.3) * scale);
          ctx.beginPath();
          ctx.moveTo(x1, y1);
          ctx.lineTo(x2, y2);
          ctx.stroke();
        }

        const pads = (orientedScene && orientedScene.pads) || [];
        for (let i = 0; i < pads.length; i += 1) {
          const p = pads[i];
          const isTht = (p.drill || 0) > 0 || String(p.layer || '').toLowerCase().includes('multi');
          if (!isTht && classifyLayerRole(p.layer) !== activeRole) continue;
          const [px, py] = worldToScreen(p.x, p.y);
          const pw = Math.max(1.2, (p.w || 1) * scale);
          const ph = Math.max(1.2, (p.h || 1) * scale);
          ctx.fillStyle = isTht
            ? 'rgba(196, 202, 210, 0.94)'
            : (activeRole === 'bottom' ? 'rgba(82, 152, 255, 0.95)' : 'rgba(255, 96, 96, 0.95)');
          ctx.fillRect(px - pw * 0.5, py - ph * 0.5, pw, ph);
          if (p.drill > 0) {
            ctx.beginPath();
            ctx.arc(px, py, Math.max(0.8, p.drill * 0.5 * scale), 0, Math.PI * 2);
            ctx.fillStyle = 'rgb(34, 40, 48)';
            ctx.fill();
          }
        }

        const vias = (orientedScene && orientedScene.vias) || [];
        for (let i = 0; i < vias.length; i += 1) {
          const v = vias[i];
          const [vx, vy] = worldToScreen(v.x, v.y);
          ctx.beginPath();
          ctx.arc(vx, vy, Math.max(1.4, (v.pad || 0.7) * 0.5 * scale), 0, Math.PI * 2);
          ctx.fillStyle = 'rgb(224, 194, 116)';
          ctx.fill();
          ctx.beginPath();
          ctx.arc(vx, vy, Math.max(0.6, (v.drill || 0.35) * 0.5 * scale), 0, Math.PI * 2);
          ctx.fillStyle = 'rgb(40, 46, 54)';
          ctx.fill();
        }

        ctx.strokeStyle = 'rgb(134, 214, 168)';
        ctx.lineWidth = 1.5;
        ctx.strokeRect(bx0, by0, bwPx, bhPx);
      }

      function drawPanelOpeningOverlay(ctx, scale, orientedScene) {
        const { w: boardW, h: boardH } = orientedDims();
        const bx0 = previewState.offsetX;
        const by0 = previewState.offsetY;
        const bwPx = boardW * scale;
        const bhPx = boardH * scale;
        const ext = orientedScene && orientedScene.outline && Array.isArray(orientedScene.outline.exterior)
          ? orientedScene.outline.exterior
          : null;

        ctx.save();
        ctx.fillStyle = 'rgba(18, 26, 36, 0.58)';
        ctx.strokeStyle = 'rgb(64, 169, 255)';
        ctx.lineWidth = 1.6;
        if (ext && ext.length >= 3) {
          ctx.beginPath();
          for (let i = 0; i < ext.length; i += 1) {
            const [px, py] = worldToScreen(ext[i][0], ext[i][1]);
            if (i === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
          }
          ctx.closePath();
          ctx.fill();
          ctx.stroke();
        } else {
          ctx.fillRect(bx0, by0, bwPx, bhPx);
          ctx.strokeRect(bx0, by0, bwPx, bhPx);
        }

        const cutouts = transformCutoutsForOrientation(
          previewState.rawCutouts,
          previewState.rawBbox,
          previewState.rotation,
          previewState.viewSide
        );
        ctx.font = '11px Consolas, monospace';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';

        for (let i = 0; i < cutouts.length; i += 1) {
          const op = cutouts[i];
          const [ox, oy] = worldToScreen(op.x, op.y);
          ctx.fillStyle = op.isNotch ? 'rgba(250, 173, 20, 0.22)' : 'rgba(24, 144, 255, 0.22)';
          ctx.strokeStyle = op.isNotch ? 'rgb(255, 197, 61)' : 'rgb(140, 200, 255)';
          ctx.lineWidth = 1.4;
          if (op.shape === 'circle' && op.r > 0) {
            const rPx = op.r * scale;
            ctx.beginPath();
            ctx.arc(ox, oy, rPx, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
            if (op.label) {
              ctx.fillStyle = 'rgb(230, 247, 255)';
              ctx.fillText(op.label, ox, oy + rPx + 2);
            }
          } else {
            const wPx = Math.max(3, op.w * scale);
            const hPx = Math.max(3, op.h * scale);
            const cornerR = op.shape === 'slot'
              ? Math.min(wPx, hPx) * 0.5
              : Math.min(3, wPx * 0.15, hPx * 0.15);
            ctx.beginPath();
            if (typeof ctx.roundRect === 'function') {
              ctx.roundRect(ox - wPx * 0.5, oy - hPx * 0.5, wPx, hPx, cornerR);
            } else {
              ctx.rect(ox - wPx * 0.5, oy - hPx * 0.5, wPx, hPx);
            }
            ctx.fill();
            ctx.stroke();
            if (op.label) {
              ctx.fillStyle = op.isNotch ? 'rgb(255, 241, 184)' : 'rgb(230, 247, 255)';
              ctx.fillText(op.label, ox, oy + hPx * 0.5 + 2);
            }
          }
        }
        ctx.restore();
      }

      function drawPhysicalReferenceOverlay(ctx, scale) {
        if (!previewState.refOverlay || previewState.refOverlay === 'none') return;
        const bx0 = previewState.offsetX;
        const by0 = previewState.offsetY;
        ctx.save();
        ctx.strokeStyle = 'rgba(250, 219, 20, 0.92)';
        ctx.fillStyle = 'rgba(250, 219, 20, 0.06)';
        ctx.lineWidth = 1.4;
        ctx.setLineDash([6, 4]);

        let label = '';
        let lx = bx0 + 6;
        let ly = by0 + 6;

        if (previewState.refOverlay === 'card') {
          const wPx = ISO_CARD_W_MM * scale;
          const hPx = ISO_CARD_H_MM * scale;
          const rPx = ISO_CARD_R_MM * scale;
          ctx.beginPath();
          if (typeof ctx.roundRect === 'function') {
            ctx.roundRect(bx0, by0, wPx, hPx, rPx);
          } else {
            ctx.rect(bx0, by0, wPx, hPx);
          }
          ctx.fill();
          ctx.stroke();
          label = '银行卡 85.60 × 53.98 mm';
          lx = bx0 + 8;
          ly = by0 + hPx - 18;
        } else if (previewState.refOverlay === 'coin') {
          const rPx = (RMB_COIN_D_MM * 0.5) * scale;
          ctx.beginPath();
          ctx.arc(bx0 + rPx, by0 + rPx, rPx, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
          label = '1元硬币 25.00 mm';
          lx = bx0 + 4;
          ly = by0 + rPx * 2 + 4;
        } else if (previewState.refOverlay === 'usba') {
          const wPx = USBA_W_MM * scale;
          const hPx = USBA_H_MM * scale;
          ctx.beginPath();
          ctx.rect(bx0, by0, wPx, hPx);
          ctx.fill();
          ctx.stroke();
          label = 'USB-A 12.0 × 16.0 mm';
          lx = bx0;
          ly = by0 + hPx + 4;
        }

        ctx.setLineDash([]);
        if (label) {
          ctx.font = '11px Consolas, monospace';
          const tw = ctx.measureText(label).width;
          ctx.fillStyle = 'rgba(20, 24, 30, 0.86)';
          ctx.fillRect(lx - 3, ly - 2, tw + 6, 15);
          ctx.fillStyle = 'rgb(255, 229, 143)';
          ctx.textAlign = 'left';
          ctx.textBaseline = 'top';
          ctx.fillText(label, lx, ly);
        }
        ctx.restore();
      }

      function updateOverflowBadge(elId, valId, mm) {
        if (!hasDom) return;
        const el = document.getElementById(elId);
        const valEl = document.getElementById(valId);
        if (!el || !valEl) return;
        if (mm > 0.05) {
          el.classList.add('visible');
          valEl.textContent = formatPhysicalLength(mm);
        } else {
          el.classList.remove('visible');
        }
      }

      function syncInputsFromDims() {
        if (!hasDom) return;
        const wEl = document.getElementById('inputWidthMm');
        const hEl = document.getElementById('inputHeightMm');
        const unitEl = document.getElementById('spUnitSelect');
        if (unitEl) unitEl.value = previewState.unit;
        if (wEl && document.activeElement !== wEl) {
          wEl.value = formatInUnit(previewState.rawW, previewState.unit);
        }
        if (hEl && document.activeElement !== hEl) {
          hEl.value = formatInUnit(previewState.rawH, previewState.unit);
        }
      }

      function updateDriftUI() {
        if (!hasDom) return;
        const calBadge = document.getElementById('calStatusBadge');
        const driftBtn = document.getElementById('btnDriftRecal');
        const curBtn = document.getElementById('btnPresetCurrent');
        if (calBadge) {
          calBadge.textContent = previewState.isCalibrated ? '已校准' : '未校准';
          calBadge.className = previewState.isCalibrated ? 'badge pass mono' : 'badge mono';
        }
        if (driftBtn) {
          driftBtn.hidden = !previewState.zoomDrifted;
        }
        if (curBtn) {
          curBtn.classList.toggle('active', !previewState.isCustomDims && previewState.hasLiveBoard);
        }
      }

      function checkZoomAndDprDrift() {
        if (!previewState.isCalibrated) {
          previewState.zoomDrifted = false;
          updateDriftUI();
          return false;
        }
        const dprNow = getEffectiveDpr();
        const swNow = curScreenW();
        const shNow = curScreenH();
        const vvScale = (typeof window !== 'undefined' && window.visualViewport && Number(window.visualViewport.scale)) || 1;
        const dprChanged = Math.abs(dprNow - previewState.calibratedDpr) > 0.008;
        const screenChanged = previewState.calibratedScreenW > 0 && swNow > 0
          && (swNow !== previewState.calibratedScreenW || shNow !== previewState.calibratedScreenH);
        const pinchChanged = Math.abs(vvScale - 1) > 0.02;
        previewState.zoomDrifted = Boolean(dprChanged || screenChanged || pinchChanged);
        updateDriftUI();
        return previewState.zoomDrifted;
      }

      function render() {
        if (!hasDom) return;
        const previewCanvas = document.getElementById('previewCanvas');
        if (!previewCanvas) return;

        const parentRect = previewCanvas.parentElement
          ? previewCanvas.parentElement.getBoundingClientRect()
          : { width: 640, height: 420 };
        const cw = Math.max(40, Math.floor(parentRect.width || 640));
        const ch = Math.max(40, Math.floor(parentRect.height || 420));
        const scale = pxPerMm();
        const { w: boardW, h: boardH } = orientedDims();
        const orientedScene = getOrientedScene();
        const engine = ensurePcbEngine();

        if (engine && orientedScene) {
          const activeLayer = pickActiveCopperLayer(orientedScene);
          if (engine.getScene() !== orientedScene) {
            engine.setScene(orientedScene, { fit: false });
          }
          engine.setActiveLayer(activeLayer);

          if (previewState.layer === 'physics') {
            engine.setViewOptions({ profile: 'standard' });
            engine.clearHighlights();
            const fKey = ['physics', previewState.boardName, boardW, boardH, previewState.rotation, previewState.viewSide, activeLayer].join('|');
            if (fieldOverlayCache.key !== fKey) {
              fieldOverlayCache = { key: fKey, spec: synthesizeFieldOverlay(orientedScene, activeLayer, 'physics') };
            }
            engine.setHeatmapOverlay(fieldOverlayCache.spec);
          } else if (previewState.layer === 'return') {
            const gndNet = detectGndNetName(orientedScene);
            engine.setViewOptions({
              profile: 'gnd_field',
              focusNet: gndNet,
              showReferenceTraces: true,
              showComponentOutlines: true,
            });
            const fKey = ['return', previewState.boardName, boardW, boardH, previewState.rotation, previewState.viewSide, activeLayer].join('|');
            if (fieldOverlayCache.key !== fKey) {
              fieldOverlayCache = { key: fKey, spec: synthesizeFieldOverlay(orientedScene, activeLayer, 'return') };
            }
            engine.setHeatmapOverlay(fieldOverlayCache.spec);
          } else {
            engine.setViewOptions({ profile: 'standard' });
            engine.setHeatmapOverlay(null);
            engine.clearHighlights();
          }

          engine.viewport.width = cw;
          engine.viewport.height = ch;
          engine.cam.isFitted = false;
          engine.cam.scale = scale;
          engine.cam.offsetX = previewState.offsetX;
          engine.cam.offsetY = previewState.offsetY;

          engine.render(previewCanvas, {
            width: cw,
            height: ch,
            theme: {
              bg: getCssVar('--pcb-bg', 'rgb(20, 20, 20)'),
              grid: getCssVar('--pcb-grid', 'rgba(255, 255, 255, 0.08)'),
            },
          });
        } else {
          syncCanvasSize(previewCanvas);
          const ctx = previewCanvas.getContext('2d');
          drawVectorFallbackScene(ctx, cw, ch, orientedScene, scale);
        }

        const ctx = previewCanvas.getContext('2d');
        if (ctx) {
          const rx = previewCanvas.width / Math.max(1, cw);
          const ry = previewCanvas.height / Math.max(1, ch);
          ctx.save();
          ctx.setTransform(rx, 0, 0, ry, 0, 0);

          if (previewState.layer === 'panel') {
            drawPanelOpeningOverlay(ctx, scale, orientedScene);
          }
          drawPhysicalReferenceOverlay(ctx, scale);

          const bx0 = previewState.offsetX;
          const by0 = previewState.offsetY;
          const bwPx = boardW * scale;
          const bhPx = boardH * scale;
          const dimText = formatPhysicalLength(boardW) + ' × ' + formatPhysicalLength(boardH);
          ctx.font = '11px Consolas, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          const dimCx = bx0 + Math.min(bwPx * 0.5, Math.max(24, (cw - bx0) * 0.5));
          const dimCy = by0 >= 18 ? (by0 - 10) : (by0 + Math.min(13, bhPx * 0.16));
          const dimTw = ctx.measureText(dimText).width;
          ctx.fillStyle = 'rgba(20, 24, 30, 0.84)';
          ctx.fillRect(dimCx - dimTw * 0.5 - 5, dimCy - 8, dimTw + 10, 16);
          ctx.strokeStyle = 'rgba(134, 214, 168, 0.45)';
          ctx.lineWidth = 1;
          ctx.strokeRect(dimCx - dimTw * 0.5 - 5, dimCy - 8, dimTw + 10, 16);
          ctx.fillStyle = 'rgba(242, 246, 252, 0.96)';
          ctx.fillText(dimText, dimCx, dimCy);
          ctx.restore();
        }

        drawRulers();

        const bwPx = boardW * scale;
        const bhPx = boardH * scale;
        const ovLeftMm = Math.max(0, -previewState.offsetX / scale);
        const ovTopMm = Math.max(0, -previewState.offsetY / scale);
        const ovRightMm = Math.max(0, (previewState.offsetX + bwPx - cw) / scale);
        const ovBottomMm = Math.max(0, (previewState.offsetY + bhPx - ch) / scale);

        updateOverflowBadge('ovLeft', 'ovLeftVal', ovLeftMm);
        updateOverflowBadge('ovTop', 'ovTopVal', ovTopMm);
        updateOverflowBadge('ovRight', 'ovRightVal', ovRightMm);
        updateOverflowBadge('ovBottom', 'ovBottomVal', ovBottomMm);

        const dimText = formatPhysicalLength(boardW) + ' × ' + formatPhysicalLength(boardH);
        const titleEl = document.getElementById('boardTitleLabel');
        const badgeEl = document.getElementById('boardDimBadge');
        const ppiEl = document.getElementById('ppiReadout');
        const vpEl = document.getElementById('statusViewportSize');
        const ovSumEl = document.getElementById('statusOverflowSummary');
        const orientEl = document.getElementById('statusOrientationInfo');
        const cornerEl = document.getElementById('rulerCorner');

        if (titleEl) titleEl.textContent = previewState.boardName;
        if (badgeEl) badgeEl.textContent = dimText;
        if (ppiEl) ppiEl.textContent = previewState.ppi.toFixed(1) + ' PPI / ' + scale.toFixed(2) + ' px/mm';
        if (vpEl) {
          vpEl.textContent = '视窗 ' + formatPhysicalLength(cw / scale) + ' × ' + formatPhysicalLength(ch / scale);
        }
        if (orientEl) {
          orientEl.textContent = previewState.rotation + '° · ' + (previewState.viewSide === 'bottom' ? '底视镜像' : '顶视');
        }
        if (cornerEl) {
          const maxVisMm = Math.max((cw - previewState.offsetX) / scale, (ch - previewState.offsetY) / scale);
          cornerEl.textContent = maxVisMm > 100 ? 'mm/cm' : 'mm';
        }

        const overflows = [];
        if (ovRightMm > 0.05) overflows.push('右 ' + formatPhysicalLength(ovRightMm));
        if (ovBottomMm > 0.05) overflows.push('下 ' + formatPhysicalLength(ovBottomMm));
        if (ovLeftMm > 0.05) overflows.push('左 ' + formatPhysicalLength(ovLeftMm));
        if (ovTopMm > 0.05) overflows.push('上 ' + formatPhysicalLength(ovTopMm));
        if (ovSumEl) ovSumEl.textContent = overflows.length ? overflows.join(' / ') : '无';
        updateDriftUI();
      }

      function renderRulerTicksSvg(widthPx, ppi) {
        const s = ppi / MM_PER_INCH;
        let lines = '';
        for (let mm = 0; mm <= 50; mm += 1) {
          const x = (mm * s).toFixed(2);
          const is10 = mm % 10 === 0;
          const is5 = !is10 && mm % 5 === 0;
          const h = is10 ? 12 : (is5 ? 8 : 4);
          lines += '<line x1="' + x + '" y1="0" x2="' + x + '" y2="' + h + '" stroke="currentColor" stroke-width="' + (is10 ? '1.3' : '0.9') + '"/>';
          if (is10 && mm > 0 && mm < 50) {
            lines += '<text x="' + x + '" y="23" font-size="11" font-family="Consolas, monospace" text-anchor="middle" fill="currentColor">' + mm + '</text>';
          }
        }
        return '<svg class="sp-cal-ruler-svg" width="' + Math.max(10, Math.round(widthPx)) + '" height="26">' + lines + '</svg>';
      }

      function updateCalibrationView() {
        if (!hasDom) return;
        const calBody = document.getElementById('calModalBody');
        const calStage = document.getElementById('calStage');
        const box = document.getElementById('bankCardBox');
        if (!calBody || !calStage || !box) return;

        const bodyRect = calBody.getBoundingClientRect();
        const stageRect = calStage.getBoundingClientRect();
        const winW = (typeof window !== 'undefined' && window.innerWidth) || 1024;
        const winH = (typeof window !== 'undefined' && window.innerHeight) || 768;

        const innerW = bodyRect.width > 40 ? (bodyRect.width - 24) : Math.min(656, Math.floor(winW * 0.95) - 24);
        const stageW = stageRect.width > 40 ? stageRect.width : innerW;
        const stageH = stageRect.height > 40 ? stageRect.height : Math.max(220, Math.min(410, Math.floor(winH * 0.53)));

        const autoKey = selectAutoCalibrationRef(innerW, stageW, stageH, previewState.modalPpi);
        const effKey = previewState.calMode === 'auto'
          ? autoKey
          : (CAL_REFS[previewState.calMode] ? previewState.calMode : autoKey);
        previewState.effectiveCalRef = effKey;
        const ref = CAL_REFS[effKey];

        const scale = previewState.modalPpi / MM_PER_INCH;
        const wPx = ref.wMm * scale;
        const hPx = ref.hMm * scale;

        box.classList.remove('is-card', 'is-coin', 'is-ruler');
        const topGraphic = document.getElementById('calRefGraphicTop');
        const dimLabel = document.getElementById('calRefDimText');
        const pxLabel = document.getElementById('calCardPxLabel');

        if (ref.shape === 'card_h' || ref.shape === 'card_v') {
          box.classList.add('is-card');
          box.style.borderRadius = (ISO_CARD_R_MM * scale).toFixed(1) + 'px';
          if (topGraphic) {
            topGraphic.className = 'sp-bank-chip';
            topGraphic.innerHTML = '';
            topGraphic.style.display = 'block';
            topGraphic.style.width = Math.max(16, 11.5 * scale).toFixed(1) + 'px';
            topGraphic.style.height = Math.max(12, 8.8 * scale).toFixed(1) + 'px';
          }
        } else if (ref.shape === 'coin') {
          box.classList.add('is-coin');
          box.style.borderRadius = '50%';
          if (topGraphic) {
            topGraphic.className = '';
            topGraphic.innerHTML = '';
            topGraphic.style.display = 'none';
          }
        } else {
          box.classList.add('is-ruler');
          box.style.borderRadius = '2px';
          if (topGraphic) {
            topGraphic.className = '';
            topGraphic.style.display = 'block';
            topGraphic.style.width = '100%';
            topGraphic.style.height = '26px';
            topGraphic.innerHTML = renderRulerTicksSvg(wPx, previewState.modalPpi);
          }
        }

        box.style.width = wPx.toFixed(1) + 'px';
        box.style.height = hPx.toFixed(1) + 'px';

        if (dimLabel) {
          dimLabel.textContent = ref.badgeText;
        }
        if (pxLabel) {
          pxLabel.textContent = ref.shape === 'coin'
            ? Math.round(wPx) + ' px'
            : Math.round(wPx) + ' × ' + Math.round(hPx) + ' px';
          pxLabel.style.display = (ref.shape === 'ruler' && hPx < 54) ? 'none' : 'block';
        }

        const autoBadge = document.getElementById('calAutoAdaptBadge');
        if (autoBadge) {
          autoBadge.textContent = previewState.calMode === 'auto'
            ? '自动适配：' + ref.label
            : '手动参照：' + ref.label;
        }
        const specLine = document.getElementById('calRefSpecText');
        if (specLine) {
          specLine.textContent = ref.specText;
        }
        const ppiLabel = document.getElementById('calModalPpiLabel');
        if (ppiLabel) {
          ppiLabel.textContent = previewState.modalPpi.toFixed(1) + ' PPI';
        }
        const slider = document.getElementById('calModalSlider');
        if (slider && document.activeElement !== slider) {
          slider.value = String(previewState.modalPpi);
        }
        const footDpr = document.getElementById('calFootDprInfo');
        if (footDpr) {
          footDpr.textContent = 'DPR ' + getEffectiveDpr().toFixed(2) + ' · ' + (previewState.modalPpi / MM_PER_INCH).toFixed(2) + ' px/mm';
        }

        document.querySelectorAll('#calModal [data-cal-mode]').forEach((btn) => {
          btn.classList.toggle('active', btn.getAttribute('data-cal-mode') === previewState.calMode);
        });
      }

      function syncFromLiveBoard(resetPan) {
        const liveScene = resolveLiveScene();
        if (liveScene) {
          const bbox = getSceneBbox(liveScene, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);
          const w = Number((bbox[2] - bbox[0]).toFixed(3));
          const h = Number((bbox[3] - bbox[1]).toFixed(3));
          previewState.hasLiveBoard = true;
          previewState.isCustomDims = false;
          previewState.preset = 'current';
          previewState.boardName = resolveLiveBoardName(liveScene);
          previewState.rawW = w;
          previewState.rawH = h;
          previewState.rawBbox = bbox;
          previewState.rawScene = liveScene;
          previewState.rawCutouts = extractPanelCutoutsFromScene(liveScene);
        } else {
          previewState.hasLiveBoard = false;
          if (!previewState.isCustomDims) {
            previewState.preset = 'current';
            previewState.boardName = '未加载板卡';
            previewState.rawW = DEFAULT_EMPTY_W_MM;
            previewState.rawH = DEFAULT_EMPTY_H_MM;
            previewState.rawBbox = [0, 0, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM];
            previewState.rawScene = buildBlankVectorFrameScene('未加载板卡', DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);
            previewState.rawCutouts = [];
          }
        }
        if (resetPan) {
          previewState.offsetX = 18;
          previewState.offsetY = 18;
        }
        sceneTransformCache.rawScene = null;
        fieldOverlayCache.key = '';
        if (hasDom) {
          syncInputsFromDims();
          updateDriftUI();
          render();
        }
      }

      function setBoardPreset(key) {
        if (key === 'current' || !key) {
          previewState.isCustomDims = false;
          syncFromLiveBoard(true);
          if (!previewState.hasLiveBoard && typeof state !== 'undefined' && state && state.boardToken && typeof ensureBoardScene === 'function') {
            ensureBoardScene(state.boardToken);
          }
        }
      }

      function applyCustomDimensionsMm(wMm, hMm, nextUnit) {
        const clampedW = Math.max(MIN_BOARD_MM, Math.min(MAX_BOARD_MM, Number(wMm) || previewState.rawW));
        const clampedH = Math.max(MIN_BOARD_MM, Math.min(MAX_BOARD_MM, Number(hMm) || previewState.rawH));
        if (nextUnit) {
          previewState.unit = normalizeUnitToken(nextUnit, previewState.unit);
        }
        previewState.isCustomDims = true;
        previewState.preset = 'custom';
        previewState.boardName = '自定义尺寸';
        previewState.rawW = Number(clampedW.toFixed(3));
        previewState.rawH = Number(clampedH.toFixed(3));
        previewState.rawBbox = [0, 0, previewState.rawW, previewState.rawH];
        previewState.rawScene = buildBlankVectorFrameScene('自定义尺寸', previewState.rawW, previewState.rawH);
        previewState.rawCutouts = [];
        sceneTransformCache.rawScene = null;
        fieldOverlayCache.key = '';

        if (hasDom) {
          syncInputsFromDims();
          updateDriftUI();
          render();
        }
      }

      function handleDimInputCommit(which) {
        if (!hasDom) return;
        const wEl = document.getElementById('inputWidthMm');
        const hEl = document.getElementById('inputHeightMm');
        if (!wEl || !hEl) return;
        const rawText = which === 'h' ? hEl.value : wEl.value;
        const parsed = parseDimensionInput(rawText, previewState.unit);
        if (!parsed) {
          syncInputsFromDims();
          return;
        }
        if (parsed.kind === 'pair') {
          applyCustomDimensionsMm(parsed.wMm, parsed.hMm, parsed.explicitUnit ? parsed.unit : previewState.unit);
          return;
        }
        const nextUnit = parsed.explicitUnit ? parsed.unit : previewState.unit;
        if (which === 'w') {
          const otherParsed = parseDimensionInput(hEl.value, nextUnit);
          const nextH = (otherParsed && otherParsed.kind === 'single') ? otherParsed.mm : previewState.rawH;
          applyCustomDimensionsMm(parsed.mm, nextH, nextUnit);
        } else {
          const otherParsed = parseDimensionInput(wEl.value, nextUnit);
          const nextW = (otherParsed && otherParsed.kind === 'single') ? otherParsed.mm : previewState.rawW;
          applyCustomDimensionsMm(nextW, parsed.mm, nextUnit);
        }
      }

      function bindDprWatcher() {
        if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
        if (dprMql && dprMqlHandler) {
          try { dprMql.removeEventListener('change', dprMqlHandler); } catch (_e) {}
        }
        const dpr = curDpr();
        dprMql = window.matchMedia('(resolution: ' + dpr + 'dppx)');
        dprMqlHandler = () => {
          checkZoomAndDprDrift();
          bindDprWatcher();
          render();
        };
        try { dprMql.addEventListener('change', dprMqlHandler); } catch (_e) {}
      }

      function bindHostBus() {
        if (previewState.busBound) return;
        if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
          previewState.busBound = true;
          Bus.on('pcb-scene-ready', () => {
            if (!previewState.isCustomDims) {
              syncFromLiveBoard(false);
            }
          });
          Bus.on('context', () => {
            if (!previewState.isCustomDims) {
              syncFromLiveBoard(false);
            }
          });
          Bus.on('theme', () => {
            const bd = hasDom && document.getElementById('scalePreviewBackdrop');
            if (bd && bd.classList.contains('open')) render();
          });
        }
      }

      function openScalePreview(opts) {
        mount();
        if (!hasDom) return;
        if (opts && opts.widthMm && opts.heightMm) {
          applyCustomDimensionsMm(opts.widthMm, opts.heightMm, opts.unit || previewState.unit);
        } else if (!previewState.isCustomDims || resolveLiveScene()) {
          syncFromLiveBoard(true);
          if (!previewState.hasLiveBoard && typeof state !== 'undefined' && state && state.boardToken && typeof ensureBoardScene === 'function') {
            ensureBoardScene(state.boardToken);
          }
        }
        checkZoomAndDprDrift();
        const backdrop = document.getElementById('scalePreviewBackdrop');
        if (backdrop) {
          backdrop.classList.add('open');
        }
        render();
        if (typeof requestAnimationFrame === 'function') {
          requestAnimationFrame(() => render());
        }
      }

      function closeScalePreview() {
        if (!hasDom) return;
        const calModal = document.getElementById('calModal');
        if (calModal) calModal.classList.remove('open');
        const backdrop = document.getElementById('scalePreviewBackdrop');
        if (backdrop) backdrop.classList.remove('open');
      }

      function openCalibrationModal() {
        mount();
        if (!hasDom) return;
        previewState.modalPpi = previewState.ppi;
        const calModal = document.getElementById('calModal');
        if (!calModal) return;
        calModal.classList.add('open');
        updateCalibrationView();
        if (typeof requestAnimationFrame === 'function') {
          requestAnimationFrame(() => updateCalibrationView());
        }
      }

      function closeCalibrationModal() {
        if (!hasDom) return;
        const calModal = document.getElementById('calModal');
        if (calModal) calModal.classList.remove('open');
      }

      function applyCalibration(nextPpi) {
        const val = Math.max(MIN_PPI, Math.min(MAX_PPI, Number(nextPpi != null ? nextPpi : previewState.modalPpi) || DEFAULT_PPI));
        previewState.ppi = Number(val.toFixed(2));
        previewState.modalPpi = previewState.ppi;
        previewState.isCalibrated = true;
        previewState.calibratedDpr = getEffectiveDpr();
        previewState.calibratedScreenW = curScreenW();
        previewState.calibratedScreenH = curScreenH();
        previewState.zoomDrifted = false;

        try {
          if (typeof localStorage !== 'undefined') {
            localStorage.setItem(CAL_STORAGE_KEY, String(previewState.ppi));
            localStorage.setItem(CAL_META_STORAGE_KEY, JSON.stringify({
              ppi: previewState.ppi,
              dpr: previewState.calibratedDpr,
              screenW: previewState.calibratedScreenW,
              screenH: previewState.calibratedScreenH,
              ts: Date.now(),
            }));
          }
        } catch (_e) {}

        if (hasDom) {
          const ppiSlider = document.getElementById('ppiSlider');
          if (ppiSlider) ppiSlider.value = String(previewState.ppi);
          closeCalibrationModal();
          updateDriftUI();
          render();
        }
      }

      function resetCalibration() {
        previewState.ppi = DEFAULT_PPI;
        previewState.modalPpi = DEFAULT_PPI;
        previewState.isCalibrated = false;
        previewState.zoomDrifted = false;
        try {
          if (typeof localStorage !== 'undefined') {
            localStorage.removeItem(CAL_STORAGE_KEY);
            localStorage.removeItem(CAL_META_STORAGE_KEY);
          }
        } catch (_e) {}
        if (hasDom) {
          const ppiSlider = document.getElementById('ppiSlider');
          if (ppiSlider) ppiSlider.value = String(DEFAULT_PPI);
          updateCalibrationView();
          updateDriftUI();
          render();
        }
      }

      function bindOpenTrigger() {
        if (!hasDom) return;
        const openBtn = document.getElementById('btnOpenScalePreview');
        if (openBtn && !openBtn.dataset.eprjScaleBound) {
          openBtn.dataset.eprjScaleBound = '1';
          openBtn.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            openScalePreview();
          }, true);
        }
      }

      function mount() {
        if (!hasDom) return api;
        bindHostBus();
        bindOpenTrigger();

        if (previewState.mounted && document.getElementById('scalePreviewBackdrop') && document.getElementById('btnPresetCurrent')) {
          return api;
        }

        let styleEl = document.getElementById('eprj-scale-preview-styles');
        if (!styleEl) {
          styleEl = document.createElement('style');
          styleEl.id = 'eprj-scale-preview-styles';
          styleEl.textContent = MODULE_CSS;
          document.head.appendChild(styleEl);
        }

        const freshBackdrop = document.createElement('div');
        freshBackdrop.id = 'scalePreviewBackdrop';
        freshBackdrop.className = 'jlc-rules-backdrop';
        freshBackdrop.setAttribute('role', 'dialog');
        freshBackdrop.setAttribute('aria-modal', 'true');
        freshBackdrop.setAttribute('aria-label', '真实尺寸预览');
        freshBackdrop.innerHTML = buildScalePreviewHtml();

        const oldBackdrop = document.getElementById('scalePreviewBackdrop');
        const wasOpen = Boolean(oldBackdrop && oldBackdrop.classList.contains('open'));
        if (oldBackdrop) oldBackdrop.remove();
        document.body.appendChild(freshBackdrop);
        if (wasOpen) freshBackdrop.classList.add('open');

        const freshCalModal = document.createElement('div');
        freshCalModal.id = 'calModal';
        freshCalModal.className = 'jlc-rules-backdrop';
        freshCalModal.setAttribute('role', 'dialog');
        freshCalModal.setAttribute('aria-modal', 'true');
        freshCalModal.setAttribute('aria-labelledby', 'calModalTitle');
        freshCalModal.innerHTML = buildCalModalHtml();

        const oldCal = document.getElementById('calModal');
        const calWasOpen = Boolean(oldCal && oldCal.classList.contains('open'));
        if (oldCal) oldCal.remove();
        document.body.appendChild(freshCalModal);
        if (calWasOpen) freshCalModal.classList.add('open');

        document.getElementById('btnCloseScalePreview').addEventListener('click', closeScalePreview);
        freshBackdrop.addEventListener('click', (ev) => {
          if (ev.target === freshBackdrop) closeScalePreview();
        });
        document.getElementById('btnResetOrigin').addEventListener('click', () => {
          previewState.offsetX = 18;
          previewState.offsetY = 18;
          render();
        });

        document.getElementById('btnPresetCurrent').addEventListener('click', () => {
          setBoardPreset('current');
        });

        const wInput = document.getElementById('inputWidthMm');
        const hInput = document.getElementById('inputHeightMm');
        const unitSelect = document.getElementById('spUnitSelect');

        wInput.addEventListener('change', () => handleDimInputCommit('w'));
        hInput.addEventListener('change', () => handleDimInputCommit('h'));
        wInput.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            handleDimInputCommit('w');
            wInput.blur();
          }
        });
        hInput.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            handleDimInputCommit('h');
            hInput.blur();
          }
        });
        const onPairPaste = (ev) => {
          const pasted = ev.clipboardData && ev.clipboardData.getData('text');
          const parsed = parseDimensionInput(pasted, previewState.unit);
          if (parsed && parsed.kind === 'pair') {
            ev.preventDefault();
            applyCustomDimensionsMm(parsed.wMm, parsed.hMm, parsed.explicitUnit ? parsed.unit : previewState.unit);
          }
        };
        wInput.addEventListener('paste', onPairPaste);
        hInput.addEventListener('paste', onPairPaste);

        unitSelect.addEventListener('change', () => {
          previewState.unit = normalizeUnitToken(unitSelect.value, 'mm');
          syncInputsFromDims();
        });

        const refSelect = document.getElementById('spRefOverlaySelect');
        refSelect.addEventListener('change', () => {
          previewState.refOverlay = refSelect.value || 'none';
          render();
        });

        freshBackdrop.querySelectorAll('[data-rot]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.rotation = Number(btn.getAttribute('data-rot')) === 90 ? 90 : 0;
            freshBackdrop.querySelectorAll('[data-rot]').forEach((b) => b.classList.toggle('active', b === btn));
            render();
          });
        });

        freshBackdrop.querySelectorAll('[data-side]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.viewSide = btn.getAttribute('data-side') === 'bottom' ? 'bottom' : 'top';
            freshBackdrop.querySelectorAll('[data-side]').forEach((b) => b.classList.toggle('active', b === btn));
            render();
          });
        });

        freshBackdrop.querySelectorAll('[data-layer]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.layer = btn.getAttribute('data-layer') || 'base';
            freshBackdrop.querySelectorAll('[data-layer]').forEach((b) => b.classList.toggle('active', b === btn));
            render();
          });
        });

        const ppiSlider = document.getElementById('ppiSlider');
        ppiSlider.value = String(previewState.ppi);
        ppiSlider.addEventListener('input', () => {
          previewState.ppi = Number(ppiSlider.value) || DEFAULT_PPI;
          render();
        });

        document.getElementById('btnOpenCal').addEventListener('click', openCalibrationModal);
        document.getElementById('btnDriftRecal').addEventListener('click', openCalibrationModal);
        document.getElementById('btnResetPpi').addEventListener('click', resetCalibration);

        const canvasWrap = document.getElementById('canvasWrap');
        const previewCanvas = document.getElementById('previewCanvas');

        canvasWrap.addEventListener('pointerdown', (ev) => {
          if (ev.button !== 0 && ev.button !== 1 && ev.pointerType === 'mouse') return;
          previewState.dragging = true;
          previewState.dragStartX = ev.clientX;
          previewState.dragStartY = ev.clientY;
          previewState.originStartX = previewState.offsetX;
          previewState.originStartY = previewState.offsetY;
          canvasWrap.classList.add('is-dragging');
          if (pcbEngine) pcbEngine._interacting = true;
          try { canvasWrap.setPointerCapture(ev.pointerId); } catch (_e) {}
        });

        canvasWrap.addEventListener('pointermove', (ev) => {
          const rect = previewCanvas.getBoundingClientRect();
          const [wx, wy] = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
          const coordEl = document.getElementById('statusCursorCoord');
          if (coordEl) {
            coordEl.textContent = 'X ' + formatPhysicalLength(wx) + '  Y ' + formatPhysicalLength(wy);
          }
          if (!previewState.dragging) return;
          previewState.offsetX = previewState.originStartX + (ev.clientX - previewState.dragStartX);
          previewState.offsetY = previewState.originStartY + (ev.clientY - previewState.dragStartY);
          render();
        });

        const stopPan = (ev) => {
          if (!previewState.dragging) return;
          previewState.dragging = false;
          canvasWrap.classList.remove('is-dragging');
          if (pcbEngine) pcbEngine._interacting = false;
          try { canvasWrap.releasePointerCapture(ev.pointerId); } catch (_e) {}
          render();
        };
        canvasWrap.addEventListener('pointerup', stopPan);
        canvasWrap.addEventListener('pointercancel', stopPan);
        canvasWrap.addEventListener('dblclick', () => {
          previewState.offsetX = 18;
          previewState.offsetY = 18;
          render();
        });

        document.getElementById('btnCloseCal').addEventListener('click', closeCalibrationModal);
        document.getElementById('btnCancelCal').addEventListener('click', closeCalibrationModal);
        freshCalModal.addEventListener('click', (ev) => {
          if (ev.target === freshCalModal) closeCalibrationModal();
        });

        freshCalModal.querySelectorAll('[data-cal-mode]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.calMode = btn.getAttribute('data-cal-mode') || 'auto';
            updateCalibrationView();
          });
        });

        const calModalSlider = document.getElementById('calModalSlider');
        calModalSlider.addEventListener('input', () => {
          previewState.modalPpi = Math.max(MIN_PPI, Math.min(MAX_PPI, Number(calModalSlider.value) || DEFAULT_PPI));
          updateCalibrationView();
        });

        document.getElementById('btnResetCalModal').addEventListener('click', () => {
          previewState.modalPpi = DEFAULT_PPI;
          calModalSlider.value = String(DEFAULT_PPI);
          updateCalibrationView();
        });

        document.getElementById('btnApplyCal').addEventListener('click', () => {
          applyCalibration(previewState.modalPpi);
        });

        const bankCardBox = document.getElementById('bankCardBox');
        const calStage = document.getElementById('calStage');

        bankCardBox.addEventListener('pointerdown', (ev) => {
          const handle = ev.target && ev.target.closest ? ev.target.closest('[data-cal-drag]') : null;
          const boxRect = bankCardBox.getBoundingClientRect();
          let axis = handle ? handle.getAttribute('data-cal-drag') : null;
          if (!axis) {
            const nearRight = Math.abs(ev.clientX - boxRect.right) <= 16;
            const nearBottom = Math.abs(ev.clientY - boxRect.bottom) <= 16;
            if (nearRight && nearBottom) axis = 'corner';
            else if (nearRight) axis = 'right';
            else if (nearBottom) axis = 'bottom';
            else return;
          }
          ev.preventDefault();
          ev.stopPropagation();
          const stageRect = calStage.getBoundingClientRect();
          previewState.calEdgeDrag = {
            pointerId: ev.pointerId,
            axis,
            refKey: previewState.effectiveCalRef,
            centerX: stageRect.left + stageRect.width * 0.5,
            centerY: stageRect.top + stageRect.height * 0.5,
            offsetRight: ev.clientX - boxRect.right,
            offsetBottom: ev.clientY - boxRect.bottom,
          };
          try { bankCardBox.setPointerCapture(ev.pointerId); } catch (_e) {}
        });

        bankCardBox.addEventListener('pointermove', (ev) => {
          const drag = previewState.calEdgeDrag;
          if (!drag) return;
          ev.preventDefault();
          const ref = CAL_REFS[drag.refKey] || CAL_REFS.card_h;
          let nextPpi = previewState.modalPpi;
          if (drag.axis === 'right') {
            const halfW = Math.max(20, (ev.clientX - drag.offsetRight) - drag.centerX);
            nextPpi = ((halfW * 2) / ref.wMm) * MM_PER_INCH;
          } else if (drag.axis === 'bottom') {
            const halfH = Math.max(20, (ev.clientY - drag.offsetBottom) - drag.centerY);
            nextPpi = ((halfH * 2) / ref.hMm) * MM_PER_INCH;
          } else {
            const halfW = Math.max(20, (ev.clientX - drag.offsetRight) - drag.centerX);
            const halfH = Math.max(20, (ev.clientY - drag.offsetBottom) - drag.centerY);
            const ppiX = ((halfW * 2) / ref.wMm) * MM_PER_INCH;
            const ppiY = ((halfH * 2) / ref.hMm) * MM_PER_INCH;
            nextPpi = (ppiX + ppiY) * 0.5;
          }
          previewState.modalPpi = Math.max(MIN_PPI, Math.min(MAX_PPI, Number(nextPpi.toFixed(1))));
          updateCalibrationView();
        });

        const stopCalEdgeDrag = (ev) => {
          if (!previewState.calEdgeDrag) return;
          try { bankCardBox.releasePointerCapture(ev.pointerId); } catch (_e) {}
          previewState.calEdgeDrag = null;
          updateCalibrationView();
        };
        bankCardBox.addEventListener('pointerup', stopCalEdgeDrag);
        bankCardBox.addEventListener('pointercancel', stopCalEdgeDrag);

        window.addEventListener('keydown', (ev) => {
          if (ev.key === 'Escape') {
            if (freshCalModal.classList.contains('open')) {
              ev.preventDefault();
              ev.stopPropagation();
              closeCalibrationModal();
              return;
            }
            if (freshBackdrop.classList.contains('open')) {
              ev.preventDefault();
              ev.stopPropagation();
              closeScalePreview();
            }
          }
        }, true);

        if (typeof ResizeObserver !== 'undefined') {
          if (viewportRo) viewportRo.disconnect();
          viewportRo = new ResizeObserver(() => {
            if (freshBackdrop.classList.contains('open')) render();
          });
          viewportRo.observe(canvasWrap);

          if (calBodyRo) calBodyRo.disconnect();
          calBodyRo = new ResizeObserver(() => {
            if (freshCalModal.classList.contains('open')) updateCalibrationView();
          });
          calBodyRo.observe(document.getElementById('calModalBody'));
          calBodyRo.observe(calStage);
        }

        window.addEventListener('resize', () => {
          checkZoomAndDprDrift();
          if (freshBackdrop.classList.contains('open')) render();
          if (freshCalModal.classList.contains('open')) updateCalibrationView();
        });
        if (typeof window !== 'undefined' && window.visualViewport) {
          window.visualViewport.addEventListener('resize', () => {
            checkZoomAndDprDrift();
            if (freshBackdrop.classList.contains('open')) render();
            if (freshCalModal.classList.contains('open')) updateCalibrationView();
          });
        }
        bindDprWatcher();

        previewState.mounted = true;
        syncFromLiveBoard(true);
        checkZoomAndDprDrift();
        return api;
      }

      function runSelfTests() {
        const truncationCases = [
          [0, '0.0 mm'],
          [0.09, '0.0 mm'],
          [9.99, '9.9 mm'],
          [24.69, '24.6 mm'],
          [45.2, '45.2 mm'],
          [53.98, '53.9 mm'],
          [68.5, '68.5 mm'],
          [85.69, '85.6 mm'],
          [99.99, '99.9 mm'],
          [100.0, '100.0 mm'],
          [100.01, '10.0 cm'],
          [100.99, '10.0 cm'],
          [118.9, '11.8 cm'],
          [142.8, '14.2 cm'],
          [-165.49, '-16.5 cm'],
        ];
        const failures = [];
        let truncationPassed = 0;
        for (let i = 0; i < truncationCases.length; i += 1) {
          const [inp, expected] = truncationCases[i];
          const actual = formatPhysicalLength(inp);
          if (actual === expected) {
            truncationPassed += 1;
          } else {
            failures.push('formatPhysicalLength(' + inp + '): expected "' + expected + '", got "' + actual + '"');
          }
        }

        const parserChecks = [
          () => {
            const r = parseDimensionInput('2000', 'mil');
            return r && r.kind === 'single' && Math.abs(r.mm - 50.8) < 1e-6;
          },
          () => {
            const r = parseDimensionInput('2.05 in', 'mm');
            return r && r.kind === 'single' && Math.abs(r.mm - 52.07) < 1e-6 && r.unit === 'in';
          },
          () => {
            const r = parseDimensionInput('52.0 mm', 'mil');
            return r && r.kind === 'single' && Math.abs(r.mm - 52.0) < 1e-6 && r.unit === 'mm';
          },
          () => {
            const r = parseDimensionInput('52.4x20.3mm', 'mil');
            return r && r.kind === 'pair' && Math.abs(r.wMm - 52.4) < 1e-6 && Math.abs(r.hMm - 20.3) < 1e-6 && r.unit === 'mm';
          },
          () => {
            const r = parseDimensionInput('2050x800mil', 'mm');
            return r && r.kind === 'pair' && Math.abs(r.wMm - 52.07) < 1e-6 && Math.abs(r.hMm - 20.32) < 1e-6 && r.unit === 'mil';
          },
          () => {
            const r = parseDimensionInput('16.54 × 11.89 cm', 'mm');
            return r && r.kind === 'pair' && Math.abs(r.wMm - 165.4) < 1e-6 && Math.abs(r.hMm - 118.9) < 1e-6 && r.unit === 'cm';
          },
          () => selectAutoCalibrationRef(520, 520, 380, 96) === 'card_h',
          () => selectAutoCalibrationRef(352, 352, 374, 96) === 'card_v',
          () => selectAutoCalibrationRef(260, 260, 240, 96) === 'ruler50',
          () => selectAutoCalibrationRef(190, 190, 220, 96) === 'coin',
        ];

        let parserPassed = 0;
        for (let i = 0; i < parserChecks.length; i += 1) {
          if (parserChecks[i]()) {
            parserPassed += 1;
          } else {
            failures.push('parser/adaptive check ' + (i + 1) + ' failed');
          }
        }

        return {
          ok: failures.length === 0,
          truncationPassed,
          truncationTotal: truncationCases.length,
          parserPassed,
          parserTotal: parserChecks.length,
          failures,
        };
      }

      const api = {
        mount,
        init: mount,
        bind: mount,
        open: openScalePreview,
        close: closeScalePreview,
        openCalibration: openCalibrationModal,
        closeCalibration: closeCalibrationModal,
        applyCalibration,
        resetCalibration,
        setBoardPreset,
        setCustomDimensionsMm: applyCustomDimensionsMm,
        setUnit(u) {
          previewState.unit = normalizeUnitToken(u, 'mm');
          syncInputsFromDims();
        },
        setRotation(deg) {
          previewState.rotation = Number(deg) === 90 ? 90 : 0;
          if (hasDom) {
            document.querySelectorAll('#scalePreviewBackdrop [data-rot]').forEach((b) => {
              b.classList.toggle('active', Number(b.getAttribute('data-rot')) === previewState.rotation);
            });
            render();
          }
        },
        setViewSide(side) {
          previewState.viewSide = side === 'bottom' ? 'bottom' : 'top';
          if (hasDom) {
            document.querySelectorAll('#scalePreviewBackdrop [data-side]').forEach((b) => {
              b.classList.toggle('active', b.getAttribute('data-side') === previewState.viewSide);
            });
            render();
          }
        },
        setLayer(layer) {
          previewState.layer = layer || 'base';
          if (hasDom) {
            document.querySelectorAll('#scalePreviewBackdrop [data-layer]').forEach((b) => {
              b.classList.toggle('active', b.getAttribute('data-layer') === previewState.layer);
            });
            render();
          }
        },
        setReferenceOverlay(refKey) {
          previewState.refOverlay = refKey || 'none';
          if (hasDom) {
            const sel = document.getElementById('spRefOverlaySelect');
            if (sel) sel.value = previewState.refOverlay;
            render();
          }
        },
        simulateDprChange(mockDpr) {
          previewState.mockDprOverride = mockDpr;
          const drifted = checkZoomAndDprDrift();
          render();
          return drifted;
        },
        refresh() {
          if (!previewState.isCustomDims) {
            syncFromLiveBoard(false);
          } else {
            render();
          }
        },
        getState() {
          return Object.assign({}, previewState, {
            orientedW: orientedDims().w,
            orientedH: orientedDims().h,
            pxPerMm: pxPerMm(),
            hasPcbCanvasEngine: Boolean(ensurePcbEngine()),
          });
        },
        formatPhysicalLength,
        parseDimensionInput,
        convertToMm,
        convertFromMm,
        formatInUnit,
        selectAutoCalibrationRef,
        transformSceneForOrientation,
        extractPanelCutoutsFromScene,
        runSelfTests,
      };

      if (hasDom) {
        if (document.readyState === 'loading') {
          document.addEventListener('DOMContentLoaded', () => mount());
        } else {
          mount();
        }
      }

      return api;
    }

    const instance = createController();
    const scaleUtils = {
      formatPhysicalLength,
      parseDimensionInput,
      convertToMm,
      convertFromMm,
      formatInUnit,
      selectAutoCalibrationRef,
    };

    if (typeof window !== 'undefined') {
      window.AboutScalePreview = instance;
      window.__EPRJ_SCALE_PREVIEW__ = instance;
      window.EprjPhysScaleUtils = Object.assign({}, window.EprjPhysScaleUtils || {}, scaleUtils);
    }
    if (typeof globalThis !== 'undefined') {
      globalThis.AboutScalePreview = instance;
      globalThis.__EPRJ_SCALE_PREVIEW__ = instance;
      globalThis.EprjPhysScaleUtils = Object.assign({}, globalThis.EprjPhysScaleUtils || {}, scaleUtils);
    }

    return instance;
  })();
