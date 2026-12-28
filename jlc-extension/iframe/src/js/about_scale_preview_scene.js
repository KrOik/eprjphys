  // ===== About Workbench: 1:1 Scale Preview Scene Math, Units, Cutouts & Caching =====
  const AboutScalePreviewScene = (() => {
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
        label: '50 mm 标尺',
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

    let orientedSceneCache = new WeakMap();
    let orientedCutoutsCache = new WeakMap();

    function clearCache() {
      orientedSceneCache = new WeakMap();
      orientedCutoutsCache = new WeakMap();
    }

    function sampleHeatRamp(t) {
      const c = AboutGeometryUtils.clampNum(t, 0, 1) * (PHYSICS_HEAT_STOPS.length - 1);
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
      const orientKey = (rot90 ? '90' : '0') + '|' + (isBottom ? 'bottom' : 'top');

      let byKey = orientedSceneCache.get(rawScene);
      if (byKey && byKey.has(orientKey)) {
        return byKey.get(orientKey);
      }

      const [minX, minY, maxX, maxY] = getSceneBbox(rawScene, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);
      const W = Math.max(0.1, maxX - minX);
      const H = Math.max(0.1, maxY - minY);

      if (!rot90 && !isBottom && Math.abs(minX) < 1e-6 && Math.abs(minY) < 1e-6) {
        if (!byKey) {
          byKey = new Map();
          orientedSceneCache.set(rawScene, byKey);
        }
        byKey.set(orientKey, rawScene);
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

      const transformed = {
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

      if (!byKey) {
        byKey = new Map();
        orientedSceneCache.set(rawScene, byKey);
      }
      byKey.set(orientKey, transformed);
      return transformed;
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
        const gInst = /** @type {Pick<Window, 'AboutPanelDrawing'>} */ (globalThis).AboutPanelDrawing || globalThis.__EPRJ_PANEL_DRAWING__;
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
                  slotOutline: shape === 'slot' && c.drillSlot
                    ? c.drillSlot.outline.map(([x, y]) => [x + rMinX, y + rMinY])
                    : null,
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

      // 2. Interactive components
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

      // 3. Large mounting drills (>= 2.0 mm)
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
      const bbox = Array.isArray(rawBbox) && rawBbox.length === 4
        ? rawBbox.map(Number)
        : [0, 0, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM];
      const cacheKey = bbox.join(',') + '|' + (rot90 ? '90' : '0') + '|' + (isBottom ? 'bottom' : 'top');

      let byKey = orientedCutoutsCache.get(cutouts);
      if (byKey && byKey.has(cacheKey)) {
        return byKey.get(cacheKey);
      }

      const [minX, minY, maxX] = bbox;
      const W = Math.max(0.1, maxX - minX);
      function orientPoint(x, y) {
        const lx = isBottom ? W - (x - minX) : x - minX;
        const ly = y - minY;
        return rot90 ? [ly, W - lx] : [lx, ly];
      }

      const result = cutouts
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
          const [nx, ny] = orientPoint(cx, cy);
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
            slotOutline: c.slotOutline ? c.slotOutline.map(([x, y]) => orientPoint(x, y)) : null,
            isNotch,
          };
        });

      if (!byKey) {
        byKey = new Map();
        orientedCutoutsCache.set(cutouts, byKey);
      }
      if (byKey.size >= 8) byKey.clear();
      byKey.set(cacheKey, result);
      return result;
    }

    function buildBlankVectorFrameScene(label, wMm, hMm) {
      // Manual inputs are clamped on commit. Respect the other axis of a narrow live PCB.
      const w = Number(wMm) > 0 ? Number(wMm) : DEFAULT_EMPTY_W_MM;
      const h = Number(hMm) > 0 ? Number(hMm) : DEFAULT_EMPTY_H_MM;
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

    return {
      MM_PER_INCH,
      MM_PER_CM,
      MM_PER_MIL,
      DEFAULT_PPI,
      MIN_PPI,
      MAX_PPI,
      MIN_BOARD_MM,
      MAX_BOARD_MM,
      DEFAULT_EMPTY_W_MM,
      DEFAULT_EMPTY_H_MM,
      ISO_CARD_W_MM,
      ISO_CARD_H_MM,
      ISO_CARD_R_MM,
      RMB_COIN_D_MM,
      RULER_SPAN_MM,
      RULER_HEIGHT_MM,
      USBA_W_MM,
      USBA_H_MM,
      CAL_STORAGE_KEY,
      CAL_META_STORAGE_KEY,
      CAL_REFS,
      PHYSICS_HEAT_STOPS,
      sampleHeatRamp,
      formatPhysicalLength,
      normalizeUnitToken,
      convertToMm,
      convertFromMm,
      formatInUnit,
      parseDimensionInput,
      selectAutoCalibrationRef,
      classifyLayerRole,
      getSceneBbox,
      transformSceneForOrientation,
      resolvePanelDrawingRecognizer,
      extractPanelCutoutsFromScene,
      transformCutoutsForOrientation,
      buildBlankVectorFrameScene,
      detectGndNetName,
      synthesizeFieldOverlay,
      runSelfTests,
      clearCache,
    };
  })();
