  async function handleSilkscreenPlace(params) {
    return await runWrite(async () => {
      const req = params && typeof params === 'object' ? params : {};
      const pngBase64 = typeof req.pngBase64 === 'string' ? req.pngBase64.trim() : '';
      const widthMm = toFiniteNum(req.widthMm);
      const heightMm = toFiniteNum(req.heightMm);
      const xMm = toFiniteNum(req.xMm);
      const yMm = toFiniteNum(req.yMm);
      const hasLayerInput =
        req.layerId !== undefined || req.layer_id !== undefined || req.layer !== undefined;
      const targetLayer = hasLayerInput ? resolveLayerId(req) : 3;

      if (
        !pngBase64 ||
        !isFiniteNum(widthMm) ||
        widthMm <= 0 ||
        !isFiniteNum(heightMm) ||
        heightMm <= 0 ||
        !isFiniteNum(xMm) ||
        !isFiniteNum(yMm) ||
        !isFiniteNum(targetLayer) ||
        !Number.isInteger(targetLayer) ||
        targetLayer <= 0
      ) {
        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: false,
            error: 'INVALID_SILKSCREEN_PARAMS',
            detail: 'pngBase64, widthMm > 0, heightMm > 0, finite xMm/yMm, and valid layerId are required.',
          },
          false,
        );
      }

      const hasSilkscreenApi = Boolean(
        typeof eda !== 'undefined' &&
          eda &&
          eda.pcb_MathPolygon &&
          typeof eda.pcb_MathPolygon.convertImageToComplexPolygon === 'function' &&
          eda.pcb_PrimitiveImage &&
          typeof eda.pcb_PrimitiveImage.create === 'function',
      );
      if (!hasSilkscreenApi) {
        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: false,
            error: 'SILKSCREEN_IMAGE_API_UNAVAILABLE',
            detail:
              '当前嘉立创 EDA 宿主未提供 pcb_MathPolygon / pcb_PrimitiveImage 接口，请升级专业版或使用离线导出功能。',
          },
          false,
        );
      }

      let imageBlob;
      try {
        imageBlob = base64ToBlob(pngBase64, 'image/png');
      } catch (decodeErr) {
        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: false,
            error: 'INVALID_BASE64_IMAGE',
            detail: decodeErr && decodeErr.message ? decodeErr.message : String(decodeErr),
          },
          false,
        );
      }

      const widthMil = widthMm * MM_TO_MIL;
      const heightMil = heightMm * MM_TO_MIL;
      const xMil = xMm * MM_TO_MIL;
      const yMil = yMm * MM_TO_MIL;
      const rotRaw = toFiniteNum(req.rotation);
      const rotationDeg = isFiniteNum(rotRaw) ? rotRaw : 0;
      const tolerance = clampNum(req.tolerance, 0, 1, 0.4);
      const simplification = clampNum(req.simplification, 0, 1, 0.46);
      const smoothing = clampNum(req.smoothing, 0, 1.33, 0);
      const despeckling = clampNum(req.despeckling, 0, 5, 0);
      const whiteAsBackground =
        req.whiteAsBackground !== undefined ? Boolean(req.whiteAsBackground) : true;
      const inversion = req.inversion !== undefined ? Boolean(req.inversion) : false;
      const vectorizeParams = {
        tolerance,
        simplification,
        smoothing,
        despeckling,
        whiteAsBackground,
        inversion,
      };

      try {
        await assertWriteAllowed();
        const complexPolygon = await eda.pcb_MathPolygon.convertImageToComplexPolygon(
          imageBlob,
          widthMil,
          heightMil,
          tolerance,
          simplification,
          smoothing,
          despeckling,
          whiteAsBackground,
          inversion,
        );
        await assertWriteAllowed();
        if (!complexPolygon) {
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'SILKSCREEN_VECTORIZE_FAILED',
              detail: 'Failed to vectorize silkscreen image into complex polygon.',
            },
            false,
          );
        }

        const img = await eda.pcb_PrimitiveImage.create(
          xMil,
          yMil,
          complexPolygon,
          targetLayer,
          widthMil,
          heightMil,
          rotationDeg,
          Boolean(req.mirror),
          Boolean(req.lock),
        );
        assertCanExecute();
        if (!img) {
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'SILKSCREEN_CREATE_FAILED',
              detail: 'pcb_PrimitiveImage.create returned an empty result.',
            },
            false,
          );
        }

        const primitiveId = callState(img, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);

        if (req.zoomToPlaced !== false) {
          try {
            if (
              primitiveId !== undefined &&
              primitiveId !== null &&
              primitiveId !== '' &&
              eda.pcb_SelectControl &&
              typeof eda.pcb_SelectControl.doSelectPrimitives === 'function'
            ) {
              await eda.pcb_SelectControl.doSelectPrimitives([primitiveId]);
            }
          } catch (_selErr) {
            // Best-effort selection.
          }
          try {
            if (
              eda.dmt_EditorControl &&
              typeof eda.dmt_EditorControl.zoomToRegion === 'function'
            ) {
              const halfX = Math.max(ZOOM_HALF_MIL, widthMil);
              const halfY = Math.max(ZOOM_HALF_MIL, heightMil);
              await eda.dmt_EditorControl.zoomToRegion(
                xMil - halfX,
                xMil + halfX,
                yMil + halfY,
                yMil - halfY,
              );
            }
          } catch (_zoomErr) {
            // Best-effort zoom.
          }
        }

        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: true,
            primitiveId: primitiveId !== undefined ? primitiveId : null,
            layerId: targetLayer,
            xMm,
            yMm,
            widthMm,
            heightMm,
            xMil,
            yMil,
            widthMil,
            heightMil,
            vectorizeParams,
          },
          false,
        );
      } catch (err) {
        if (
          err &&
          (err.code === 'BRIDGE_OWNERSHIP_LOST' || err.code === 'EXECUTION_DEADLINE_EXCEEDED')
        ) {
          throw err;
        }
        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: false,
            error: 'SILKSCREEN_PLACE_FAILED',
            detail: err && err.message ? err.message : String(err),
          },
          false,
        );
      }
    });
  }

  async function handleSilkscreenDelete(params) {
    return await runWrite(async () => {
      const req = params && typeof params === 'object' ? params : {};
      let rawIds = [];
      if (Array.isArray(req.primitiveIds)) {
        rawIds = req.primitiveIds;
      } else if (req.primitiveId !== undefined && req.primitiveId !== null && req.primitiveId !== '') {
        rawIds = [req.primitiveId];
      }
      const ids = rawIds.filter((id) => id !== undefined && id !== null && String(id).trim() !== '');
      if (ids.length === 0) {
        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: false,
            error: 'NO_PRIMITIVE_IDS_PROVIDED',
            deletedIds: [],
            failedIds: [],
          },
          false,
        );
      }

      if (
        typeof eda === 'undefined' ||
        !eda ||
        !eda.pcb_PrimitiveImage ||
        typeof eda.pcb_PrimitiveImage.delete !== 'function'
      ) {
        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: false,
            error: 'SILKSCREEN_IMAGE_API_UNAVAILABLE',
            detail:
              '当前嘉立创 EDA 宿主未提供 pcb_PrimitiveImage.delete 接口，请升级专业版或手动删除图元。',
            deletedIds: [],
            failedIds: ids,
          },
          false,
        );
      }

      const deletedIds = [];
      const failedIds = [];
      for (let i = 0; i < ids.length; i += 1) {
        await assertWriteAllowed();
        const id = ids[i];
        try {
          const res = await eda.pcb_PrimitiveImage.delete(id);
          if (res === false) {
            failedIds.push(id);
          } else {
            deletedIds.push(id);
          }
        } catch (_delErr) {
          if (isGuardFailureError(_delErr)) throw _delErr;
          failedIds.push(id);
        }
        assertCanExecute();
      }
      return packEnvelope(
        'eprjphysSilkscreenJson',
        {
          ok: failedIds.length === 0,
          deletedIds,
          failedIds,
        },
        false,
      );
    });
  }

  async function handleEnvelopeRoundtrip(params) {
    return await runGuarded(async () => {
      const req = params && typeof params === 'object' ? params : {};
      const key = typeof req.envelopeKey === 'string' && req.envelopeKey ? req.envelopeKey : 'eprjphysResultJson';
      const decoded = unpackEnvelope(req, key);
      return packEnvelope(key, { ok: true, decoded }, Boolean(req.statusOnly));
    });
  }
