/**
 * EprjPhys Telemetry Edge Ingestion Worker (Cloudflare Workers + D1)
 *
 * Fully self-contained on Cloudflare's edge (zero origin server exposure):
 * 1. Enforces strict compressed body size limits (<= 64 KiB) and decompressed
 *    limits (<= 256 KiB).
 * 2. Requires `X-EprjPhys-Timestamp` within the replay window and verifies
 *    `X-EprjPhys-Signature: sha256=<hex>` in constant time over
 *    `<timestamp>.<raw_bytes>` (gzipped when `Content-Encoding: gzip`),
 *    matching `eprjphys.core.telemetry.compute_webhook_signature`.
 * 3. Persists validated zero-PII telemetry batches directly into Cloudflare D1
 *    binding `env.TELEMETRY_DB`.
 *
 * Required Cloudflare bindings / secrets:
 *   - Secret `TELEMETRY_HMAC_SECRET` : 64-char shared secret (matches telemetry_relay.json)
 *   - D1 binding `TELEMETRY_DB`      : Cloudflare D1 database initialized with schema.sql
 */

const MAX_BODY_BYTES = 65536; // 64 KiB compressed
const MAX_DECOMPRESSED_BYTES = 262144; // 256 KiB decompressed
const MAX_EVENTS_PER_BATCH = 100;
const MAX_CLOCK_SKEW_S = 600; // +-10 minutes replay window for X-EprjPhys-Timestamp
const DEFAULT_RETENTION_DAYS = 90;
const DEFAULT_BASE_PATH = "/ep-telemetry/v1";

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

function hexToBytes(hex) {
  if (typeof hex !== "string" || !/^[0-9a-f]{64}$/i.test(hex)) {
    return null;
  }
  const bytes = new Uint8Array(32);
  for (let i = 0; i < 32; i += 1) {
    bytes[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  }
  return bytes;
}

async function verifyHmacSha256(secret, timestamp, rawBytes, sigHeader) {
  if (!secret || !timestamp || !sigHeader || !sigHeader.startsWith("sha256=")) {
    return false;
  }
  const providedBytes = hexToBytes(sigHeader.slice(7).trim());
  if (!providedBytes) {
    return false;
  }
  const prefix = new TextEncoder().encode(`${timestamp}.`);
  const signedPayload = new Uint8Array(prefix.byteLength + rawBytes.byteLength);
  signedPayload.set(prefix, 0);
  signedPayload.set(rawBytes, prefix.byteLength);
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  return crypto.subtle.verify("HMAC", key, providedBytes, signedPayload);
}

async function readBoundedStream(stream, maxBytes) {
  const reader = stream.getReader();
  const chunks = [];
  let total = 0;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel();
      return { tooLarge: true, bytes: null };
    }
    chunks.push(value);
  }

  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { tooLarge: false, bytes: merged };
}

async function readBoundedBody(request, maxBytes) {
  const declared = Number(request.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > maxBytes) {
    return { tooLarge: true, bytes: null };
  }
  if (!request.body) {
    return { tooLarge: false, bytes: new Uint8Array(0) };
  }
  return readBoundedStream(request.body, maxBytes);
}

async function gunzipBounded(rawBytes, maxBytes) {
  const compressedStream = new Blob([rawBytes]).stream();
  const decompressedStream = compressedStream.pipeThrough(new DecompressionStream("gzip"));
  return readBoundedStream(decompressedStream, maxBytes);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const basePath = (env.BASE_PATH || DEFAULT_BASE_PATH).replace(/\/+$/, "");
    const pathname = url.pathname.replace(/\/+$/, "");

    if (request.method === "GET" && pathname === `${basePath}/health`) {
      return jsonResponse(
        {
          ok: true,
          edge: "cloudflare-worker",
          storage: env.TELEMETRY_DB ? "d1" : "unconfigured",
        },
        200,
      );
    }

    const isIngest = request.method === "POST" && pathname === `${basePath}/ingest`;
    const isErase = request.method === "DELETE" && pathname === `${basePath}/erase`;

    if (!isIngest && !isErase) {
      return jsonResponse({ ok: false, error: "not_found" }, 404);
    }

    if (!env.TELEMETRY_HMAC_SECRET || !env.TELEMETRY_DB) {
      return jsonResponse({ ok: false, error: "edge_not_configured" }, 503);
    }

    const contentType = (request.headers.get("Content-Type") || "").split(";", 1)[0].trim().toLowerCase();
    if (contentType !== "application/json") {
      return jsonResponse({ ok: false, error: "unsupported_media_type" }, 415);
    }

    const rawTs = (request.headers.get("X-EprjPhys-Timestamp") || "").trim();
    if (!rawTs) {
      return jsonResponse({ ok: false, error: "missing_timestamp" }, 401);
    }
    if (!/^\d{9,12}$/.test(rawTs)) {
      return jsonResponse({ ok: false, error: "invalid_timestamp" }, 401);
    }
    const clientTs = Number(rawTs);
    const nowTs = Math.floor(Date.now() / 1000);
    if (!Number.isFinite(clientTs) || Math.abs(nowTs - clientTs) > MAX_CLOCK_SKEW_S) {
      return jsonResponse({ ok: false, error: "timestamp_out_of_range" }, 401);
    }

    const { tooLarge, bytes } = await readBoundedBody(request, MAX_BODY_BYTES);
    if (tooLarge) {
      return jsonResponse({ ok: false, error: "payload_too_large" }, 413);
    }
    if (!bytes || bytes.byteLength === 0) {
      return jsonResponse({ ok: false, error: "empty_body" }, 400);
    }

    const sigHeader = request.headers.get("X-EprjPhys-Signature") || "";
    const valid = await verifyHmacSha256(env.TELEMETRY_HMAC_SECRET, rawTs, bytes, sigHeader);
    if (!valid) {
      return jsonResponse({ ok: false, error: "unauthorized" }, 401);
    }

    const contentEncoding = (request.headers.get("Content-Encoding") || "").trim().toLowerCase();
    let decodedBytes = bytes;
    if (contentEncoding === "gzip") {
      try {
        const res = await gunzipBounded(bytes, MAX_DECOMPRESSED_BYTES);
        if (res.tooLarge) {
          return jsonResponse({ ok: false, error: "decompressed_payload_too_large" }, 413);
        }
        decodedBytes = res.bytes;
      } catch (_err) {
        return jsonResponse({ ok: false, error: "invalid_gzip" }, 400);
      }
    } else if (contentEncoding !== "" && contentEncoding !== "identity") {
      return jsonResponse({ ok: false, error: "unsupported_content_encoding" }, 415);
    }

    let payloadText = "";
    let parsed = null;
    try {
      payloadText = new TextDecoder("utf-8", { fatal: true }).decode(decodedBytes);
      parsed = JSON.parse(payloadText);
    } catch (_err) {
      return jsonResponse({ ok: false, error: "invalid_json" }, 400);
    }

    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return jsonResponse({ ok: false, error: "invalid_payload_shape" }, 400);
    }

    if (isErase) {
      const distinctId = typeof parsed.distinct_id === "string" ? parsed.distinct_id.trim().slice(0, 64) : "";
      const installFp = typeof parsed.install_fp === "string" ? parsed.install_fp.trim().slice(0, 32) : "";
      if (!distinctId && !installFp) {
        return jsonResponse({ ok: false, error: "missing_erasure_identifier" }, 400);
      }
      try {
        let stmt;
        if (distinctId && installFp) {
          stmt = env.TELEMETRY_DB.prepare(
            "DELETE FROM telemetry_batches WHERE distinct_id = ? OR install_fp = ?",
          ).bind(distinctId, installFp);
        } else if (distinctId) {
          stmt = env.TELEMETRY_DB.prepare(
            "DELETE FROM telemetry_batches WHERE distinct_id = ?",
          ).bind(distinctId);
        } else {
          stmt = env.TELEMETRY_DB.prepare(
            "DELETE FROM telemetry_batches WHERE install_fp = ?",
          ).bind(installFp);
        }
        const res = await stmt.run();
        const deleted = Number(res?.meta?.changes ?? res?.changes ?? 0);
        return jsonResponse({ ok: true, deleted: Number.isFinite(deleted) ? deleted : 0 }, 200);
      } catch (_err) {
        return jsonResponse({ ok: false, error: "storage_error" }, 500);
      }
    }

    const events = parsed.events;
    if (!Array.isArray(events) || events.length < 1 || events.length > MAX_EVENTS_PER_BATCH) {
      return jsonResponse({ ok: false, error: "invalid_events_batch" }, 400);
    }

    const eventCount = events.length;
    const receivedAt = new Date().toISOString();
    const source = String(parsed.source || "eprjphys").slice(0, 64);
    const appVersion = String(parsed.app_version || "").slice(0, 32);
    const distinctId = String(parsed.distinct_id || "").slice(0, 64);
    const installFp = String(parsed.install_fp || "").slice(0, 32);

    try {
      await env.TELEMETRY_DB.prepare(
        `INSERT INTO telemetry_batches
          (received_at, source, app_version, distinct_id, install_fp, event_count, payload_json)
         VALUES (?, ?, ?, ?, ?, ?, ?)`,
      )
        .bind(receivedAt, source, appVersion, distinctId, installFp, eventCount, payloadText)
        .run();
      return jsonResponse({ ok: true, accepted: eventCount }, 202);
    } catch (_err) {
      return jsonResponse({ ok: false, error: "storage_error" }, 500);
    }
  },

  async scheduled(_controller, env) {
    if (!env.TELEMETRY_DB) {
      return;
    }
    const parsedDays = Number(env.RETENTION_DAYS);
    const retentionDays =
      Number.isFinite(parsedDays) && parsedDays >= 1 && parsedDays <= 3650
        ? Math.floor(parsedDays)
        : DEFAULT_RETENTION_DAYS;
    const cutoffIso = new Date(Date.now() - retentionDays * 86400 * 1000).toISOString();
    await env.TELEMETRY_DB.prepare(
      "DELETE FROM telemetry_batches WHERE received_at < ?",
    )
      .bind(cutoffIso)
      .run();
  },
};
