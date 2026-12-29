import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const JS_DIR = resolve(ROOT, 'iframe/src/js');

function readJs(name) {
  return readFileSync(resolve(JS_DIR, name), 'utf8');
}

/**
 * Rich canonical topology fixture exercising:
 * - center hub (U1), left IO (USB1), right IO (H2), top clock (X1), bottom power (LDO1)
 * - multiple grouped passives/chips of same category for grouping & expansion checks
 * - multi-pin data bus edge for topologyBusLayout()
 * - power/data/clock harnesses (>2 edges per domain)
 * - route / data_paths hops
 */
function buildRichTopologyFixture() {
  const mkNode = (refdes, category_zh, kind, extra = {}) => ({
    refdes,
    category_zh,
    kind,
    value: extra.value || '',
    footprint: extra.footprint || 'SOIC-8',
    symbol: extra.symbol || refdes,
    description: '',
    category_source: 'role',
    input_ports: extra.input_ports || [],
    output_ports: extra.output_ports || [],
    bidir_ports: extra.bidir_ports || [],
    power_ports: extra.power_ports || [],
  });

  const nodes = [
    mkNode('U1', '微控制器', 'mcu_soc', {
      power_ports: [
        { pin_number: '1', net: '+3V3', direction: 'power_in' },
        { pin_number: '2', net: 'GND', direction: 'ground' },
      ],
      bidir_ports: [
        { pin_number: '3', net: 'USB_DP' },
        { pin_number: '4', net: 'USB_DM' },
        { pin_number: '5', net: 'UART_TX' },
        { pin_number: '6', net: 'UART_RX' },
        { pin_number: '7', net: 'SPI_CLK' },
        { pin_number: '8', net: 'SPI_MOSI' },
        { pin_number: '9', net: 'SPI_MISO' },
        { pin_number: '10', net: 'CAN_TX' },
        { pin_number: '11', net: 'CAN_RX' },
        { pin_number: '12', net: 'I2C_SDA' },
        { pin_number: '13', net: 'I2C_SCL' },
      ],
      input_ports: [{ pin_number: '14', net: 'XTAL_IN' }],
    }),
    mkNode('USB1', '外部接口', 'connector', {
      power_ports: [{ pin_number: '1', net: '+5V', direction: 'power_out' }],
      bidir_ports: [
        { pin_number: '2', net: 'USB_DP' },
        { pin_number: '3', net: 'USB_DM' },
      ],
    }),
    mkNode('H2', '排针接口', 'connector', {
      bidir_ports: [
        { pin_number: '1', net: 'UART_TX' },
        { pin_number: '2', net: 'UART_RX' },
      ],
    }),
    mkNode('LDO1', '稳压器', 'power_regulator', {
      power_ports: [
        { pin_number: '1', net: '+5V', direction: 'power_in' },
        { pin_number: '2', net: '+3V3', direction: 'power_out' },
        { pin_number: '3', net: 'GND', direction: 'ground' },
      ],
    }),
    mkNode('X1', '晶振', 'clock_source', {
      output_ports: [{ pin_number: '1', net: 'XTAL_IN' }],
    }),
    mkNode('U2', '通信芯片', 'ic', {
      power_ports: [{ pin_number: '1', net: '+3V3', direction: 'power_in' }],
      bidir_ports: [
        { pin_number: '2', net: 'CAN_TX' },
        { pin_number: '3', net: 'CAN_RX' },
      ],
    }),
    mkNode('U3', '传感器', 'ic', {
      power_ports: [{ pin_number: '1', net: '+3V3', direction: 'power_in' }],
      bidir_ports: [
        { pin_number: '2', net: 'I2C_SDA' },
        { pin_number: '3', net: 'I2C_SCL' },
      ],
    }),
    mkNode('U4', '传感器', 'ic', {
      power_ports: [{ pin_number: '1', net: '+3V3', direction: 'power_in' }],
      bidir_ports: [
        { pin_number: '2', net: 'SPI_CLK' },
        { pin_number: '3', net: 'SPI_MOSI' },
        { pin_number: '4', net: 'SPI_MISO' },
      ],
    }),
  ];

  const mkEdge = (edge_id, source_ref, target_ref, domain, label, nets, pin_pairs, signal_groups = []) => ({
    edge_id,
    source_ref,
    target_ref,
    domain,
    direction: 'forward',
    label,
    nets,
    pin_pairs,
    series_components: [],
    shunt_components: [],
    component_counts: { series: 0, shunt: 0, total_passive: 0 },
    signal_groups,
  });

  const edges = [
    mkEdge('e_pwr_5v', 'USB1', 'LDO1', 'power', '+5V', ['+5V'], [
      { source_pin: '1', source_net: '+5V', target_pin: '1', target_net: '+5V' },
    ]),
    mkEdge('e_pwr_u1', 'LDO1', 'U1', 'power', '+3V3', ['+3V3'], [
      { source_pin: '2', source_net: '+3V3', target_pin: '1', target_net: '+3V3' },
    ]),
    mkEdge('e_pwr_u2', 'LDO1', 'U2', 'power', '+3V3', ['+3V3'], [
      { source_pin: '2', source_net: '+3V3', target_pin: '1', target_net: '+3V3' },
    ]),
    mkEdge('e_pwr_u3', 'LDO1', 'U3', 'power', '+3V3', ['+3V3'], [
      { source_pin: '2', source_net: '+3V3', target_pin: '1', target_net: '+3V3' },
    ]),
    mkEdge('e_pwr_u4', 'LDO1', 'U4', 'power', '+3V3', ['+3V3'], [
      { source_pin: '2', source_net: '+3V3', target_pin: '1', target_net: '+3V3' },
    ]),
    mkEdge('e_clk', 'X1', 'U1', 'clock', 'XTAL', ['XTAL_IN'], [
      { source_pin: '1', source_net: 'XTAL_IN', target_pin: '14', target_net: 'XTAL_IN' },
    ]),
    mkEdge('e_usb', 'USB1', 'U1', 'data', 'USB', ['USB_DP', 'USB_DM'], [
      { source_pin: '2', source_net: 'USB_DP', target_pin: '3', target_net: 'USB_DP' },
      { source_pin: '3', source_net: 'USB_DM', target_pin: '4', target_net: 'USB_DM' },
    ], ['USB']),
    mkEdge('e_uart', 'U1', 'H2', 'data', 'UART', ['UART_TX', 'UART_RX'], [
      { source_pin: '5', source_net: 'UART_TX', target_pin: '1', target_net: 'UART_TX' },
      { source_pin: '6', source_net: 'UART_RX', target_pin: '2', target_net: 'UART_RX' },
    ], ['UART']),
    mkEdge('e_can', 'U1', 'U2', 'data', 'CAN', ['CAN_TX', 'CAN_RX'], [
      { source_pin: '10', source_net: 'CAN_TX', target_pin: '2', target_net: 'CAN_TX' },
      { source_pin: '11', source_net: 'CAN_RX', target_pin: '3', target_net: 'CAN_RX' },
    ], ['CAN']),
    mkEdge('e_i2c', 'U1', 'U3', 'data', 'I2C', ['I2C_SDA', 'I2C_SCL'], [
      { source_pin: '12', source_net: 'I2C_SDA', target_pin: '2', target_net: 'I2C_SDA' },
      { source_pin: '13', source_net: 'I2C_SCL', target_pin: '3', target_net: 'I2C_SCL' },
    ], ['I2C']),
    mkEdge('e_spi', 'U1', 'U4', 'data', 'SPI', ['SPI_CLK', 'SPI_MOSI', 'SPI_MISO'], [
      { source_pin: '7', source_net: 'SPI_CLK', target_pin: '2', target_net: 'SPI_CLK' },
      { source_pin: '8', source_net: 'SPI_MOSI', target_pin: '3', target_net: 'SPI_MOSI' },
      { source_pin: '9', source_net: 'SPI_MISO', target_pin: '4', target_net: 'SPI_MISO' },
    ], ['SPI']),
  ];

  return {
    schema_version: 'eprjphys/topology/v1',
    nodes,
    edges,
    power_tree: [
      { rail_net: '+5V', parent_rail_net: null, depth: 0, nominal_v: 5.0, source_refs: ['USB1'], load_refs: ['LDO1'], decoupling_cap_refs: [] },
      { rail_net: '+3V3', parent_rail_net: '+5V', depth: 1, nominal_v: 3.3, source_refs: ['LDO1'], load_refs: ['U1', 'U2', 'U3', 'U4'], decoupling_cap_refs: [] },
    ],
    clock_tree: [{ clock_net: 'XTAL_IN', source_ref: 'X1', sink_refs: ['U1'] }],
    data_paths: [
      {
        path_id: 'p_usb_uart',
        node_chain: ['USB1', 'U1', 'H2'],
        hops: [edges[6], edges[7]],
      },
    ],
    net_directory: {
      '+5V': { net_class: 'power', pins: ['USB1.1', 'LDO1.1'], shunt_refs: [] },
      '+3V3': { net_class: 'power', pins: ['LDO1.2', 'U1.1', 'U2.1', 'U3.1', 'U4.1'], shunt_refs: [] },
      GND: { net_class: 'ground', pins: ['LDO1.3', 'U1.2'], shunt_refs: [] },
    },
  };
}

describe('board topology frontend layout, styles, harnesses, and card labels', () => {
  it('computes orthogonal collision-free canvas layouts with grouping, routes, and bus details', () => {
    const ctx = vm.createContext({ Math, Map, Set, Array, Object, Number, String, JSON });
    vm.runInContext(
      `${readJs('topology_layout.js')}\nglobalThis.__out = { topologyLayout, topologyBusLayout };`,
      ctx,
    );
    const { topologyLayout, topologyBusLayout } = ctx.__out;

    const data = buildRichTopologyFixture();
    const { nodes, edges } = data;
    const route = data.data_paths[0]?.hops || [];
    const onPath = new Set(route.flatMap(e => [e.source_ref, e.target_ref]));

    for (const vertical of [false, true]) {
      for (const group of [false, true]) {
        const opts = { vertical, group, route };
        const { boxes, wires, width, height } = topologyLayout(nodes, edges, opts);
        expect(boxes.reduce((n, b) => n + b.members.length, 0)).toBe(nodes.length);
        expect(new Set(boxes.map(b => [b.x, b.y].join(':'))).size).toBe(boxes.length);
        expect(boxes.every(b => b.x >= 0 && b.y >= 0 && b.x + b.w <= width && b.y + b.h <= height)).toBe(true);

        for (const b of boxes.filter(box => box.members.length > 1)) {
          expect(b.members.every(n => !onPath.has(n.refdes))).toBe(true);
          const expanded = new Set([b.n.category_zh]);
          const open = topologyLayout(nodes, edges, { ...opts, expanded });
          expect(open.boxes.length).toBeGreaterThan(boxes.length);
        }

        if (!group) {
          expect(wires.flatMap(w => w.edges).length).toBe(edges.length);
        }

        for (const w of wires) {
          for (let i = 1; i < w.points.length; i++) {
            const [x, y] = w.points[i - 1];
            const [u, v] = w.points[i];
            expect(x === u || y === v).toBe(true);
            for (const b of boxes) {
              expect(
                Math.max(x, u) <= b.x
                || Math.min(x, u) >= b.x + b.w
                || Math.max(y, v) <= b.y
                || Math.min(y, v) >= b.y + b.h,
              ).toBe(true);
            }
          }
          if (w.onRoute) expect(w.points.length).toBe(2);
          if (w.junctions?.length) {
            expect(Boolean(w.net && w.out.wires.every(o => o.net === w.net))).toBe(true);
          }
          if (!group && w.bus) {
            const detail = topologyBusLayout(w);
            expect(detail.wires.length).toBe(w.edges.flatMap(e => e.pin_pairs).length);
            expect(detail.wires.every(line => line.label && line.points[0][1] === line.points[1][1])).toBe(true);
          }
        }
      }
    }
  });

  it('keeps topology styles isolated from solver rules and presets', async () => {
    const store = new Map();
    const events = [];
    const elements = {
      rulesModalBackdrop: { classList: { remove() {} } },
      rulesPresetSelect: { value: 'standard_1oz' },
    };
    const ctx = vm.createContext({
      window: {
        localStorage: {
          getItem: k => store.get(k),
          setItem: (k, v) => store.set(k, v),
        },
      },
      Bus: { emit: (...args) => events.push(args) },
      state: {},
      $: id => elements[id] || null,
      showBanner: () => {},
      ManifestRulesEditor: { gateLabel: 'Gates', saveManifestIfDirty() {}, saveIntentIfDirty() {} },
      Math, Map, Set, Array, Object, Number, String, JSON, RegExp, Error, Promise,
    });
    vm.runInContext(
      `${readJs('topology_styles.js')}\n${readJs('rules_config.js')}\n`
      + 'globalThis.__api = { TopologyStyles, buildRuleOverridesPayload, draftDesignRules, '
      + 'getActiveDesignRules, applyDraftDesignRules, loadStoredDesignRules, closeDesignRulesModal, '
      + 'changePhysicalPreset, DESIGN_RULE_PRESETS, DESIGN_RULES_STORAGE_KEY, state };',
      ctx,
    );

    const api = ctx.__api;
    const s = api.TopologyStyles;
    const initial = JSON.stringify(s.presets);
    const overrides = api.buildRuleOverridesPayload();
    const draft = api.draftDesignRules.topologyStyle;

    expect(s.selected(draft)).toBe(s.standard);
    expect(Object.values(s.standard.lines).map(s.dash)).toEqual([[], [8, 4], [2, 3]]);
    expect(s.border(s.standard.cards.io, false)).toBe('--border-control-hi');
    expect(s.border(s.standard.cards.chip, true)).toBe('--series-5');
    expect(s.contrast('#161616')).toBe('white');
    expect(s.contrast('#F1F1F1')).toBe('black');

    for (const [i, p] of s.presets.entries()) {
      const copy = s.normalize({ active: -i });
      expect(s.selected(copy)).toBe(p);
      s.editable(copy).cards.io.shape = 'none';
      expect(s.selected(copy)).not.toBe(p);
    }

    const edit = s.editable(draft);
    edit.cards.io.shape = 'dot';
    edit.cards.io.badge = '#9876AB';
    edit.cards.io.border = 'badge';
    edit.lines.data.pattern = 'dashdot';
    edit.lines.data.width = 3;
    expect(s.border(edit.cards.io, false)).toBe('#9876AB');
    expect(s.sample(edit.lines.data, 20)).toMatch(/8 3 2 3/);
    expect(s.selected(api.getActiveDesignRules().topologyStyle)).toBe(s.standard);
    expect(s.copy(draft, '夜间')).toBeTruthy();
    expect(!s.copy(draft, '夜间') && !s.copy(draft, '默认样式')).toBe(true);
    s.editable(draft).cards.io.shape = 'square';
    expect(edit.cards.io.shape).toBe('dot');

    await api.applyDraftDesignRules(false);
    expect(api.getActiveDesignRules().rulerUnit).toBe('mm');
    api.draftDesignRules.rulerUnit = 'mil';
    await api.applyDraftDesignRules(false);
    expect(events.some(([name, unit]) => name === 'pcb-ruler-unit' && unit === 'mil')).toBe(true);
    expect(api.loadStoredDesignRules().rulerUnit).toBe('mil');
    expect(api.getActiveDesignRules().unit).toBe('mm');
    expect(api.state.rulesDirty).toBeFalsy();
    expect(api.buildRuleOverridesPayload()).toEqual(overrides);
    expect(api.loadStoredDesignRules().topologyStyle).toEqual(draft);

    s.editable(draft).cards.io.shape = 'none';
    api.closeDesignRulesModal();
    expect(s.current.cards.io.shape).toBe('square');

    api.changePhysicalPreset(api.DESIGN_RULE_PRESETS.high_current_2oz);
    expect(api.draftDesignRules.rulerUnit).toBe('mil');
    expect(api.draftDesignRules.topologyStyle).toBe(draft);
    expect(JSON.stringify(s.presets)).toBe(initial);

    store.set(api.DESIGN_RULES_STORAGE_KEY, JSON.stringify({ dropWarnPct: 7 }));
    expect(api.loadStoredDesignRules().dropWarnPct).toBe(7);
    expect(s.selected(api.loadStoredDesignRules().topologyStyle)).toBe(s.standard);

    const bad = s.normalize({
      active: 2,
      profiles: [
        null,
        {
          name: 'X',
          cards: { io: { border: 'url(bad)', shape: 'constructor', badge: '#12345x' } },
          lines: { clock: { color: 'var(--unknown)', width: 1000, pattern: '__proto__' } },
        },
      ],
    });
    expect(s.selected(bad).cards.io).toEqual(s.standard.cards.io);
    expect(s.selected(bad).lines.clock).toEqual(s.standard.lines.clock);
  });

  it('computes system block roles, catalog, and orthogonal harnesses', () => {
    const ctx = vm.createContext({ Math, Map, Set, Array, Object, Number, String, JSON, RegExp });
    vm.runInContext(
      `${readJs('topology_blocks.js')}\n${readJs('topology_filters.js')}\n`
      + 'globalThis.__out = { topologyRoles, topologyCatalog, topologyBlockLayout };',
      ctx,
    );
    const { topologyRoles, topologyCatalog, topologyBlockLayout } = ctx.__out;

    const data = buildRichTopologyFixture();
    const { nodes, edges } = data;
    const roles = topologyRoles(nodes, edges);
    expect(roles.get('U1').side).toBe('center');
    expect(roles.get('USB1').side).toBe('left');
    expect(roles.get('H2').side).toBe('right');
    expect(roles.get('LDO1').side).toBe('bottom');
    expect(roles.get('X1').side).toBe('top');
    expect(topologyRoles(nodes, edges, 'U2').get('U2').side).toBe('center');

    const catalog = topologyCatalog(data);
    expect(catalog.rails.size).toBe(data.power_tree.length);
    expect(catalog.dataIds.size).toBe(edges.filter(e => e.domain === 'data').length);

    for (const group of [true, false]) {
      const { boxes, wires, strokes, width, height } = topologyBlockLayout(nodes, edges, { group, roles });
      const hub = boxes.find(b => b.hub);
      expect(hub.n.refdes).toBe('U1');
      expect(hub.members.length).toBe(1);
      expect(strokes.some(s => s.harness && s.edges.length > 2)).toBe(true);
      expect(new Set(strokes.flatMap(s => s.edges))).toEqual(new Set(wires.flatMap(w => w.edges)));

      for (const b of boxes) {
        if (b.side === 'bottom') expect(b.y).toBeGreaterThan(hub.y);
        if (b.side === 'top') expect(b.y).toBeLessThan(hub.y);
        for (const ports of Object.values(b.ports)) {
          for (const d of ['data', 'power', 'clock']) {
            const bank = ports.filter(p => p.wire.domain === d);
            if (bank.length > 2) {
              expect(new Set(bank.map(p => p.point.join(','))).size).toBe(1);
            }
          }
        }
      }

      for (const s of strokes) {
        const [[x, y], [u, v]] = s.points;
        expect(s.edges.every(e => e.domain === s.domain)).toBe(true);
        expect(x === u || y === v).toBe(true);
        expect(s.points.every(([px, py]) => px >= 0 && py >= 0 && px <= width && py <= height)).toBe(true);
        for (const b of boxes) {
          expect(
            Math.max(x, u) <= b.x
            || Math.min(x, u) >= b.x + b.w
            || Math.max(y, v) <= b.y
            || Math.min(y, v) >= b.y + b.h,
          ).toBe(true);
        }
      }
    }
  });

  it('derives canvas selected card labels from pin_pairs rather than layout side', () => {
    const ctx = vm.createContext({ Math, Map, Set, Array, Object, Number, String, JSON, RegExp });
    vm.runInContext(
      `${readJs('topology_graph.js')}\nglobalThis.__out = { topologyPortColumns, topologyPinTraces };`,
      ctx,
    );
    const { topologyPortColumns, topologyPinTraces } = ctx.__out;

    const n = {
      refdes: 'LED3',
      category_zh: '电源指示灯',
      input_ports: [],
      output_ports: [],
      bidir_ports: [],
      power_ports: [
        { pin_number: '1', net: '+3V3', direction: 'power_in' },
        { pin_number: '2', net: '$2N2252', direction: 'ground' },
      ],
    };
    const edge = {
      edge_id: 'tx',
      label: 'UART',
      source_ref: 'U1',
      target_ref: 'J1',
      pin_pairs: [{ source_pin: '3', target_pin: '1' }],
    };
    const box = { n, incoming: [{ edges: [edge] }], outgoing: [] };
    expect(topologyPortColumns(box, new Set(['tx']))).toEqual([
      { title: '受电 1', name: '+3V3' },
      { title: '回流 1', name: '$2N2252' },
    ]);

    box.n = { ...n, refdes: 'U1', category_zh: '微控制器', output_ports: [{ pin_number: '3', net: 'TX' }] };
    expect(topologyPortColumns(box, new Set(['tx']))).toEqual([
      { title: '入 1', name: '+3V3' },
      { title: '出/双 1', name: 'UART' },
    ]);

    const directory = {
      $2N2252: { pins: ['LED3.2', 'R1.1'], net_class: 'auto_net', shunt_refs: ['R1'] },
      GND: { pins: ['R1.2', 'U1.7'], net_class: 'ground', shunt_refs: [] },
    };
    const ground = topologyPinTraces({ nodes: [n], edges: [], net_directory: directory });
    const ret = topologyPortColumns({ n }, new Set(), ground)[1];
    expect(ret.name).toBe('$2N2252');
    expect(ret.tooltip).toBe('LED3.2 · $2N2252\n↳ R1.1 — R1.2 · GND');

    const chip = {
      ...box.n,
      kind: 'mcu_soc',
      power_ports: [],
      output_ports: [{ pin_number: '3', pin_name: 'PA4', net: 'CTRL' }],
    };
    for (const net of ['CTRL', '$2N2252']) {
      const lamp = {
        ...n,
        category_zh: '指示灯',
        power_ports: [n.power_ports[0]],
        input_ports: [{ pin_number: '2', pin_name: 'K', net }],
      };
      const control = {
        ...edge,
        target_ref: 'LED3',
        label: 'GPIO',
        pin_pairs: [{ source_pin: '3', source_net: 'CTRL', target_pin: '2', target_net: net }],
        series_components: net === 'CTRL' ? [] : [{ refdes: 'R1', nets: [net, 'CTRL'] }],
      };
      const traces = topologyPinTraces({ nodes: [lamp, chip], edges: [control] });
      const b = { n: lamp, incoming: [{ edges: [control] }], outgoing: [] };
      const col = topologyPortColumns(b, new Set(['tx']), traces)[1];
      expect(col.name).toBe(net === 'CTRL' ? 'U1.3' : net);
      expect(col.tooltip).toContain('U1.3 · PA4 · CTRL');
      expect(col.tooltip.includes('R1')).toBe(net !== 'CTRL');
      expect(traces.lines.get('tx')[0]).toContain('LED3.2 · K');
    }
  });

  it('maps offline device categories to topology block types consistently', () => {
    const ctx = vm.createContext({ Math, Map, Set, Array, Object, Number, String, JSON });
    vm.runInContext(`${readJs('topology_blocks.js')}\nglobalThis.__topologyType = topologyType;`, ctx);
    const topologyType = ctx.__topologyType;

    expect(topologyType({ kind: 'power_switch', category_zh: '限流开关' })).toBe('supply');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: '负载开关' })).toBe('supply');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: '隔离电源' })).toBe('supply');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: 'USB PD 控制器' })).toBe('link');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: '音频编解码' })).toBe('link');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: '音频功放' })).toBe('discrete');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: '半桥驱动' })).toBe('discrete');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: '传感器' })).toBe('discrete');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: 'eMMC 存储器' })).toBe('storage');
    expect(topologyType({ kind: 'transceiver_ic', category_zh: '实时时钟' })).toBe('clock');
  });
});
