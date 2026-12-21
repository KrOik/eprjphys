  // ===== Filter Calculator & Port ESD Protection Math Engine =====
  const FilterEsdCalc = (() => {
    const TWO_PI = 2 * Math.PI;
    const E24_MANTISSAS = [
      1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0,
      2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3,
      4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1,
    ];

    const TOPOLOGIES = {
      rc1_lp: { id: 'rc1_lp', label: '一阶 RC 低通', order: 1, fields: ['r1', 'c1'] },
      rc1_hp: { id: 'rc1_hp', label: '一阶 RC 高通', order: 1, fields: ['r1', 'c1'] },
      rc2: { id: 'rc2', label: '二级 RC 低通（耦合梯形）', order: 2, fields: ['r1', 'c1', 'r2', 'c2'] },
      rc3: { id: 'rc3', label: '三级 RC 低通（耦合梯形）', order: 3, fields: ['r1', 'c1', 'r2', 'c2', 'r3', 'c3'] },
      lc: { id: 'lc', label: '二阶 LC 低通', order: 2, fields: ['l', 'c1', 'rLoad', 'r1'] },
      pi_clc: { id: 'pi_clc', label: 'π 型 CLC 电源 EMI 滤波', order: 3, fields: ['c1', 'l', 'c2', 'rLoad', 'r1'] },
      pi_crc: { id: 'pi_crc', label: 'π 型 CRC 电源滤波', order: 2, fields: ['c1', 'r1', 'c2', 'rLoad'] },
      twin_t: { id: 'twin_t', label: '双 T 陷波滤波（Notch）', order: 2, fields: ['r1', 'c1'] },
      rl_lp: { id: 'rl_lp', label: '磁珠 / RL + 电容滤波', order: 2, fields: ['l', 'r1', 'c1', 'rLoad'] },
    };

    const CUSTOM_PRESET_TAGS = [
      '自定义',
      '陷波',
      '电源滤波',
      '模拟采样',
      'PWM 滤波',
      '数字输入',
      '高频去耦',
      '自定义输入',
    ];

    const FILTER_PRESETS = [
      {
        id: 'notch_50hz',
        name: '50 Hz 工频双 T 陷波',
        tag: '陷波',
        desc: '抑制 50 Hz 交流工频干扰（R=31.83kΩ, C=100nF，并联臂 R/2 与 2C）',
        topology: 'twin_t',
        params: { r1: 31831, c1: 100e-9 },
      },
      {
        id: 'notch_60hz',
        name: '60 Hz 工频双 T 陷波',
        tag: '陷波',
        desc: '抑制 60 Hz 交流工频干扰（R=26.53kΩ, C=100nF）',
        topology: 'twin_t',
        params: { r1: 26526, c1: 100e-9 },
      },
      {
        id: 'rectifier_100hz',
        name: '100 Hz 整流纹波二级 RC',
        tag: '纹波',
        desc: '全波整流 100 Hz 纹波深度衰减（两级耦合 RC）',
        topology: 'rc2',
        params: { r1: 1000, c1: 10e-6, r2: 1000, c2: 10e-6 },
      },
      {
        id: 'debounce_btn',
        name: '按键消抖 RC',
        tag: '数字输入',
        desc: '机械按键抖动抑制（R=10kΩ, C=1µF, τ=10ms）',
        topology: 'rc1_lp',
        params: { r1: 10000, c1: 1e-6 },
      },
      {
        id: 'adc_antialias',
        name: 'ADC 抗混叠 / 电荷桶 RC',
        tag: '模拟采样',
        desc: 'SAR ADC 前端抗混叠与采样保持电容（R=1kΩ, C=10nF, fc≈15.9kHz）',
        topology: 'rc1_lp',
        params: { r1: 1000, c1: 10e-9 },
      },
      {
        id: 'pwm_dac_rc2',
        name: 'PWM 转 DAC 二级 RC',
        tag: 'PWM 滤波',
        desc: '20 kHz–100 kHz PWM 平滑为直流模拟量（二级耦合 RC）',
        topology: 'rc2',
        params: { r1: 4700, c1: 100e-9, r2: 4700, c2: 100e-9 },
      },
      {
        id: 'pwm_dac_rc3',
        name: 'PWM 转 DAC 三级 RC',
        tag: 'PWM 滤波',
        desc: '低纹波高精度 PWM 转直流（三级耦合 RC，-60 dB/dec）',
        topology: 'rc3',
        params: { r1: 3300, c1: 47e-9, r2: 3300, c2: 47e-9, r3: 3300, c3: 47e-9 },
      },
      {
        id: 'buck_lc',
        name: '开关电源 500 kHz LC 滤波',
        tag: '电源滤波',
        desc: 'DC-DC Buck 输出纹波滤波（L=10µH, C=22µF, Rload=5Ω）',
        topology: 'lc',
        params: { l: 10e-6, c1: 22e-6, rLoad: 5, r1: 0.08 },
      },
      {
        id: 'emi_pi_clc',
        name: '电源 EMI π 型 CLC 滤波',
        tag: '电源 EMI',
        desc: '输入端传导噪声抑制（C1=10µF, L=4.7µH, C2=10µF, Rload=10Ω）',
        topology: 'pi_clc',
        params: { c1: 10e-6, l: 4.7e-6, c2: 10e-6, rLoad: 10, r1: 0.1, rSource: 0.5 },
      },
      {
        id: 'power_pi_crc',
        name: '低压小电流 π 型 CRC 滤波',
        tag: '模拟供电',
        desc: 'AVDD / 基准源低噪声滤波（C1=10µF, R=10Ω, C2=10µF）',
        topology: 'pi_crc',
        params: { c1: 10e-6, r1: 10, c2: 10e-6, rLoad: 100, rSource: 0.5 },
      },
      {
        id: 'ferrite_rc',
        name: '磁珠 + 电容高频去耦',
        tag: '高频去耦',
        desc: '模拟/数字电源隔离（磁珠等效 L=1µH + R=0.3Ω, C=1µF）',
        topology: 'rl_lp',
        params: { l: 1e-6, r1: 0.3, c1: 1e-6, rLoad: 20 },
      },
    ];

    // ---- Complex arithmetic helpers ----
    function cAdd(a, b) {
      return [a[0] + b[0], a[1] + b[1]];
    }
    function cMul(a, b) {
      return [a[0] * b[0] - a[1] * b[1], a[0] * b[1] + a[1] * b[0]];
    }
    function cDiv(a, b) {
      const d = b[0] * b[0] + b[1] * b[1];
      if (d <= 1e-300) return [0, 0];
      return [(a[0] * b[0] + a[1] * b[1]) / d, (a[1] * b[0] - a[0] * b[1]) / d];
    }
    function cAbs(a) {
      return Math.hypot(a[0], a[1]);
    }
    function cPhaseDeg(a) {
      return Math.atan2(a[1], a[0]) * (180 / Math.PI);
    }

    // ---- Formatting & E24 helpers ----
    function nearestE24(val) {
      if (!Number.isFinite(val) || val <= 0) return 0;
      const exp = Math.floor(Math.log10(val));
      const base = Math.pow(10, exp);
      const norm = val / base;
      let best = E24_MANTISSAS[0] * base;
      let bestErr = Math.abs(val - best) / val;
      for (let shift = -1; shift <= 1; shift += 1) {
        const scale = Math.pow(10, exp + shift);
        for (let i = 0; i < E24_MANTISSAS.length; i += 1) {
          const cand = E24_MANTISSAS[i] * scale;
          const err = Math.abs(val - cand) / val;
          if (err < bestErr) {
            bestErr = err;
            best = cand;
          }
        }
      }
      // Clean floating-point noise
      return Number(best.toPrecision(3));
    }

    function formatSI(val, unit, digits) {
      if (!Number.isFinite(val)) return '--';
      const d = digits != null ? digits : 2;
      const abs = Math.abs(val);
      if (abs === 0) return '0 ' + unit;
      const prefixes = [
        [1e9, 'G'],
        [1e6, 'M'],
        [1e3, 'k'],
        [1, ''],
        [1e-3, 'm'],
        [1e-6, 'µ'],
        [1e-9, 'n'],
        [1e-12, 'p'],
      ];
      for (let i = 0; i < prefixes.length; i += 1) {
        if (abs >= prefixes[i][0] * 0.9995) {
          const scaled = val / prefixes[i][0];
          const numStr = Math.abs(scaled) >= 100
            ? scaled.toFixed(Math.max(0, d - 1))
            : scaled.toFixed(d);
          return numStr.replace(/\.0+$/, '').replace(/(\.\d*[1-9])0+$/, '$1') + ' ' + prefixes[i][1] + unit;
        }
      }
      return val.toExponential(2) + ' ' + unit;
    }

    const TOPOLOGY_DEFAULTS = {
      rc1_lp: { r1: 1000, c1: 100e-9, rLoad: 0, rSource: 0 },
      rc1_hp: { r1: 1000, c1: 100e-9, rLoad: 0, rSource: 0 },
      rc2: { r1: 1000, c1: 100e-9, r2: 1000, c2: 100e-9, rLoad: 0, rSource: 0 },
      rc3: { r1: 1000, c1: 100e-9, r2: 1000, c2: 100e-9, r3: 1000, c3: 100e-9, rLoad: 0, rSource: 0 },
      lc: { l: 10e-6, c1: 22e-6, rLoad: 10, r1: 0.08, rSource: 0 },
      pi_clc: { c1: 10e-6, l: 4.7e-6, c2: 10e-6, rLoad: 10, r1: 0.1, rSource: 0.5 },
      pi_crc: { c1: 10e-6, r1: 10, c2: 10e-6, rLoad: 100, rSource: 0.5 },
      twin_t: { r1: 31831, c1: 100e-9, rLoad: 0, rSource: 0 },
      rl_lp: { l: 1e-6, r1: 0.3, c1: 1e-6, rLoad: 20, rSource: 0 },
    };

    function r1RoleOf(topo) {
      if (topo === 'lc' || topo === 'pi_clc') return 'inductor_dcr';
      if (topo === 'rl_lp') return 'ferrite_r';
      if (topo === 'pi_crc') return 'power_r';
      return 'signal_r';
    }

    function isPowerTopology(topo) {
      return topo === 'lc' || topo === 'pi_clc' || topo === 'pi_crc' || topo === 'rl_lp';
    }

    function sanitizeConfigForTopology(prevCfg, nextTopology) {
      const nextTopo = TOPOLOGIES[nextTopology] ? nextTopology : 'rc1_lp';
      const prevTopo = prevCfg && TOPOLOGIES[prevCfg.topology] ? prevCfg.topology : null;
      const base = Object.assign({}, prevCfg || {}, { topology: nextTopo });
      const defs = TOPOLOGY_DEFAULTS[nextTopo] || TOPOLOGY_DEFAULTS.rc1_lp;
      const prevFields = prevTopo ? (TOPOLOGIES[prevTopo].fields || []) : [];
      const nextFields = TOPOLOGIES[nextTopo].fields || [];

      // Reset r1 whenever its physical meaning changes (e.g. signal resistor vs inductor DCR vs ferrite R)
      const prevRole = prevTopo ? r1RoleOf(prevTopo) : null;
      const nextRole = r1RoleOf(nextTopo);
      const dcrTooLarge = nextRole === 'inductor_dcr' && Number(base.r1) > 100;
      const ferriteTooLarge = nextRole === 'ferrite_r' && Number(base.r1) > 100;
      if (prevRole !== nextRole || dcrTooLarge || ferriteTooLarge) {
        base.r1 = defs.r1;
      }

      // Reset domain-specific defaults when crossing signal <-> power filter domains
      const domainChanged = prevTopo != null && isPowerTopology(prevTopo) !== isPowerTopology(nextTopo);
      if (domainChanged) {
        ['c1', 'c2', 'c3', 'l', 'r2', 'r3', 'rLoad', 'rSource'].forEach((k) => {
          if (defs[k] != null) base[k] = defs[k];
        });
      } else {
        // Populate newly revealed fields with sensible defaults for the target topology
        nextFields.forEach((k) => {
          if (k === 'r1') return;
          if (!prevFields.includes(k) && defs[k] != null) {
            base[k] = defs[k];
          }
        });
        if (nextFields.includes('rLoad') && !(Number(base.rLoad) > 0) && defs.rLoad > 0) {
          base.rLoad = defs.rLoad;
        }
        if ((nextTopo === 'pi_clc' || nextTopo === 'pi_crc') && !(Number(base.rSource) > 0) && defs.rSource > 0) {
          base.rSource = defs.rSource;
        }
      }

      return base;
    }

    function normalizeCfg(raw) {
      const c = raw || {};
      const topo = TOPOLOGIES[c.topology] ? c.topology : 'rc1_lp';
      const num = (v, def) => {
        const n = Number(v);
        return Number.isFinite(n) && n >= 0 ? n : def;
      };
      const pos = (v, def) => {
        const n = Number(v);
        return Number.isFinite(n) && n > 0 ? n : def;
      };
      const r1 = pos(c.r1 != null ? c.r1 : c.R1, topo === 'lc' || topo === 'pi_clc' ? 0.08 : 1000);
      const c1 = pos(c.c1 != null ? c.c1 : c.C1, topo === 'lc' || topo === 'pi_clc' || topo === 'pi_crc' ? 10e-6 : 100e-9);
      const r2 = pos(c.r2 != null ? c.r2 : c.R2, r1);
      const c2 = pos(c.c2 != null ? c.c2 : c.C2, c1);
      const r3 = pos(c.r3 != null ? c.r3 : c.R3, r2);
      const c3 = pos(c.c3 != null ? c.c3 : c.C3, c2);
      const l = pos(c.l != null ? c.l : c.L, 10e-6);
      const rLoad = c.rLoad != null && Number(c.rLoad) > 0
        ? Number(c.rLoad)
        : (c.rLoadOhm != null && Number(c.rLoadOhm) > 0 ? Number(c.rLoadOhm) : (topo === 'lc' || topo === 'pi_clc' || topo === 'rl_lp' ? 10 : 0));
      const rSource = num(c.rSource != null ? c.rSource : c.rSourceOhm, topo === 'pi_clc' || topo === 'pi_crc' ? 0.5 : 0);
      const cEsrMohm = num(c.cEsrMohm, 0);
      const cEslNh = num(c.cEslNh, 0);
      return { topology: topo, r1, c1, r2, c2, r3, c3, l, rLoad, rSource, cEsrMohm, cEslNh };
    }

    function capImpedance(cFarad, w, cfg) {
      const esr = (cfg.cEsrMohm || 0) * 1e-3;
      const esl = (cfg.cEslNh || 0) * 1e-9;
      return [esr, w * esl - 1 / (w * cFarad)];
    }

    function capAdmittance(cFarad, w, cfg) {
      if (!(cfg.cEsrMohm > 0) && !(cfg.cEslNh > 0)) return [0, w * cFarad];
      return cDiv([1, 0], capImpedance(cFarad, w, cfg));
    }

    // ---- Exact Complex Transfer Function H(jw) ----
    function evalTransferComplex(cfg, fHz) {
      const w = TWO_PI * Math.max(fHz, 1e-6);
      const s = [0, w]; // j*w
      const topo = cfg.topology;

      if (topo === 'rc1_lp') {
        const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
        const yShunt = cAdd([gLoad, 0], capAdmittance(cfg.c1, w, cfg));
        const rSer = cfg.r1 + (cfg.rSource || 0);
        const vIn = cAdd([1, 0], cMul([rSer, 0], yShunt));
        return cDiv([1, 0], vIn);
      }

      if (topo === 'rc1_hp') {
        const zC = capImpedance(cfg.c1, w, cfg);
        const zIn = cAdd([cfg.rSource || 0, 0], zC);
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        return cDiv([rEff, 0], cAdd([rEff, 0], zIn));
      }

      if (topo === 'rc2') {
        const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
        const v2 = [1, 0];
        const i2 = cAdd([gLoad, 0], capAdmittance(cfg.c2, w, cfg));
        const v1 = cAdd(v2, cMul([cfg.r2, 0], i2));
        const i1 = cAdd(i2, cMul(capAdmittance(cfg.c1, w, cfg), v1));
        const vIn = cAdd(v1, cMul([cfg.r1 + (cfg.rSource || 0), 0], i1));
        return cDiv([1, 0], vIn);
      }

      if (topo === 'rc3') {
        const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
        const v3 = [1, 0];
        const i3 = cAdd([gLoad, 0], capAdmittance(cfg.c3, w, cfg));
        const v2 = cAdd(v3, cMul([cfg.r3, 0], i3));
        const i2 = cAdd(i3, cMul(capAdmittance(cfg.c2, w, cfg), v2));
        const v1 = cAdd(v2, cMul([cfg.r2, 0], i2));
        const i1 = cAdd(i2, cMul(capAdmittance(cfg.c1, w, cfg), v1));
        const vIn = cAdd(v1, cMul([cfg.r1 + (cfg.rSource || 0), 0], i1));
        return cDiv([1, 0], vIn);
      }

      if (topo === 'lc' || topo === 'rl_lp') {
        const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
        const yShunt = cAdd([gLoad, 0], capAdmittance(cfg.c1, w, cfg));
        const zSer = [cfg.r1 + (cfg.rSource || 0), w * cfg.l];
        const vIn = cAdd([1, 0], cMul(zSer, yShunt));
        return cDiv([1, 0], vIn);
      }

      if (topo === 'pi_clc') {
        const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
        const v2 = [1, 0];
        const i2 = cAdd([gLoad, 0], capAdmittance(cfg.c2, w, cfg));
        const v1 = cAdd(v2, cMul([cfg.r1, w * cfg.l], i2));
        const i1 = cAdd(i2, cMul(capAdmittance(cfg.c1, w, cfg), v1));
        const vIn = cAdd(v1, cMul([cfg.rSource, 0], i1));
        return cDiv([1, 0], vIn);
      }

      if (topo === 'pi_crc') {
        const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
        const v2 = [1, 0];
        const i2 = cAdd([gLoad, 0], capAdmittance(cfg.c2, w, cfg));
        const v1 = cAdd(v2, cMul([cfg.r1, 0], i2));
        const i1 = cAdd(i2, cMul(capAdmittance(cfg.c1, w, cfg), v1));
        const vIn = cAdd(v1, cMul([cfg.rSource, 0], i1));
        return cDiv([1, 0], vIn);
      }

      if (topo === 'twin_t') {
        const w0 = 1 / (cfg.r1 * cfg.c1);
        const s2 = cMul(s, s);
        const num = cAdd(s2, [w0 * w0, 0]);
        const den = cAdd(cAdd(s2, [0, 4 * w0 * w]), [w0 * w0, 0]);
        let h = cDiv(num, den);
        if (cfg.rLoad > 0) {
          const att = cfg.rLoad / (cfg.rLoad + cfg.r1 + (cfg.rSource || 0));
          h = [h[0] * att, h[1] * att];
        }
        return h;
      }

      return [1, 0];
    }

    function evalAtFreq(rawCfg, fHz) {
      const cfg = normalizeCfg(rawCfg);
      const h = evalTransferComplex(cfg, fHz);
      const mag = cAbs(h);
      const magDb = mag > 1e-6 ? 20 * Math.log10(mag) : -120;
      return { fHz, mag, magDb, phaseDeg: cPhaseDeg(h) };
    }

    // ---- Linear 3x3 solver for implicit trapezoidal step response ----
    function solveLinearSystem(A, b) {
      const n = b.length;
      const M = A.map((row, idx) => row.concat([b[idx]]));
      for (let col = 0; col < n; col += 1) {
        let piv = col;
        for (let r = col + 1; r < n; r += 1) {
          if (Math.abs(M[r][col]) > Math.abs(M[piv][col])) piv = r;
        }
        const tmp = M[col];
        M[col] = M[piv];
        M[piv] = tmp;
        const diag = M[col][col];
        if (Math.abs(diag) < 1e-30) continue;
        for (let r = col + 1; r < n; r += 1) {
          const f = M[r][col] / diag;
          for (let k = col; k <= n; k += 1) {
            M[r][k] -= f * M[col][k];
          }
        }
      }
      const x = new Array(n).fill(0);
      for (let r = n - 1; r >= 0; r -= 1) {
        let s = M[r][n];
        for (let k = r + 1; k < n; k += 1) s -= M[r][k] * x[k];
        x[r] = Math.abs(M[r][r]) > 1e-30 ? s / M[r][r] : 0;
      }
      return x;
    }

    function simulateStepResponse(cfg, tEnd, numPoints) {
      const pts = [];
      const N = Math.max(40, numPoints || 120);
      const dt = tEnd / N;
      const topo = cfg.topology;

      // Analytical closed-form for 1st-order & Twin-T
      if (topo === 'rc1_lp') {
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        const dcGain = cfg.rLoad > 0 ? cfg.rLoad / (cfg.r1 + cfg.rLoad) : 1;
        const tau = rEff * cfg.c1;
        for (let i = 0; i <= N; i += 1) {
          const t = i * dt;
          pts.push({ tS: t, v: dcGain * (1 - Math.exp(-t / tau)) });
        }
        return pts;
      }

      if (topo === 'rc1_hp') {
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        const tau = rEff * cfg.c1;
        for (let i = 0; i <= N; i += 1) {
          const t = i * dt;
          pts.push({ tS: t, v: Math.exp(-t / tau) });
        }
        return pts;
      }

      if (topo === 'twin_t') {
        const w0 = 1 / (cfg.r1 * cfg.c1);
        const s3 = Math.sqrt(3);
        const p1 = (-2 + s3) * w0;
        const p2 = (-2 - s3) * w0;
        const k = 2 / s3;
        for (let i = 0; i <= N; i += 1) {
          const t = i * dt;
          const v = 1 - k * (Math.exp(p1 * t) - Math.exp(p2 * t));
          pts.push({ tS: t, v });
        }
        return pts;
      }

      // State-space Crank-Nicolson (unconditionally stable for any stiffness)
      // System form: D * dx/dt = M * x + u
      let D;
      let M;
      let u;
      let outIdx = 0;
      const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;

      if (topo === 'rc2') {
        const g1 = 1 / cfg.r1;
        const g2 = 1 / cfg.r2;
        D = [[cfg.c1, 0], [0, cfg.c2]];
        M = [
          [-(g1 + g2), g2],
          [g2, -(g2 + gLoad)],
        ];
        u = [g1, 0];
        outIdx = 1;
      } else if (topo === 'rc3') {
        const g1 = 1 / cfg.r1;
        const g2 = 1 / cfg.r2;
        const g3 = 1 / cfg.r3;
        D = [[cfg.c1, 0, 0], [0, cfg.c2, 0], [0, 0, cfg.c3]];
        M = [
          [-(g1 + g2), g2, 0],
          [g2, -(g2 + g3), g3],
          [0, g3, -(g3 + gLoad)],
        ];
        u = [g1, 0, 0];
        outIdx = 2;
      } else if (topo === 'lc' || topo === 'rl_lp') {
        // State: [iL, vC]
        D = [[cfg.l, 0], [0, cfg.c1]];
        M = [
          [-cfg.r1, -1],
          [1, -gLoad],
        ];
        u = [1, 0];
        outIdx = 1;
      } else if (topo === 'pi_clc') {
        // State: [vC1, iL, vC2]
        const gSrc = cfg.rSource > 0 ? 1 / cfg.rSource : 1 / 0.05;
        D = [[cfg.c1, 0, 0], [0, cfg.l, 0], [0, 0, cfg.c2]];
        M = [
          [-gSrc, -1, 0],
          [1, -cfg.r1, -1],
          [0, 1, -gLoad],
        ];
        u = [gSrc, 0, 0];
        outIdx = 2;
      } else {
        // pi_crc: State: [vC1, vC2]
        const gSrc = cfg.rSource > 0 ? 1 / cfg.rSource : 1 / 0.05;
        const g1 = 1 / cfg.r1;
        D = [[cfg.c1, 0], [0, cfg.c2]];
        M = [
          [-(gSrc + g1), g1],
          [g1, -(g1 + gLoad)],
        ];
        u = [gSrc, 0];
        outIdx = 1;
      }

      const dim = u.length;
      const subSteps = 4;
      const h = dt / subSteps;
      const lhs = Array.from({ length: dim }, (_, r) =>
        Array.from({ length: dim }, (_, c) => D[r][c] - 0.5 * h * M[r][c])
      );
      let x = new Array(dim).fill(0);
      pts.push({ tS: 0, v: 0 });
      for (let i = 1; i <= N; i += 1) {
        for (let s = 0; s < subSteps; s += 1) {
          const rhs = new Array(dim).fill(0);
          for (let r = 0; r < dim; r += 1) {
            let acc = h * u[r];
            for (let c = 0; c < dim; c += 1) {
              acc += (D[r][c] + 0.5 * h * M[r][c]) * x[c];
            }
            rhs[r] = acc;
          }
          x = solveLinearSystem(lhs, rhs);
        }
        pts.push({ tS: i * dt, v: x[outIdx] });
      }
      return pts;
    }

    function findCutoffHz(cfg, fRef, passbandDb, isHighPass) {
      const targetDb = passbandDb - 3.0103;
      const evalDb = (f) => {
        const m = cAbs(evalTransferComplex(cfg, f));
        return m > 1e-6 ? 20 * Math.log10(m) : -120;
      };
      // Bracket search across a wide logarithmic range centered on fRef
      const fLoBound = Math.max(1e-3, fRef * 1e-4);
      const fHiBound = Math.min(1e10, fRef * 1e4);
      const steps = 160;
      const logLo = Math.log10(fLoBound);
      const logHi = Math.log10(fHiBound);

      let prevF = fLoBound;
      let prevDb = evalDb(prevF);
      let bracketLo = null;
      let bracketHi = null;

      for (let i = 1; i <= steps; i += 1) {
        const f = Math.pow(10, logLo + ((logHi - logLo) * i) / steps);
        const db = evalDb(f);
        if (!isHighPass && prevDb >= targetDb && db <= targetDb) {
          bracketLo = prevF;
          bracketHi = f;
          break;
        }
        if (isHighPass && prevDb <= targetDb && db >= targetDb) {
          bracketLo = prevF;
          bracketHi = f;
          break;
        }
        prevF = f;
        prevDb = db;
      }

      if (bracketLo == null || bracketHi == null) return fRef;
      let lo = Math.log10(bracketLo);
      let hi = Math.log10(bracketHi);
      for (let iter = 0; iter < 32; iter += 1) {
        const mid = 0.5 * (lo + hi);
        const db = evalDb(Math.pow(10, mid));
        if ((!isHighPass && db > targetDb) || (isHighPass && db < targetDb)) {
          lo = mid;
        } else {
          hi = mid;
        }
      }
      return Math.pow(10, 0.5 * (lo + hi));
    }

    function buildE24Suggestion(cfg) {
      const fields = TOPOLOGIES[cfg.topology].fields;
      const items = [];
      const map = {};
      fields.forEach((f) => {
        if (f === 'rLoad') return;
        const raw = cfg[f];
        if (!Number.isFinite(raw) || raw <= 0) return;
        const std = nearestE24(raw);
        let unit = 'Ω';
        let label = f.toUpperCase();
        if (f.startsWith('c')) {
          unit = 'F';
        } else if (f === 'l') {
          unit = 'H';
          label = 'L';
        }
        map[f] = std;
        items.push({
          key: f,
          label,
          raw,
          std,
          rawText: formatSI(raw, unit),
          stdText: formatSI(std, unit),
        });
      });
      if (cfg.topology === 'twin_t') {
        const rShunt = nearestE24(cfg.r1 / 2);
        const cShunt = nearestE24(cfg.c1 * 2);
        map.rShunt = rShunt;
        map.cShunt = cShunt;
        items.push({
          key: 'rShunt',
          label: 'R/2（并联臂）',
          raw: cfg.r1 / 2,
          std: rShunt,
          rawText: formatSI(cfg.r1 / 2, 'Ω'),
          stdText: formatSI(rShunt, 'Ω'),
        });
        items.push({
          key: 'cShunt',
          label: '2C（并联臂）',
          raw: cfg.c1 * 2,
          std: cShunt,
          rawText: formatSI(cfg.c1 * 2, 'F'),
          stdText: formatSI(cShunt, 'F'),
        });
      }
      const bomSummary = items
        .filter((it) => it.key !== 'rLoad')
        .map((it) => it.label + '=' + it.stdText)
        .join(', ');
      return { items, map, bomSummary };
    }

    function computeFilter(rawCfg) {
      const cfg = normalizeCfg(rawCfg);
      const topo = cfg.topology;

      // Characteristic reference frequency
      let f0Hz = 1000;
      let qFactor = null;
      let rolloffDbDec = -20;

      if (topo === 'rc1_lp') {
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        f0Hz = 1 / (TWO_PI * rEff * cfg.c1);
        rolloffDbDec = -20;
      } else if (topo === 'rc1_hp') {
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        f0Hz = 1 / (TWO_PI * rEff * cfg.c1);
        rolloffDbDec = 20;
      } else if (topo === 'rc2') {
        const tauSum = cfg.r1 * cfg.c1 + cfg.r2 * cfg.c2 + cfg.r1 * cfg.c2;
        f0Hz = 1 / (TWO_PI * tauSum);
        rolloffDbDec = -40;
      } else if (topo === 'rc3') {
        const tauSum = cfg.r1 * (cfg.c1 + cfg.c2 + cfg.c3) + cfg.r2 * (cfg.c2 + cfg.c3) + cfg.r3 * cfg.c3;
        f0Hz = 1 / (TWO_PI * tauSum);
        rolloffDbDec = -60;
      } else if (topo === 'lc' || topo === 'rl_lp') {
        f0Hz = 1 / (TWO_PI * Math.sqrt(cfg.l * cfg.c1));
        const z0 = Math.sqrt(cfg.l / cfg.c1);
        const damping = (cfg.rLoad > 0 ? z0 / cfg.rLoad : 0) + cfg.r1 / z0;
        qFactor = damping > 1e-9 ? 1 / damping : 100;
        rolloffDbDec = -40;
      } else if (topo === 'pi_clc') {
        f0Hz = 1 / (TWO_PI * Math.sqrt(cfg.l * cfg.c2));
        const z0 = Math.sqrt(cfg.l / cfg.c2);
        const damping = (cfg.rLoad > 0 ? z0 / cfg.rLoad : 0) + (cfg.r1 + cfg.rSource) / z0;
        qFactor = damping > 1e-9 ? 1 / damping : 100;
        rolloffDbDec = cfg.rSource > 0 ? -60 : -40;
      } else if (topo === 'pi_crc') {
        f0Hz = 1 / (TWO_PI * cfg.r1 * cfg.c2);
        rolloffDbDec = cfg.rSource > 0 ? -40 : -20;
      } else if (topo === 'twin_t') {
        f0Hz = 1 / (TWO_PI * cfg.r1 * cfg.c1);
        qFactor = 0.25;
        rolloffDbDec = 0;
      }

      const dcEval = evalAtFreq(cfg, Math.max(1e-3, f0Hz * 1e-4));
      const hfEval = evalAtFreq(cfg, Math.min(1e10, f0Hz * 1e4));
      const passbandDb = topo === 'rc1_hp' ? hfEval.magDb : dcEval.magDb;

      let fcHz = f0Hz;
      if (topo === 'twin_t') {
        fcHz = f0Hz;
      } else if (topo === 'rc1_lp' || topo === 'rc1_hp') {
        fcHz = f0Hz;
      } else {
        fcHz = findCutoffHz(cfg, f0Hz, passbandDb, false);
      }

      // Logarithmic Bode sweep (160 base points + exact f0Hz/fcHz injection)
      const fMin = Math.min(1, Math.pow(10, Math.floor(Math.log10(Math.max(1e-2, Math.min(fcHz, f0Hz))) - 2)));
      const fMax = Math.max(1e8, Math.pow(10, Math.ceil(Math.log10(Math.max(10, Math.max(fcHz, f0Hz))) + 2.5)));
      const logMin = Math.log10(fMin);
      const logMax = Math.log10(fMax);
      const freqSet = [];
      const sweepN = 160;
      for (let i = 0; i <= sweepN; i += 1) {
        freqSet.push(Math.pow(10, logMin + ((logMax - logMin) * i) / sweepN));
      }
      if (f0Hz >= fMin && f0Hz <= fMax) freqSet.push(f0Hz);
      if (fcHz >= fMin && fcHz <= fMax) freqSet.push(fcHz);
      freqSet.sort((a, b) => a - b);

      const bodePoints = [];
      let maxMagDb = -120;
      let peakFreqHz = f0Hz;
      for (let i = 0; i < freqSet.length; i += 1) {
        if (i > 0 && Math.abs(freqSet[i] - freqSet[i - 1]) / freqSet[i] < 1e-6) continue;
        const pt = evalAtFreq(cfg, freqSet[i]);
        bodePoints.push({ fHz: pt.fHz, magDb: pt.magDb, phaseDeg: pt.phaseDeg });
        if (pt.magDb > maxMagDb) {
          maxMagDb = pt.magDb;
          peakFreqHz = pt.fHz;
        }
      }

      const peakingDb = Math.max(0, maxMagDb - passbandDb);
      const resonanceWarning = (topo === 'lc' || topo === 'pi_clc' || topo === 'rl_lp') && peakingDb > 3.0;

      // Time-domain metrics & step response
      const tauS = 1 / (TWO_PI * Math.max(fcHz, 1e-6));
      let tEnd = Math.max(tauS * 10, 1e-9);
      if (topo === 'lc' || topo === 'pi_clc') {
        const qClamp = Math.min(Math.max(qFactor || 0.7, 0.5), 12);
        tEnd = Math.max(tauS * (6 + 2.5 * qClamp), 1e-9);
      }
      const stepPoints = simulateStepResponse(cfg, tEnd, 120);

      // Compute 10%-90% rise time & settling times
      const dcGain = topo === 'rc1_hp' ? 1 : Math.pow(10, dcEval.magDb / 20);
      let riseTime10_90S = 2.1972 * tauS;
      if (topo !== 'rc1_hp' && topo !== 'twin_t' && dcGain > 1e-4) {
        let t10 = null;
        let t90 = null;
        for (let i = 1; i < stepPoints.length; i += 1) {
          const prev = stepPoints[i - 1].v / dcGain;
          const cur = stepPoints[i].v / dcGain;
          if (t10 == null && prev < 0.1 && cur >= 0.1) {
            const frac = (0.1 - prev) / Math.max(cur - prev, 1e-12);
            t10 = stepPoints[i - 1].tS + frac * (stepPoints[i].tS - stepPoints[i - 1].tS);
          }
          if (t90 == null && prev < 0.9 && cur >= 0.9) {
            const frac = (0.9 - prev) / Math.max(cur - prev, 1e-12);
            t90 = stepPoints[i - 1].tS + frac * (stepPoints[i].tS - stepPoints[i - 1].tS);
            break;
          }
        }
        if (t10 != null && t90 != null && t90 > t10) {
          riseTime10_90S = t90 - t10;
        }
      }

      const settle99S = 4.6052 * tauS;
      const settle12BitS = 8.3178 * tauS;
      const settle16BitS = 11.0904 * tauS;

      return {
        config: cfg,
        topologyLabel: TOPOLOGIES[topo].label,
        fcHz,
        f0Hz,
        peakFreqHz,
        passbandDb,
        notchDepthDb: topo === 'twin_t' ? evalAtFreq(cfg, f0Hz).magDb : null,
        tauS,
        riseTime10_90S,
        settle99S,
        settle12BitS,
        settle16BitS,
        rolloffDbDec,
        qFactor,
        peakingDb,
        resonanceWarning,
        e24Suggestion: buildE24Suggestion(cfg),
        bodePoints,
        stepPoints,
      };
    }

    function solveComponentFromTarget(topology, targetFreqHz, fixedC_F) {
      const topo = TOPOLOGIES[topology] ? topology : 'rc1_lp';
      const f = Number(targetFreqHz);
      const c = Number(fixedC_F);
      if (!Number.isFinite(f) || f <= 0 || !Number.isFinite(c) || c <= 0) {
        return null;
      }

      if (topo === 'lc' || topo === 'pi_clc' || topo === 'rl_lp') {
        const exactL_H = 1 / (Math.pow(TWO_PI * f, 2) * c);
        const e24L_H = nearestE24(exactL_H);
        const actualFreqHz = 1 / (TWO_PI * Math.sqrt(e24L_H * c));
        const errorPct = ((actualFreqHz - f) / f) * 100;
        return {
          topology: topo,
          solvedParam: 'l',
          exactL_H,
          e24L_H,
          exactR_Ohm: null,
          e24R_Ohm: null,
          actualFreqHz,
          errorPct,
          summary: '目标 ' + formatSI(f, 'Hz') + ' + C=' + formatSI(c, 'F') + ' → 推荐电感 L=' + formatSI(e24L_H, 'H') + '（实际 ' + formatSI(actualFreqHz, 'Hz') + '）',
        };
      }

      // Coupled RC ladder -3 dB factors for equal R, C stages:
      // rc1: 1.0, rc2: 0.37424, rc3: 0.19597, twin_t: 1.0 (notch f0)
      let factor = 1.0;
      if (topo === 'rc2') factor = 0.37424;
      else if (topo === 'rc3') factor = 0.19597;

      const exactR_Ohm = factor / (TWO_PI * f * c);
      const e24R_Ohm = nearestE24(exactR_Ohm);
      const actualFreqHz = factor / (TWO_PI * e24R_Ohm * c);
      const errorPct = ((actualFreqHz - f) / f) * 100;

      return {
        topology: topo,
        solvedParam: 'r1',
        exactR_Ohm,
        e24R_Ohm,
        exactL_H: null,
        e24L_H: null,
        actualFreqHz,
        errorPct,
        summary: '目标 ' + formatSI(f, 'Hz') + ' + C=' + formatSI(c, 'F') + ' → 推荐电阻 R=' + formatSI(e24R_Ohm, 'Ω') + '（E24，实际 ' + formatSI(actualFreqHz, 'Hz') + '，偏差 ' + errorPct.toFixed(1) + '%）',
      };
    }

    // ===== Port & ESD Protection Selector =====
    const PORT_PRESETS = [
      {
        id: 'usb2',
        name: 'USB 2.0 (D+/D-/VBUS)',
        desc: '480 Mbps 高速差分数据，需低结电容 TVS（≤3 pF）及 VBUS 过压防护',
        defaults: {
          portType: 'usb2',
          workingVoltageV: 5,
          maxCapacitancePf: 3,
          channelCount: 2,
          bidirectional: false,
          esdLevelKv: 15,
          packagePref: 'SOT-23-6',
          includeSeriesR: false,
          includeCmc: true,
        },
      },
      {
        id: 'usb3_typec',
        name: 'USB 3.x / Type-C 高速口',
        desc: '5–10 Gbps 超高速差分对，要求超低结电容（≤0.5 pF）直通封装',
        defaults: {
          portType: 'usb3_typec',
          workingVoltageV: 5,
          maxCapacitancePf: 0.5,
          channelCount: 4,
          bidirectional: true,
          esdLevelKv: 15,
          packagePref: 'DFN2510',
          includeSeriesR: false,
          includeCmc: true,
        },
      },
      {
        id: 'can_rs485',
        name: 'CAN / RS485 工业总线',
        desc: '长线工业现场总线，需高耐压双路双向 TVS（±24V / -7V~+12V）及共模扼流圈',
        defaults: {
          portType: 'can_rs485',
          workingVoltageV: 24,
          maxCapacitancePf: 15,
          channelCount: 2,
          bidirectional: true,
          esdLevelKv: 30,
          packagePref: '不限',
          includeSeriesR: true,
          includeCmc: true,
        },
      },
      {
        id: 'uart_i2c_spi',
        name: 'UART / I2C / SPI 排针',
        desc: '3.3V/5V 串行通信排针，建议低容 ESD 二极管配 33Ω–100Ω 串联限流阻尼电阻',
        defaults: {
          portType: 'uart_i2c_spi',
          workingVoltageV: 3.3,
          maxCapacitancePf: 15,
          channelCount: 4,
          bidirectional: true,
          esdLevelKv: 15,
          packagePref: 'DFN1006',
          includeSeriesR: true,
          includeCmc: false,
        },
      },
      {
        id: 'gpio_header',
        name: '通用 GPIO / 按键排针',
        desc: '对外引出排针与按键输入，需多路 ESD 阵列配串联限流电阻防闩锁',
        defaults: {
          portType: 'gpio_header',
          workingVoltageV: 3.3,
          maxCapacitancePf: 15,
          channelCount: 4,
          bidirectional: true,
          esdLevelKv: 15,
          packagePref: 'SOT-23-6',
          includeSeriesR: true,
          includeCmc: false,
        },
      },
      {
        id: 'dc_power_vbus',
        name: 'DC 电源输入 / VBUS',
        desc: '电源入口防静电与热插拔浪涌，需大功率单向 TVS 管 + 自恢复保险丝',
        defaults: {
          portType: 'dc_power_vbus',
          workingVoltageV: 12,
          maxCapacitancePf: 100,
          channelCount: 1,
          bidirectional: false,
          esdLevelKv: 30,
          packagePref: 'SMB',
          includeSeriesR: false,
          includeCmc: false,
        },
      },
      {
        id: 'battery_pack',
        name: '锂电池接口 (VBAT / PACK)',
        desc: '电池接入防反接、防浪涌与防短路；注意 B- 不可直接短接系统 GND',
        defaults: {
          portType: 'battery_pack',
          workingVoltageV: 5,
          maxCapacitancePf: 100,
          channelCount: 1,
          bidirectional: false,
          esdLevelKv: 30,
          packagePref: 'SMB',
          includeSeriesR: false,
          includeCmc: false,
        },
      },
      {
        id: 'eth_hdmi',
        name: '以太网 / HDMI 高速接口',
        desc: '千兆网口 / TMDS 差分通道，需 ≤0.5 pF 4 路直通型 ESD 阵列',
        defaults: {
          portType: 'eth_hdmi',
          workingVoltageV: 3.3,
          maxCapacitancePf: 0.5,
          channelCount: 4,
          bidirectional: true,
          esdLevelKv: 15,
          packagePref: 'DFN2510',
          includeSeriesR: false,
          includeCmc: true,
        },
      },
    ];

    const ESD_CATALOG = [
      // Ultra-low cap <= 0.5 pF
      { part: '4 路超低容双向 ESD 阵列', type: '高速差分防护', vrwm: 5.0, cjPf: 0.5, channels: 4, bidir: true, esdKv: 15, pkg: 'DFN2510 (直通) / SOT-23-6', matchPkg: 'DFN2510', ports: ['usb3_typec', 'eth_hdmi', 'usb2'], reason: '结电容 ≤ 0.5 pF 直通布线，适合 USB3 / HDMI / 千兆网高速差分对，阻抗失配极小' },
      { part: '4 路超低容双向 ESD 阵列（3.3V 级）', type: '高速低压差分防护', vrwm: 3.3, cjPf: 0.5, channels: 4, bidir: true, esdKv: 15, pkg: 'DFN2510 (直通) / DFN1610', matchPkg: 'DFN2510', ports: ['eth_hdmi', 'usb3_typec'], reason: '3.3V 低钳位、结电容 ≤ 0.5 pF 直通阵列，适合千兆以太网 PHY 与低压高速差分通道' },
      { part: '单路超低容双向 ESD 二极管', type: '紧凑高速单线防护', vrwm: 5.0, cjPf: 0.5, channels: 1, bidir: true, esdKv: 15, pkg: 'DFN1006 (0402) / DFN0603', matchPkg: 'DFN1006', ports: ['usb3_typec', 'usb2', 'eth_hdmi'], reason: '单路超小封装紧贴焊盘摆放，适合空间受限的高速单线或差分对逐线防护' },
      { part: '单路超低容单向 ESD 二极管', type: '单向高速信号防护', vrwm: 5.0, cjPf: 0.5, channels: 1, bidir: false, esdKv: 15, pkg: 'DFN1006 (0402) / SOD-523', matchPkg: 'DFN1006', ports: ['usb2', 'usb3_typec', 'uart_i2c_spi'], reason: '单向低钳位电压与超低结电容兼顾，适合紧凑型高速单端/差分信号线' },
      // Low cap <= 3 pF
      { part: '2 路低容 ESD 阵列（含 VBUS 钳位）', type: 'USB 2.0 集成防护', vrwm: 5.0, cjPf: 2.0, channels: 2, bidir: false, esdKv: 15, pkg: 'SOT-23-6 / DFN1610', matchPkg: 'SOT-23-6', ports: ['usb2', 'uart_i2c_spi'], reason: '单颗集成 2 路数据线与 1 路电源钳位，结电容 ≤ 2 pF，USB 2.0 接口布线简洁' },
      { part: '4 路低容 ESD 保护阵列', type: '通用中高速多路防护', vrwm: 5.0, cjPf: 3.0, channels: 4, bidir: false, esdKv: 15, pkg: 'SOT-23-6 / MSOP-8', matchPkg: 'SOT-23-6', ports: ['usb2', 'uart_i2c_spi', 'gpio_header'], reason: '通用 4 路低容阵列（≤ 3 pF），兼顾 USB 2.0 与高速串行排针防护' },
      { part: '4 路低容双向 ESD 阵列（3.3V）', type: '3.3V 多路高速防护', vrwm: 3.3, cjPf: 3.0, channels: 4, bidir: true, esdKv: 15, pkg: 'SOT-23-6 / DFN2510', matchPkg: 'SOT-23-6', ports: ['eth_hdmi', 'uart_i2c_spi', 'gpio_header'], reason: '3.3V 低开启电压双向 4 路阵列，适合低电压通信总线与排针' },
      // Medium cap <= 15 pF (UART/I2C/SPI/GPIO/CAN/RS485)
      { part: '2 路双向工业总线 TVS 阵列（24V）', type: 'CAN 总线专用防护', vrwm: 24.0, cjPf: 15, channels: 2, bidir: true, esdKv: 30, pkg: 'SOT-23 / SOT-23-6 / DFN1610', matchPkg: 'SOT-23-6', ports: ['can_rs485'], reason: 'CANH / CANL 双路 ±24V 双向 30 kV 静电与脉冲防护，低结电容不影响 1 Mbps 波形' },
      { part: '2 路非对称双极性总线 TVS（-7V/+12V）', type: 'RS485 工业总线防护', vrwm: 12.0, cjPf: 45, channels: 2, bidir: true, esdKv: 30, pkg: 'SOT-23 / SMB', matchPkg: 'SOT-23-6', ports: ['can_rs485'], reason: '匹配 RS485 共模电压范围（-7V ~ +12V），抗工业现场浪涌能力强（350W–400W）' },
      { part: '单路 3.3V 通用 ESD 二极管', type: '单线排针防护', vrwm: 3.3, cjPf: 12, channels: 1, bidir: false, esdKv: 30, pkg: 'SOD-323 / DFN1006', matchPkg: 'SOD-323', ports: ['uart_i2c_spi', 'gpio_header'], reason: '经典 3.3V 单路 30 kV 静电防护，SOD-323 封装手工焊接与返修友好' },
      { part: '单路 3.3V 双向 ESD 二极管', type: '紧凑单线双向防护', vrwm: 3.3, cjPf: 10, channels: 1, bidir: true, esdKv: 30, pkg: 'DFN1006 (0402) / SOD-523', matchPkg: 'DFN1006', ports: ['uart_i2c_spi', 'gpio_header'], reason: '3.3V 双向 ±30 kV 防护，超小封装便于紧贴排针焊盘就近放置' },
      { part: '4 路 3.3V 排针 ESD 阵列', type: '多路数字 I/O 防护', vrwm: 3.3, cjPf: 15, channels: 4, bidir: false, esdKv: 15, pkg: 'SOT-23-6 / DFN2510', matchPkg: 'SOT-23-6', ports: ['uart_i2c_spi', 'gpio_header'], reason: '单颗保护 4 路 3.3V GPIO / SPI / UART 信号，节省板面与贴片点数' },
      { part: '单路 5V 通用 ESD 二极管', type: '5V 信号线防护', vrwm: 5.0, cjPf: 15, channels: 1, bidir: false, esdKv: 30, pkg: 'SOD-323 / DFN1006', matchPkg: 'SOD-323', ports: ['uart_i2c_spi', 'gpio_header'], reason: '5V 通用单路 ±30 kV 静电防护，适合按键、串口与外部传感器信号线' },
      // Power / Battery TVS
      { part: '5V 功率浪涌 TVS（600W 单向）', type: '5V 电源入口防护', vrwm: 5.0, cjPf: 500, channels: 1, bidir: false, esdKv: 30, pkg: 'SMB / SMA / SOD-123FL', matchPkg: 'SMB', ports: ['dc_power_vbus', 'battery_pack', 'usb2', 'usb3_typec'], reason: '5V VBUS / 1S 锂电入口 600W 瞬态浪涌钳位，有效抑制热插拔感性尖峰' },
      { part: '12V 功率浪涌 TVS（600W 单向）', type: '12V 电源入口防护', vrwm: 12.0, cjPf: 350, channels: 1, bidir: false, esdKv: 30, pkg: 'SMB / SMA', matchPkg: 'SMB', ports: ['dc_power_vbus', 'battery_pack'], reason: '12V 直流电源 / 3S 电池入口 600W 瞬态过压吸收与静电泄放' },
      { part: '24V 功率浪涌 TVS（600W 单向）', type: '24V 工业电源防护', vrwm: 24.0, cjPf: 200, channels: 1, bidir: false, esdKv: 30, pkg: 'SMB / SMC', matchPkg: 'SMB', ports: ['dc_power_vbus', 'battery_pack', 'can_rs485'], reason: '24V 工业电源入口大功率瞬态抑制，配合保险丝抵御抛负载与浪涌冲击' },
      { part: '12V 功率浪涌 TVS（600W 双向）', type: '12V 双向电源防护', vrwm: 12.0, cjPf: 300, channels: 1, bidir: true, esdKv: 30, pkg: 'SMB / SMA', matchPkg: 'SMB', ports: ['dc_power_vbus', 'can_rs485'], reason: '12V 双向大功率 TVS，适合无极性输入或存在负压浪涌的电源/总线端口' },
      { part: '24V 功率浪涌 TVS（600W 双向）', type: '24V 双向电源防护', vrwm: 24.0, cjPf: 180, channels: 1, bidir: true, esdKv: 30, pkg: 'SMB / SMC', matchPkg: 'SMB', ports: ['dc_power_vbus', 'can_rs485'], reason: '24V 双向大功率 TVS，抑制正负向高压浪涌与静电脉冲' },
      { part: '5V 薄型功率 TVS（200W 单向）', type: '紧凑电源口防护', vrwm: 5.0, cjPf: 300, channels: 1, bidir: false, esdKv: 30, pkg: 'SOD-123FL / SOD-323', matchPkg: 'SOD-323', ports: ['dc_power_vbus', 'battery_pack', 'usb2'], reason: '超薄小体积 200W 电源 TVS，适合紧凑手持设备与 Type-C VBUS 防护' },
    ];

    function mergeByKey(baseList, otaList, keyField, validator) {
      const out = baseList.slice();
      if (!Array.isArray(otaList) || otaList.length === 0) return out;
      const idxMap = new Map();
      for (let i = 0; i < out.length; i += 1) {
        if (out[i] && out[i][keyField]) idxMap.set(String(out[i][keyField]), i);
      }
      for (let i = 0; i < otaList.length; i += 1) {
        const item = otaList[i];
        if (!item || typeof item !== 'object') continue;
        const normalized = typeof validator === 'function' ? validator(item) : item;
        if (!normalized || !normalized[keyField]) continue;
        const k = String(normalized[keyField]);
        if (idxMap.has(k)) {
          out[idxMap.get(k)] = Object.assign({}, out[idxMap.get(k)], normalized);
        } else {
          idxMap.set(k, out.length);
          out.push(normalized);
        }
      }
      return out;
    }

    function readOtaCatalogList(domainKey) {
      if (typeof EpOtaCatalogs === 'undefined' || !EpOtaCatalogs || typeof EpOtaCatalogs.getDomain !== 'function') {
        return [];
      }
      const res = EpOtaCatalogs.getDomain(domainKey);
      return Array.isArray(res) ? res : [];
    }

    function getFilterPresets() {
      return mergeByKey(FILTER_PRESETS, readOtaCatalogList('filter_presets'), 'id', (p) => {
        const id = String(p.id || '').trim();
        const name = String(p.name || '').trim();
        const topology = p.topology && TOPOLOGIES[p.topology] ? p.topology : null;
        if (!id || !name || !topology || !p.params || typeof p.params !== 'object') return null;
        return {
          id,
          name,
          tag: String(p.tag || 'OTA 预设').trim(),
          desc: String(p.desc || '').trim(),
          topology,
          params: Object.assign({}, p.params),
        };
      });
    }

    function getPortPresets() {
      return mergeByKey(PORT_PRESETS, readOtaCatalogList('port_presets'), 'id', (p) => {
        const id = String(p.id || '').trim();
        const name = String(p.name || '').trim();
        if (!id || !name || !p.defaults || typeof p.defaults !== 'object') return null;
        return {
          id,
          name,
          desc: String(p.desc || '').trim(),
          defaults: Object.assign({ portType: id }, p.defaults),
        };
      });
    }

    function getEsdCatalog() {
      return mergeByKey(ESD_CATALOG, readOtaCatalogList('esd_catalog'), 'part', (p) => {
        const part = String(p.part || '').trim();
        if (!part) return null;
        return {
          part,
          type: String(p.type || 'OTA ESD/TVS').trim(),
          vrwm: Number(p.vrwm) > 0 ? Number(p.vrwm) : 5.0,
          cjPf: Number(p.cjPf) >= 0 ? Number(p.cjPf) : 1.0,
          channels: Math.max(1, Math.round(Number(p.channels) || 1)),
          bidir: Boolean(p.bidir),
          esdKv: Number(p.esdKv) > 0 ? Number(p.esdKv) : 15,
          pkg: String(p.pkg || 'DFN1006').trim(),
          matchPkg: String(p.matchPkg || p.pkg || 'DFN1006').trim(),
          ports: Array.isArray(p.ports) && p.ports.length ? p.ports.map((x) => String(x)) : ['usb2'],
          reason: String(p.reason || 'OTA 远程目录器件').trim(),
        };
      });
    }

    function recommendPortProtection(rawCfg) {
      const c = rawCfg || {};
      const activePortPresets = getPortPresets();
      const portType = activePortPresets.some((p) => p.id === c.portType) ? c.portType : 'usb2';
      const workingVoltageV = Number(c.workingVoltageV) > 0 ? Number(c.workingVoltageV) : 5;
      const maxCapacitancePf = Number(c.maxCapacitancePf) > 0 ? Number(c.maxCapacitancePf) : 3;
      const channelCount = Math.max(1, Math.round(Number(c.channelCount) || 2));
      const bidirectional = Boolean(c.bidirectional);
      const esdLevelKv = Number(c.esdLevelKv) > 0 ? Number(c.esdLevelKv) : 15;
      const packagePref = String(c.packagePref || '不限').trim() || '不限';
      const includeSeriesR = Boolean(c.includeSeriesR);
      const includeCmc = Boolean(c.includeCmc);
      const isPowerPort = portType === 'dc_power_vbus' || portType === 'battery_pack';

      // Score catalog entries (built-in + OTA + custom user parts; user customParts highest priority)
      const customParts = Array.isArray(c.customParts) ? c.customParts : [];
      const normalizedCustom = customParts
        .filter((p) => p && p.part)
        .map((p) => ({
          part: String(p.part),
          type: p.type || '自定义 TVS/ESD',
          vrwm: Number(p.vrwm) > 0 ? Number(p.vrwm) : workingVoltageV,
          cjPf: Number(p.cjPf) >= 0 ? Number(p.cjPf) : 1.0,
          channels: Math.max(1, Math.round(Number(p.channels) || 1)),
          bidir: Boolean(p.bidir),
          esdKv: Number(p.esdKv) > 0 ? Number(p.esdKv) : 15,
          pkg: String(p.pkg || 'DFN1006'),
          matchPkg: String(p.pkg || 'DFN1006'),
          ports: Array.isArray(p.ports) && p.ports.length ? p.ports : [portType],
          reason: p.reason || '用户自定义防护型号（实时参与匹配评分）',
          __isCustom: true,
        }));
      const combinedCatalog = mergeByKey(getEsdCatalog(), normalizedCustom, 'part');
      const scored = combinedCatalog.map((item) => {
        let score = 0;
        if (item.ports.includes(portType)) score += 40;
        // Voltage match: VRWM should be >= workingVoltageV * 0.95 and not wildly oversized
        if (item.vrwm >= workingVoltageV * 0.95 && item.vrwm <= workingVoltageV * 1.6) {
          score += 30;
        } else if (item.vrwm >= workingVoltageV * 0.85 && item.vrwm <= workingVoltageV * 2.2) {
          score += 12;
        } else {
          score -= 25;
        }
        // Capacitance constraint (relaxed for power ports)
        if (!isPowerPort) {
          if (item.cjPf <= maxCapacitancePf * 1.1) score += 25;
          else if (item.cjPf <= maxCapacitancePf * 2.5) score += 5;
          else score -= 30;
        } else if (item.pkg === 'SMB' || item.type.includes('电源')) {
          score += 20;
        }
        // Polarity match
        if (item.bidir === bidirectional) score += 12;
        // Channel match
        if (item.channels === channelCount) score += 12;
        else if (item.channels >= channelCount && item.channels <= channelCount * 2) score += 6;
        else if (item.channels === 1 && channelCount > 1) score += 2;
        // ESD level match
        if (item.esdKv >= esdLevelKv) score += 8;
        // Package match
        const pkgKey = item.matchPkg || item.pkg;
        if (packagePref !== '不限' && pkgKey.toLowerCase().includes(packagePref.toLowerCase())) score += 15;
        return { item, score };
      });

      scored.sort((a, b) => b.score - a.score);
      const recommendations = scored.slice(0, 3).map(({ item }) => ({
        part: item.part,
        type: item.type,
        vrwm: item.vrwm + ' V',
        cjPf: (isPowerPort ? '≈ ' : '≤ ') + item.cjPf + ' pF',
        channels: item.channels + ' 路' + (item.bidir ? '双向' : '单向'),
        pkg: item.pkg,
        esdKv: '±' + item.esdKv + ' kV',
        reason: item.reason,
      }));

      // Add auxiliary part recommendations
      if (includeSeriesR) {
        const rVal = portType === 'can_rs485' ? '10Ω 脉冲电阻' : (portType === 'gpio_header' ? '100Ω–1kΩ 0402' : '33Ω 0402');
        recommendations.push({
          part: '串联限流 / 阻尼电阻 (' + rVal + ')',
          type: '辅助限流',
          vrwm: workingVoltageV + ' V',
          cjPf: '<0.1 pF',
          channels: channelCount + ' 路',
          pkg: '0402 / 0603',
          esdKv: '辅助限流',
          reason: '放在 TVS 与 MCU 引脚之间，限制残余钳位电流进入芯片内部 ESD 钳位二极管',
        });
      }

      if (includeCmc) {
        const cmcSpec = portType === 'can_rs485'
          ? { part: 'CAN / RS485 总线共模电感 (51 µH)', pkg: '4532 / 3225', reason: '抑制工业长线共模干扰，满足 CAN / RS485 电磁兼容要求' }
          : { part: '高速差分共模电感 (90Ω@100MHz)', pkg: '0805 / 0603', reason: '抑制高速差分线共模辐射，保持 90Ω / 100Ω 差分阻抗连续' };
        recommendations.push({
          part: cmcSpec.part,
          type: '共模滤波',
          vrwm: workingVoltageV + ' V',
          cjPf: '差分匹配',
          channels: '2 线差分',
          pkg: cmcSpec.pkg,
          esdKv: 'EMI 抑制',
          reason: cmcSpec.reason,
        });
      }

      if (isPowerPort) {
        recommendations.push({
          part: portType === 'battery_pack' ? 'PTC 自恢复保险丝 + 防反接 MOS' : 'PTC 自恢复保险丝 (0805 / 1206)',
          type: '过流/防反接',
          vrwm: workingVoltageV + ' V',
          cjPf: '—',
          channels: '1 路电源',
          pkg: '0805 / 1206',
          esdKv: '过流保护',
          reason: portType === 'battery_pack'
            ? '串联在电池正极入口，防止外部短路拉垮电芯；B- 须经锂电保护芯片/采样电阻再接系统 GND'
            : '串联在 TVS 前端，过流或持续过压击穿 TVS 时及时限流保护电源与 PCB 走线',
        });
      }

      // Build structured search keywords
      const vStr = Number.isInteger(workingVoltageV) ? (workingVoltageV + 'V') : (workingVoltageV.toFixed(1) + 'V');
      const dirStr = bidirectional ? '双向' : '单向';
      const capStr = isPowerPort ? '600W' : (maxCapacitancePf + 'pF');
      const chStr = channelCount + '路';
      const pkgChip = packagePref !== '不限' ? packagePref : '';

      const keywordChips = [
        { id: 'cat', label: '器件类型', text: isPowerPort ? 'TVS' : 'TVS ESD', enabled: true },
        { id: 'volt', label: '工作电压', text: vStr, enabled: true },
        { id: 'dir', label: '极性', text: dirStr, enabled: true },
        { id: 'cap', label: isPowerPort ? '功率' : '结电容', text: capStr, enabled: true },
        { id: 'ch', label: '路数', text: chStr, enabled: !isPowerPort },
        { id: 'pkg', label: '封装', text: pkgChip, enabled: Boolean(pkgChip) },
        { id: 'esd', label: 'ESD 等级', text: esdLevelKv + 'kV', enabled: false },
      ].filter((chip) => Boolean(chip.text));

      const lcKeywords = keywordChips
        .filter((chip) => chip.enabled)
        .map((chip) => chip.text)
        .join(' ');

      const auxKeywords = [];
      if (includeCmc) {
        auxKeywords.push({
          label: '共模电感',
          keywords: portType === 'can_rs485' ? '共模电感 CAN 51uH 4532' :
            portType === 'eth_hdmi' ? '共模电感 以太网 HDMI 高速差分' :
            portType.startsWith('usb') ? '共模电感 90Ω 0805 USB' : '共模电感 高速差分',
        });
      }
      if (includeSeriesR) {
        auxKeywords.push({
          label: '串联限流电阻',
          keywords: portType === 'gpio_header' ? '贴片电阻 0402 100Ω 1%' : '贴片电阻 0402 33Ω 1%',
        });
      }
      if (isPowerPort) {
        auxKeywords.push({
          label: '自恢复保险丝',
          keywords: '自恢复保险丝 PTC ' + vStr + ' 1206',
        });
      }

      const layoutTips = [
        'ESD / TVS 器件必须紧贴外部接口焊盘摆放（推荐距离 ≤ 2 mm），先过 TVS 再进主控或串联电阻。',
        'TVS 接地引脚就近打 1–2 个低感过孔直连完整 GND 平面，避免细长地走线抬高残余钳位电压。',
        isPowerPort
          ? '电源入口顺序：接口 → 保险丝/PTC → TVS → 滤波电容 → 后端电路；大电流回路走宽铜皮。'
          : '高速差分线（USB / HDMI / 以太网）优先选用直通型封装（DFN2510），减少打孔与分支 stub。',
      ];
      if (portType === 'battery_pack') {
        layoutTips.push('锂电池负极 B- 禁止直接短接板卡系统 GND，须经锂电保护芯片与保护开关管或电流采样后再接系统地。');
      }

      return {
        config: {
          portType,
          workingVoltageV,
          maxCapacitancePf,
          channelCount,
          bidirectional,
          esdLevelKv,
          packagePref,
          includeSeriesR,
          includeCmc,
        },
        recommendations,
        layoutTips,
        keywordChips,
        lcKeywords,
        auxKeywords,
      };
    }

    function detectBoardExternalPorts(boardSummary) {
      if (!boardSummary || typeof boardSummary !== 'object') return [];
      const found = [];
      const seenKey = new Set();

      const addPort = (portType, sourceLabel, detail, voltageOverride) => {
        const key = portType + '::' + sourceLabel;
        if (seenKey.has(key)) return;
        seenKey.add(key);
        const preset = PORT_PRESETS.find((p) => p.id === portType) || PORT_PRESETS[0];
        const profile = Object.assign({}, preset.defaults);
        if (voltageOverride && Number.isFinite(voltageOverride)) {
          profile.workingVoltageV = voltageOverride;
        }
        found.push({
          portType,
          presetName: preset.name,
          sourceLabel,
          detail,
          profile,
        });
      };

      const classifyText = (text) => {
        const up = String(text || '').toUpperCase();
        if (!up) return null;
        if (/TYPE[-_]?C|USBC|USB3|SSRX|SSTX/.test(up)) return 'usb3_typec';
        if (/USB|D\+|D-|DP\b|DM\b|VBUS/.test(up)) return 'usb2';
        if (/CANH|CANL|CAN[_-]|RS485|485[_-]|MODBUS/.test(up)) return 'can_rs485';
        if (/HDMI|TMDS|ETH|MDI|RJ45|RGMII/.test(up)) return 'eth_hdmi';
        if (/VBAT|BAT\+|B\+|PACK\+|CELL\+|LIPO|BATTERY/.test(up)) return 'battery_pack';
        if (/UART|TXD|RXD|I2C|SCL|SDA|SPI|MOSI|MISO|SWDIO|SWCLK|JTAG/.test(up)) return 'uart_i2c_spi';
        if (/DC[_-]?IN|VIN|PWR[_-]?IN|\+12V|\+24V|12V_IN|24V_IN/.test(up)) return 'dc_power_vbus';
        if (/GPIO|KEY|BTN|HEADER|PINHEAD/.test(up)) return 'gpio_header';
        return null;
      };

      // Scan components / connectors if available
      const comps = []
        .concat(Array.isArray(boardSummary.components) ? boardSummary.components : [])
        .concat(Array.isArray(boardSummary.connectors) ? boardSummary.connectors : [])
        .concat(Array.isArray(boardSummary.nodes) ? boardSummary.nodes : []);

      comps.forEach((comp) => {
        if (!comp || typeof comp !== 'object') return;
        const ref = String(comp.refdes || comp.ref || comp.designator || '').trim();
        const desc = [comp.name, comp.value, comp.model, comp.footprint, comp.package, comp.category_zh]
          .filter(Boolean)
          .join(' ');
        const isConn = /^(J|P|CN|CON|USB|H|BAT|X)\d+/i.test(ref) || /USB|CONN|HDR|HEADER|TYPE-?C|RJ45|HDMI|BAT|TERMINAL/i.test(desc);
        if (!isConn) return;
        const netStr = Array.isArray(comp.nets) ? comp.nets.join(' ') : '';
        const kind = classifyText(ref + ' ' + desc + ' ' + netStr) || 'gpio_header';
        addPort(kind, ref || desc.slice(0, 16) || '外部接口', desc || netStr || '外部连接器');
      });

      // Scan nets / rails
      const netItems = []
        .concat(Array.isArray(boardSummary.nets) ? boardSummary.nets : [])
        .concat(Array.isArray(boardSummary.rails) ? boardSummary.rails : []);

      netItems.forEach((n) => {
        const netName = typeof n === 'string' ? n : String((n && (n.net || n.name)) || '');
        const volt = n && typeof n === 'object' ? Number(n.nominal_voltage_v || n.voltage_v || n.voltage) : NaN;
        const kind = classifyText(netName);
        if (!kind) return;
        let vUse = Number.isFinite(volt) && volt > 0 ? volt : null;
        if (!vUse) {
          if (/24V/i.test(netName)) vUse = 24;
          else if (/12V/i.test(netName)) vUse = 12;
          else if (/5V|VBUS/i.test(netName)) vUse = 5;
          else if (/3V3|3\.3V/i.test(netName)) vUse = 3.3;
        }
        addPort(kind, netName, '检测到网络 ' + netName, vUse);
      });

      return found.slice(0, 12);
    }

    function buildCustomPresetDesc(topoKey, params) {
      const topo = TOPOLOGIES[topoKey] || TOPOLOGIES.rc1_lp;
      const parts = [];
      (topo.fields || []).forEach((f) => {
        const v = params[f];
        if (!Number.isFinite(v) || v <= 0) return;
        let label = f.toUpperCase();
        let unit = 'Ω';
        if (f.startsWith('c')) {
          unit = 'F';
        } else if (f === 'l') {
          label = 'L';
          unit = 'H';
        } else if (f === 'rLoad') {
          label = 'R_load';
        } else if (f === 'r1' && (topoKey === 'lc' || topoKey === 'pi_clc')) {
          label = 'DCR';
        }
        parts.push(label + '=' + formatSI(v, unit));
      });
      return parts.length ? topo.label + '（' + parts.join(', ') + '）' : topo.label;
    }

    function normalizeCustomPreset(raw) {
      if (!raw || typeof raw !== 'object') return null;
      const name = String(raw.name == null ? '' : raw.name).trim().slice(0, 40);
      if (!name) return null;
      const topoKey = raw.topology ? String(raw.topology) : 'rc1_lp';
      if (!TOPOLOGIES[topoKey]) return null;
      const rawParams = raw.params && typeof raw.params === 'object' ? raw.params : {};
      const normalized = normalizeCfg(Object.assign({}, rawParams, { topology: topoKey }));
      const fields = TOPOLOGIES[topoKey].fields || [];
      const params = {};
      fields.forEach((f) => {
        if (f === 'rLoad' && rawParams.rLoad !== undefined && Number(rawParams.rLoad) === 0) {
          params.rLoad = 0;
        } else {
          params[f] = normalized[f];
        }
      });
      if ((topoKey === 'pi_clc' || topoKey === 'pi_crc') && Number.isFinite(normalized.rSource)) {
        params.rSource = normalized.rSource;
      }
      const tag = String(raw.tag == null ? '' : raw.tag).trim().slice(0, 16) || '自定义';
      const desc = String(raw.desc == null ? '' : raw.desc).trim().slice(0, 80) || buildCustomPresetDesc(topoKey, params);
      const rawId = typeof raw.id === 'string' ? raw.id.trim() : '';
      const id = /^custom_[a-zA-Z0-9_-]{3,48}$/.test(rawId)
        ? rawId
        : 'custom_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
      return {
        id,
        name,
        tag,
        desc,
        topology: topoKey,
        params,
        isCustom: true,
      };
    }

    function parseCustomPresets(rawInput) {
      let arr = rawInput;
      if (typeof rawInput === 'string') {
        if (!rawInput.trim()) return [];
        try {
          arr = JSON.parse(rawInput);
        } catch (_err) {
          return [];
        }
      }
      if (!Array.isArray(arr)) return [];
      const seen = new Set();
      const out = [];
      for (let i = 0; i < arr.length; i += 1) {
        const item = normalizeCustomPreset(arr[i]);
        if (!item || seen.has(item.id)) continue;
        seen.add(item.id);
        out.push(item);
      }
      return out;
    }

    function serializeCustomPresets(list) {
      return JSON.stringify(parseCustomPresets(Array.isArray(list) ? list : []));
    }

    return {
      TOPOLOGIES,
      CUSTOM_PRESET_TAGS,
      get FILTER_PRESETS() { return getFilterPresets(); },
      get PORT_PRESETS() { return getPortPresets(); },
      get ESD_CATALOG() { return getEsdCatalog(); },
      getFilterPresets,
      getPortPresets,
      getEsdCatalog,
      nearestE24,
      formatSI,
      sanitizeConfigForTopology,
      evalAtFreq,
      computeFilter,
      solveComponentFromTarget,
      normalizeCustomPreset,
      parseCustomPresets,
      serializeCustomPresets,
      recommendPortProtection,
      detectBoardExternalPorts,
    };
  })();
