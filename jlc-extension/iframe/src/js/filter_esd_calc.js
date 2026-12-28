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
      if (d <= 1e-300) {
        return (a[0] * a[0] + a[1] * a[1]) <= 1e-300 ? [0, 0] : [1e6, 0];
      }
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
      /** @type {[number, string][]} */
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
      const hasVal = (v) => v !== undefined && v !== null && v !== '' && Number.isFinite(Number(v));
      const num = (v, def) => {
        if (!hasVal(v)) return def;
        const n = Number(v);
        return n >= 0 ? n : def;
      };
      const pos = (v, def) => {
        if (!hasVal(v)) return def;
        const n = Number(v);
        return n > 0 ? n : def;
      };
      const rawR1 = hasVal(c.r1) ? c.r1 : (hasVal(c.R1) ? c.R1 : c.r1Ohm);
      const allowZeroR1 = topo === 'lc' || topo === 'pi_clc' || topo === 'rl_lp';
      const defR1 = topo === 'lc' || topo === 'pi_clc' ? 0.08 : (topo === 'rl_lp' ? 0.3 : 1000);
      const r1 = allowZeroR1 ? num(rawR1, defR1) : pos(rawR1, defR1);
      const rawC1 = hasVal(c.c1) ? c.c1 : (hasVal(c.C1) ? c.C1 : c.c1F);
      const c1 = pos(rawC1, topo === 'lc' || topo === 'pi_clc' || topo === 'pi_crc' ? 10e-6 : 100e-9);
      const rawR2 = hasVal(c.r2) ? c.r2 : (hasVal(c.R2) ? c.R2 : c.r2Ohm);
      const r2 = pos(rawR2, r1 > 0 ? r1 : 1000);
      const rawC2 = hasVal(c.c2) ? c.c2 : (hasVal(c.C2) ? c.C2 : c.c2F);
      const c2 = pos(rawC2, c1);
      const rawR3 = hasVal(c.r3) ? c.r3 : (hasVal(c.R3) ? c.R3 : c.r3Ohm);
      const r3 = pos(rawR3, r2);
      const rawC3 = hasVal(c.c3) ? c.c3 : (hasVal(c.C3) ? c.C3 : c.c3F);
      const c3 = pos(rawC3, c2);
      const rawL = hasVal(c.l) ? c.l : (hasVal(c.L) ? c.L : c.lH);
      const l = pos(rawL, 10e-6);
      const defRLoad = topo === 'lc' || topo === 'pi_clc' || topo === 'rl_lp' ? 10 : 0;
      const rawRLoad = hasVal(c.rLoad) ? c.rLoad : c.rLoadOhm;
      const rLoad = num(rawRLoad, defRLoad);
      const rawRSource = hasVal(c.rSource) ? c.rSource : c.rSourceOhm;
      const rSource = num(rawRSource, topo === 'pi_clc' || topo === 'pi_crc' ? 0.5 : 0);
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
        const gR = 1 / Math.max(cfg.r1, 1e-12);
        const gSh = 2 / Math.max(cfg.r1, 1e-12);
        const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
        const rSrc = cfg.rSource || 0;
        const yC = capAdmittance(cfg.c1, w, cfg);
        const yCSh = capAdmittance(2 * cfg.c1, w, cfg);
        if (!(rSrc > 0) && !(gLoad > 0) && !(cfg.cEsrMohm > 0) && !(cfg.cEslNh > 0)) {
          const w0 = 1 / (cfg.r1 * cfg.c1);
          const s2 = cMul(s, s);
          const num = cAdd(s2, [w0 * w0, 0]);
          const den = cAdd(cAdd(s2, [0, 4 * w0 * w]), [w0 * w0, 0]);
          return cDiv(num, den);
        }
        // Exact 4-node complex nodal solve for symmetric Twin-T with source & load resistances:
        // Nodes: 0 = V_in (after rSource), 1 = T1 mid (R1-R1-2C1), 2 = T2 mid (C1-C1-R1/2), 3 = V_out
        const solveComplexNodal4 = (Y, rhs) => {
          const n = 4;
          const M = Y.map((row, r) => row.map((z) => [z[0], z[1]]).concat([[rhs[r][0], rhs[r][1]]]));
          for (let col = 0; col < n; col += 1) {
            let piv = col;
            let best = cAbs(M[col][col]);
            for (let r = col + 1; r < n; r += 1) {
              const mag = cAbs(M[r][col]);
              if (mag > best) { best = mag; piv = r; }
            }
            if (piv !== col) {
              const tmp = M[col]; M[col] = M[piv]; M[piv] = tmp;
            }
            const diag = M[col][col];
            if (cAbs(diag) < 1e-30) continue;
            for (let r = col + 1; r < n; r += 1) {
              const factor = cDiv(M[r][col], diag);
              for (let k = col; k <= n; k += 1) {
                const prod = cMul(factor, M[col][k]);
                M[r][k] = [M[r][k][0] - prod[0], M[r][k][1] - prod[1]];
              }
            }
          }
          const x = Array.from({ length: n }, () => [0, 0]);
          for (let r = n - 1; r >= 0; r -= 1) {
            let sum = [M[r][n][0], M[r][n][1]];
            for (let k = r + 1; k < n; k += 1) {
              const prod = cMul(M[r][k], x[k]);
              sum = [sum[0] - prod[0], sum[1] - prod[1]];
            }
            x[r] = cAbs(M[r][r]) > 1e-30 ? cDiv(sum, M[r][r]) : [0, 0];
          }
          return x;
        };
        const gSrc = rSrc > 0 ? 1 / rSrc : 1e12;
        const Y = [
          [cAdd([gSrc + gR, 0], yC), [-gR, 0], [-yC[0], -yC[1]], [0, 0]],
          [[-gR, 0], cAdd([2 * gR, 0], yCSh), [0, 0], [-gR, 0]],
          [[-yC[0], -yC[1]], [0, 0], [gSh + 2 * yC[0], 2 * yC[1]], [-yC[0], -yC[1]]],
          [[0, 0], [-gR, 0], [-yC[0], -yC[1]], cAdd([gR + gLoad, 0], yC)],
        ];
        const rhs = [[gSrc, 0], [0, 0], [0, 0], [0, 0]];
        return solveComplexNodal4(Y, rhs)[3];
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

    // ---- Linear solver & 2x2/3x3 matrix helpers for step response ----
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

    function computeExactSteadyState(cfg) {
      const topo = cfg.topology;
      const rSrc = cfg.rSource || 0;
      if (topo === 'rc1_hp') return 0;
      if (topo === 'twin_t') {
        return cfg.rLoad > 0 ? cfg.rLoad / (cfg.rLoad + 2 * cfg.r1 + rSrc) : 1;
      }
      if (topo === 'rc2') {
        return cfg.rLoad > 0 ? cfg.rLoad / (cfg.rLoad + cfg.r1 + cfg.r2 + rSrc) : 1;
      }
      if (topo === 'rc3') {
        return cfg.rLoad > 0 ? cfg.rLoad / (cfg.rLoad + cfg.r1 + cfg.r2 + cfg.r3 + rSrc) : 1;
      }
      return cfg.rLoad > 0 ? cfg.rLoad / (cfg.rLoad + cfg.r1 + rSrc) : 1;
    }

    function evalClosedFormStep(cfg, t) {
      const topo = cfg.topology;
      const rSrc = cfg.rSource || 0;
      const rEsr = (cfg.cEsrMohm || 0) * 1e-3;

      if (topo === 'rc1_lp') {
        const rSer = cfg.r1 + rSrc;
        const rPar = cfg.rLoad > 0 ? (rSer * cfg.rLoad) / (rSer + cfg.rLoad) : rSer;
        const dcGain = cfg.rLoad > 0 ? cfg.rLoad / (rSer + cfg.rLoad) : 1;
        const rSh0 = cfg.rLoad > 0 ? (rEsr * cfg.rLoad) / (rEsr + cfg.rLoad) : rEsr;
        const v0 = rSh0 > 0 ? rSh0 / (rSer + rSh0) : 0;
        const tau = Math.max((rPar + rEsr) * cfg.c1, 1e-18);
        return dcGain + (v0 - dcGain) * Math.exp(-t / tau);
      }

      if (topo === 'rc1_hp') {
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        const v0 = rEff / Math.max(rEff + rSrc + rEsr, 1e-18);
        const tau = Math.max((rEff + rSrc + rEsr) * cfg.c1, 1e-18);
        return v0 * Math.exp(-t / tau);
      }

      if (topo === 'twin_t') {
        if (rSrc > 0 || cfg.rLoad > 0 || rEsr > 0) return null;
        const w0 = 1 / (cfg.r1 * cfg.c1);
        const s3 = Math.sqrt(3);
        const p1 = (-2 + s3) * w0;
        const p2 = (-2 - s3) * w0;
        const k = 2 / s3;
        return 1 - k * (Math.exp(p1 * t) - Math.exp(p2 * t));
      }

      return null;
    }

    function applyCapacitorEsrToRcModel(D, M0, u0, rEsr) {
      const dim = D.length;
      if (!(rEsr > 0)) {
        const outWeights = new Array(dim).fill(0);
        outWeights[dim - 1] = 1;
        return { D, M: M0, u: u0, outWeights, outDirect: 0 };
      }
      // Exact algebraic elimination for v = x + rEsr * i_C with i_C = M0 * v + u0:
      // W = (I - rEsr * M0)^(-1), D * dx/dt = (M0 * W) * x + (W * u0), v = W * x + rEsr * (W * u0)
      const H = Array.from({ length: dim }, (_, r) =>
        Array.from({ length: dim }, (_, c) => (r === c ? 1 : 0) - rEsr * M0[r][c])
      );
      const W = Array.from({ length: dim }, () => new Array(dim).fill(0));
      for (let col = 0; col < dim; col += 1) {
        const eCol = new Array(dim).fill(0);
        eCol[col] = 1;
        const wCol = solveLinearSystem(H, eCol);
        for (let r = 0; r < dim; r += 1) W[r][col] = wCol[r];
      }
      const M = Array.from({ length: dim }, (_, r) =>
        Array.from({ length: dim }, (_, c) => {
          let acc = 0;
          for (let k = 0; k < dim; k += 1) acc += M0[r][k] * W[k][c];
          return acc;
        })
      );
      const u = solveLinearSystem(H, u0);
      return {
        D,
        M,
        u,
        outWeights: W[dim - 1].slice(),
        outDirect: rEsr * u[dim - 1],
      };
    }

    function buildStateSpaceModel(cfg) {
      const topo = cfg.topology;
      const gLoad = cfg.rLoad > 0 ? 1 / cfg.rLoad : 0;
      const rSrc = cfg.rSource || 0;
      const rEsr = (cfg.cEsrMohm || 0) * 1e-3;

      if (topo === 'rc2') {
        const g1 = 1 / (cfg.r1 + rSrc);
        const g2 = 1 / cfg.r2;
        return applyCapacitorEsrToRcModel(
          [cfg.c1, cfg.c2],
          [
            [-(g1 + g2), g2],
            [g2, -(g2 + gLoad)],
          ],
          [g1, 0],
          rEsr,
        );
      }

      if (topo === 'rc3') {
        const g1 = 1 / (cfg.r1 + rSrc);
        const g2 = 1 / cfg.r2;
        const g3 = 1 / cfg.r3;
        return applyCapacitorEsrToRcModel(
          [cfg.c1, cfg.c2, cfg.c3],
          [
            [-(g1 + g2), g2, 0],
            [g2, -(g2 + g3), g3],
            [0, g3, -(g3 + gLoad)],
          ],
          [g1, 0, 0],
          rEsr,
        );
      }

      if (topo === 'lc' || topo === 'rl_lp' || (topo === 'pi_clc' && !(rSrc > 0))) {
        const cShunt = topo === 'pi_clc' ? cfg.c2 : cfg.c1;
        const rSer = cfg.r1 + (topo === 'pi_clc' ? 0 : rSrc);
        const d2 = 1 + gLoad * rEsr;
        return {
          D: [cfg.l, cShunt],
          M: [
            [-(rSer + rEsr / d2), -1 / d2],
            [1 / d2, -gLoad / d2],
          ],
          u: [1, 0],
          outWeights: [rEsr / d2, 1 / d2],
          outDirect: 0,
        };
      }

      if (topo === 'pi_clc') {
        const gSrc = 1 / rSrc;
        const d1 = 1 + gSrc * rEsr;
        const d2 = 1 + gLoad * rEsr;
        return {
          D: [cfg.c1, cfg.l, cfg.c2],
          M: [
            [-gSrc / d1, -1 / d1, 0],
            [1 / d1, -(cfg.r1 + rEsr / d1 + rEsr / d2), -1 / d2],
            [0, 1 / d2, -gLoad / d2],
          ],
          u: [gSrc / d1, (gSrc * rEsr) / d1, 0],
          outWeights: [0, rEsr / d2, 1 / d2],
          outDirect: 0,
        };
      }

      if (topo === 'twin_t') {
        // Exact 3-capacitor state-space model for symmetric Twin-T with R_source, R_load & ESR:
        // States: x = [u1, u2, u3] across C_a = 2*C1 (shunt at mid node V_a),
        // C_b1 = C1 (V_in - V_b), and C_b2 = C1 (V_b - V_out).
        const c1 = cfg.c1;
        const r1 = Math.max(cfg.r1, 1e-12);
        const gR = 1 / r1;
        const gSh = 2 / r1;
        const r1Esr = 0.5 * rEsr;
        const r2Esr = rEsr;
        const r3Esr = rEsr;
        // Solve algebraic node voltages V = [V_in, V_a, V_b, V_out] and capacitor currents I_C = [i1, i2, i3]
        // as linear functions of state x = [u1, u2, u3] and unit step input V_s = 1:
        // Unknowns z = [V_in, V_a, V_b, V_out, i1, i2, i3] (7x7 linear system solved once)
        const hasSrc = rSrc > 0;
        const gSrc = hasSrc ? 1 / rSrc : 0;
        const A7 = Array.from({ length: 7 }, () => new Array(7).fill(0));
        if (hasSrc) {
          // KCL at V_in: gSrc*(V_in - V_s) + gR*(V_in - V_a) + i2 = 0
          A7[0][0] = gSrc + gR; A7[0][1] = -gR; A7[0][5] = 1;
        } else {
          // V_in = V_s
          A7[0][0] = 1;
        }
        // KCL at V_a: gR*(V_a - V_in) + gR*(V_a - V_out) + i1 = 0
        A7[1][0] = -gR; A7[1][1] = 2 * gR; A7[1][3] = -gR; A7[1][4] = 1;
        // KCL at V_b: -i2 + i3 + gSh*V_b = 0
        A7[2][2] = gSh; A7[2][5] = -1; A7[2][6] = 1;
        // KCL at V_out: gR*(V_out - V_a) - i3 + gLoad*V_out = 0
        A7[3][1] = -gR; A7[3][3] = gR + gLoad; A7[3][6] = -1;
        // Constitutive capacitor branch laws (with series ESR):
        // V_a - r1Esr * i1 = u1
        A7[4][1] = 1; A7[4][4] = -r1Esr;
        // V_in - V_b - r2Esr * i2 = u2
        A7[5][0] = 1; A7[5][2] = -1; A7[5][5] = -r2Esr;
        // V_b - V_out - r3Esr * i3 = u3
        A7[6][2] = 1; A7[6][3] = -1; A7[6][6] = -r3Esr;

        // Basis columns for u1=1, u2=1, u3=1, and Vs=1
        const zCols = [
          solveLinearSystem(A7, [0, 0, 0, 0, 1, 0, 0]),
          solveLinearSystem(A7, [0, 0, 0, 0, 0, 1, 0]),
          solveLinearSystem(A7, [0, 0, 0, 0, 0, 0, 1]),
        ];
        const zVs = solveLinearSystem(A7, [hasSrc ? gSrc : 1, 0, 0, 0, 0, 0, 0]);
        return {
          D: [2 * c1, c1, c1],
          M: [
            [zCols[0][4], zCols[1][4], zCols[2][4]],
            [zCols[0][5], zCols[1][5], zCols[2][5]],
            [zCols[0][6], zCols[1][6], zCols[2][6]],
          ],
          u: [zVs[4], zVs[5], zVs[6]],
          outWeights: [zCols[0][3], zCols[1][3], zCols[2][3]],
          outDirect: zVs[3],
        };
      }

      // pi_crc
      if (!(rSrc > 0)) {
        const g1 = 1 / cfg.r1;
        return applyCapacitorEsrToRcModel([cfg.c2], [[-(g1 + gLoad)]], [g1], rEsr);
      }
      const gSrc = 1 / rSrc;
      const g1 = 1 / cfg.r1;
      return applyCapacitorEsrToRcModel(
        [cfg.c1, cfg.c2],
        [
          [-(gSrc + g1), g1],
          [g1, -(g1 + gLoad)],
        ],
        [gSrc, 0],
        rEsr,
      );
    }

    function analyzeStateSpaceModes(model) {
      const dim = model.D.length;
      const A = model.M.map((row, r) => row.map((val) => val / model.D[r]));

      if (dim === 1) {
        const rawRate = Math.max(0, -A[0][0]);
        const rate = Math.max(1e-12, rawRate);
        return { rawMinDecayRate: rawRate, minDecayRate: rate, tauEnv: 1 / rate, maxOscOmega: 0, maxModeMag: rate };
      }

      if (dim === 2) {
        const tr = A[0][0] + A[1][1];
        const det = A[0][0] * A[1][1] - A[0][1] * A[1][0];
        const disc = tr * tr - 4 * det;
        if (disc >= 0) {
          const root = Math.sqrt(disc);
          const lFast = 0.5 * (tr - root);
          const lSlow = Math.abs(lFast) > 1e-30 ? det / lFast : 0.5 * (tr + root);
          const rawRate = Math.max(0, Math.min(-lSlow, -lFast));
          const minDecayRate = Math.max(1e-12, rawRate);
          return {
            rawMinDecayRate: rawRate,
            minDecayRate,
            tauEnv: 1 / minDecayRate,
            maxOscOmega: 0,
            maxModeMag: Math.max(Math.abs(lFast), Math.abs(lSlow)),
          };
        }
        const rawAlpha = Math.max(0, -0.5 * tr);
        const alpha = Math.max(1e-12, rawAlpha);
        const omegaD = 0.5 * Math.sqrt(-disc);
        return {
          rawMinDecayRate: rawAlpha,
          minDecayRate: alpha,
          tauEnv: 1 / alpha,
          maxOscOmega: omegaD,
          maxModeMag: Math.hypot(alpha, omegaD),
        };
      }

      // dim === 3: exact Cardano eigenvalues of P(lambda) = lambda^3 + a2*lambda^2 + a1*lambda + a0 = 0
      const a2 = -(A[0][0] + A[1][1] + A[2][2]);
      const m01 = A[0][0] * A[1][1] - A[0][1] * A[1][0];
      const m02 = A[0][0] * A[2][2] - A[0][2] * A[2][0];
      const m12 = A[1][1] * A[2][2] - A[1][2] * A[2][1];
      const a1 = m01 + m02 + m12;
      const det3 =
        A[0][0] * (A[1][1] * A[2][2] - A[1][2] * A[2][1]) -
        A[0][1] * (A[1][0] * A[2][2] - A[1][2] * A[2][0]) +
        A[0][2] * (A[1][0] * A[2][1] - A[1][1] * A[2][0]);
      const a0 = -det3;

      const p = a1 - (a2 * a2) / 3;
      const q = (2 * a2 * a2 * a2) / 27 - (a2 * a1) / 3 + a0;
      const delta = (q * q) / 4 + (p * p * p) / 27;

      let rawMinDecayRate = Infinity;
      let minDecayRate = Infinity;
      let maxOscOmega = 0;
      let maxModeMag = 0;

      if (delta > 0) {
        const sqrtD = Math.sqrt(delta);
        const uC = Math.cbrt(-0.5 * q + sqrtD);
        const vC = Math.cbrt(-0.5 * q - sqrtD);
        const real1 = uC + vC - a2 / 3;
        const realPair = -0.5 * (uC + vC) - a2 / 3;
        const imagPair = 0.5 * Math.sqrt(3) * Math.abs(uC - vC);
        rawMinDecayRate = Math.max(0, Math.min(-real1, -realPair));
        minDecayRate = Math.max(1e-12, rawMinDecayRate);
        maxOscOmega = imagPair;
        maxModeMag = Math.max(Math.abs(real1), Math.hypot(realPair, imagPair));
      } else {
        const r = Math.sqrt(Math.max(0, -p / 3));
        const cosArg = r > 1e-30 ? Math.max(-1, Math.min(1, -q / (2 * r * r * r))) : 0;
        const theta = Math.acos(cosArg);
        for (let k = 0; k < 3; k += 1) {
          const lam = 2 * r * Math.cos((theta + TWO_PI * k) / 3) - a2 / 3;
          const rawDecay = Math.max(0, -lam);
          if (rawDecay < rawMinDecayRate) rawMinDecayRate = rawDecay;
          if (Math.abs(lam) > maxModeMag) maxModeMag = Math.abs(lam);
        }
        minDecayRate = Math.max(1e-12, rawMinDecayRate);
      }

      if (!Number.isFinite(minDecayRate) || minDecayRate <= 0) minDecayRate = 1e-6;
      return {
        rawMinDecayRate: Number.isFinite(rawMinDecayRate) ? rawMinDecayRate : minDecayRate,
        minDecayRate,
        tauEnv: 1 / minDecayRate,
        maxOscOmega,
        maxModeMag,
      };
    }

    function simulateStepResponse(cfg, tEnd, numPoints, cachedModel) {
      const pts = [];
      const N = Math.max(40, numPoints || 120);
      const dt = tEnd / N;
      const topo = cfg.topology;

      // Exact closed-form for 1st-order & ideal unloaded Twin-T
      if (topo === 'rc1_lp' || topo === 'rc1_hp' ||
          (topo === 'twin_t' && !((cfg.rSource || 0) > 0) && !(cfg.rLoad > 0) && !((cfg.cEsrMohm || 0) > 0))) {
        for (let i = 0; i <= N; i += 1) {
          const t = i * dt;
          pts.push({ tS: t, v: evalClosedFormStep(cfg, t) });
        }
        return pts;
      }

      // State-space Crank-Nicolson with pre-inverted step transition x_{k+1} = P * x_k + q
      const model = cachedModel || buildStateSpaceModel(cfg);
      const { D, M, u, outWeights, outDirect } = model;
      const dim = u.length;
      const subSteps = 4;
      const h = dt / subSteps;
      const lhs = Array.from({ length: dim }, (_, r) =>
        Array.from({ length: dim }, (_, c) => (r === c ? D[r] : 0) - 0.5 * h * M[r][c])
      );
      const rhsMat = Array.from({ length: dim }, (_, r) =>
        Array.from({ length: dim }, (_, c) => (r === c ? D[r] : 0) + 0.5 * h * M[r][c])
      );

      // Invert lhs once by solving lhs * col_j = e_j
      const P = Array.from({ length: dim }, () => new Array(dim).fill(0));
      for (let col = 0; col < dim; col += 1) {
        const rhsCol = Array.from({ length: dim }, (_, r) => rhsMat[r][col]);
        const pCol = solveLinearSystem(lhs, rhsCol);
        for (let r = 0; r < dim; r += 1) P[r][col] = pCol[r];
      }
      const q = solveLinearSystem(
        lhs,
        u.map((uk) => h * uk),
      );

      let x = new Array(dim).fill(0);
      pts.push({ tS: 0, v: outDirect || 0 });
      for (let i = 1; i <= N; i += 1) {
        for (let s = 0; s < subSteps; s += 1) {
          if (dim === 2) {
            const nx0 = P[0][0] * x[0] + P[0][1] * x[1] + q[0];
            const nx1 = P[1][0] * x[0] + P[1][1] * x[1] + q[1];
            x[0] = nx0;
            x[1] = nx1;
          } else if (dim === 3) {
            const nx0 = P[0][0] * x[0] + P[0][1] * x[1] + P[0][2] * x[2] + q[0];
            const nx1 = P[1][0] * x[0] + P[1][1] * x[1] + P[1][2] * x[2] + q[1];
            const nx2 = P[2][0] * x[0] + P[2][1] * x[1] + P[2][2] * x[2] + q[2];
            x[0] = nx0;
            x[1] = nx1;
            x[2] = nx2;
          } else {
            x[0] = P[0][0] * x[0] + q[0];
          }
        }
        let vOut = outDirect || 0;
        for (let c = 0; c < dim; c += 1) vOut += outWeights[c] * x[c];
        pts.push({ tS: i * dt, v: vOut });
      }
      return pts;
    }

    function findSettlingTimeFromPoints(pts, ySs, refAmp, relTol) {
      if (!pts || pts.length < 2 || !(refAmp > 0) || !(relTol > 0)) return 0;
      const band = relTol * refAmp;
      const lastIdx = pts.length - 1;
      if (Math.abs(pts[lastIdx].v - ySs) > band) {
        return null; // Did not permanently settle within simulated horizon
      }
      let exitIdx = -1;
      for (let i = lastIdx - 1; i >= 0; i -= 1) {
        if (Math.abs(pts[i].v - ySs) > band) {
          exitIdx = i;
          break;
        }
      }
      if (exitIdx < 0) return 0;
      const p0 = pts[exitIdx];
      const p1 = pts[exitIdx + 1];
      const e0 = p0.v - ySs;
      const e1 = p1.v - ySs;
      let frac = 1;
      if (e0 > band) {
        frac = (e0 - band) / Math.max(e0 - e1, 1e-30);
      } else if (e0 < -band) {
        frac = (-e0 - band) / Math.max(e1 - e0, 1e-30);
      }
      frac = Math.max(0, Math.min(1, frac));
      return p0.tS + frac * (p1.tS - p0.tS);
    }

    function solveMonotonicCrossing(evalFn, tLo, tHi, targetV, increasing) {
      let lo = tLo;
      let hi = tHi;
      for (let iter = 0; iter < 56; iter += 1) {
        const mid = 0.5 * (lo + hi);
        const val = evalFn(mid);
        if ((increasing && val < targetV) || (!increasing && val > targetV)) {
          lo = mid;
        } else {
          hi = mid;
        }
      }
      return 0.5 * (lo + hi);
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

    function resolvePassbandDb(cfg, f0Hz) {
      if (cfg.topology === 'rc1_hp') {
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        const rEsr = (cfg.cEsrMohm || 0) * 1e-3;
        const midGain = rEff / Math.max(rEff + (cfg.rSource || 0) + rEsr, 1e-18);
        if (cfg.cEslNh > 0) {
          return midGain > 1e-6 ? 20 * Math.log10(midGain) : -120;
        }
        return evalAtFreq(cfg, Math.min(1e10, f0Hz * 1e4)).magDb;
      }
      return evalAtFreq(cfg, Math.max(1e-3, f0Hz * 1e-4)).magDb;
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

      const rSrc = cfg.rSource || 0;
      const rEsr = (cfg.cEsrMohm || 0) * 1e-3;

      if (topo === 'rc1_lp') {
        const rSer = cfg.r1 + rSrc;
        const rPar = cfg.rLoad > 0 ? (rSer * cfg.rLoad) / (rSer + cfg.rLoad) : rSer;
        f0Hz = 1 / (TWO_PI * Math.max((rPar + rEsr) * cfg.c1, 1e-18));
        rolloffDbDec = -20;
      } else if (topo === 'rc1_hp') {
        const rEff = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        f0Hz = 1 / (TWO_PI * Math.max((rEff + rSrc + rEsr) * cfg.c1, 1e-18));
        rolloffDbDec = 20;
      } else if (topo === 'rc2') {
        const r1Ser = cfg.r1 + rSrc;
        const tauSum = r1Ser * cfg.c1 + cfg.r2 * cfg.c2 + r1Ser * cfg.c2;
        f0Hz = 1 / (TWO_PI * Math.max(tauSum, 1e-18));
        rolloffDbDec = -40;
      } else if (topo === 'rc3') {
        const r1Ser = cfg.r1 + rSrc;
        const tauSum = r1Ser * (cfg.c1 + cfg.c2 + cfg.c3) + cfg.r2 * (cfg.c2 + cfg.c3) + cfg.r3 * cfg.c3;
        f0Hz = 1 / (TWO_PI * Math.max(tauSum, 1e-18));
        rolloffDbDec = -60;
      } else if (topo === 'lc' || topo === 'rl_lp') {
        f0Hz = 1 / (TWO_PI * Math.sqrt(cfg.l * cfg.c1));
        const z0 = Math.sqrt(cfg.l / cfg.c1);
        const damping = (cfg.rLoad > 0 ? z0 / cfg.rLoad : 0) + (cfg.r1 + rSrc + rEsr) / z0;
        qFactor = damping > 1e-9 ? Math.min(1 / damping, 1e4) : 1e4;
        rolloffDbDec = -40;
      } else if (topo === 'pi_clc') {
        f0Hz = 1 / (TWO_PI * Math.sqrt(cfg.l * cfg.c2));
        const z0 = Math.sqrt(cfg.l / cfg.c2);
        const damping = (cfg.rLoad > 0 ? z0 / cfg.rLoad : 0) + (cfg.r1 + rSrc + rEsr) / z0;
        qFactor = damping > 1e-9 ? Math.min(1 / damping, 1e4) : 1e4;
        rolloffDbDec = rSrc > 0 ? -60 : -40;
      } else if (topo === 'pi_crc') {
        f0Hz = 1 / (TWO_PI * Math.max((cfg.r1 + rEsr) * cfg.c2, 1e-18));
        rolloffDbDec = rSrc > 0 ? -40 : -20;
      } else if (topo === 'twin_t') {
        f0Hz = 1 / (TWO_PI * cfg.r1 * cfg.c1);
        qFactor = 0.25;
        rolloffDbDec = 0;
      }

      const passbandDb = resolvePassbandDb(cfg, f0Hz);

      let fcHz = f0Hz;
      if (topo === 'twin_t') {
        fcHz = f0Hz;
      } else if ((topo === 'rc1_lp' || topo === 'rc1_hp') && !(cfg.cEsrMohm > 0) && !(cfg.cEslNh > 0)) {
        fcHz = f0Hz;
      } else {
        fcHz = findCutoffHz(cfg, f0Hz, passbandDb, topo === 'rc1_hp');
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

      // Time-domain metrics & step response (computed directly from true topology step response y(t))
      const tauS = 1 / (TWO_PI * Math.max(fcHz, 1e-6));
      const TOL_99 = 0.01;
      const TOL_12BIT = 1 / 4096;
      const TOL_16BIT = 1 / 65536;

      const steadyStateV = computeExactSteadyState(cfg);
      let refAmp = Math.abs(steadyStateV);
      if (topo === 'rc1_hp') {
        const rEffHp = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        const rEsrHp = (cfg.cEsrMohm || 0) * 1e-3;
        refAmp = rEffHp / Math.max(rEffHp + (cfg.rSource || 0) + rEsrHp, 1e-18);
      }

      let tauEnv = tauS;
      let maxOscOmega = 0;
      let undamped = false;
      let ssModel = null;
      let settle99S = 0;
      let settle12BitS = 0;
      let settle16BitS = 0;
      let riseTime10_90S = null;
      let riseTimeApplicable = true;
      let riseTimeMode = 'rise_10_90';
      let notchRecovery90S = null;
      let decayTime90_10S = null;

      if (topo === 'rc1_lp') {
        const rSer = cfg.r1 + rSrc;
        const rPar = cfg.rLoad > 0 ? (rSer * cfg.rLoad) / (rSer + cfg.rLoad) : rSer;
        tauEnv = Math.max((rPar + rEsr) * cfg.c1, 1e-18);
        const fn = (t) => evalClosedFormStep(cfg, t);
        const v0 = fn(0);
        const frac0 = steadyStateV > 1e-12 ? Math.max(0, 1 - v0 / steadyStateV) : 1;
        settle99S = frac0 <= TOL_99 ? 0 : solveMonotonicCrossing(fn, 0, 30 * tauEnv, steadyStateV * (1 - TOL_99), true);
        settle12BitS = frac0 <= TOL_12BIT ? 0 : solveMonotonicCrossing(fn, 0, 30 * tauEnv, steadyStateV * (1 - TOL_12BIT), true);
        settle16BitS = frac0 <= TOL_16BIT ? 0 : solveMonotonicCrossing(fn, 0, 30 * tauEnv, steadyStateV * (1 - TOL_16BIT), true);
        const t10 = v0 >= 0.1 * steadyStateV ? 0 : solveMonotonicCrossing(fn, 0, 10 * tauEnv, 0.1 * steadyStateV, true);
        const t90 = v0 >= 0.9 * steadyStateV ? 0 : solveMonotonicCrossing(fn, 0, 10 * tauEnv, 0.9 * steadyStateV, true);
        riseTime10_90S = Math.max(0, t90 - t10);
      } else if (topo === 'rc1_hp') {
        const rEffHp = cfg.rLoad > 0 ? (cfg.r1 * cfg.rLoad) / (cfg.r1 + cfg.rLoad) : cfg.r1;
        tauEnv = Math.max((rEffHp + rSrc + rEsr) * cfg.c1, 1e-18);
        const fn = (t) => evalClosedFormStep(cfg, t);
        settle99S = solveMonotonicCrossing(fn, 0, 30 * tauEnv, refAmp * TOL_99, false);
        settle12BitS = solveMonotonicCrossing(fn, 0, 30 * tauEnv, refAmp * TOL_12BIT, false);
        settle16BitS = solveMonotonicCrossing(fn, 0, 30 * tauEnv, refAmp * TOL_16BIT, false);
        const t90d = solveMonotonicCrossing(fn, 0, 10 * tauEnv, 0.9 * refAmp, false);
        const t10d = solveMonotonicCrossing(fn, 0, 10 * tauEnv, 0.1 * refAmp, false);
        decayTime90_10S = Math.max(0, t10d - t90d);
        riseTime10_90S = null;
        riseTimeApplicable = false;
        riseTimeMode = 'hp_decay_90_10';
      } else if (topo === 'twin_t' && !(rSrc > 0) && !(cfg.rLoad > 0) && !(rEsr > 0)) {
        // Unloaded symmetric Twin-T notch: y(0+) = 1, dips to ~0.134 at t_min, then recovers monotonically to 1
        const w0 = 1 / (cfg.r1 * cfg.c1);
        tauEnv = (2 + Math.sqrt(3)) / w0;
        const tMin = Math.log(7 + 4 * Math.sqrt(3)) / (2 * Math.sqrt(3) * w0);
        const fn = (t) => evalClosedFormStep(cfg, t);
        settle99S = solveMonotonicCrossing(fn, tMin, 30 * tauEnv, steadyStateV * (1 - TOL_99), true);
        settle12BitS = solveMonotonicCrossing(fn, tMin, 30 * tauEnv, steadyStateV * (1 - TOL_12BIT), true);
        settle16BitS = solveMonotonicCrossing(fn, tMin, 30 * tauEnv, steadyStateV * (1 - TOL_16BIT), true);
        notchRecovery90S = solveMonotonicCrossing(fn, tMin, 15 * tauEnv, steadyStateV * 0.9, true);
        riseTime10_90S = null;
        riseTimeApplicable = false;
        riseTimeMode = 'notch_recovery_90';
      } else {
        if (topo === 'twin_t') {
          const rSrcEff = rSrc > 0 ? rSrc : 0;
          const v0Twin = cfg.rLoad > 0 ? cfg.rLoad / (cfg.rLoad + rSrcEff) : 1;
          refAmp = Math.max(Math.abs(steadyStateV), Math.abs(v0Twin), 1e-6);
          riseTimeApplicable = false;
          riseTimeMode = 'notch_recovery_90';
        }
        ssModel = buildStateSpaceModel(cfg);
        const modes = analyzeStateSpaceModes(ssModel);
        tauEnv = modes.tauEnv;
        maxOscOmega = modes.maxOscOmega;
        undamped = maxOscOmega > 0 && modes.rawMinDecayRate <= 1e-10 * maxOscOmega;

        const oscPeriod = maxOscOmega > 0 ? TWO_PI / maxOscOmega : 0;
        if (undamped) {
          settle99S = null;
          settle12BitS = null;
          settle16BitS = null;
          const risePts = simulateStepResponse(cfg, oscPeriod * 1.5, 400, ssModel);
          let t10 = null;
          let t90 = null;
          for (let i = 1; i < risePts.length; i += 1) {
            const prev = risePts[i - 1].v / steadyStateV;
            const cur = risePts[i].v / steadyStateV;
            if (t10 == null && prev < 0.1 && cur >= 0.1) {
              const frac = (0.1 - prev) / Math.max(cur - prev, 1e-12);
              t10 = risePts[i - 1].tS + frac * (risePts[i].tS - risePts[i - 1].tS);
            }
            if (t90 == null && prev < 0.9 && cur >= 0.9) {
              const frac = (0.9 - prev) / Math.max(cur - prev, 1e-12);
              t90 = risePts[i - 1].tS + frac * (risePts[i].tS - risePts[i - 1].tS);
              break;
            }
          }
          riseTime10_90S = t10 != null && t90 != null && t90 >= t10 ? t90 - t10 : 2.1972 * tauS;
        } else {
          let tKpiEnd = Math.max(28 * tauEnv, 15 * tauS, 1e-9);
          const MAX_KPI_STEPS = 120000;
          let kpiSteps = 1200;
          if (oscPeriod > 0) {
            const desiredOscSteps = Math.ceil((tKpiEnd / oscPeriod) * 64);
            if (desiredOscSteps <= MAX_KPI_STEPS) {
              kpiSteps = Math.max(kpiSteps, desiredOscSteps);
            } else {
              // Ultra-high-Q nearly lossless tank: simulate 3,000 crisp cycles at 40 pts/cycle
              tKpiEnd = (MAX_KPI_STEPS / 40) * oscPeriod;
              kpiSteps = MAX_KPI_STEPS;
            }
          }
          const fastTau = Math.max(Math.min(tauS, tauEnv), tKpiEnd / 20000);
          kpiSteps = Math.min(MAX_KPI_STEPS, Math.max(kpiSteps, Math.ceil(tKpiEnd / (fastTau / 32))));

          const kpiPts = simulateStepResponse(cfg, tKpiEnd, kpiSteps, ssModel);

          const fallbackEnvSettle = (tol) => {
            const wn = Math.hypot(modes.minDecayRate, maxOscOmega);
            const sinPhi = wn > 0 && maxOscOmega > 0 ? Math.max(0.1, maxOscOmega / wn) : 1;
            return Math.log(1 / (tol * sinPhi)) * tauEnv;
          };

          const s99 = findSettlingTimeFromPoints(kpiPts, steadyStateV, refAmp, TOL_99);
          const s12 = findSettlingTimeFromPoints(kpiPts, steadyStateV, refAmp, TOL_12BIT);
          const s16 = findSettlingTimeFromPoints(kpiPts, steadyStateV, refAmp, TOL_16BIT);
          settle99S = s99 != null ? s99 : fallbackEnvSettle(TOL_99);
          settle12BitS = s12 != null ? s12 : fallbackEnvSettle(TOL_12BIT);
          settle16BitS = s16 != null ? s16 : fallbackEnvSettle(TOL_16BIT);

          if (topo === 'twin_t') {
            riseTime10_90S = null;
            let minIdx = 0;
            for (let i = 1; i < kpiPts.length; i += 1) {
              if (kpiPts[i].v < kpiPts[minIdx].v) minIdx = i;
            }
            const target90 = steadyStateV * 0.9;
            notchRecovery90S = 0;
            for (let i = Math.max(1, minIdx); i < kpiPts.length; i += 1) {
              if (kpiPts[i - 1].v < target90 && kpiPts[i].v >= target90) {
                const frac = (target90 - kpiPts[i - 1].v) / Math.max(kpiPts[i].v - kpiPts[i - 1].v, 1e-12);
                notchRecovery90S = kpiPts[i - 1].tS + frac * (kpiPts[i].tS - kpiPts[i - 1].tS);
                break;
              }
            }
          } else if (refAmp > 1e-6) {
            const tRiseEnd = oscPeriod > 0 ? Math.min(tKpiEnd, oscPeriod * 1.5) : Math.min(tKpiEnd, Math.max(tauEnv * 6, tauS * 8));
            const risePts = tKpiEnd > tRiseEnd * 40
              ? simulateStepResponse(cfg, tRiseEnd, 600, ssModel)
              : kpiPts;
            let t10 = risePts[0].v / steadyStateV >= 0.1 ? 0 : null;
            let t90 = risePts[0].v / steadyStateV >= 0.9 ? 0 : null;
            for (let i = 1; i < risePts.length; i += 1) {
              const prev = risePts[i - 1].v / steadyStateV;
              const cur = risePts[i].v / steadyStateV;
              if (t10 == null && prev < 0.1 && cur >= 0.1) {
                const frac = (0.1 - prev) / Math.max(cur - prev, 1e-12);
                t10 = risePts[i - 1].tS + frac * (risePts[i].tS - risePts[i - 1].tS);
              }
              if (t90 == null && prev < 0.9 && cur >= 0.9) {
                const frac = (0.9 - prev) / Math.max(cur - prev, 1e-12);
                t90 = risePts[i - 1].tS + frac * (risePts[i].tS - risePts[i - 1].tS);
                break;
              }
            }
            riseTime10_90S = t10 != null && t90 != null && t90 >= t10 ? t90 - t10 : 2.1972 * tauS;
          } else {
            riseTime10_90S = 2.1972 * tauS;
          }
        }
      }

      // Choose sensible plot horizon so plotted step response is visually crisp & consistent with KPIs
      let tEnd;
      if (undamped && maxOscOmega > 0) {
        tEnd = Math.max(6 * (TWO_PI / maxOscOmega), 1e-9);
      } else {
        tEnd = Math.max((settle12BitS > 0 ? settle12BitS * 1.12 : tauEnv * 10), tauS * 10, 1e-9);
        if (maxOscOmega > 0 && (qFactor || 0) > 0.8) {
          const oscPeriod = TWO_PI / maxOscOmega;
          const maxPlotWindow = Math.max(12 * oscPeriod, tauS * 10);
          if (tEnd > maxPlotWindow) {
            tEnd = maxPlotWindow;
          }
        }
      }
      let plotPointsCount = 240;
      if (maxOscOmega > 0) {
        const oscPeriod = TWO_PI / maxOscOmega;
        plotPointsCount = Math.max(280, Math.min(600, Math.ceil((tEnd / oscPeriod) * 40)));
      } else if (topo === 'twin_t') {
        plotPointsCount = 360;
      }
      const stepPoints = simulateStepResponse(cfg, tEnd, plotPointsCount, ssModel);
      const settle12BitBeyondPlot = Number.isFinite(settle12BitS) && settle12BitS > tEnd * 1.001;

      return {
        config: cfg,
        topologyLabel: TOPOLOGIES[topo].label,
        fcHz,
        f0Hz,
        peakFreqHz,
        passbandDb,
        notchDepthDb: topo === 'twin_t' ? evalAtFreq(cfg, f0Hz).magDb : null,
        tauS,
        tauEnvelopeS: tauEnv,
        undamped,
        steadyStateV,
        stepWindowS: tEnd,
        settle12BitBeyondPlot,
        riseTime10_90S,
        riseTimeApplicable,
        riseTimeMode,
        notchRecovery90S,
        decayTime90_10S,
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

    function candidateE24Around(val) {
      if (!Number.isFinite(val) || val <= 0) return [];
      const exp = Math.floor(Math.log10(val));
      const cands = [];
      for (let shift = -1; shift <= 1; shift += 1) {
        const scale = Math.pow(10, exp + shift);
        for (let i = 0; i < E24_MANTISSAS.length; i += 1) {
          cands.push(Number((E24_MANTISSAS[i] * scale).toPrecision(3)));
        }
      }
      cands.sort((a, b) => Math.abs(a - val) - Math.abs(b - val));
      return cands.slice(0, 4);
    }

    function solveComponentFromTarget(topology, targetFreqHz, fixedC_F, rawCfg) {
      const topo = TOPOLOGIES[topology] ? topology : 'rc1_lp';
      const f = Number(targetFreqHz);
      const baseCfg = rawCfg && typeof rawCfg === 'object'
        ? normalizeCfg(Object.assign({}, rawCfg, { topology: topo }))
        : null;
      const cFromCfg = baseCfg
        ? ((topo === 'pi_clc' || topo === 'pi_crc') ? baseCfg.c2 : baseCfg.c1)
        : NaN;
      const c = (topo === 'pi_clc' || topo === 'pi_crc') && Number.isFinite(cFromCfg) && cFromCfg > 0
        ? cFromCfg
        : (Number(fixedC_F) > 0 ? Number(fixedC_F) : cFromCfg);
      if (!Number.isFinite(f) || f <= 0 || !Number.isFinite(c) || c <= 0) {
        return null;
      }
      const fmtSignedPct = (pct) => {
        if (!Number.isFinite(pct)) return '0.0%';
        const rounded = Math.abs(pct) < 0.05 ? 0 : pct;
        return (rounded > 0 ? '+' : '') + rounded.toFixed(1) + '%';
      };

      if (topo === 'lc' || topo === 'pi_clc' || topo === 'rl_lp') {
        const exactL_H = 1 / (Math.pow(TWO_PI * f, 2) * c);
        const e24L_H = nearestE24(exactL_H);
        const actualFreqHz = 1 / (TWO_PI * Math.sqrt(e24L_H * c));
        const errorPct = ((actualFreqHz - f) / f) * 100;
        const cLabel = topo === 'pi_clc' && baseCfg ? 'C2=' : 'C=';
        return {
          topology: topo,
          targetFreqHz: f,
          solvedParam: 'l',
          exactL_H,
          e24L_H,
          exactR_Ohm: null,
          e24R_Ohm: null,
          actualFreqHz,
          errorPct,
          summary:
            '目标 ' + formatSI(f, 'Hz') + ' + ' + cLabel + formatSI(c, 'F') +
            ' → 推荐电感 L=' + formatSI(e24L_H, 'H') +
            '（E24，实际 f0=' + formatSI(actualFreqHz, 'Hz') +
            '，偏差 ' + fmtSignedPct(errorPct) + '）',
        };
      }

      // Twin-T notch center frequency is strictly f0 = 1 / (2*pi*R1*C1) regardless of loading
      if (topo === 'twin_t') {
        const c1Use = baseCfg ? baseCfg.c1 : c;
        const exactR_Ohm = 1 / (TWO_PI * f * c1Use);
        const e24R_Ohm = nearestE24(exactR_Ohm);
        const actualFreqHz = 1 / (TWO_PI * e24R_Ohm * c1Use);
        const errorPct = ((actualFreqHz - f) / f) * 100;
        return {
          topology: topo,
          targetFreqHz: f,
          solvedParam: 'r1',
          exactR_Ohm,
          e24R_Ohm,
          exactL_H: null,
          e24L_H: null,
          actualFreqHz,
          errorPct,
          summary:
            '目标 ' + formatSI(f, 'Hz') + ' + C=' + formatSI(c1Use, 'F') +
            ' → 推荐电阻 R=' + formatSI(e24R_Ohm, 'Ω') +
            '（E24，实际 f0=' + formatSI(actualFreqHz, 'Hz') +
            '，偏差 ' + fmtSignedPct(errorPct) + '）',
        };
      }

      // Check whether full-circuit -3 dB numerical inversion is needed (unequal C1/C2/C3, pi_crc, or non-zero R_source/R_load/ESR/ESL)
      const needsFullSolve = Boolean(baseCfg) && (
        topo === 'pi_crc' ||
        baseCfg.rSource > 0 ||
        baseCfg.rLoad > 0 ||
        baseCfg.cEsrMohm > 0 ||
        baseCfg.cEslNh > 0 ||
        (topo === 'rc2' && Math.abs(baseCfg.c2 - baseCfg.c1) > 1e-18 * Math.max(baseCfg.c1, baseCfg.c2)) ||
        (topo === 'rc3' && (
          Math.abs(baseCfg.c2 - baseCfg.c1) > 1e-18 * Math.max(baseCfg.c1, baseCfg.c2) ||
          Math.abs(baseCfg.c3 - baseCfg.c1) > 1e-18 * Math.max(baseCfg.c1, baseCfg.c3)
        ))
      );

      if (needsFullSolve) {
        const isHp = topo === 'rc1_hp';
        const cfgWithR = (rVal) => {
          if (topo === 'rc3') return Object.assign({}, baseCfg, { r1: rVal, r2: rVal, r3: rVal });
          if (topo === 'rc2') return Object.assign({}, baseCfg, { r1: rVal, r2: rVal });
          return Object.assign({}, baseCfg, { r1: rVal });
        };
        const evalFcOfR = (rVal) => {
          const cTest = cfgWithR(rVal);
          const fSeed = Math.max(1e-4, Math.min(1e10, 1 / (TWO_PI * Math.max(rVal, 1e-6) * c)));
          const pb = isHp
            ? resolvePassbandDb(cTest, fSeed)
            : evalAtFreq(cTest, Math.max(1e-5, Math.min(f, fSeed) * 1e-4)).magDb;
          return findCutoffHz(cTest, fSeed, pb, isHp);
        };

        const rMin = 1e-2;
        const rMax = 1e9;
        const fcHi = evalFcOfR(rMin);
        const fcLo = evalFcOfR(rMax);
        let exactR_Ohm;
        let boundClamped = false;
        if (f >= fcHi) {
          exactR_Ohm = rMin;
          boundClamped = f > fcHi * 1.03;
        } else if (f <= fcLo) {
          exactR_Ohm = rMax;
          boundClamped = f < fcLo * 0.97;
        } else {
          let lo = Math.log10(rMin);
          let hi = Math.log10(rMax);
          for (let iter = 0; iter < 44; iter += 1) {
            const mid = 0.5 * (lo + hi);
            const fcMid = evalFcOfR(Math.pow(10, mid));
            if (fcMid > f) {
              lo = mid;
            } else {
              hi = mid;
            }
          }
          exactR_Ohm = Math.pow(10, 0.5 * (lo + hi));
        }

        const cands = candidateE24Around(exactR_Ohm);
        let e24R_Ohm = nearestE24(exactR_Ohm);
        let actualFreqHz = evalFcOfR(e24R_Ohm);
        let bestAbsErr = Math.abs(actualFreqHz - f);
        for (let i = 0; i < cands.length; i += 1) {
          const fcCand = evalFcOfR(cands[i]);
          const errCand = Math.abs(fcCand - f);
          if (errCand < bestAbsErr) {
            bestAbsErr = errCand;
            e24R_Ohm = cands[i];
            actualFreqHz = fcCand;
          }
        }
        const errorPct = ((actualFreqHz - f) / f) * 100;
        let capTag = 'C=' + formatSI(c, 'F');
        if (topo === 'pi_crc') {
          capTag = Math.abs(baseCfg.c1 - baseCfg.c2) > 1e-18
            ? ('C1=' + formatSI(baseCfg.c1, 'F') + '/C2=' + formatSI(baseCfg.c2, 'F'))
            : ('C2=' + formatSI(baseCfg.c2, 'F'));
        } else if (topo === 'rc2' && Math.abs(baseCfg.c1 - baseCfg.c2) > 1e-18) {
          capTag = 'C1=' + formatSI(baseCfg.c1, 'F') + '/C2=' + formatSI(baseCfg.c2, 'F');
        } else if (topo === 'rc3' && (Math.abs(baseCfg.c1 - baseCfg.c2) > 1e-18 || Math.abs(baseCfg.c1 - baseCfg.c3) > 1e-18)) {
          capTag = 'C1..C3';
        }
        return {
          topology: topo,
          targetFreqHz: f,
          solvedParam: 'r1',
          exactR_Ohm,
          e24R_Ohm,
          exactL_H: null,
          e24L_H: null,
          actualFreqHz,
          errorPct,
          boundClamped,
          summary:
            '目标 ' + formatSI(f, 'Hz') + ' + ' + capTag +
            ' → 推荐电阻 R=' + formatSI(e24R_Ohm, 'Ω') +
            '（E24，实际 fc=' + formatSI(actualFreqHz, 'Hz') +
            '，偏差 ' + fmtSignedPct(errorPct) +
            (boundClamped ? '，受源内阻/负载限制' : '') + '）',
        };
      }

      // Coupled RC ladder -3 dB factors for unloaded equal R, C stages:
      // rc1: 1.0, rc2: 0.37424, rc3: 0.19597
      let factor = 1.0;
      if (topo === 'rc2') factor = 0.37424;
      else if (topo === 'rc3') factor = 0.19597;

      const exactR_Ohm = factor / (TWO_PI * f * c);
      const e24R_Ohm = nearestE24(exactR_Ohm);
      const actualFreqHz = factor / (TWO_PI * e24R_Ohm * c);
      const errorPct = ((actualFreqHz - f) / f) * 100;

      return {
        topology: topo,
        targetFreqHz: f,
        solvedParam: 'r1',
        exactR_Ohm,
        e24R_Ohm,
        exactL_H: null,
        e24L_H: null,
        actualFreqHz,
        errorPct,
        summary:
          '目标 ' + formatSI(f, 'Hz') + ' + C=' + formatSI(c, 'F') +
          ' → 推荐电阻 R=' + formatSI(e24R_Ohm, 'Ω') +
          '（E24，实际 fc=' + formatSI(actualFreqHz, 'Hz') +
          '，偏差 ' + fmtSignedPct(errorPct) + '）',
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

    // Datasheet-verified electrical reference table for recognizing already-placed board TVS/ESD parts
    // (kept separate from vendor-neutral generic recommendations in ESD_CATALOG).
    const VERIFIED_ESD_SPECS = [
      { re: /\bUSBLC6[-_ ]?2SC6\w*/i, family: 'USBLC6-2SC6', vrwm: 5.25, cjPf: 3.0, vcClampV: 17.0, pkg: 'SOT-23-6' },
      { re: /\bSRV05[-_ ]?4\w*/i, family: 'SRV05-4', vrwm: 5.0, cjPf: 1.5, vcClampV: 15.0, pkg: 'SOT-23-6' },
      { re: /\bSP0503BA\w*/i, family: 'SP0503BAHTG', vrwm: 5.5, cjPf: 30.0, vcClampV: 12.5, pkg: 'SOT-143' },
      { re: /\bPRTR5V0U2X\w*/i, family: 'PRTR5V0U2X', vrwm: 5.5, cjPf: 1.0, vcClampV: 15.0, pkg: 'SOT-143B' },
      { re: /\bTPD4E05U06\w*/i, family: 'TPD4E05U06', vrwm: 5.5, cjPf: 0.42, vcClampV: 15.0, pkg: 'USON-10' },
      { re: /\bLESD8L5\.0CT5G\b/i, family: 'LESD8L5.0CT5G', vrwm: 5.0, cjPf: 0.4, vcClampV: 15.0, pkg: 'DFN1006' },
      { re: /\bSM712\w*/i, family: 'SM712', vrwm: 12.0, cjPf: 75.0, vcClampV: 26.0, pkg: 'SOT-23-3' },
      { re: /\bNUP2105L?\w*/i, family: 'NUP2105L', vrwm: 24.0, cjPf: 20.0, vcClampV: 44.0, pkg: 'SOT-23-3' },
      { re: /\bSMAJ5\.0C?A\w*/i, family: 'SMAJ5.0A', vrwm: 5.0, cjPf: 400.0, vcClampV: 9.2, pkg: 'SMA' },
      { re: /\bSMBJ12C?A\w*/i, family: 'SMBJ12A', vrwm: 12.0, cjPf: 350.0, vcClampV: 19.9, pkg: 'SMB' },
      { re: /\bSMCJ24C?A\w*/i, family: 'SMCJ24A', vrwm: 24.0, cjPf: 220.0, vcClampV: 38.9, pkg: 'SMC' },
      { re: /\bSM(?:CJ|BJ|AJ|F)\d+(?:\.\d+)?C?A\w*/i, family: 'SMxJ-TVS', vrwm: null, cjPf: 300.0, vcClampV: null, pkg: 'DO-214' },
    ];

    const ESD_CATALOG = [
      // Datasheet limits are used for matching. Clamping pulses are separate from ESD ratings.
      {
        part: 'ESD2CAN24-Q1', type: 'CAN 总线 TVS', vrwm: 24, cjPf: 5, channels: 2, bidir: true,
        esdKv: 30, esdRating: '±30 kV（IEC 61000-4-2 接触／空气）', pkg: 'SOT-23-3 / SC-70-3',
        ports: ['can_rs485'], vcClampV: 37, clampCondition: '典型值，5.7 A / 8/20 µs',
        datasheetRef: 'TI SLVSFW5D，§5.3、5.7',
        reason: 'Cj 最大 5 pF（0 V、1 MHz，每线）。±24 V 对称双向方案用于 CAN。RS485 须另核对收发器的负共模范围与钳位要求。',
      },
      {
        part: 'D12V0H1U2LP', type: 'DC 电源入口 TVS', vrwm: 12, cjPf: 95, channels: 1, bidir: false,
        esdKv: 30, esdRating: '±30 kV（IEC 61000-4-2 接触／空气）', pkg: 'X1-DFN1006-2',
        ports: ['dc_power_vbus'], vcClampV: 23, clampCondition: '最大值，13 A / 8/20 µs',
        datasheetRef: 'Diodes Incorporated DS36751，第 2 页',
        reason: 'Cj 最大 95 pF（0 V、1 MHz）。选型电压须覆盖电源上偏差，并按热插拔的实际浪涌波形与下游耐压校核。',
      },
      {
        part: 'PESD5V0L1ULS', type: '电池端口 TVS', vrwm: 5.5, cjPf: 100, channels: 1, bidir: false,
        esdKv: 30, esdRating: '30 kV（IEC 61000-4-2 接触）', pkg: 'DFN1006BD-2 (SOD882BD)',
        ports: ['battery_pack'], vcClampV: 20, clampCondition: '最大值，10 A / 8/20 µs',
        datasheetRef: 'Nexperia PESD5V0L1ULS，表 5、6',
        reason: 'Cj 最大 100 pF（0 V、1 MHz）。按电池组充满电压和热插拔脉冲校核，电池过流由独立保护电路处理。',
      },
      // Ultra-low cap <= 0.5 pF (calibrated electrical specs, vendor-neutral naming)
      { part: '4 路超低容双向 ESD 阵列 (0.42 pF)', type: 'USB3 / HDMI 超高速防护', vrwm: 5.5, cjPf: 0.42, vcClampV: 15.0, channels: 4, bidir: true, esdKv: 15, pkg: 'USON-10 / DFN2510 (直通)', matchPkg: 'DFN2510', ports: ['usb3_typec', 'eth_hdmi', 'usb2'], reason: '手动校验档：4 路超低结电容 Cj≈0.42 pF，Vc≤15 V，直通布线阻抗失配极小' },
      { part: '4 路超低容双向 ESD 阵列（3.3V 级）', type: '高速低压差分防护', vrwm: 3.3, cjPf: 0.5, vcClampV: 12.0, channels: 4, bidir: true, esdKv: 15, pkg: 'DFN2510 (直通) / DFN1610', matchPkg: 'DFN2510', ports: ['eth_hdmi', 'usb3_typec'], reason: '3.3V 低钳位、结电容 ≤ 0.5 pF 直通阵列，适合千兆以太网 PHY 与低压高速差分通道' },
      { part: '单路超低容双向 ESD 二极管 (0.4 pF)', type: '紧凑高速单线防护', vrwm: 5.0, cjPf: 0.4, vcClampV: 15.0, channels: 1, bidir: true, esdKv: 15, pkg: 'SOD-882 (DFN1006) / DFN0603', matchPkg: 'DFN1006', ports: ['usb3_typec', 'usb2', 'eth_hdmi'], reason: '手动校验档：单路双向 5V，Cj≈0.4 pF，Vc≤15 V，紧贴高速焊盘摆放' },
      { part: '单路超低容单向 ESD 二极管', type: '单向高速信号防护', vrwm: 5.0, cjPf: 0.5, vcClampV: 15.0, channels: 1, bidir: false, esdKv: 15, pkg: 'DFN1006 (0402) / SOD-523', matchPkg: 'DFN1006', ports: ['usb2', 'usb3_typec', 'uart_i2c_spi'], reason: '单向低钳位电压与超低结电容兼顾，适合紧凑型高速单端/差分信号线' },
      // Low cap <= 3 pF
      { part: '2 路超低容 ESD 阵列 (1.0 pF · USB 2.0)', type: 'USB 2.0 集成防护', vrwm: 5.5, cjPf: 1.0, vcClampV: 15.0, channels: 2, bidir: false, esdKv: 15, pkg: 'SOT-143B / SOT-23-6', matchPkg: 'SOT-23-6', ports: ['usb2', 'uart_i2c_spi'], reason: '手动校验档：2 路 USB 2.0 集成防护，Cj≈1.0 pF (IO-GND)，Vc≤15 V@8A，适合 480 Mbps 差分线' },
      { part: '2 路低容 ESD 阵列（含 VBUS 钳位）', type: 'USB 2.0 集成防护', vrwm: 5.25, cjPf: 3.0, vcClampV: 17.0, channels: 2, bidir: false, esdKv: 15, pkg: 'SOT-23-6 / DFN1610', matchPkg: 'SOT-23-6', ports: ['usb2', 'uart_i2c_spi'], reason: '手动校验档：单颗集成 2 路数据线与 1 路 VBUS 钳位，Cj≤3.0 pF，SOT-23-6 布线简洁' },
      { part: '4 路低容轨到轨 ESD 阵列 (1.5 pF)', type: '通用中高速多路防护', vrwm: 5.0, cjPf: 1.5, vcClampV: 15.0, channels: 4, bidir: false, esdKv: 15, pkg: 'SOT-23-6 / MSOP-8', matchPkg: 'SOT-23-6', ports: ['usb2', 'uart_i2c_spi', 'gpio_header'], reason: '手动校验档：4 路轨到轨低容 ESD 阵列（Cj≈1.5 pF，Vc≤15 V），兼顾 USB 2.0 与高速串行排针' },
      { part: '4 路低容双向 ESD 阵列（3.3V）', type: '3.3V 多路高速防护', vrwm: 3.3, cjPf: 3.0, vcClampV: 12.0, channels: 4, bidir: true, esdKv: 15, pkg: 'SOT-23-6 / DFN2510', matchPkg: 'SOT-23-6', ports: ['eth_hdmi', 'uart_i2c_spi', 'gpio_header'], reason: '3.3V 低开启电压双向 4 路阵列，适合低电压通信总线与排针' },
      { part: '4 路通用双向 ESD 阵列（5V 选型目标）', type: '排针 / 数字 I/O 防护', vrwm: 5, cjPf: 10, channels: 4, bidir: true, esdKv: 15, pkg: 'SOT-23-6', ports: ['gpio_header', 'uart_i2c_spi'], reason: '按每片 4 路、双向、结电容不超过 10 pF 检索，实际钳位曲线与引脚定义须查器件手册' },
      // Medium cap (UART/I2C/SPI/GPIO/CAN/RS485)
      { part: '2 路双向 24V CAN 总线 TVS 阵列', type: 'CAN 总线专用防护', vrwm: 24.0, cjPf: 20.0, vcClampV: 44.0, channels: 2, bidir: true, esdKv: 30, pkg: 'SOT-23-3 / SOT-23-6', matchPkg: 'SOT-23-6', ports: ['can_rs485'], reason: '手动校验档：CANH / CANL 双路 ±24V 双向 30 kV 防护，Cj≈20 pF，Vc≈44 V，兼容 1 Mbps 波形' },
      { part: '2 路非对称双极性 RS485 总线 TVS (-7V/+12V)', type: 'RS485 工业总线防护', vrwm: 12.0, cjPf: 75.0, vcClampV: 26.0, channels: 2, bidir: true, esdKv: 30, pkg: 'SOT-23-3 / SMB', matchPkg: 'SOT-23-6', ports: ['can_rs485'], reason: '手动校验档：非对称 +12V/-7V 共模电压范围，Vc≤26 V@17A，工业现场抗浪涌能力强' },
      { part: '3 路 5.5V 低速排针 TVS 阵列 (Vc 12.5V)', type: '低速排针/按键防护', vrwm: 5.5, cjPf: 30.0, vcClampV: 12.5, channels: 3, bidir: false, esdKv: 15, pkg: 'SOT-143 / SOT-23-6', matchPkg: 'SOT-143', ports: ['gpio_header', 'uart_i2c_spi'], reason: '手动校验档：3 路 5.5V TVS 阵列，Vc=12.5 V@8A（Cj=30 pF，适用按键/低速 I/O，不用于 USB HS）' },
      { part: '单路 3.3V 通用 ESD 二极管', type: '单线排针防护', vrwm: 3.3, cjPf: 12, vcClampV: 11.0, channels: 1, bidir: false, esdKv: 30, pkg: 'SOD-323 / DFN1006', matchPkg: 'SOD-323', ports: ['uart_i2c_spi', 'gpio_header'], reason: '经典 3.3V 单路 30 kV 静电防护，SOD-323 封装手工焊接与返修友好' },
      { part: '单路 3.3V 双向 ESD 二极管', type: '紧凑单线双向防护', vrwm: 3.3, cjPf: 10, vcClampV: 11.0, channels: 1, bidir: true, esdKv: 30, pkg: 'DFN1006 (0402) / SOD-523', matchPkg: 'DFN1006', ports: ['uart_i2c_spi', 'gpio_header'], reason: '3.3V 双向 ±30 kV 防护，超小封装便于紧贴排针焊盘就近放置' },
      { part: '4 路 3.3V 排针 ESD 阵列', type: '多路数字 I/O 防护', vrwm: 3.3, cjPf: 15, vcClampV: 12.0, channels: 4, bidir: false, esdKv: 15, pkg: 'SOT-23-6 / DFN2510', matchPkg: 'SOT-23-6', ports: ['uart_i2c_spi', 'gpio_header'], reason: '单颗保护 4 路 3.3V GPIO / SPI / UART 信号，节省板面与贴片点数' },
      // Power / Battery TVS (SMA 400W / SMB 600W / SMC 1500W / SMF 200W)
      { part: '5V 功率浪涌 TVS（400W 单向 · SMA）', type: '5V 电源入口防护', vrwm: 5.0, cjPf: 400, vcClampV: 9.2, channels: 1, bidir: false, esdKv: 30, pkg: 'SMA (DO-214AC) / SMB', matchPkg: 'SMA', ports: ['dc_power_vbus', 'battery_pack', 'usb2', 'usb3_typec'], reason: '手动校验档：400W (10/1000µs) 5V 单向电源浪涌 TVS，Vc=9.2 V，有效抑制热插拔感性尖峰' },
      { part: '12V 功率浪涌 TVS（600W 单向 · SMB）', type: '12V 电源入口防护', vrwm: 12.0, cjPf: 350, vcClampV: 19.9, channels: 1, bidir: false, esdKv: 30, pkg: 'SMB (DO-214AA) / SMA', matchPkg: 'SMB', ports: ['dc_power_vbus', 'battery_pack'], reason: '手动校验档：600W (10/1000µs) 12V 单向电源浪涌 TVS，Vc=19.9 V，适合 12V 适配器/3S 电池入口' },
      { part: '24V 工业电源浪涌 TVS（1500W 单向 · SMC）', type: '24V 工业电源防护', vrwm: 24.0, cjPf: 220, vcClampV: 38.9, channels: 1, bidir: false, esdKv: 30, pkg: 'SMC (DO-214AB) / SMB', matchPkg: 'SMB', ports: ['dc_power_vbus', 'battery_pack', 'can_rs485'], reason: '手动校验档：1500W (10/1000µs) 24V 大功率工业 TVS，Vc=38.9 V，配合保险丝抵御抛负载冲击' },
      { part: '12V 功率浪涌 TVS（600W 双向 · SMB）', type: '12V 双向电源防护', vrwm: 12.0, cjPf: 300, vcClampV: 19.9, channels: 1, bidir: true, esdKv: 30, pkg: 'SMB / SMA', matchPkg: 'SMB', ports: ['dc_power_vbus', 'can_rs485'], reason: '手动校验档：12V 双向 600W TVS（Vc=19.9 V），适合无极性输入或存在负压浪涌的电源/总线端口' },
      { part: '24V 工业电源浪涌 TVS（1500W 双向 · SMC）', type: '24V 双向电源防护', vrwm: 24.0, cjPf: 180, vcClampV: 38.9, channels: 1, bidir: true, esdKv: 30, pkg: 'SMC / SMB', matchPkg: 'SMB', ports: ['dc_power_vbus', 'can_rs485'], reason: '手动校验档：24V 双向 1500W TVS（Vc=38.9 V），抑制正负向高压浪涌与静电脉冲' },
      { part: '5V 薄型功率 TVS（200W 单向 · SOD-123FL）', type: '紧凑电源口防护', vrwm: 5.0, cjPf: 300, vcClampV: 9.2, channels: 1, bidir: false, esdKv: 30, pkg: 'SOD-123FL / SOD-323', matchPkg: 'SOD-323', ports: ['dc_power_vbus', 'battery_pack', 'usb2'], reason: '手动校验档：超薄小体积 200W 5V 电源 TVS（Vc=9.2 V），适合紧凑手持设备与 Type-C VBUS 防护' },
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

    const traceDefaults = { portTraceMm: 2, gndViaTraceMm: 0.5 };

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
      }).map(p => ({ ...p, defaults: { ...traceDefaults, ...p.defaults } }));
    }

    const isBidirectional = value => [true, 1, '1', 'true'].includes(value);

    function getEsdCatalog() {
      return mergeByKey(ESD_CATALOG, readOtaCatalogList('esd_catalog'), 'part', (p) => {
        const part = String(p.part || '').trim();
        if (!part) return null;
        return {
          part,
          type: String(p.type || 'OTA ESD/TVS').trim(),
          vrwm: Number(p.vrwm) > 0 ? Number(p.vrwm) : 5.0,
          cjPf: Number(p.cjPf) >= 0 ? Number(p.cjPf) : 1.0,
          vcClampV: Number(p.vcClampV) > 0 ? Number(p.vcClampV) : null,
          channels: Math.max(1, Math.round(Number(p.channels) || 1)),
          bidir: isBidirectional(p.bidir),
          esdKv: Number(p.esdKv) > 0 ? Number(p.esdKv) : 15,
          pkg: String(p.pkg || 'DFN1006').trim(),
          matchPkg: String(p.matchPkg || p.pkg || 'DFN1006').trim(),
          ports: Array.isArray(p.ports) && p.ports.length ? p.ports.map((x) => String(x)) : ['usb2'],
          reason: String(p.reason || 'OTA 远程目录器件').trim(),
        };
      });
    }

    function recommendPortProtection(rawCfg) {
      const presets = getPortPresets();
      const preset = presets.find(p => p.id === rawCfg?.portType) ||
        presets.find(p => p.id === (Number(rawCfg?.channelCount) > 2 && isBidirectional(rawCfg?.bidirectional)
          ? 'gpio_header' : 'usb2'));
      const portType = preset.id;
      const c = { ...preset.defaults, ...rawCfg };
      const workingVoltageV = Number(c.workingVoltageV) > 0 ? Number(c.workingVoltageV) : 5;
      const maxCapacitancePf = Number(c.maxCapacitancePf) > 0 ? Number(c.maxCapacitancePf) : 3;
      const channelCount = Math.max(1, Math.round(Number(c.channelCount) || 2));
      const bidirectional = isBidirectional(c.bidirectional);
      const esdLevelKv = Number(c.esdLevelKv) > 0 ? Number(c.esdLevelKv) : 15;
      const packagePref = String(c.packagePref || '不限').trim() || '不限';
      const includeSeriesR = Boolean(c.includeSeriesR);
      const includeCmc = Boolean(c.includeCmc);
      const isPowerPort = portType === 'dc_power_vbus' || portType === 'battery_pack';

      const length = key => c[key] != null && c[key] !== '' && Number.isFinite(+c[key]) && +c[key] >= 0
        ? +c[key] : traceDefaults[key];
      const portTraceMm = length('portTraceMm');
      const gndViaTraceMm = length('gndViaTraceMm');
      // IEC 61000-4-2 8 kV contact reference, 30 A / 0.8 ns (TI SLVA680A).
      // Estimate the connector-to-ground path, not the waveform at the IC pin.
      const traceInductanceNh = (portTraceMm + gndViaTraceMm) * 0.9;
      const extraClampV = traceInductanceNh * (30 / 0.8);
      const parasitics = {
        traceInductanceNh, extraClampV,
        portWithinTarget: portTraceMm <= 2, gndWithinTarget: gndViaTraceMm <= 1,
      };

      // Apply the same electrical requirements to built-in, OTA and custom parts.
      const customParts = Array.isArray(c.customParts) ? c.customParts : [];
      const normalizedCustom = customParts
        // Previously saved invalid entries must not be scored with invented ratings.
        .filter((p) => p && p.part && ['vrwm','cjPf','channels','esdKv'].every(key =>
          p[key] === undefined || (Number.isFinite(Number(p[key])) && Number(p[key]) > 0)) &&
          (p.channels === undefined || Number.isInteger(Number(p.channels))))
        .map((p) => ({
          part: String(p.part),
          type: p.type || '自定义 TVS/ESD',
          vrwm: Number(p.vrwm) > 0 ? Number(p.vrwm) : workingVoltageV,
          cjPf: Number(p.cjPf) >= 0 ? Number(p.cjPf) : 1.0,
          vcClampV: Number(p.vcClampV) > 0 ? Number(p.vcClampV) : null,
          channels: Math.max(1, Math.round(Number(p.channels) || 1)),
          bidir: isBidirectional(p.bidir),
          esdKv: Number(p.esdKv) > 0 ? Number(p.esdKv) : 15,
          pkg: String(p.pkg || 'DFN1006'),
          matchPkg: String(p.pkg || 'DFN1006'),
          ports: Array.isArray(p.ports) && p.ports.length ? p.ports : [portType],
          reason: p.reason || '用户自定义防护型号（实时参与匹配评分）',
          __isCustom: true,
        }));
      const combinedCatalog = mergeByKey(getEsdCatalog(), normalizedCustom, 'part');
      const scored = combinedCatalog.filter(item =>
        item.ports.includes(portType) && item.bidir === bidirectional &&
        item.vrwm >= workingVoltageV && item.cjPf <= maxCapacitancePf && item.esdKv >= esdLevelKv
      ).map(item => {
        const quantity = Math.ceil(channelCount / item.channels);
        const unused = quantity * item.channels - channelCount;
        const packageMatch = packagePref !== '不限' &&
          (item.matchPkg || item.pkg).toLowerCase().includes(packagePref.toLowerCase());
        return { item, quantity, unused, packageMatch };
      });
      // Minimize IC count first. On equivalent high-speed arrays prioritize low loading.
      const highSpeed = portType.startsWith('usb') || portType === 'eth_hdmi';
      scored.sort((a, b) => a.quantity - b.quantity || a.unused - b.unused ||
        (highSpeed ? a.item.cjPf - b.item.cjPf : 0) || a.item.vrwm - b.item.vrwm ||
        Number(b.packageMatch) - Number(a.packageMatch) || a.item.cjPf - b.item.cjPf);
      const recommendations = scored.slice(0, 3).map(({ item, quantity }) => ({
        role: 'tvs',
        quantity,
        coveredChannels: quantity * item.channels,
        dynamicClampV: item.vcClampV == null || item.clampCondition ? null : item.vcClampV + extraClampV,
        part: item.part,
        type: item.type,
        vrwm: item.vrwm + ' V',
        cjPf: (isPowerPort && !item.datasheetRef ? '≈ ' : '≤ ') + item.cjPf + ' pF',
        vcClamp: item.vcClampV == null ? '' : item.vcClampV + ' V' +
          (item.clampCondition ? '（' + item.clampCondition + '）' : ''),
        datasheetRef: item.datasheetRef || '',
        channels: item.channels + ' 路' + (item.bidir ? '双向' : '单向') + ' × ' + quantity + ' 片',
        pkg: item.pkg,
        esdKv: item.esdRating || '±' + item.esdKv + ' kV',
        reason: item.reason,
      }));

      // Add auxiliary part recommendations
      if (includeSeriesR) {
        const rVal = portType === 'can_rs485' ? '10Ω 脉冲电阻' : (portType === 'gpio_header' ? '100Ω–1kΩ 0402' : '33Ω 0402');
        recommendations.push({
          role: 'auxiliary',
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
          role: 'auxiliary',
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
          role: 'auxiliary',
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
      const capStr = maxCapacitancePf + 'pF';
      const chStr = channelCount + '路';
      const pkgChip = packagePref !== '不限' ? packagePref : '';

      const keywordChips = [
        { id: 'cat', label: '器件类型', text: isPowerPort ? 'TVS' : 'TVS ESD', enabled: true },
        { id: 'volt', label: '工作电压', text: vStr, enabled: true },
        { id: 'dir', label: '极性', text: dirStr, enabled: true },
        { id: 'cap', label: '结电容', text: capStr, enabled: true },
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
        (parasitics.portWithinTarget ? '端口侧距离符合建议' : '请缩短端口到 ESD 的走线') + '（' + portTraceMm + ' mm，目标 ≤ 2 mm）。',
        (parasitics.gndWithinTarget ? '接地侧距离符合建议' : '请将 GND 过孔移近 ESD 接地焊盘') + '（' + gndViaTraceMm + ' mm，目标 ≤ 1 mm）。',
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
          portTraceMm,
          gndViaTraceMm,
        },
        parasitics,
        hasMatchingTvs: scored.length > 0,
        recommendations,
        layoutTips,
        keywordChips,
        lcKeywords,
        auxKeywords,
      };
    }

    function parseSimplePassiveValue(text, kind) {
      if (!text) return null;
      const raw = String(text).replace(/[µμ]/g, 'u').replace(/Ω|ohm/gi, 'R').trim();
      if (kind === 'c') {
        const m = raw.match(/(?:^|[^a-z0-9.])(\d*\.?\d+)\s*([pnum])(\d+)?f?(?![a-z0-9])/i);
        if (!m) return null;
        const scales = { p: 1e-12, n: 1e-9, u: 1e-6, m: 1e-3 };
        const val = Number(m[1] + (m[3] ? '.' + m[3] : '')) * scales[m[2].toLowerCase()];
        return Number.isFinite(val) && val > 0 ? val : null;
      }
      if (kind === 'l') {
        const m = raw.match(/(?:^|[^a-z0-9.])(\d*\.?\d+)\s*([num])(\d+)?h(?![a-z0-9])/i);
        if (!m) return null;
        const scales = { n: 1e-9, u: 1e-6, m: 1e-3 };
        const val = Number(m[1] + (m[3] ? '.' + m[3] : '')) * scales[m[2].toLowerCase()];
        return Number.isFinite(val) && val > 0 ? val : null;
      }
      if (kind === 'r') {
        const cleaned = raw.replace(
          /(?:^|[\s,;/(_-])(?:C|R|L)?(?:01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?=$|[\s,;/)_-])/gi,
          ' ',
        );
        // 1) R-decimal / k-decimal / M-decimal notation: 4R7, 0R01, 4k7, 2M2
        const rDec = cleaned.match(/(?:^|[^a-z0-9.])(\d+)\s*([rRkKmM])(\d+)(?![a-z0-9])/);
        if (rDec) {
          const base = Number(rDec[1] + '.' + rDec[3]);
          const u = rDec[2];
          const mult = (u === 'k' || u === 'K') ? 1e3 : (u === 'M' ? 1e6 : (u === 'm' ? 1e-3 : 1));
          const val = base * mult;
          if (Number.isFinite(val) && val > 0) return val;
        }
        // 2) Explicit unit suffix first (e.g. 10k, 4.7kR, 25mR, 100R) before bare numbers
        const explicit = cleaned.match(/(?:^|[^a-z0-9.])(\d*\.?\d+)\s*(?:(m)\s*R|([kKmM])\s*R?|R)(?![a-z0-9])/);
        if (explicit) {
          const num = Number(explicit[1]);
          if (Number.isFinite(num) && num > 0) {
            if (explicit[2] === 'm') return num * 1e-3;
            if (explicit[3] === 'k' || explicit[3] === 'K') return num * 1e3;
            if (explicit[3] === 'M') return num * 1e6;
            if (explicit[3] === 'm') return num * 1e-3;
            return num;
          }
        }
        // 3) Bare numeric resistance (e.g. "100", "49.9") after package codes were stripped
        const bare = cleaned.match(/(?:^|[^a-z0-9.])(\d*\.?\d+)(?![a-z0-9.%])/);
        if (!bare) return null;
        const num = Number(bare[1]);
        return Number.isFinite(num) && num > 0 ? num : null;
      }
      return null;
    }

    function detectBoardFilterNetworks(boardContext) {
      if (!boardContext || typeof boardContext !== 'object') return [];
      const found = [];
      const seen = new Set();
      const isGnd = (n) => /^(?:[ADPS]?GND|VSS|AGND|PGND|DGND)\d*$/i.test(String(n || '').trim());
      const parts = new Map();
      const capsByNet = new Map();
      const indexPart = (p) => {
        if (!p || typeof p !== 'object') return;
        const ref = String(p.refdes || p.ref || p.designator || '').trim();
        if (!ref) return;
        const cur = parts.get(ref) || {};
        parts.set(ref, Object.assign({}, cur, p, { refdes: ref }));
      };
      (Array.isArray(boardContext.components) ? boardContext.components : []).forEach(indexPart);
      (Array.isArray(boardContext.nodes) ? boardContext.nodes : []).forEach(indexPart);

      const capModels = (boardContext.capModels && typeof boardContext.capModels === 'object') ? boardContext.capModels : {};
      for (const [ref, p] of parts.entries()) {
        if (!/^C\d/i.test(ref)) continue;
        const nets = Array.isArray(p.nets) ? p.nets.filter(Boolean) : [];
        if (nets.length < 2 || !nets.some(isGnd)) continue;
        const sigNet = nets.find((n) => !isGnd(n));
        if (!sigNet) continue;
        const cm = capModels[ref] || {};
        const cF = Number(cm.nominal_f) > 0
          ? Number(cm.nominal_f)
          : (parseSimplePassiveValue(p.value, 'c') ||
             parseSimplePassiveValue([p.model, p.description].filter(Boolean).join(' '), 'c'));
        if (!(cF > 0)) continue;
        const esrMohm = Number(cm.esr_ohm) >= 0 ? Number(cm.esr_ohm) * 1e3 : (Number(cm.esr_mohm) >= 0 ? Number(cm.esr_mohm) : 15);
        const eslNh = Number(cm.esl_h) >= 0 ? Number(cm.esl_h) * 1e9 : (Number(cm.esl_nh) >= 0 ? Number(cm.esl_nh) : 0.55);
        if (!capsByNet.has(sigNet)) capsByNet.set(sigNet, []);
        capsByNet.get(sigNet).push({ refdes: ref, cF, esrMohm, eslNh });
      }

      const pushNetwork = (id, label, detail, topology, params) => {
        if (seen.has(id)) return;
        seen.add(id);
        found.push({ id, label, detail, topology, params, source: 'board_attribute' });
      };

      // 1. From power_draft / intent series_links (ferrite beads, power inductors, RC power filters)
      const seriesLinks = Array.isArray(boardContext.series_links) ? boardContext.series_links : [];
      seriesLinks.forEach((sl) => {
        if (!sl || !sl.refdes || !sl.output_net) return;
        const ref = String(sl.refdes).trim();
        const part = parts.get(ref) || {};
        const desc = [part.value, part.model, part.description, ref].filter(Boolean).join(' ');
        const inCaps = capsByNet.get(sl.input_net) || [];
        const outCaps = capsByNet.get(sl.output_net) || [];
        const cOut = outCaps.reduce((s, c) => s + c.cF, 0) || 1e-6;
        const cIn = inCaps.reduce((s, c) => s + c.cF, 0);
        const esrMohm = outCaps.length ? Number((outCaps[0].esrMohm / outCaps.length).toFixed(1)) : 15;
        const eslNh = outCaps.length ? Number((outCaps[0].eslNh / Math.sqrt(outCaps.length)).toFixed(2)) : 0.55;
        const dcr = Number(sl.resistance_ohm) >= 0
          ? Number(sl.resistance_ohm)
          : (parseSimplePassiveValue(part.value, 'r') ??
             parseSimplePassiveValue([part.model, part.description].filter(Boolean).join(' '), 'r') ??
             0.15);
        const isBead = /^(?:FB|BD|BLM|MPZ)/i.test(ref) || /FERRITE|BEAD|磁珠|BLM|MPZ|@\s*100M/i.test(desc);
        const isInd = /^L\d/i.test(ref) && !isBead;
        if (isBead) {
          const zMatch = desc.match(/(\d+(?:\.\d+)?)\s*(?:R|Ω|OHM)?\s*@\s*100\s*M/i);
          const z100 = zMatch ? Number(zMatch[1]) : 120;
          const lEquiv = Number(sl.esl_h) > 0 ? Number(sl.esl_h) : (z100 / (TWO_PI * 100e6));
          pushNetwork(
            'fb:' + ref + ':' + sl.output_net,
            ref + ' → ' + sl.output_net + ' (磁珠滤波)',
            '串联 ' + ref + ' (DCR ' + formatSI(dcr, 'Ω') + ', L≈' + formatSI(lEquiv, 'H') + ') + 退耦 ' + formatSI(cOut, 'F') + (outCaps.length ? ' (' + outCaps.map(c => c.refdes).slice(0, 3).join(',') + ')' : ''),
            'rl_lp',
            { l: lEquiv, r1: Math.max(0.02, dcr), c1: cOut, rLoad: 20, cEsrMohm: esrMohm, cEslNh: eslNh }
          );
        } else if (isInd) {
          const lVal = parseSimplePassiveValue(desc, 'l') || Number(sl.esl_h) || 4.7e-6;
          if (cIn > 0 && outCaps.length > 0) {
            pushNetwork(
              'pi_clc:' + ref + ':' + sl.output_net,
              ref + ' → ' + sl.output_net + ' (π型 CLC)',
              'C1=' + formatSI(cIn, 'F') + ' + ' + ref + '=' + formatSI(lVal, 'H') + ' + C2=' + formatSI(cOut, 'F'),
              'pi_clc',
              { c1: cIn, l: lVal, r1: Math.max(0.01, dcr), c2: cOut, rLoad: 10, rSource: 0.2, cEsrMohm: esrMohm, cEslNh: eslNh }
            );
          } else {
            pushNetwork(
              'lc:' + ref + ':' + sl.output_net,
              ref + ' → ' + sl.output_net + ' (LC 滤波)',
              ref + '=' + formatSI(lVal, 'H') + ' (DCR ' + formatSI(dcr, 'Ω') + ') + C=' + formatSI(cOut, 'F'),
              'lc',
              { l: lVal, r1: Math.max(0.01, dcr), c1: cOut, rLoad: 10, cEsrMohm: esrMohm, cEslNh: eslNh }
            );
          }
        } else if (/^R\d/i.test(ref) && outCaps.length > 0 && dcr >= 1) {
          if (cIn > 0) {
            pushNetwork(
              'pi_crc:' + ref + ':' + sl.output_net,
              ref + ' → ' + sl.output_net + ' (π型 CRC)',
              'C1=' + formatSI(cIn, 'F') + ' + ' + ref + '=' + formatSI(dcr, 'Ω') + ' + C2=' + formatSI(cOut, 'F'),
              'pi_crc',
              { c1: cIn, r1: dcr, c2: cOut, rLoad: 100, rSource: 0.5, cEsrMohm: esrMohm, cEslNh: eslNh }
            );
          } else {
            pushNetwork(
              'rc:' + ref + ':' + sl.output_net,
              ref + ' → ' + sl.output_net + ' (RC 滤波)',
              ref + '=' + formatSI(dcr, 'Ω') + ' + C=' + formatSI(cOut, 'F'),
              'rc1_lp',
              { r1: dcr, c1: cOut, rLoad: 0, cEsrMohm: esrMohm, cEslNh: eslNh }
            );
          }
        }
      });

      // 2. Scan signal/power R/L/FB components bridged to shunt caps in component list
      for (const [ref, p] of parts.entries()) {
        if (!/^(?:R|FB|L)\d/i.test(ref)) continue;
        const nets = (Array.isArray(p.nets) ? p.nets : []).filter((n) => n && !isGnd(n));
        if (nets.length !== 2) continue;
        const [nA, nB] = nets;
        const cA = capsByNet.get(nA) || [];
        const cB = capsByNet.get(nB) || [];
        if (!cA.length && !cB.length) continue;
        const outNet = cB.length >= cA.length ? nB : nA;
        const outCaps = outNet === nB ? cB : cA;
        const inCaps = outNet === nB ? cA : cB;
        const cOut = outCaps.reduce((s, c) => s + c.cF, 0);
        const cIn = inCaps.reduce((s, c) => s + c.cF, 0);
        const esrMohm = Number((outCaps[0].esrMohm / outCaps.length).toFixed(1));
        const eslNh = Number((outCaps[0].eslNh / Math.sqrt(outCaps.length)).toFixed(2));
        const desc = [p.value, p.model, p.description].filter(Boolean).join(' ');
        if (/^FB\d/i.test(ref) || /FERRITE|BEAD|磁珠/i.test(desc)) {
          const zMatch = desc.match(/(\d+(?:\.\d+)?)\s*(?:R|Ω|OHM)?\s*@\s*100\s*M/i);
          const lEquiv = (zMatch ? Number(zMatch[1]) : 120) / (TWO_PI * 100e6);
          pushNetwork(
            'fb:' + ref + ':' + outNet,
            ref + '+' + outCaps[0].refdes + ' (' + outNet + ')',
            '磁珠 ' + ref + ' + ' + outCaps.map(c => c.refdes).slice(0, 3).join(',') + ' (' + formatSI(cOut, 'F') + ')',
            'rl_lp',
            { l: lEquiv, r1: 0.25, c1: cOut, rLoad: 20, cEsrMohm: esrMohm, cEslNh: eslNh }
          );
        } else if (/^L\d/i.test(ref)) {
          const lVal = parseSimplePassiveValue(p.value, 'l') ||
            parseSimplePassiveValue([p.model, p.description].filter(Boolean).join(' '), 'l');
          if (!(lVal > 0)) continue;
          const isPi = cIn > 0;
          pushNetwork(
            (isPi ? 'pi_clc:' : 'lc:') + ref + ':' + outNet,
            ref + '+' + outCaps[0].refdes + ' (' + outNet + ')',
            (isPi ? 'π型 CLC ' : 'LC ') + ref + '=' + formatSI(lVal, 'H') + ' + C=' + formatSI(cOut, 'F'),
            isPi ? 'pi_clc' : 'lc',
            isPi
              ? { c1: cIn, l: lVal, r1: 0.08, c2: cOut, rLoad: 10, rSource: 0.2, cEsrMohm: esrMohm, cEslNh: eslNh }
              : { l: lVal, r1: 0.08, c1: cOut, rLoad: 10, cEsrMohm: esrMohm, cEslNh: eslNh }
          );
        } else if (/^R\d/i.test(ref)) {
          const rVal = parseSimplePassiveValue(p.value, 'r') ??
            parseSimplePassiveValue([p.model, p.description].filter(Boolean).join(' '), 'r');
          if (!(rVal >= 1 && rVal <= 1e6)) continue;
          pushNetwork(
            'rc:' + ref + ':' + outNet,
            ref + '+' + outCaps[0].refdes + ' (' + outNet + ')',
            'RC 低通 ' + ref + '=' + formatSI(rVal, 'Ω') + ' + ' + outCaps[0].refdes + '=' + formatSI(cOut, 'F'),
            'rc1_lp',
            { r1: rVal, c1: cOut, rLoad: 0, cEsrMohm: esrMohm, cEslNh: eslNh }
          );
        }
        if (found.length >= 12) break;
      }

      return found.slice(0, 12);
    }

    function detectBoardExternalPorts(boardSummary) {
      if (!boardSummary || typeof boardSummary !== 'object') return [];
      const found = [];
      const list = value => Array.isArray(value) ? value : [];
      const netName = n => String(typeof n === 'string' ? n : n?.net || n?.net_name || n?.name || '').trim();
      const key = n => netName(n).toUpperCase();
      const refOf = c => String(c.refdes || c.ref || c.designator || c.component_ref || '').trim();
      const isGround = n => /^(?:[ADPS]?GND\d*|VSS)(?:[_-]\w+)?$/i.test(n);
      const isSupply = n => isGround(n) ||
        /(?:^|[_./-])(?:[ADPS]?GND|VSS|VCC|VDD|VBUS\d*|VIN|VBAT|SHIELD\d*|SHELL|CHASSIS|NC|N\/C|\+?\d+(?:V\d*|\.\d+V))(?:$|[_./-])/i.test(n);
      const railVoltMap = new Map();
      (Array.isArray(boardSummary.rails) ? boardSummary.rails : []).forEach((r) => {
        if (r && r.net && Number(r.nominal_voltage_v) > 0) {
          railVoltMap.set(String(r.net).toUpperCase(), Number(r.nominal_voltage_v));
        }
      });

      // A board can report one row per pin, then add a richer scene for the same reference.
      const isSignal = n => !isSupply(n) && !railVoltMap.has(key(n));
      const byRef = new Map();
      const merge = (c, connector = false) => {
        if (!c || typeof c !== 'object') return;
        const ref = refOf(c);
        const id = ref.toUpperCase() || c.uuid || c.id || c;
        const comp = byRef.get(id) || { refdes: ref, nets: new Map(), pads: [] };
        for (const [field, value] of Object.entries(c)) {
          if (value != null && value !== '' && !['pads', 'nets', 'pins'].includes(field)) comp[field] = value;
        }
        comp.connector ||= connector;
        const pins = [...list(c.pins), ...list(c.pads)];
        comp.pads.push(...pins);
        for (const n of [...list(c.nets), c.net, ...pins]) {
          if (key(n)) comp.nets.set(key(n), netName(n));
        }
        byRef.set(id, comp);
      };
      list(boardSummary.components).forEach(c => merge(c));
      list(boardSummary.connectors).forEach(c => merge(c, true));
      list(boardSummary.nodes).forEach(c => merge(c));
      for (const net of list(boardSummary.nets)) {
        if (net && refOf(net)) merge({ refdes: refOf(net), net: netName(net) });
      }
      for (const pad of list(boardSummary.pads)) {
        if (pad && refOf(pad)) merge({ refdes: refOf(pad), pads: [pad] });
      }
      const comps = Array.from(byRef.values(), c => ({ ...c, nets: [...c.nets.values()] }));
      const xy = obj => {
        const x = obj?.x_mm ?? obj?.x, y = obj?.y_mm ?? obj?.y;
        return Number.isFinite(x) && Number.isFinite(y) ? [x, y] : null;
      };
      const locations = (c, net) => {
        const pads = c.pads.filter(p => key(p) === net).map(xy).filter(Boolean);
        return pads.length ? pads : [xy(c)].filter(Boolean);
      };
      const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
      const groundVias = list(boardSummary.vias).filter(v => isGround(key(v)) && xy(v));
      // Match suppressors by signal, never by a shared supply or a family elsewhere on the board.
      const PROTECTION_RE = /(?:USBLC6|SRV05|PRTR5V0|TPD\dE|SP0503|SM712|NUP2105|LESD\d|PESD|ESD\d|RCLAMP|UCLAMP|TVS|SMAJ\d|SMBJ\d|SMCJ\d|SMF\d|MF-NSMF|PPTC|POLY\s*FUSE|COMMON\s*MODE|CMC|DLW\d|ACM\d|ZJYS)/i;
      const protByNet = new Map();
      const suppressors = new Set();
      for (const comp of comps) {
        const ref = refOf(comp);
        const desc = [comp.name, comp.value, comp.model, comp.mpn, comp.description, comp.category_zh, comp.footprint_name].filter(Boolean).join(' ');
        if (!/^(?:TVS|ESD|Z)\d/i.test(ref) && !PROTECTION_RE.test(desc) && !/\bESD\b/i.test(desc)) continue;
        suppressors.add(comp);
        if (/^(?:F|PTC|CMC)\d/i.test(ref) || /MF-NSMF|PPTC|POLY\s*FUSE|COMMON\s*MODE|CMC|DLW\d|ACM\d|ZJYS/i.test(desc)) continue;
        const spec = VERIFIED_ESD_SPECS.find(s => s.re.test(desc));
        const record = {
          refdes: ref, label: spec?.family || comp.model || comp.value || ref, desc,
          vrwm: spec?.vrwm ?? null, cjPf: spec?.cjPf ?? null, vcClampV: spec?.vcClampV ?? null,
        };
        for (const n of comp.nets.map(key)) {
          if (!protByNet.has(n)) protByNet.set(n, []);
          protByNet.get(n).push({ comp, record });
        }
      }

      const addPort = (portType, sourceLabel, detail, voltage, nets, connector) => {
        const preset = PORT_PRESETS.find(p => p.id === portType);
        /** @type {typeof traceDefaults & typeof preset.defaults & {portTraceSource?: string, gndViaTraceSource?: string}} */
        const profile = { ...traceDefaults, ...preset.defaults };
        const power = portType === 'dc_power_vbus' || portType === 'battery_pack';
        const signalNets = nets.filter(isSignal);
        if (!power && signalNets.length) profile.channelCount = signalNets.length;
        if (voltage > 0 && !portType.startsWith('usb')) profile.workingVoltageV = voltage;
        const protectedNets = [];
        const matched = new Map();
        let nearest = Infinity, device;
        for (const n of power ? nets.filter(n => !isGround(n)) : signalNets) {
          const matches = protByNet.get(key(n)) || [];
          if (matches.length) protectedNets.push(n);
          for (const { comp, record } of matches) {
            matched.set(comp, record);
            if (!connector) continue;
            for (const a of locations(connector, key(n))) {
              for (const b of locations(comp, key(n))) {
                const d = distance(a, b);
                if (d < nearest) { nearest = d; device = comp; }
              }
            }
          }
        }
        const protectionParts = [...matched.values()];
        const complete = power ? protectedNets.length > 0 : signalNets.length && protectedNets.length === signalNets.length;
        const protectionStatus = complete ? 'protected' : protectionParts.length ? 'partial' : 'missing';
        const protectionSummary = protectionParts.length
          ? (complete ? '已配 ' : '部分已配 ') + protectionParts.map(p => p.label).join('/') : '缺少 TVS';
        if (device) {
          profile.portTraceMm = +nearest.toFixed(3);
          profile.portTraceSource = device.refdes;
        } else if (matched.size === 1) device = matched.keys().next().value;
        if (device) {
          const grounds = device.nets.map(key).filter(isGround);
          let groundDistance = Infinity;
          for (const via of groundVias) {
            if (grounds.length ? !grounds.includes(key(via)) : key(via) !== 'GND') continue;
            for (const a of locations(device, key(via))) groundDistance = Math.min(groundDistance, distance(a, xy(via)));
          }
          if (Number.isFinite(groundDistance)) {
            profile.gndViaTraceMm = +groundDistance.toFixed(3);
            profile.gndViaTraceSource = device.refdes;
          }
        }
        found.push({
          portType, presetName: preset.name, sourceLabel, profile, nets, signalNets, protectedNets,
          detail: [detail, signalNets.join(', '), protectionSummary].filter(Boolean).join(' · '),
          protectionParts, protectionStatus, protectionSummary,
        });
      };

      const classifyText = (text) => {
        const up = String(text || '').toUpperCase();
        if (!up) return null;
        if (/TYPE[-_ ]?C|USBC|USB 3|USB3\.|SSRX|SSTX|(?:^|[_\s])(?:CC[12]|SBU[12])\b/.test(up)) return 'usb3_typec';
        if (/USB|(?:^|[_\s])D(?:[+-]|[PM]\b)|VBUS/.test(up)) return 'usb2';
        if (/CANH|CANL|CAN[_-]|RS485|485[_-]|MODBUS/.test(up)) return 'can_rs485';
        if (/HDMI|TMDS|ETH|MDI|RJ45|RGMII/.test(up)) return 'eth_hdmi';
        if (/VBAT|BAT\+|B\+|PACK\+|CELL\+|LIPO|BATTERY/.test(up)) return 'battery_pack';
        if (/UART|TXD|RXD|I2C|SCL|SDA|SPI|MOSI|MISO|SWDIO|SWCLK|JTAG/.test(up)) return 'uart_i2c_spi';
        if (/DC[_-]?IN|VIN|PWR[_-]?IN|\+12V|\+24V|12V_IN|24V_IN/.test(up)) return 'dc_power_vbus';
        if (/GPIO|KEY|BTN|HEADER|PINHEAD/.test(up)) return 'gpio_header';
        return null;
      };

      const claimed = new Set();
      for (const comp of comps) {
        if (suppressors.has(comp)) continue;
        const ref = refOf(comp);
        const desc = [comp.name, comp.value, comp.model, comp.description, comp.footprint_name, comp.footprint, comp.package, comp.category_zh]
          .filter(Boolean).join(' ');
        if (!comp.connector && !/^(?:J|P|CN|CON|USB|TYPE[-_]?C|H|BAT|X)\d+/i.test(ref) &&
            !/CONN|HDR|HEADER|RECEPTACLE|RJ45|TERMINAL|连接器|插座/i.test(desc)) continue;
        if (/^(?:X|Y)\d/i.test(ref) && /CRYSTAL|OSC[-_ ]|(?:K|M)HZ|晶振/i.test(desc)) continue;
        const signals = comp.nets.filter(isSignal);
        const identity = ref + ' ' + desc;
        const explicitUsb = /USB|TYPE[-_ ]?C/i.test(identity);
        const usbPins = signals.filter(n => /USB|^(?:D[PM+-]|CC[12]|SBU[12]|ID|(?:SS)?(?:TX|RX)\d*[PN+-])$/i.test(n));
        // A breakout header may expose USB D+/D- or VBAT alongside unrelated GPIOs.
        // Retain its own profile instead of making another USB or battery port.
        const mixedHeader = !explicitUsb && signals.length >= 4 && usbPins.length < signals.length / 2 &&
          (/HDR|HEADER|排针|排母/i.test(desc) || /^(?:P|H|J)\d/i.test(ref));
        const kind = mixedHeader ? 'gpio_header' :
          classifyText(identity + ' ' + comp.nets.join(' ')) || 'gpio_header';
        let voltage = 0;
        for (const n of comp.nets) {
          claimed.add(key(n));
          const railV = railVoltMap.get(key(n));
          if (!mixedHeader || (railV <= 5.5 && !/VBAT|VBUS|VIN/i.test(n))) {
            voltage = Math.max(voltage, railV || 0);
          }
        }
        addPort(kind, ref || desc.slice(0, 16) || '外部接口', desc, voltage, comp.nets, comp);
      }
      // Only use USB net-name fallback on boards with no identified USB connector.
      // Unassigned pair labels and rail names are not additional physical connectors.
      const hasUsbConnector = found.some(p => p.portType.startsWith('usb'));

      // Scan nets / rails
      const netItems = []
        .concat(Array.isArray(boardSummary.nets) ? boardSummary.nets : [])
        .concat(Array.isArray(boardSummary.rails) ? boardSummary.rails : []);

      netItems.forEach((n) => {
        const netName = typeof n === 'string' ? n : String((n && (n.net || n.name)) || '');
        const volt = n && typeof n === 'object' ? Number(n.nominal_voltage_v || n.voltage_v || n.voltage) : NaN;
        const kind = classifyText(netName);
        if (!kind || claimed.has(key(netName)) || (hasUsbConnector && kind.startsWith('usb'))) return;
        claimed.add(key(netName));
        let vUse = Number.isFinite(volt) && volt > 0 ? volt : null;
        if (!vUse) {
          if (/24V/i.test(netName)) vUse = 24;
          else if (/12V/i.test(netName)) vUse = 12;
          else if (/5V|VBUS/i.test(netName)) vUse = 5;
          else if (/3V3|3\.3V/i.test(netName)) vUse = 3.3;
        }
        addPort(kind, netName, '检测到网络 ' + netName, vUse, [netName]);
      });

      return found;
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
      detectBoardFilterNetworks,
      parseSimplePassiveValue,
      VERIFIED_ESD_SPECS,
    };
  })();
