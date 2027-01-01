  function packEnvelope(key, payload, statusOnly = false) {
    if (typeof BridgeProtocol !== 'undefined' && BridgeProtocol && typeof BridgeProtocol.packJsonEnvelope === 'function') {
      return BridgeProtocol.packJsonEnvelope(key, payload, statusOnly);
    }
    const serialized = JSON.stringify(payload);
    if (statusOnly) {
      const wrapped = {};
      wrapped[key] = serialized;
      return wrapped;
    }
    const out =
      payload && typeof payload === 'object' && !Array.isArray(payload)
        ? Object.assign({}, payload)
        : { value: payload };
    out[key] = serialized;
    return out;
  }

  /**
   * @param {any} raw
   * @param {...string} keys
   */
  function unpackEnvelope(raw, ...keys) {
    if (typeof BridgeProtocol !== 'undefined' && BridgeProtocol && typeof BridgeProtocol.unpackJsonEnvelope === 'function') {
      return BridgeProtocol.unpackJsonEnvelope(raw, ...keys);
    }
    if (!raw || typeof raw !== 'object') {
      return raw;
    }
    for (let i = 0; i < keys.length; i += 1) {
      const key = keys[i];
      if (Object.prototype.hasOwnProperty.call(raw, key) && typeof raw[key] === 'string') {
        try {
          return JSON.parse(raw[key]);
        } catch (_parseErr) {
          throw makeCodedError('BRIDGE_RESPONSE_ENVELOPE_INVALID');
        }
      }
    }
    return raw;
  }

  const ADD_PAD_VIA_KIND = 'add_pad_via';
  const VIA_PATCH_KINDS = [ADD_PAD_VIA_KIND, 'add_current_via', 'add_thermal_via', 'add_stitching_via'];
  const TRACE_WIDENING_ENABLED = false;
  const WIDEN_TRACE_KIND = 'widen_trace';
  const SHOVE_TRACE_KIND = 'shove_trace';
  const ADD_COPPER_STRAP_KIND = 'add_copper_strap';
  const MEANDER_TRACE_KIND = 'meander_trace';
  const MOVE_STITCHING_VIA_KIND = 'move_stitching_via';
  const ADD_KEEPOUT_REGION_KIND = 'add_keepout_region';
  const SPLIT_ESD_BYPASS_KIND = 'split_esd_bypass';
  const ADD_TEARDROP_POUR_KIND = 'add_teardrop_pour';
  const ROUTE_ANCHOR_SPAN_KIND = 'route_anchor_span';
  const MIL_TO_MM = 0.0254;
  const MM_TO_MIL = 1 / MIL_TO_MM;
  const DEFAULT_TRACE_MATCH_TOL_MIL = 2.0;
  const DEFAULT_VIA_MATCH_TOL_MIL = 4.0;
  const DEFAULT_ESD_BOX_MARGIN_MIL = 45.0;
  const MAX_TRACE_WIDTH_MIL = 2000;
  const DRC_COORD_ROUND_MIL = 1;
  const MAX_NEW_ERROR_SAMPLES = 5;
  const MAX_PATCHES_PER_GROUP = 256;
