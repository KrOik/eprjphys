  // ===== EpOtaCatalogs: Loopback-Only JSON Data-Pack OTA Client =====
  // Pure JSON data-pack overlay client (zero eval / zero new Function / zero external URLs).
  // Fetches verified catalog packs from the local solver engine (/api/v1/ota/catalogs),
  // caches the last good snapshot in memory + localStorage, and broadcasts reactive
  // updates via EpConfigBus. Gracefully falls back to built-in catalogs when offline.
  const EpOtaCatalogs = (() => {
    const STORAGE_KEY = 'eprjphys_ota_catalogs_v1';
    const EXPECTED_SCHEMA_VERSION = 1;
    const MAX_STORAGE_BYTES = 2_000_000;
    const MAX_REGEX_CHARS = 2048;
    const LOOPBACK_RE = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?\/?$/i;
    // Pinned official release Ed25519 public key (RFC 8032, matches release_trust.py)
    const OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64 = '6rtRZfCxTKfFx/XS+tt+hXGhGoc6u2EURtnRgPyWRRA=';
    const OFFICIAL_RELEASE_KEY_ID = '0de81f3d7120800d';
    const SIGNATURE_ENVELOPE_KEYS = new Set([
      'signature', 'signature_alg', 'key_id', 'source', 'lastSyncedAt', 'lastError',
    ]);

    // ===== Pure-JS RFC 8032 Ed25519 + SHA-512 Verifier (zero eval / zero new Function) =====
    const B64_ALPHA = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
    const B64_LOOKUP = (() => {
      const tbl = new Int16Array(128).fill(-1);
      for (let i = 0; i < B64_ALPHA.length; i += 1) tbl[B64_ALPHA.charCodeAt(i)] = i;
      return tbl;
    })();

    function base64ToBytes(b64) {
      if (typeof b64 !== 'string') return null;
      const clean = b64.trim();
      if (!clean || clean.length % 4 !== 0) return null;
      let pad = 0;
      if (clean.endsWith('==')) pad = 2;
      else if (clean.endsWith('=')) pad = 1;
      const outLen = (clean.length / 4) * 3 - pad;
      const out = new Uint8Array(outLen);
      let oi = 0;
      for (let i = 0; i < clean.length; i += 4) {
        const c0 = clean.charCodeAt(i);
        const c1 = clean.charCodeAt(i + 1);
        const c2 = clean.charCodeAt(i + 2);
        const c3 = clean.charCodeAt(i + 3);
        if (c0 >= 128 || c1 >= 128 || c2 >= 128 || c3 >= 128) return null;
        const v0 = B64_LOOKUP[c0];
        const v1 = B64_LOOKUP[c1];
        const v2 = c2 === 61 ? 0 : B64_LOOKUP[c2];
        const v3 = c3 === 61 ? 0 : B64_LOOKUP[c3];
        if (v0 < 0 || v1 < 0 || v2 < 0 || v3 < 0) return null;
        if ((c2 === 61 && (i + 4 !== clean.length || c3 !== 61)) ||
            (c3 === 61 && i + 4 !== clean.length)) return null;
        const trip = (v0 << 18) | (v1 << 12) | (v2 << 6) | v3;
        if (oi < outLen) out[oi++] = (trip >> 16) & 0xff;
        if (oi < outLen) out[oi++] = (trip >> 8) & 0xff;
        if (oi < outLen) out[oi++] = trip & 0xff;
      }
      return out;
    }

    function utf8ToBytes(str) {
      if (typeof TextEncoder === 'function') {
        return new TextEncoder().encode(str);
      }
      const bytes = [];
      for (let i = 0; i < str.length; i += 1) {
        let code = str.charCodeAt(i);
        if (code < 0x80) {
          bytes.push(code);
        } else if (code < 0x800) {
          bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
        } else if ((code & 0xfc00) === 0xd800 && i + 1 < str.length && (str.charCodeAt(i + 1) & 0xfc00) === 0xdc00) {
          code = 0x10000 + (((code & 0x3ff) << 10) | (str.charCodeAt(++i) & 0x3ff));
          bytes.push(
            0xf0 | (code >> 18),
            0x80 | ((code >> 12) & 0x3f),
            0x80 | ((code >> 6) & 0x3f),
            0x80 | (code & 0x3f),
          );
        } else {
          bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f));
        }
      }
      return new Uint8Array(bytes);
    }

    const MASK64 = 0xffffffffffffffffn;
    const SHA512_K = [
      0x428a2f98d728ae22n, 0x7137449123ef65cdn, 0xb5c0fbcfec4d3b2fn, 0xe9b5dba58189dbbcn,
      0x3956c25bf348b538n, 0x59f111f1b605d019n, 0x923f82a4af194f9bn, 0xab1c5ed5da6d8118n,
      0xd807aa98a3030242n, 0x12835b0145706fben, 0x243185be4ee4b28cn, 0x550c7dc3d5ffb4e2n,
      0x72be5d74f27b896fn, 0x80deb1fe3b1696b1n, 0x9bdc06a725c71235n, 0xc19bf174cf692694n,
      0xe49b69c19ef14ad2n, 0xefbe4786384f25e3n, 0x0fc19dc68b8cd5b5n, 0x240ca1cc77ac9c65n,
      0x2de92c6f592b0275n, 0x4a7484aa6ea6e483n, 0x5cb0a9dcbd41fbd4n, 0x76f988da831153b5n,
      0x983e5152ee66dfabn, 0xa831c66d2db43210n, 0xb00327c898fb213fn, 0xbf597fc7beef0ee4n,
      0xc6e00bf33da88fc2n, 0xd5a79147930aa725n, 0x06ca6351e003826fn, 0x142929670a0e6e70n,
      0x27b70a8546d22ffcn, 0x2e1b21385c26c926n, 0x4d2c6dfc5ac42aedn, 0x53380d139d95b3dfn,
      0x650a73548baf63den, 0x766a0abb3c77b2a8n, 0x81c2c92e47edaee6n, 0x92722c851482353bn,
      0xa2bfe8a14cf10364n, 0xa81a664bbc423001n, 0xc24b8b70d0f89791n, 0xc76c51a30654be30n,
      0xd192e819d6ef5218n, 0xd69906245565a910n, 0xf40e35855771202an, 0x106aa07032bbd1b8n,
      0x19a4c116b8d2d0c8n, 0x1e376c085141ab53n, 0x2748774cdf8eeb99n, 0x34b0bcb5e19b48a8n,
      0x391c0cb3c5c95a63n, 0x4ed8aa4ae3418acbn, 0x5b9cca4f7763e373n, 0x682e6ff3d6b2b8a3n,
      0x748f82ee5defb2fcn, 0x78a5636f43172f60n, 0x84c87814a1f0ab72n, 0x8cc702081a6439ecn,
      0x90befffa23631e28n, 0xa4506cebde82bde9n, 0xbef9a3f7b2c67915n, 0xc67178f2e372532bn,
      0xca273eceea26619cn, 0xd186b8c721c0c207n, 0xeada7dd6cde0eb1en, 0xf57d4f7fee6ed178n,
      0x06f067aa72176fban, 0x0a637dc5a2c898a6n, 0x113f9804bef90daen, 0x1b710b35131c471bn,
      0x28db77f523047d84n, 0x32caab7b40c72493n, 0x3c9ebe0a15c9bebcn, 0x431d67c49c100d4cn,
      0x4cc5d4becb3e42b6n, 0x597f299cfc657e2an, 0x5fcb6fab3ad6faecn, 0x6c44198c4a475817n,
    ];
    const SHA512_IV = [
      0x6a09e667f3bcc908n, 0xbb67ae8584caa73bn, 0x3c6ef372fe94f82bn, 0xa54ff53a5f1d36f1n,
      0x510e527fade682d1n, 0x9b05688c2b3e6c1fn, 0x1f83d9abfb41bd6bn, 0x5be0cd19137e2179n,
    ];

    /** @param {bigint} x @param {bigint} n */
    function rotr64(x, n) {
      return ((x >> n) | ((x << (64n - n)) & MASK64)) & MASK64;
    }

    function sha512Bytes(msg) {
      const bitLen = BigInt(msg.length) * 8n;
      const padLen = ((112 - ((msg.length + 1) % 128)) + 128) % 128;
      const total = msg.length + 1 + padLen + 16;
      const buf = new Uint8Array(total);
      buf.set(msg, 0);
      buf[msg.length] = 0x80;
      let tmpLen = bitLen;
      for (let i = total - 1; i >= total - 16; i -= 1) {
        buf[i] = Number(tmpLen & 0xffn);
        tmpLen >>= 8n;
      }
      const H = SHA512_IV.slice();
      const W = new Array(80);
      for (let off = 0; off < total; off += 128) {
        for (let i = 0; i < 16; i += 1) {
          let v = 0n;
          const base = off + i * 8;
          for (let j = 0; j < 8; j += 1) v = (v << 8n) | BigInt(buf[base + j]);
          W[i] = v;
        }
        for (let i = 16; i < 80; i += 1) {
          const s0 = rotr64(W[i - 15], 1n) ^ rotr64(W[i - 15], 8n) ^ (W[i - 15] >> 7n);
          const s1 = rotr64(W[i - 2], 19n) ^ rotr64(W[i - 2], 61n) ^ (W[i - 2] >> 6n);
          W[i] = (W[i - 16] + s0 + W[i - 7] + s1) & MASK64;
        }
        let [a, b, c, d, e, f, g, h] = H;
        for (let i = 0; i < 80; i += 1) {
          const S1 = rotr64(e, 14n) ^ rotr64(e, 18n) ^ rotr64(e, 41n);
          const ch = (e & f) ^ ((~e & MASK64) & g);
          const t1 = (h + S1 + ch + SHA512_K[i] + W[i]) & MASK64;
          const S0 = rotr64(a, 28n) ^ rotr64(a, 34n) ^ rotr64(a, 39n);
          const maj = (a & b) ^ (a & c) ^ (b & c);
          const t2 = (S0 + maj) & MASK64;
          h = g; g = f; f = e; e = (d + t1) & MASK64;
          d = c; c = b; b = a; a = (t1 + t2) & MASK64;
        }
        H[0] = (H[0] + a) & MASK64; H[1] = (H[1] + b) & MASK64;
        H[2] = (H[2] + c) & MASK64; H[3] = (H[3] + d) & MASK64;
        H[4] = (H[4] + e) & MASK64; H[5] = (H[5] + f) & MASK64;
        H[6] = (H[6] + g) & MASK64; H[7] = (H[7] + h) & MASK64;
      }
      const out = new Uint8Array(64);
      for (let i = 0; i < 8; i += 1) {
        let v = H[i];
        for (let j = 7; j >= 0; j -= 1) {
          out[i * 8 + j] = Number(v & 0xffn);
          v >>= 8n;
        }
      }
      return out;
    }

    const ED_P = (1n << 255n) - 19n;
    const ED_L = (1n << 252n) + 27742317777372353535851937790883648493n;

    /** @param {bigint} a @param {bigint} m */
    function edMod(a, m) {
      const r = a % m;
      return r >= 0n ? r : r + m;
    }

    /** @param {bigint} base @param {bigint} exp @param {bigint} mod */
    function edModPow(base, exp, mod) {
      let res = 1n;
      let b = edMod(base, mod);
      let e = exp;
      while (e > 0n) {
        if (e & 1n) res = (res * b) % mod;
        b = (b * b) % mod;
        e >>= 1n;
      }
      return res;
    }

    const ED_D = edMod(-121665n * edModPow(121666n, ED_P - 2n, ED_P), ED_P);
    const ED_I = edModPow(2n, (ED_P - 1n) >> 2n, ED_P);
    const ED_BY = edMod(4n * edModPow(5n, ED_P - 2n, ED_P), ED_P);
    const ED_BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202n;
    /** @type {[bigint, bigint, bigint, bigint]} */
    const ED_BASE = [ED_BX, ED_BY, 1n, edMod(ED_BX * ED_BY, ED_P)];
    /** @type {[bigint, bigint, bigint, bigint]} */
    const ED_ID = [0n, 1n, 1n, 0n];

    /**
     * @param {[bigint, bigint, bigint, bigint]} p1
     * @param {[bigint, bigint, bigint, bigint]} p2
     * @returns {[bigint, bigint, bigint, bigint]}
     */
    function edPointAdd(p1, p2) {
      const [x1, y1, z1, t1] = p1;
      const [x2, y2, z2, t2] = p2;
      const a = edMod((y1 - x1) * (y2 - x2), ED_P);
      const b = edMod((y1 + x1) * (y2 + x2), ED_P);
      const c = edMod(2n * ED_D * t1 * t2, ED_P);
      const d = edMod(2n * z1 * z2, ED_P);
      const e = edMod(b - a, ED_P);
      const f = edMod(d - c, ED_P);
      const g = edMod(d + c, ED_P);
      const h = edMod(b + a, ED_P);
      return [edMod(e * f, ED_P), edMod(g * h, ED_P), edMod(f * g, ED_P), edMod(e * h, ED_P)];
    }

    /**
     * @param {[bigint, bigint, bigint, bigint]} p
     * @returns {[bigint, bigint, bigint, bigint]}
     */
    function edPointDouble(p) {
      const [x1, y1, z1] = p;
      const a = edMod(x1 * x1, ED_P);
      const b = edMod(y1 * y1, ED_P);
      const c = edMod(2n * z1 * z1, ED_P);
      const h = edMod(a + b, ED_P);
      const e = edMod(h - (x1 + y1) * (x1 + y1), ED_P);
      const g = edMod(a - b, ED_P);
      const f = edMod(c + g, ED_P);
      return [edMod(e * f, ED_P), edMod(g * h, ED_P), edMod(f * g, ED_P), edMod(e * h, ED_P)];
    }

    /**
     * @param {bigint} scalar
     * @param {[bigint, bigint, bigint, bigint]} point
     * @returns {[bigint, bigint, bigint, bigint]}
     */
    function edScalarMult(scalar, point) {
      if (scalar === 0n) return ED_ID;
      let res = ED_ID;
      let addend = point;
      let k = scalar;
      while (k > 0n) {
        if (k & 1n) res = edPointAdd(res, addend);
        addend = edPointDouble(addend);
        k >>= 1n;
      }
      return res;
    }

    /** @param {Uint8Array} bytes */
    function bytesToBigIntLE(bytes) {
      let v = 0n;
      for (let i = bytes.length - 1; i >= 0; i -= 1) {
        v = (v << 8n) | BigInt(bytes[i]);
      }
      return v;
    }

    /**
     * @param {Uint8Array} raw
     * @returns {[bigint, bigint, bigint, bigint] | null}
     */
    function edDecodePoint(raw) {
      if (!raw || raw.length !== 32) return null;
      const val = bytesToBigIntLE(raw);
      const signBit = (val >> 255n) & 1n;
      const y = val & ((1n << 255n) - 1n);
      if (y >= ED_P) return null;
      const y2 = edMod(y * y, ED_P);
      const u = edMod(y2 - 1n, ED_P);
      const v = edMod(ED_D * y2 + 1n, ED_P);
      const vInv = edModPow(v, ED_P - 2n, ED_P);
      const x2 = edMod(u * vInv, ED_P);
      if (x2 === 0n) {
        if (signBit === 1n) return null;
        return [0n, y, 1n, 0n];
      }
      let x = edModPow(x2, (ED_P + 3n) >> 3n, ED_P);
      if (edMod(x * x - x2, ED_P) !== 0n) {
        x = edMod(x * ED_I, ED_P);
        if (edMod(x * x - x2, ED_P) !== 0n) return null;
      }
      if ((x & 1n) !== signBit) x = ED_P - x;
      return [x, y, 1n, edMod(x * y, ED_P)];
    }

    /**
     * @param {[bigint, bigint, bigint, bigint]} p1
     * @param {[bigint, bigint, bigint, bigint]} p2
     */
    function edPointEqual(p1, p2) {
      return (
        edMod(p1[0] * p2[2] - p2[0] * p1[2], ED_P) === 0n &&
        edMod(p1[1] * p2[2] - p2[1] * p1[2], ED_P) === 0n
      );
    }

    function ed25519Verify(pubBytes, msgBytes, sigBytes) {
      if (!pubBytes || pubBytes.length !== 32) return false;
      if (!sigBytes || sigBytes.length !== 64) return false;
      if (!msgBytes) return false;
      try {
        const rBytes = sigBytes.subarray(0, 32);
        const s = bytesToBigIntLE(sigBytes.subarray(32, 64));
        if (s >= ED_L) return false;
        const pubPoint = edDecodePoint(pubBytes);
        const rPoint = edDecodePoint(rBytes);
        if (!pubPoint || !rPoint) return false;
        const hInput = new Uint8Array(64 + msgBytes.length);
        hInput.set(rBytes, 0);
        hInput.set(pubBytes, 32);
        hInput.set(msgBytes, 64);
        const k = bytesToBigIntLE(sha512Bytes(hInput)) % ED_L;
        const lhs = edScalarMult(s, ED_BASE);
        const rhs = edPointAdd(rPoint, edScalarMult(k, pubPoint));
        return edPointEqual(lhs, rhs);
      } catch (_e) {
        return false;
      }
    }

    function canonicalJsonStringify(value) {
      if (value === null || typeof value !== 'object') {
        return JSON.stringify(value);
      }
      if (Array.isArray(value)) {
        return '[' + value.map((item) => (item === undefined ? 'null' : canonicalJsonStringify(item))).join(',') + ']';
      }
      const keys = Object.keys(value).filter((k) => value[k] !== undefined).sort();
      return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonicalJsonStringify(value[k])).join(',') + '}';
    }

    function stripSignatureEnvelope(obj) {
      const out = {};
      for (const [k, v] of Object.entries(obj)) {
        if (!SIGNATURE_ENVELOPE_KEYS.has(k) && v !== undefined) {
          out[k] = v;
        }
      }
      return out;
    }

    function isStoreCatalogMode() {
      return (
        (typeof EXT_IS_STORE_BUILD !== 'undefined' && Boolean(EXT_IS_STORE_BUILD)) ||
        (typeof EXT_IS_VERIFIED_RELEASE !== 'undefined' && Boolean(EXT_IS_VERIFIED_RELEASE))
      );
    }

    function verifyPayloadSignature(raw, opts) {
      if (!isPlainObject(raw)) {
        return { ok: false, error: 'OTA_CATALOG_INVALID_PAYLOAD' };
      }
      const o = opts && typeof opts === 'object' ? opts : {};
      const allowCustomKey = !isStoreCatalogMode();
      const pubB64 =
        allowCustomKey && typeof o.publicKeyRawB64 === 'string' && o.publicKeyRawB64.trim()
          ? o.publicKeyRawB64.trim()
          : OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64;
      const pubBytes = base64ToBytes(pubB64);
      if (!pubBytes || pubBytes.length !== 32) {
        return { ok: false, error: 'OTA_CATALOG_SIGNATURE_INVALID' };
      }

      const manifestObj = isPlainObject(raw.manifest) ? raw.manifest : {};
      const sigStr =
        typeof raw.signature === 'string' && raw.signature.trim()
          ? raw.signature.trim()
          : (typeof manifestObj.signature === 'string' && manifestObj.signature.trim()
              ? manifestObj.signature.trim()
              : '');
      if (!sigStr) {
        return { ok: false, error: 'OTA_CATALOG_SIGNATURE_MISSING' };
      }
      if (raw.signature_alg != null && raw.signature_alg !== 'Ed25519') {
        return { ok: false, error: 'OTA_CATALOG_SIGNATURE_INVALID' };
      }
      const sigBytes = base64ToBytes(sigStr);
      if (!sigBytes || sigBytes.length !== 64) {
        return { ok: false, error: 'OTA_CATALOG_SIGNATURE_INVALID' };
      }

      const targetObj = isPlainObject(raw.signed_pack)
        ? raw.signed_pack
        : stripSignatureEnvelope(raw);
      const canonicalBytes = utf8ToBytes(canonicalJsonStringify(targetObj));
      if (!ed25519Verify(pubBytes, canonicalBytes, sigBytes)) {
        return { ok: false, error: 'OTA_CATALOG_SIGNATURE_INVALID' };
      }

      const keyId =
        typeof raw.key_id === 'string' && raw.key_id.trim()
          ? raw.key_id.trim()
          : (typeof manifestObj.key_id === 'string' && manifestObj.key_id.trim()
              ? manifestObj.key_id.trim()
              : OFFICIAL_RELEASE_KEY_ID);

      // Build a self-contained verified envelope for safe localStorage persistence.
      const verifiedEnvelope = isPlainObject(raw.signed_pack)
        ? {
            signed_pack: deepClone(raw.signed_pack),
            signature: sigStr,
            signature_alg: 'Ed25519',
            key_id: keyId,
          }
        : Object.assign(deepClone(targetObj), {
            signature: sigStr,
            signature_alg: 'Ed25519',
            key_id: keyId,
          });

      return {
        ok: true,
        verifiedSource: isPlainObject(raw.signed_pack) ? raw.signed_pack : raw,
        verifiedEnvelope,
        signature: sigStr,
        key_id: keyId,
      };
    }

    function createEmptyCatalogs() {
      return {
        topology_block_rules: [],
        channel_profiles: [],
        interface_profiles: [],
        net_patterns: {},
        esd_catalog: [],
        filter_presets: [],
        port_presets: [],
        design_rules: {},
        layout_limits: {},
        performance_budget: {},
      };
    }

    function createBuiltinSnapshot() {
      return {
        schema_version: EXPECTED_SCHEMA_VERSION,
        active: false,
        pack_id: 'builtin',
        revision: '0',
        published_at: '',
        applied_at: '',
        sha256: '',
        domains_summary: {},
        catalogs: createEmptyCatalogs(),
        source: 'builtin',
        lastSyncedAt: null,
        lastError: null,
      };
    }

    let snapshot = createBuiltinSnapshot();
    let syncInFlight = null;

    function isPlainObject(val) {
      return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
    }

    function deepClone(val) {
      try {
        return JSON.parse(JSON.stringify(val));
      } catch (_e) {
        return val;
      }
    }

    function isSafeRegex(pattern) {
      if (typeof pattern !== 'string') return false;
      const trimmed = pattern.trim();
      if (!trimmed || trimmed.length > MAX_REGEX_CHARS) return false;
      try {
        new RegExp(trimmed, 'i');
        return true;
      } catch (_e) {
        return false;
      }
    }

    function sanitizeNumMap(raw) {
      if (!isPlainObject(raw)) return {};
      const out = {};
      for (const [k, v] of Object.entries(raw)) {
        const key = String(k || '').trim();
        if (!key) continue;
        if (typeof v === 'boolean') {
          out[key] = v;
        } else if (typeof v === 'number' && Number.isFinite(v)) {
          out[key] = v;
        }
      }
      return out;
    }

    function sanitizeLayoutLimits(raw) {
      if (!isPlainObject(raw)) return {};
      const out = {};
      for (const [k, v] of Object.entries(raw)) {
        const key = String(k || '').trim();
        if (!key) continue;
        if (typeof v === 'boolean') {
          out[key] = { enabled: v };
        } else if (typeof v === 'number' && Number.isFinite(v) && v >= 0) {
          out[key] = { value: v, enabled: true };
        } else if (isPlainObject(v)) {
          const entry = { enabled: v.enabled !== false };
          if (v.value != null && typeof v.value === 'number' && Number.isFinite(v.value) && v.value >= 0) {
            entry.value = v.value;
          }
          if (typeof v.title === 'string' && v.title.trim()) entry.title = v.title.trim();
          if (typeof v.category === 'string' && v.category.trim()) entry.category = v.category.trim();
          if (typeof v.unit === 'string' && v.unit.trim()) entry.unit = v.unit.trim();
          if (typeof v.minimum === 'boolean') entry.minimum = v.minimum;
          out[key] = entry;
        }
      }
      return out;
    }

    function sanitizeTopologyBlockRules(raw) {
      if (!Array.isArray(raw)) return [];
      const validTypes = new Set(['clock', 'io', 'supply', 'storage', 'link', 'chip', 'discrete']);
      const validSides = new Set(['top', 'bottom', 'left', 'right', 'center']);
      const out = [];
      for (let i = 0; i < raw.length; i += 1) {
        const item = raw[i];
        if (!isPlainObject(item) || !isSafeRegex(item.pattern)) continue;
        const entry = { pattern: String(item.pattern).trim() };
        if (typeof item.block_type === 'string' && validTypes.has(item.block_type.trim())) {
          entry.block_type = item.block_type.trim();
        }
        if (typeof item.side === 'string' && validSides.has(item.side.trim())) {
          entry.side = item.side.trim();
        }
        if (typeof item.role === 'string' && item.role.trim()) {
          entry.role = item.role.trim();
        }
        if (entry.block_type || entry.side || entry.role) {
          out.push(entry);
        }
      }
      return out;
    }

    function sanitizeNetPatterns(raw) {
      if (!isPlainObject(raw)) return {};
      const out = {};
      for (const [bucket, list] of Object.entries(raw)) {
        const key = String(bucket || '').trim().toLowerCase();
        if (!key || !Array.isArray(list)) continue;
        const valid = [];
        for (let i = 0; i < list.length; i += 1) {
          if (isSafeRegex(list[i])) {
            valid.push(String(list[i]).trim());
          }
        }
        if (valid.length > 0) {
          out[key] = valid;
        }
      }
      return out;
    }

    function sanitizeChannelProfiles(raw, fallbackInterfaceProfiles) {
      const out = [];
      const seen = new Set();
      const pushEntry = (val, label, extra) => {
        const v = String(val || '').trim();
        const l = String(label || '').trim();
        if (!v || !l || seen.has(v)) return;
        seen.add(v);
        out.push(Object.assign({}, extra || {}, { value: v, label: l }));
      };
      if (Array.isArray(raw)) {
        for (let i = 0; i < raw.length; i += 1) {
          const item = raw[i];
          if (Array.isArray(item) && item.length >= 2) {
            pushEntry(item[0], item[1]);
          } else if (isPlainObject(item)) {
            pushEntry(
              item.value != null ? item.value : item.name,
              item.label != null ? item.label : item.standard,
              item
            );
          }
        }
      }
      if (out.length === 0 && Array.isArray(fallbackInterfaceProfiles)) {
        for (let i = 0; i < fallbackInterfaceProfiles.length; i += 1) {
          const p = fallbackInterfaceProfiles[i];
          if (isPlainObject(p) && p.name) {
            pushEntry(p.name, p.standard || p.name, {
              rate_gbps: p.rate_gbps,
              rise_ps: p.rise_ps,
              zdiff_ohm: p.zdiff_ohm,
            });
          }
        }
      }
      return out;
    }

    function sanitizeDictList(raw) {
      if (!Array.isArray(raw)) return [];
      const out = [];
      for (let i = 0; i < raw.length; i += 1) {
        if (isPlainObject(raw[i])) {
          out.push(deepClone(raw[i]));
        }
      }
      return out;
    }

    function normalizePayload(raw, sourceLabel) {
      if (!isPlainObject(raw)) {
        return { ok: false, error: 'OTA_CATALOG_INVALID_PAYLOAD' };
      }
      // Unwrap nested server envelopes if catalogs itself holds export_frontend_catalogs()
      const inner = isPlainObject(raw.catalogs) && isPlainObject(raw.catalogs.catalogs)
        ? raw.catalogs
        : raw;
      const manifestObj = isPlainObject(raw.manifest)
        ? raw.manifest
        : (isPlainObject(inner.manifest) ? inner.manifest : {});

      const schemaVer =
        inner.schema_version != null
          ? inner.schema_version
          : (manifestObj.schema_version != null ? manifestObj.schema_version : EXPECTED_SCHEMA_VERSION);
      if (typeof schemaVer !== 'number' || schemaVer !== EXPECTED_SCHEMA_VERSION) {
        return { ok: false, error: 'OTA_CATALOG_SCHEMA_MISMATCH' };
      }

      const catSrc = isPlainObject(inner.catalogs) ? inner.catalogs : {};
      // Support both flat export_frontend_catalogs() keys and domain-grouped keys
      const topoDom = isPlainObject(catSrc.topology_parts) ? catSrc.topology_parts : {};
      const ifaceDom = isPlainObject(catSrc.interfaces_and_nets) ? catSrc.interfaces_and_nets : {};
      const protDom = isPlainObject(catSrc.protection_and_audit) ? catSrc.protection_and_audit : {};
      const numDom = isPlainObject(catSrc.numeric_rules) ? catSrc.numeric_rules : {};

      const rawInterfaceProfiles = Array.isArray(catSrc.interface_profiles)
        ? catSrc.interface_profiles
        : (Array.isArray(ifaceDom.interface_profiles) ? ifaceDom.interface_profiles : []);
      const rawChannelProfiles = Array.isArray(catSrc.channel_profiles)
        ? catSrc.channel_profiles
        : (Array.isArray(ifaceDom.frontend_channel_profiles) ? ifaceDom.frontend_channel_profiles : []);

      const catalogs = {
        topology_block_rules: sanitizeTopologyBlockRules(
          catSrc.topology_block_rules != null ? catSrc.topology_block_rules : topoDom.frontend_block_rules
        ),
        channel_profiles: sanitizeChannelProfiles(rawChannelProfiles, rawInterfaceProfiles),
        interface_profiles: sanitizeDictList(rawInterfaceProfiles),
        net_patterns: sanitizeNetPatterns(
          catSrc.net_patterns != null ? catSrc.net_patterns : ifaceDom.net_patterns
        ),
        esd_catalog: sanitizeDictList(
          catSrc.esd_catalog != null ? catSrc.esd_catalog : protDom.esd_catalog
        ),
        filter_presets: sanitizeDictList(
          catSrc.filter_presets != null ? catSrc.filter_presets : protDom.filter_presets
        ),
        port_presets: sanitizeDictList(
          catSrc.port_presets != null ? catSrc.port_presets : protDom.port_presets
        ),
        design_rules: sanitizeNumMap(
          catSrc.design_rules != null ? catSrc.design_rules : numDom.design_rules
        ),
        layout_limits: sanitizeLayoutLimits(
          catSrc.layout_limits != null ? catSrc.layout_limits : numDom.layout_limits
        ),
        performance_budget: sanitizeNumMap(
          catSrc.performance_budget != null ? catSrc.performance_budget : numDom.performance_budget
        ),
      };

      const revision = String(
        raw.revision != null
          ? raw.revision
          : (inner.revision != null
              ? inner.revision
              : (manifestObj.revision != null ? manifestObj.revision : '0'))
      ).trim() || '0';
      const packId = String(
        inner.pack_id || manifestObj.pack_id || (revision === '0' ? 'builtin' : 'ota-pack')
      ).trim();
      const sha256 = String(raw.sha256 || inner.sha256 || '').trim().toLowerCase();
      const hasAnyCatalogData =
        catalogs.topology_block_rules.length > 0 ||
        catalogs.channel_profiles.length > 0 ||
        catalogs.interface_profiles.length > 0 ||
        Object.keys(catalogs.net_patterns).length > 0 ||
        catalogs.esd_catalog.length > 0 ||
        catalogs.filter_presets.length > 0 ||
        catalogs.port_presets.length > 0 ||
        Object.keys(catalogs.design_rules).length > 0 ||
        Object.keys(catalogs.layout_limits).length > 0 ||
        Object.keys(catalogs.performance_budget).length > 0;
      const active =
        typeof inner.active === 'boolean'
          ? inner.active
          : (typeof raw.active === 'boolean' ? raw.active : (hasAnyCatalogData || (revision !== '0' && Boolean(sha256))));

      return {
        ok: true,
        snapshot: {
          schema_version: EXPECTED_SCHEMA_VERSION,
          active,
          pack_id: packId,
          revision,
          published_at: String(inner.published_at || manifestObj.published_at || '').trim(),
          applied_at: String(inner.applied_at || '').trim(),
          sha256,
          domains_summary: isPlainObject(inner.domains_summary)
            ? deepClone(inner.domains_summary)
            : (isPlainObject(manifestObj.domains_summary) ? deepClone(manifestObj.domains_summary) : {}),
          catalogs,
          source: sourceLabel || 'engine',
          lastSyncedAt: Date.now(),
          lastError: null,
        },
      };
    }

    function persistToStorage(snap, verifiedEnvelope) {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return;
        if (!snap || !snap.active || !verifiedEnvelope) {
          window.localStorage.removeItem(STORAGE_KEY);
          return;
        }
        const serialized = JSON.stringify(verifiedEnvelope);
        if (serialized.length <= MAX_STORAGE_BYTES) {
          window.localStorage.setItem(STORAGE_KEY, serialized);
        }
      } catch (_e) {
        // Ignore storage quota or sandbox errors
      }
    }

    function restoreFromStorage(opts) {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return false;
        const raw = window.localStorage.getItem(STORAGE_KEY);
        if (!raw || raw.length > MAX_STORAGE_BYTES) return false;
        const parsed = JSON.parse(raw);
        const sigCheck = verifyPayloadSignature(parsed, opts);
        if (!sigCheck.ok) {
          window.localStorage.removeItem(STORAGE_KEY);
          snapshot = createBuiltinSnapshot();
          return false;
        }
        const norm = normalizePayload(sigCheck.verifiedSource, 'local_cache');
        if (norm.ok && norm.snapshot && norm.snapshot.active) {
          norm.snapshot.verified = true;
          norm.snapshot.key_id = sigCheck.key_id;
          snapshot = norm.snapshot;
          return true;
        }
      } catch (_e) {
        // Ignore corrupt storage and keep built-in fallback
      }
      return false;
    }

    function computeAffectedBusDomains(prevSnap, nextSnap) {
      const domains = ['ota_catalogs'];
      const prevCat = (prevSnap && prevSnap.catalogs) || createEmptyCatalogs();
      const nextCat = (nextSnap && nextSnap.catalogs) || createEmptyCatalogs();
      const diff = (a, b) => JSON.stringify(a) !== JSON.stringify(b);

      if (diff(prevCat.topology_block_rules, nextCat.topology_block_rules)) {
        domains.push('topology_query');
      }
      if (
        diff(prevCat.channel_profiles, nextCat.channel_profiles) ||
        diff(prevCat.interface_profiles, nextCat.interface_profiles) ||
        diff(prevCat.net_patterns, nextCat.net_patterns)
      ) {
        domains.push('si_study');
      }
      if (
        diff(prevCat.esd_catalog, nextCat.esd_catalog) ||
        diff(prevCat.filter_presets, nextCat.filter_presets) ||
        diff(prevCat.port_presets, nextCat.port_presets)
      ) {
        domains.push('filter_esd');
      }
      if (diff(prevCat.design_rules, nextCat.design_rules)) {
        domains.push('design_rules');
      }
      if (diff(prevCat.layout_limits, nextCat.layout_limits)) {
        domains.push('layout_limits');
      }
      return domains;
    }

    function emitBusUpdate(domains, meta) {
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
        try {
          EpConfigBus.emitChange(domains, Object.assign({ source: 'ota_catalogs' }, meta || {}));
        } catch (_e) {
          // Ignore bus callback errors
        }
      } else if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        try {
          Bus.emit('ota:catalogs_updated', Object.assign({ domains }, meta || {}));
        } catch (_e2) {
          // Ignore
        }
      }
    }

    function isLoopbackOrigin(origin) {
      if (typeof validateLoopbackOtaOrigin === 'function') {
        try {
          validateLoopbackOtaOrigin(origin);
          return true;
        } catch (_e) {
          return false;
        }
      }
      const trimmed = String(origin || '').trim();
      const m = LOOPBACK_RE.exec(trimmed);
      if (!m) return false;
      if (m[1] !== undefined) {
        const port = Number(m[1]);
        if (!Number.isInteger(port) || port < 1 || port > 65535) return false;
      }
      return true;
    }

    function getSnapshot() {
      return Object.assign({}, snapshot, {
        domains_summary: deepClone(snapshot.domains_summary),
        catalogs: deepClone(snapshot.catalogs),
      });
    }

    function getDomain(name) {
      const key = String(name || '').trim();
      if (!key) return null;
      const cats = snapshot.catalogs || createEmptyCatalogs();
      if (Object.prototype.hasOwnProperty.call(cats, key)) {
        return deepClone(cats[key]);
      }
      // Support domain-grouped accessors as well
      if (key === 'topology_parts') {
        return { frontend_block_rules: deepClone(cats.topology_block_rules) };
      }
      if (key === 'interfaces_and_nets') {
        return {
          frontend_channel_profiles: deepClone(cats.channel_profiles),
          interface_profiles: deepClone(cats.interface_profiles),
          net_patterns: deepClone(cats.net_patterns),
        };
      }
      if (key === 'protection_and_audit') {
        return {
          esd_catalog: deepClone(cats.esd_catalog),
          filter_presets: deepClone(cats.filter_presets),
          port_presets: deepClone(cats.port_presets),
        };
      }
      if (key === 'numeric_rules') {
        return {
          design_rules: deepClone(cats.design_rules),
          layout_limits: deepClone(cats.layout_limits),
          performance_budget: deepClone(cats.performance_budget),
        };
      }
      return null;
    }

    function applySnapshot(payload, opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      if (!isPlainObject(payload)) {
        snapshot.lastError = 'OTA_CATALOG_INVALID_PAYLOAD';
        return { ok: false, error: 'OTA_CATALOG_INVALID_PAYLOAD', snapshot: getSnapshot() };
      }

      // Check schema & baseline inactive state before requiring signature.
      const preNorm = normalizePayload(
        isPlainObject(payload.signed_pack) ? payload.signed_pack : payload,
        o.source || 'engine'
      );
      if (!preNorm.ok) {
        snapshot.lastError = preNorm.error;
        return { ok: false, error: preNorm.error, snapshot: getSnapshot() };
      }

      // Inactive built-in baseline (no OTA pack active): fall back to built-in catalogs cleanly.
      if (!preNorm.snapshot.active && preNorm.snapshot.revision === '0') {
        const prev = snapshot;
        const next = createBuiltinSnapshot();
        const changed = prev.active || prev.revision !== '0';
        snapshot = next;
        if (o.persist !== false) {
          persistToStorage(next, null);
        }
        const affectedDomains = changed ? computeAffectedBusDomains(prev, next) : [];
        if (changed && !o.silent) {
          emitBusUpdate(affectedDomains, { revision: '0', reset: true });
        }
        return {
          ok: true,
          changed,
          revision: '0',
          sha256: '',
          affectedDomains,
          snapshot: getSnapshot(),
        };
      }

      // Active / non-empty JSON knowledge pack: require valid Ed25519 signature against pinned key.
      const sigCheck = verifyPayloadSignature(payload, o);
      if (!sigCheck.ok) {
        snapshot.lastError = sigCheck.error;
        return { ok: false, error: sigCheck.error, snapshot: getSnapshot() };
      }

      const norm = normalizePayload(sigCheck.verifiedSource, o.source || 'engine');
      if (!norm.ok) {
        snapshot.lastError = norm.error;
        return { ok: false, error: norm.error, snapshot: getSnapshot() };
      }
      const prev = snapshot;
      const next = norm.snapshot;
      next.verified = true;
      next.key_id = sigCheck.key_id;
      const changed =
        prev.active !== next.active ||
        prev.revision !== next.revision ||
        prev.sha256 !== next.sha256 ||
        JSON.stringify(prev.catalogs) !== JSON.stringify(next.catalogs);
      snapshot = next;
      if (o.persist !== false) {
        persistToStorage(next, sigCheck.verifiedEnvelope);
      }
      const affectedDomains = changed ? computeAffectedBusDomains(prev, next) : [];
      if (changed && !o.silent) {
        emitBusUpdate(affectedDomains, {
          revision: next.revision,
          sha256: next.sha256,
          pack_id: next.pack_id,
        });
      }
      return {
        ok: true,
        changed,
        revision: next.revision,
        sha256: next.sha256,
        affectedDomains,
        snapshot: getSnapshot(),
      };
    }

    function reset(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const prev = snapshot;
      const next = createBuiltinSnapshot();
      const affectedDomains = computeAffectedBusDomains(prev, next);
      snapshot = next;
      try {
        if (typeof window !== 'undefined' && window.localStorage) {
          window.localStorage.removeItem(STORAGE_KEY);
        }
      } catch (_e) {
        // Ignore storage errors
      }
      if (!o.silent && (prev.active || affectedDomains.length > 1)) {
        emitBusUpdate(affectedDomains, { revision: '0', reset: true });
      }
      return getSnapshot();
    }

    async function syncIfNeeded(healthRevision, opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const revHint = typeof healthRevision === 'string' ? healthRevision.trim() : '';

      // Enforce loopback-only OTA data-pack origin
      const origin =
        typeof o.origin === 'string' && o.origin.trim()
          ? o.origin.trim()
          : (typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : 'http://127.0.0.1:49620');
      if (!isLoopbackOrigin(origin)) {
        return {
          ok: false,
          skipped: true,
          reason: 'OTA_ORIGIN_NOT_LOOPBACK',
          snapshot: getSnapshot(),
        };
      }

      if (!o.force && revHint && snapshot.revision === revHint && (snapshot.active || revHint === '0')) {
        return {
          ok: true,
          unchanged: true,
          revision: snapshot.revision,
          snapshot: getSnapshot(),
        };
      }

      if (syncInFlight) {
        return await syncInFlight;
      }

      syncInFlight = (async () => {
        try {
          let resp;
          if (typeof o.fetcher === 'function') {
            resp = await o.fetcher('/api/v1/ota/catalogs');
          } else if (typeof bridgeRequest === 'function') {
            resp = await bridgeRequest('/api/v1/ota/catalogs', 'GET', null, { timeoutMs: o.timeoutMs || 6000 });
          } else {
            return {
              ok: false,
              error: 'OTA_FETCH_UNAVAILABLE',
              snapshot: getSnapshot(),
            };
          }
          return applySnapshot(resp, {
            source: 'engine',
            silent: Boolean(o.silent),
            publicKeyRawB64: o.publicKeyRawB64,
          });
        } catch (err) {
          const msg = (err && err.message) ? String(err.message) : String(err || 'OTA_SYNC_FAILED');
          snapshot.lastError = msg;
          return {
            ok: false,
            error: msg,
            snapshot: getSnapshot(),
          };
        } finally {
          syncInFlight = null;
        }
      })();

      return await syncInFlight;
    }

    // ===== Idle-Aware Scheduled Automatic OTA Update Checker =====
    const DEFAULT_STARTUP_GRACE_MS = 90_000;
    const DEFAULT_CHECK_INTERVAL_MS = 1_800_000; // 30 minutes
    const DEFAULT_USER_IDLE_MS = 10_000;
    const DEFAULT_MAX_EVENT_LOOP_LAG_MS = 50;
    const DEFAULT_DEFER_BASE_MS = 15_000;
    const DEFAULT_DEFER_MAX_MS = 300_000;
    const JANK_PROBE_SLICE_MS = 20;
    const ACTIVITY_EVENTS = ['pointerdown', 'pointermove', 'mousedown', 'wheel', 'keydown', 'touchstart', 'input'];

    const initNow = Date.now();
    const sched = {
      running: false,
      startedAt: initNow,
      startupGraceMs: DEFAULT_STARTUP_GRACE_MS,
      startupGraceUntil: initNow + DEFAULT_STARTUP_GRACE_MS,
      checkIntervalMs: DEFAULT_CHECK_INTERVAL_MS,
      userIdleMs: DEFAULT_USER_IDLE_MS,
      maxEventLoopLagMs: DEFAULT_MAX_EVENT_LOOP_LAG_MS,
      deferBaseMs: DEFAULT_DEFER_BASE_MS,
      deferMaxMs: DEFAULT_DEFER_MAX_MS,
      nudgeRemoteSync: true,
      lastUserActivityAt: initNow,
      lastCheckAt: null,
      nextCheckAt: null,
      lastNudgeAt: null,
      lastDeferredReason: null,
      consecutiveDefers: 0,
      pendingHealthRevision: '',
      lastMeasuredLagMs: null,
      timerId: null,
      listenersBound: false,
      checkInFlight: null,
    };

    function nowMs(opts) {
      if (opts && typeof opts.now === 'function') return Number(opts.now());
      return Date.now();
    }

    function recordUserActivity(ts) {
      const t = typeof ts === 'number' && Number.isFinite(ts) ? ts : Date.now();
      if (t > sched.lastUserActivityAt) {
        sched.lastUserActivityAt = t;
      }
    }

    function onDomActivity() {
      const t = Date.now();
      if (t - sched.lastUserActivityAt >= 250) {
        sched.lastUserActivityAt = t;
      }
    }

    function bindActivityListeners() {
      if (sched.listenersBound) return;
      if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
      for (let i = 0; i < ACTIVITY_EVENTS.length; i += 1) {
        try {
          window.addEventListener(ACTIVITY_EVENTS[i], onDomActivity, { passive: true, capture: true });
        } catch (_e) {
          // Ignore sandboxed listener restrictions
        }
      }
      sched.listenersBound = true;
    }

    function unbindActivityListeners() {
      if (!sched.listenersBound) return;
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        for (let i = 0; i < ACTIVITY_EVENTS.length; i += 1) {
          try {
            window.removeEventListener(ACTIVITY_EVENTS[i], onDomActivity, { capture: true });
          } catch (_e) {
            // Ignore
          }
        }
      }
      sched.listenersBound = false;
    }

    function isEngineOrUiBusy() {
      if (typeof state !== 'undefined' && state) {
        if (Number(state.activeBusyTasks) > 0) return true;
        if (Number(state.activePerfModeTasks) > 0) return true;
        if (state.impedanceRescanning === true) return true;
        if (state.vcs && state.vcs.ciBusy === true) return true;
      }
      if (
        typeof PerformanceGuard !== 'undefined' &&
        PerformanceGuard &&
        typeof PerformanceGuard.isBusy === 'function' &&
        PerformanceGuard.isBusy()
      ) {
        return true;
      }
      if (typeof EngineController !== 'undefined' && EngineController) {
        const ph = EngineController.phase;
        if (ph === 'BUSY' || ph === 'DRAINING' || ph === 'PROBING' || ph === 'STARTING') {
          return true;
        }
      }
      return false;
    }

    function isHostIdleNow(opts) {
      const t = nowMs(opts);
      if (t < sched.startupGraceUntil) return false;
      if (isEngineOrUiBusy()) return false;
      if (t - sched.lastUserActivityAt < sched.userIdleMs) return false;
      return true;
    }

    async function measureMainThreadLagMs(opts) {
      if (opts && typeof opts.lagProbe === 'function') {
        const measured = await opts.lagProbe();
        const num = Number(measured);
        return Number.isFinite(num) && num >= 0 ? num : 0;
      }
      const start = Date.now();
      await new Promise((resolve) => {
        const id = setTimeout(resolve, JANK_PROBE_SLICE_MS);
        if (id && typeof id.unref === 'function') id.unref();
      });
      let lag = Math.max(0, Date.now() - start - JANK_PROBE_SLICE_MS);
      if (typeof requestIdleCallback === 'function') {
        const idlePenalty = await new Promise((resolve) => {
          try {
            requestIdleCallback(
              (deadline) => {
                if (deadline && !deadline.didTimeout && typeof deadline.timeRemaining === 'function') {
                  resolve(deadline.timeRemaining() < 5 ? sched.maxEventLoopLagMs + 1 : 0);
                } else {
                  resolve(0);
                }
              },
              { timeout: 100 }
            );
          } catch (_e) {
            resolve(0);
          }
        });
        if (idlePenalty > lag) lag = idlePenalty;
      }
      return lag;
    }

    function clearSchedulerTimer() {
      if (sched.timerId != null) {
        clearTimeout(sched.timerId);
        sched.timerId = null;
      }
    }

    function computeBackoffMs(defers) {
      const exp = Math.max(0, Math.min(8, Number(defers) - 1));
      return Math.min(sched.deferMaxMs, sched.deferBaseMs * Math.pow(2, exp));
    }

    function scheduleNextTimer(delayMs, opts) {
      clearSchedulerTimer();
      const t = nowMs(opts);
      const safeDelay = Math.max(100, Math.floor(Number(delayMs) || sched.checkIntervalMs));
      sched.nextCheckAt = t + safeDelay;
      if (!sched.running) return;
      sched.timerId = setTimeout(() => {
        sched.timerId = null;
        runScheduledCheck().catch(() => {});
      }, safeDelay);
      if (sched.timerId && typeof sched.timerId.unref === 'function') {
        sched.timerId.unref();
      }
    }

    function configureScheduler(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const t = nowMs(o);
      if (typeof o.startupGraceMs === 'number' && Number.isFinite(o.startupGraceMs) && o.startupGraceMs >= 0) {
        sched.startupGraceMs = Math.floor(o.startupGraceMs);
        sched.startupGraceUntil = sched.startedAt + sched.startupGraceMs;
      }
      if (typeof o.startupGraceUntil === 'number' && Number.isFinite(o.startupGraceUntil)) {
        sched.startupGraceUntil = Math.floor(o.startupGraceUntil);
      }
      if (typeof o.checkIntervalMs === 'number' && Number.isFinite(o.checkIntervalMs) && o.checkIntervalMs >= 1000) {
        sched.checkIntervalMs = Math.floor(o.checkIntervalMs);
      }
      if (typeof o.userIdleMs === 'number' && Number.isFinite(o.userIdleMs) && o.userIdleMs >= 0) {
        sched.userIdleMs = Math.floor(o.userIdleMs);
      }
      if (typeof o.maxEventLoopLagMs === 'number' && Number.isFinite(o.maxEventLoopLagMs) && o.maxEventLoopLagMs >= 0) {
        sched.maxEventLoopLagMs = Number(o.maxEventLoopLagMs);
      }
      if (typeof o.deferBaseMs === 'number' && Number.isFinite(o.deferBaseMs) && o.deferBaseMs >= 100) {
        sched.deferBaseMs = Math.floor(o.deferBaseMs);
      }
      if (typeof o.deferMaxMs === 'number' && Number.isFinite(o.deferMaxMs) && o.deferMaxMs >= sched.deferBaseMs) {
        sched.deferMaxMs = Math.floor(o.deferMaxMs);
      }
      if (typeof o.nudgeRemoteSync === 'boolean') {
        sched.nudgeRemoteSync = o.nudgeRemoteSync;
      }
      if (typeof o.lastUserActivityAt === 'number' && Number.isFinite(o.lastUserActivityAt)) {
        sched.lastUserActivityAt = o.lastUserActivityAt;
      }
      if (o.resetStartTime) {
        sched.startedAt = t;
        sched.startupGraceUntil = t + sched.startupGraceMs;
      }
      return getSchedulerState({ now: () => t });
    }

    function getSchedulerState(opts) {
      return {
        running: sched.running,
        startedAt: sched.startedAt,
        startupGraceUntil: sched.startupGraceUntil,
        startupGraceMs: sched.startupGraceMs,
        checkIntervalMs: sched.checkIntervalMs,
        userIdleMs: sched.userIdleMs,
        maxEventLoopLagMs: sched.maxEventLoopLagMs,
        lastUserActivityAt: sched.lastUserActivityAt,
        lastCheckAt: sched.lastCheckAt,
        nextCheckAt: sched.nextCheckAt,
        lastNudgeAt: sched.lastNudgeAt,
        lastDeferredReason: sched.lastDeferredReason,
        consecutiveDefers: sched.consecutiveDefers,
        pendingHealthRevision: sched.pendingHealthRevision,
        lastMeasuredLagMs: sched.lastMeasuredLagMs,
        isHostIdle: isHostIdleNow(opts),
      };
    }

    function deferCheck(reason, opts, customDelayMs) {
      sched.lastDeferredReason = reason;
      sched.consecutiveDefers += 1;
      const delay =
        typeof customDelayMs === 'number' && Number.isFinite(customDelayMs) && customDelayMs > 0
          ? customDelayMs
          : computeBackoffMs(sched.consecutiveDefers);
      if (sched.running) {
        scheduleNextTimer(delay, opts);
      }
      return {
        ok: false,
        deferred: true,
        reason,
        retryInMs: delay,
        scheduler: getSchedulerState(opts),
      };
    }

    async function runScheduledCheck(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      if (sched.checkInFlight) {
        return await sched.checkInFlight;
      }
      sched.checkInFlight = (async () => {
        const t = nowMs(o);
        const origin =
          typeof o.origin === 'string' && o.origin.trim()
            ? o.origin.trim()
            : (typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : 'http://127.0.0.1:49620');
        if (!isLoopbackOrigin(origin)) {
          sched.lastDeferredReason = 'OTA_ORIGIN_NOT_LOOPBACK';
          if (sched.running) scheduleNextTimer(sched.checkIntervalMs, o);
          return {
            ok: false,
            skipped: true,
            reason: 'OTA_ORIGIN_NOT_LOOPBACK',
            scheduler: getSchedulerState(o),
          };
        }

        // 1. Startup grace period check (never run OTA immediately on startup/open)
        if (!o.bypassStartupGrace && t < sched.startupGraceUntil) {
          return deferCheck('STARTUP_GRACE', o, Math.max(1000, sched.startupGraceUntil - t));
        }

        // 2. Engine / UI busy check (never interrupt solve, patch, CI, or heavy render)
        if (isEngineOrUiBusy()) {
          return deferCheck('ENGINE_OR_UI_BUSY', o);
        }

        // 3. User interaction idle check
        const idleElapsed = t - sched.lastUserActivityAt;
        if (idleElapsed < sched.userIdleMs) {
          const waitMore = Math.max(1000, sched.userIdleMs - idleElapsed);
          return deferCheck('USER_ACTIVE', o, waitMore);
        }

        // 4. Main-thread responsiveness / jank probe
        const lagMs = await measureMainThreadLagMs(o);
        sched.lastMeasuredLagMs = lagMs;
        if (lagMs > sched.maxEventLoopLagMs) {
          return deferCheck('MAIN_THREAD_JANK', o);
        }

        // Re-check busy/activity right after async lag probe
        if (isEngineOrUiBusy()) {
          return deferCheck('ENGINE_OR_UI_BUSY', o);
        }

        // Clean idle window achieved!
        sched.consecutiveDefers = 0;
        sched.lastDeferredReason = null;
        sched.lastCheckAt = nowMs(o);

        // Optionally nudge engine remote sync (throttled to checkIntervalMs)
        const shouldNudge =
          (o.nudgeRemoteSync !== undefined ? Boolean(o.nudgeRemoteSync) : sched.nudgeRemoteSync) &&
          (sched.lastNudgeAt === null || sched.lastCheckAt - sched.lastNudgeAt >= sched.checkIntervalMs);
        let nudged = false;
        if (shouldNudge) {
          sched.lastNudgeAt = sched.lastCheckAt;
          try {
            if (typeof o.nudgeFetcher === 'function') {
              await o.nudgeFetcher('/api/v1/ota/sync');
              nudged = true;
            } else if (typeof bridgeRequest === 'function') {
              await bridgeRequest('/api/v1/ota/sync', 'POST', {}, { timeoutMs: 8000 });
              nudged = true;
            }
          } catch (_eNudge) {
            // Remote sync may be unconfigured or offline; proceed with local catalog check
          }
        }

        const revHint = sched.pendingHealthRevision;
        const syncRes = await syncIfNeeded(revHint, {
          force: Boolean(o.force || nudged || revHint),
          origin,
          fetcher: o.fetcher,
          timeoutMs: o.timeoutMs,
          silent: o.silent,
          publicKeyRawB64: o.publicKeyRawB64,
        });
        if (syncRes && syncRes.ok) {
          sched.pendingHealthRevision = '';
        }
        if (sched.running) {
          scheduleNextTimer(sched.checkIntervalMs, o);
        }
        return Object.assign({}, syncRes, {
          deferred: false,
          nudged,
          scheduler: getSchedulerState(o),
        });
      })();

      try {
        return await sched.checkInFlight;
      } finally {
        sched.checkInFlight = null;
      }
    }

    function notifyHealthRevision(healthRevision, opts) {
      const rev = typeof healthRevision === 'string' ? healthRevision.trim() : '';
      if (!rev || (rev === snapshot.revision && (snapshot.active || rev === '0'))) {
        return { queued: false, reason: 'UNCHANGED', scheduler: getSchedulerState(opts) };
      }
      sched.pendingHealthRevision = rev;
      const t = nowMs(opts);
      const graceRemain = Math.max(0, sched.startupGraceUntil - t);
      const idleRemain = Math.max(0, sched.userIdleMs - (t - sched.lastUserActivityAt));
      const delay = Math.max(graceRemain, idleRemain, 1000);
      if (sched.running) {
        if (sched.nextCheckAt === null || t + delay < sched.nextCheckAt) {
          scheduleNextTimer(delay, opts);
        }
      }
      return { queued: true, revision: rev, delayMs: delay, scheduler: getSchedulerState(opts) };
    }

    function startScheduler(opts) {
      if (opts && typeof opts === 'object') {
        configureScheduler(opts);
      }
      bindActivityListeners();
      sched.running = true;
      const t = nowMs(opts);
      const initialDelay = Math.max(1000, sched.startupGraceUntil - t);
      scheduleNextTimer(initialDelay, opts);
      return getSchedulerState(opts);
    }

    function stopScheduler() {
      sched.running = false;
      clearSchedulerTimer();
      unbindActivityListeners();
      sched.nextCheckAt = null;
      return getSchedulerState();
    }

    // Restore cached OTA snapshot silently on startup if available
    restoreFromStorage();

    const api = {
      STORAGE_KEY,
      EXPECTED_SCHEMA_VERSION,
      OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
      OFFICIAL_RELEASE_KEY_ID,
      DEFAULT_STARTUP_GRACE_MS,
      DEFAULT_CHECK_INTERVAL_MS,
      DEFAULT_USER_IDLE_MS,
      DEFAULT_MAX_EVENT_LOOP_LAG_MS,
      getSnapshot,
      getDomain,
      syncIfNeeded,
      applySnapshot,
      verifyPayloadSignature,
      canonicalJsonStringify,
      restoreFromStorage,
      reset,
      startScheduler,
      stopScheduler,
      configureScheduler,
      runScheduledCheck,
      notifyHealthRevision,
      recordUserActivity,
      getSchedulerState,
    };

    return api;
  })();
