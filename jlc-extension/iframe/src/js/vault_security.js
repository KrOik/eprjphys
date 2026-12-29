  const VaultSecurity = (() => {
    const storageKey = 'eprjphys_vault_key_v1';
    let sessionKey = null;
    let upload = null;
    let generation = 0;
    let aes = null;
    const derivedOriginKeys = new Map();

    const SHA256_K = new Uint32Array([
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ]);

    function sha256Bytes(msgBytes) {
      const len = msgBytes.length;
      const bitLenHi = Math.floor((len * 8) / 0x100000000);
      const bitLenLo = (len * 8) >>> 0;
      const paddedLen = (((len + 9 + 63) >> 6) << 6);
      const padded = new Uint8Array(paddedLen);
      padded.set(msgBytes, 0);
      padded[len] = 0x80;
      const view = new DataView(padded.buffer);
      view.setUint32(paddedLen - 8, bitLenHi, false);
      view.setUint32(paddedLen - 4, bitLenLo, false);

      let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
      let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
      const w = new Uint32Array(64);
      for (let off = 0; off < paddedLen; off += 64) {
        for (let i = 0; i < 16; i += 1) w[i] = view.getUint32(off + i * 4, false);
        for (let i = 16; i < 64; i += 1) {
          const s0 = ((w[i - 15] >>> 7) | (w[i - 15] << 25)) ^ ((w[i - 15] >>> 18) | (w[i - 15] << 14)) ^ (w[i - 15] >>> 3);
          const s1 = ((w[i - 2] >>> 17) | (w[i - 2] << 15)) ^ ((w[i - 2] >>> 19) | (w[i - 2] << 13)) ^ (w[i - 2] >>> 10);
          w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
        }
        let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
        for (let i = 0; i < 64; i += 1) {
          const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
          const ch = (e & f) ^ (~e & g);
          const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
          const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
          const maj = (a & b) ^ (a & c) ^ (b & c);
          const temp2 = (S0 + maj) >>> 0;
          h = g; g = f; f = e; e = (d + temp1) >>> 0;
          d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
        }
        h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
        h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
      }
      const out = new Uint8Array(32);
      const ov = new DataView(out.buffer);
      ov.setUint32(0, h0, false); ov.setUint32(4, h1, false); ov.setUint32(8, h2, false); ov.setUint32(12, h3, false);
      ov.setUint32(16, h4, false); ov.setUint32(20, h5, false); ov.setUint32(24, h6, false); ov.setUint32(28, h7, false);
      return out;
    }

    function hmacSha256Fallback(keyBytes, msgBytes) {
      const k = keyBytes.length > 64 ? sha256Bytes(keyBytes) : keyBytes;
      const ipad = new Uint8Array(64 + msgBytes.length);
      const opad = new Uint8Array(64 + 32);
      for (let i = 0; i < 64; i += 1) {
        const kb = i < k.length ? k[i] : 0;
        ipad[i] = kb ^ 0x36;
        opad[i] = kb ^ 0x5c;
      }
      ipad.set(msgBytes, 64);
      opad.set(sha256Bytes(ipad), 64);
      return sha256Bytes(opad);
    }

    function hexToBytes(hex) {
      const out = new Uint8Array(hex.length / 2);
      for (let i = 0; i < out.length; i += 1) {
        out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
      }
      return out;
    }

    function bytesToHex(bytes) {
      let hex = '';
      for (let i = 0; i < bytes.length; i += 1) hex += bytes[i].toString(16).padStart(2, '0');
      return hex;
    }

    function randomBytes(size) {
      const bytes = new Uint8Array(size);
      for (let i = 0; i < size; i += 65536) crypto.getRandomValues(bytes.subarray(i, i + 65536));
      return bytes;
    }

    function rotateVaultKey() {
      const key = Array.from(randomBytes(32), b => b.toString(16).padStart(2, '0')).join('');
      derivedOriginKeys.clear();
      try {
        localStorage.setItem(storageKey, key);
        sessionKey = null;
      } catch (_) {
        sessionKey = key;
        try { localStorage.removeItem(storageKey); } catch (_) {}
      }
      clearUpload();
      return key;
    }

    function getVaultKey() {
      if (sessionKey) return sessionKey;
      try {
        const key = localStorage.getItem(storageKey);
        if (/^[a-f0-9]{64}$/.test(key)) return key;
      } catch (_) {}
      return rotateVaultKey();
    }

    async function getVaultKeyForOrigin(origin) {
      const masterHex = getVaultKey();
      const normOrigin = typeof parseEngineEndpointUrl === 'function'
        ? (parseEngineEndpointUrl(origin) || '')
        : String(origin || '').trim().replace(/\/+$/, '');
      if (!normOrigin || (typeof isLoopbackEndpointUrl === 'function' && isLoopbackEndpointUrl(normOrigin))) {
        return masterHex;
      }
      const cacheKey = masterHex.slice(0, 16) + '|' + normOrigin;
      if (derivedOriginKeys.has(cacheKey)) {
        return derivedOriginKeys.get(cacheKey);
      }
      const keyBytes = hexToBytes(masterHex);
      const msgBytes = new TextEncoder().encode('eprjphys/origin-vault/v1:' + normOrigin);
      let derivedHex = '';
      try {
        if (typeof crypto !== 'undefined' && crypto && crypto.subtle && typeof crypto.subtle.importKey === 'function') {
          const cryptoKey = await crypto.subtle.importKey(
            'raw',
            keyBytes,
            { name: 'HMAC', hash: 'SHA-256' },
            false,
            ['sign']
          );
          const sig = await crypto.subtle.sign('HMAC', cryptoKey, msgBytes);
          derivedHex = bytesToHex(new Uint8Array(sig));
        }
      } catch (_eSubtle) {
        derivedHex = '';
      }
      if (!/^[a-f0-9]{64}$/.test(derivedHex)) {
        derivedHex = bytesToHex(hmacSha256Fallback(keyBytes, msgBytes));
      }
      keyBytes.fill(0);
      derivedOriginKeys.set(cacheKey, derivedHex);
      return derivedHex;
    }

    function clearUpload() {
      generation++;
      if (upload && upload.pad) upload.pad.fill(0);
      upload = null;
      aes = null;
      state.lastUpload = null;
    }

    function decodeUpload(base64) {
      const binary = atob((base64 || '').replace(/^data:[^,]*,/, ''));
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < bytes.length; i++) bytes[i] = binary.charCodeAt(i);
      return bytes;
    }

    function copyUploadBytes(raw) {
      if (raw == null) return null;
      if (ArrayBuffer.isView(raw)) {
        const view = new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength);
        const copy = new Uint8Array(view.byteLength);
        copy.set(view);
        return copy;
      }
      if (raw instanceof ArrayBuffer) {
        return new Uint8Array(raw.slice(0));
      }
      try {
        const length = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength').get.call(raw);
        const copy = new Uint8Array(length);
        copy.set(new Uint8Array(raw, 0, length));
        return copy;
      } catch (_) {
        return null;
      }
    }

    async function sealUpload({ filename, base64 = '', bytes: rawBytes = undefined, sample = undefined, identity }, valid = () => true) {
      const version = ++generation;
      const origin = getValidatedBridgeBase();
      const meta = { filename, sample, identity, sealed: true, origin };
      const bytes = copyUploadBytes(rawBytes) || decodeUpload(base64);
      let next;
      try {
        if (crypto.subtle) {
          if (!aes) {
            aes = crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
              .catch((err) => {
                aes = null;
                throw err;
              });
          }
          const key = await aes;
          const iv = randomBytes(12);
          const data = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, bytes);
          bytes.fill(0);
          next = { meta, key, iv, data };
        } else {
          // Non-secure WebViews lack SubtleCrypto. Never reuse a pad.
          const pad = randomBytes(bytes.length);
          for (let i = 0; i < bytes.length; i++) bytes[i] ^= pad[i];
          next = { meta, pad, data: bytes.buffer };
        }
      } catch (err) {
        bytes.fill(0);
        throw err;
      }
      if (version !== generation || origin !== getValidatedBridgeBase() || !valid()) {
        if (next.pad) next.pad.fill(0);
        return false;
      }
      if (upload && upload.pad) upload.pad.fill(0);
      upload = next;
      state.lastUpload = meta;
      return true;
    }

    async function openUpload() {
      const record = upload;
      if (!record || record.meta.origin !== getValidatedBridgeBase()) return null;
      const buffer = record.pad ? record.data.slice(0) :
        await crypto.subtle.decrypt({ name: 'AES-GCM', iv: record.iv }, record.key, record.data);
      const bytes = new Uint8Array(buffer);
      try {
        if (record !== upload || record.meta.origin !== getValidatedBridgeBase()) return null;
        if (record.pad) for (let i = 0; i < bytes.length; i++) bytes[i] ^= record.pad[i];
        return { ...record.meta, base64: arrayBufferToBase64(buffer) };
      } finally {
        bytes.fill(0);
      }
    }

    return { getVaultKey, getVaultKeyForOrigin, rotateVaultKey, sealUpload, openUpload, clearUpload };
  })();
