/**
 * EprjPhys Telemetry Edge Ingestion Worker (Cloudflare Workers + D1)
 *
 * Fully self-contained on Cloudflare's edge without a global client-bundled secret:
 * 1. Enforces per-IP rate limiting (Cloudflare Rate Limiting binding when attached,
 *    plus an in-isolate bounded fixed-window rate limiter).
 * 2. Enforces strict compressed body size limits (<= 64 KiB) and decompressed
 *    limits (<= 256 KiB), plus `X-EprjPhys-Timestamp` replay-window validation.
 * 3. Supports an optional per-install ephemeral token (`X-EprjPhys-Install-Token`
 *    or `Authorization: Bearer <install_fp>.<expires_unix_s>.<hmac_sha256_hex>`)
 *    signed with `env.EPHEMERAL_TOKEN_SECRET`.
 * 4. Applies strict JSON schema validation to all incoming telemetry batches before
 *    persisting zero-PII events into Cloudflare D1 binding `env.TELEMETRY_DB`.
 *
 * Required Cloudflare bindings:
 *   - D1 binding `TELEMETRY_DB` : Cloudflare D1 database initialized with schema.sql
 *
 * Optional Cloudflare bindings / secrets / vars:
 *   - Rate Limiter binding `TELEMETRY_RATE_LIMITER`
 *   - Var `RATE_LIMIT_MAX` (default 30) and `RATE_LIMIT_WINDOW_S` (default 60)
 *   - Secret `EPHEMERAL_TOKEN_SECRET` + Var `REQUIRE_EPHEMERAL_TOKEN` ("1" / "true")
 */

const MAX_BODY_BYTES = 65536; // 64 KiB compressed
const MAX_DECOMPRESSED_BYTES = 262144; // 256 KiB decompressed
const MAX_EVENTS_PER_BATCH = 100;
const MAX_CLOCK_SKEW_S = 600; // +-10 minutes replay window for X-EprjPhys-Timestamp
const DEFAULT_RETENTION_DAYS = 90;
const DEFAULT_BASE_PATH = "/ep-telemetry/v1";
const DEFAULT_RATE_LIMIT_MAX = 30;
const DEFAULT_RATE_LIMIT_WINDOW_S = 60;
const MAX_RATE_LIMIT_BUCKETS = 4096;
const EVENT_NAME_RE = /^[a-zA-Z0-9._-]{1,80}$/;
const MAX_EVENT_PROPERTIES = 64;

// Per-isolate bounded in-memory IP rate limit map: ip -> { windowStart, count }
const ipRateBuckets = new Map();

function jsonResponse(payload, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      ...extraHeaders,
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

function extractClientIp(request) {
  const cfIp = (request.headers.get("CF-Connecting-IP") || "").trim();
  if (cfIp) {
    return cfIp.slice(0, 64);
  }
  const xff = (request.headers.get("X-Forwarded-For") || "").split(",", 1)[0].trim();
  if (xff) {
    return xff.slice(0, 64);
  }
  return "unknown";
}

async function checkPerIpRateLimit(clientIp, env, nowSec) {
  if (env.TELEMETRY_RATE_LIMITER && typeof env.TELEMETRY_RATE_LIMITER.limit === "function") {
    const outcome = await env.TELEMETRY_RATE_LIMITER.limit({ key: clientIp });
    if (outcome && outcome.success === false) {
      return { allowed: false, retryAfterS: DEFAULT_RATE_LIMIT_WINDOW_S };
    }
  }

  const parsedMax = Number(env.RATE_LIMIT_MAX);
  const maxReq =
    Number.isFinite(parsedMax) && parsedMax >= 1 ? Math.floor(parsedMax) : DEFAULT_RATE_LIMIT_MAX;
  const parsedWindow = Number(env.RATE_LIMIT_WINDOW_S);
  const windowS =
    Number.isFinite(parsedWindow) && parsedWindow >= 1
      ? Math.floor(parsedWindow)
      : DEFAULT_RATE_LIMIT_WINDOW_S;

  if (ipRateBuckets.size >= MAX_RATE_LIMIT_BUCKETS) {
    for (const [key, entry] of ipRateBuckets.entries()) {
      if (nowSec - entry.windowStart >= windowS) {
        ipRateBuckets.delete(key);
      }
    }
    if (ipRateBuckets.size >= MAX_RATE_LIMIT_BUCKETS) {
      ipRateBuckets.clear();
    }
  }

  const existing = ipRateBuckets.get(clientIp);
  if (!existing || nowSec - existing.windowStart >= windowS) {
    ipRateBuckets.set(clientIp, { windowStart: nowSec, count: 1 });
    return { allowed: true, retryAfterS: 0 };
  }
  if (existing.count >= maxReq) {
    const retryAfterS = Math.max(1, windowS - (nowSec - existing.windowStart));
    return { allowed: false, retryAfterS };
  }
  existing.count += 1;
  return { allowed: true, retryAfterS: 0 };
}

function extractEphemeralToken(request) {
  const explicit = (request.headers.get("X-EprjPhys-Install-Token") || "").trim();
  if (explicit) {
    return explicit;
  }
  const auth = (request.headers.get("Authorization") || "").trim();
  if (auth.toLowerCase().startsWith("bearer ")) {
    return auth.slice(7).trim();
  }
  return "";
}

async function verifyEphemeralInstallToken(secret, token, nowSec) {
  if (!secret || typeof token !== "string") {
    return { ok: false, error: "invalid_token", installFp: "" };
  }
  const parts = token.split(".");
  if (parts.length !== 3) {
    return { ok: false, error: "invalid_token", installFp: "" };
  }
  const [installFp, expRaw, sigHex] = parts;
  if (!installFp || installFp.length > 64 || !/^\d{9,12}$/.test(expRaw)) {
    return { ok: false, error: "invalid_token", installFp: "" };
  }
  const expTs = Number(expRaw);
  if (!Number.isFinite(expTs) || expTs < nowSec) {
    return { ok: false, error: "expired_token", installFp: "" };
  }
  const sigBytes = hexToBytes(sigHex);
  if (!sigBytes) {
    return { ok: false, error: "invalid_token", installFp: "" };
  }
  const signedData = new TextEncoder().encode(`${installFp}.${expRaw}`);
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  const valid = await crypto.subtle.verify("HMAC", key, sigBytes, signedData);
  if (!valid) {
    return { ok: false, error: "invalid_token", installFp: "" };
  }
  return { ok: true, error: "", installFp };
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validateOptionalString(value, maxLen) {
  if (value === undefined || value === null) {
    return true;
  }
  return typeof value === "string" && value.length <= maxLen;
}

function validatePayloadSchema(parsed) {
  if (!isPlainObject(parsed)) {
    return "invalid_payload_shape";
  }
  if (
    parsed.schema_version !== undefined &&
    (typeof parsed.schema_version !== "number" ||
      !Number.isInteger(parsed.schema_version) ||
      parsed.schema_version < 1 ||
      parsed.schema_version > 10)
  ) {
    return "invalid_schema_version";
  }
  if (
    !validateOptionalString(parsed.source, 64) ||
    !validateOptionalString(parsed.app_version, 32) ||
    !validateOptionalString(parsed.distinct_id, 64) ||
    !validateOptionalString(parsed.install_fp, 32) ||
    !validateOptionalString(parsed.sent_at, 64)
  ) {
    return "invalid_payload_shape";
  }

  const events = parsed.events;
  if (!Array.isArray(events) || events.length < 1 || events.length > MAX_EVENTS_PER_BATCH) {
    return "invalid_events_batch";
  }

  for (const ev of events) {
    if (!isPlainObject(ev)) {
      return "invalid_event_schema";
    }
    if (typeof ev.event !== "string" || !EVENT_NAME_RE.test(ev.event)) {
      return "invalid_event_schema";
    }
    if (
      !validateOptionalString(ev.surface, 32) ||
      !validateOptionalString(ev.status, 32) ||
      !validateOptionalString(ev.timestamp, 64) ||
      !validateOptionalString(ev.error_code, 64) ||
      !validateOptionalString(ev.error_category, 64)
    ) {
      return "invalid_event_schema";
    }
    if (ev.properties !== undefined && ev.properties !== null) {
      if (!isPlainObject(ev.properties)) {
        return "invalid_event_schema";
      }
      if (Object.keys(ev.properties).length > MAX_EVENT_PROPERTIES) {
        return "invalid_event_schema";
      }
    }
  }
  return null;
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

    if (!env.TELEMETRY_DB) {
      return jsonResponse({ ok: false, error: "edge_not_configured" }, 503);
    }

    const nowTs = Math.floor(Date.now() / 1000);
    const clientIp = extractClientIp(request);
    const rateCheck = await checkPerIpRateLimit(clientIp, env, nowTs);
    if (!rateCheck.allowed) {
      return jsonResponse(
        { ok: false, error: "rate_limited" },
        429,
        { "Retry-After": String(rateCheck.retryAfterS) },
      );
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
    if (!Number.isFinite(clientTs) || Math.abs(nowTs - clientTs) > MAX_CLOCK_SKEW_S) {
      return jsonResponse({ ok: false, error: "timestamp_out_of_range" }, 401);
    }

    const requireToken = ["1", "true", "yes"].includes(
      String(env.REQUIRE_EPHEMERAL_TOKEN || "").trim().toLowerCase(),
    );
    const presentedToken = extractEphemeralToken(request);
    let verifiedInstallFp = "";
    if (requireToken || (presentedToken && env.EPHEMERAL_TOKEN_SECRET)) {
      if (!env.EPHEMERAL_TOKEN_SECRET) {
        return jsonResponse({ ok: false, error: "edge_not_configured" }, 503);
      }
      if (!presentedToken) {
        return jsonResponse({ ok: false, error: "missing_token" }, 401);
      }
      const tokenCheck = await verifyEphemeralInstallToken(
        env.EPHEMERAL_TOKEN_SECRET,
        presentedToken,
        nowTs,
      );
      if (!tokenCheck.ok) {
        return jsonResponse({ ok: false, error: tokenCheck.error }, 401);
      }
      verifiedInstallFp = tokenCheck.installFp;
    }

    const { tooLarge, bytes } = await readBoundedBody(request, MAX_BODY_BYTES);
    if (tooLarge) {
      return jsonResponse({ ok: false, error: "payload_too_large" }, 413);
    }
    if (!bytes || bytes.byteLength === 0) {
      return jsonResponse({ ok: false, error: "empty_body" }, 400);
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

    if (isErase) {
      if (!isPlainObject(parsed)) {
        return jsonResponse({ ok: false, error: "invalid_payload_shape" }, 400);
      }
      const distinctId =
        typeof parsed.distinct_id === "string" ? parsed.distinct_id.trim().slice(0, 64) : "";
      const eraseInstallFp =
        typeof parsed.install_fp === "string" ? parsed.install_fp.trim().slice(0, 32) : "";
      if (verifiedInstallFp && (!eraseInstallFp || verifiedInstallFp !== eraseInstallFp)) {
        return jsonResponse({ ok: false, error: "token_install_mismatch" }, 401);
      }
      if (!distinctId && !eraseInstallFp) {
        return jsonResponse({ ok: false, error: "missing_erasure_identifier" }, 400);
      }
      const scopedInstallFp = verifiedInstallFp || eraseInstallFp;
      try {
        let stmt;
        if (distinctId && scopedInstallFp) {
          stmt = env.TELEMETRY_DB.prepare(
            "DELETE FROM telemetry_batches WHERE distinct_id = ? AND install_fp = ?",
          ).bind(distinctId, scopedInstallFp);
        } else if (scopedInstallFp) {
          stmt = env.TELEMETRY_DB.prepare(
            "DELETE FROM telemetry_batches WHERE install_fp = ?",
          ).bind(scopedInstallFp);
        } else {
          stmt = env.TELEMETRY_DB.prepare(
            "DELETE FROM telemetry_batches WHERE distinct_id = ?",
          ).bind(distinctId);
        }
        const res = await stmt.run();
        const deleted = Number(res?.meta?.changes ?? res?.changes ?? 0);
        return jsonResponse({ ok: true, deleted: Number.isFinite(deleted) ? deleted : 0 }, 200);
      } catch (_err) {
        return jsonResponse({ ok: false, error: "storage_error" }, 500);
      }
    }

    const schemaErr = validatePayloadSchema(parsed);
    if (schemaErr) {
      return jsonResponse({ ok: false, error: schemaErr }, 400);
    }

    const installFp = String(parsed.install_fp || "").slice(0, 32);
    if (verifiedInstallFp && installFp && verifiedInstallFp !== installFp) {
      return jsonResponse({ ok: false, error: "token_install_mismatch" }, 401);
    }

    const events = parsed.events;
    const eventCount = events.length;
    const receivedAt = new Date().toISOString();
    const source = String(parsed.source || "eprjphys").slice(0, 64);
    const appVersion = String(parsed.app_version || "").slice(0, 32);
    const distinctId = String(parsed.distinct_id || "").slice(0, 64);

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
