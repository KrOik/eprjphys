var eprjphysTaskModule = (() => {
  'use strict';

  /* @@include task/guards_rollback.js */
  /* @@include task/constants_envelope.js */
  /* @@include task/drc_diff.js */
  /* @@include task/geometry_helpers.js */
  /* @@include task/patch_widen_shove_strap.js */
  /* @@include task/patch_meander.js */
  /* @@include task/patch_via_keepout.js */
  /* @@include task/patch_esd_teardrop.js */
  /* @@include task/patch_anchor_span.js */
  /* @@include task/patch_bound_rules.js */
  /* @@include task/viewport_locate.js */
  /* @@include task/schematic_payload.js */
  /* @@include task/schematic_harvest.js */
  /* @@include task/handlers_core.js */
  /* @@include task/handlers_patches.js */
  /* @@include task/handlers_pinout.js */
  /* @@include task/handlers_silkscreen.js */

  const handlers = {
    '/bridge/eprjphys/ping': handlePing,
    '/bridge/eprjphys/context': handleContext,
    '/bridge/eprjphys/locate': handleLocate,
    '/bridge/eprjphys/export-document': handleExportDocument,
    '/bridge/eprjphys/apply-patches': handleApplyPatches,
    '/bridge/eprjphys/read-project-pinout': handleReadProjectPinout,
    '/bridge/eprjphys/silkscreen/place': handleSilkscreenPlace,
    '/bridge/eprjphys/silkscreen/delete': handleSilkscreenDelete,
    '/bridge/eprjphys/envelope/roundtrip': handleEnvelopeRoundtrip,
  };

  return {
    abi: ABI_VERSION,
    isIdle,
    setOwnershipGuard,
    setExecutionGuard,
    setExecutionDeadline,
    packEnvelope,
    unpackEnvelope,
    extractDrcErrorCount,
    extractDrcInfo,
    diffDrcInfo,
    buildDrcFingerprint,
    resolveLayerId,
    syncDiffRules,
    handlers,
  };
})();
