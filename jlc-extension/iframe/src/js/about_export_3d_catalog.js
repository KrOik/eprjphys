  // The inventory describes host bindings only. It never generates model IDs or geometry.
  const AboutExport3DCatalog = (() => {
    const DEFAULT_FORMAT = 'step';
    const FORMATS = [
      { id: 'step', source: 'step', label: 'STEP 装配体 (.step)', mime: 'application/step' },
      { id: 'stp', source: 'step', label: 'STEP 装配体 (.stp)', mime: 'application/step' },
      { id: 'obj', source: 'obj', label: 'OBJ 原生文件 / 材质包', mime: 'model/obj' },
      { id: 'stl', source: 'obj', label: 'STL · 从 OBJ 转换', mime: 'model/stl' },
      { id: '3mf', source: 'obj', label: '3MF · 从 OBJ 转换', mime: 'model/3mf' },
    ];
    const FORMAT_MAP = new Map(FORMATS.map(f => [f.id, f]));

    function format(value) {
      const key = String(value || DEFAULT_FORMAT).trim().toLowerCase().replace(/^\./, '');
      const spec = FORMAT_MAP.get(key);
      if (!spec) throw new Error('不支持所选的整板 3D 格式。请选择 STEP 或 OBJ。');
      return spec;
    }

    function text(value) {
      return typeof value === 'string' ? value.trim() : '';
    }

    function componentRecord(c, host = false) {
      const attrs = c.getState_OtherProperty?.() || c.otherProperty || {};
      const fp = c.getState_Footprint?.();
      const layer = c.getState_Layer?.() ?? c.layer;
      // Current SDK returns a library object, even for an empty association.
      // Never override an explicit empty association with obsolete custom properties.
      const nativeGetter = typeof c.getState_Model3D === 'function';
      const model = nativeGetter ? c.getState_Model3D() : c.model3D || c.model;
      const hasRecord = nativeGetter || typeof c.getState_Model3DUuid === 'function' ||
        model != null || c.model3dUuid != null || c.model_3d_uuid != null || attrs['3D Model'] != null;
      const uuid = nativeGetter ? text(model?.uuid) :
        text(model?.uuid || c.getState_Model3DUuid?.() || c.model3dUuid || c.model_3d_uuid || attrs['3D Model']);
      const suspect = /^(?:jlc3d-|native-|null$|undefined$|0{32}$)/i.test(uuid);
      const status = suspect ? 'suspect' : uuid ? 'bound' : hasRecord || host ? 'missing' : 'unknown';
      const rawFootprint = text(fp?.name || c.getState_FootprintName?.() || c.footprint_name ||
        c.footprintName || c.footprint || attrs.Footprint || attrs.Package);
      return {
        refdes: text(c.getState_Designator?.() || c.designator || c.refdes || c.ref) || '—',
        footprint: rawFootprint || '—',
        layerLabel: layer == null ? '—' : /^(?:2|bottom.*|b\.cu|底.*|背.*)$/i.test(String(layer)) ? '背面' : '正面',
        modelUuid: suspect ? '' : uuid,
        modelTitle: status === 'bound'
          ? text(model?.name || c.model3dTitle || c.model_3d_title || attrs['3D Model Title']) || uuid
          : suspect ? '标识异常，请在 EDA 中核对' : status === 'missing' ? '未绑定 3D 模型' : '未读取到绑定信息',
        status,
      };
    }

    function inventory(list, host = false) {
      if (!Array.isArray(list)) return null;
      const rows = list.filter(Boolean).map(c => componentRecord(c, host));
      const bound = rows.filter(r => r.status === 'bound').length;
      const unknown = rows.filter(r => r.status === 'unknown').length;
      const missing = rows.length - bound - unknown;
      return { rows, total: rows.length, bound, missing, unknown };
    }

    // Large drill pads include footprints (e.g. M1), not just free pads. A drill is
    // an observation to verify against the file, never an instruction to cut a model.
    function drillChecks(scene) {
      const checks = new Map();
      for (const pad of scene?.pads || []) {
        const x = Number(pad.x), y = Number(pad.y), d = Number(pad.drill);
        if (![x, y, d].every(Number.isFinite) || d < 2 || pad.x == null || pad.y == null) continue;
        const key = [x, y, d].map(n => n.toFixed(3)).join('/');
        checks.set(key, { x, y, d, refdes: text(pad.ref) || '(' + x.toFixed(2) + ', ' + y.toFixed(2) + ')' });
      }
      return Array.from(checks.values());
    }

    // The native exporter runs inside the editor. Version 4.1.126 exhausted the
    // renderer on a 1,497-part board. Keep this guard aligned with the CLI.
    const largeBoard = count => count >= 1000;
    const sameDocument = (a, b) => Boolean(a?.documentUuid && a.documentUuid === b?.documentUuid &&
      (a.projectUuid || '') === (b.projectUuid || ''));
    return { DEFAULT_FORMAT, FORMATS, format, inventory, drillChecks, largeBoard, sameDocument };
  })();
