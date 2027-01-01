  const VaultSecurity = (() => {
    const storageKey = 'eprjphys_vault_key_v1';
    let sessionKey = null;
    let upload = null;
    let generation = 0;
    let aes = null;
    const derivedOriginKeys = new Map();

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
      AppStore.patchBoard({ lastUpload: null }, { silent: true });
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
      AppStore.patchBoard({ lastUpload: meta }, { silent: true });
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
        const base64 = (typeof BoardLoadWorker !== 'undefined' && BoardLoadWorker &&
          typeof BoardLoadWorker.encodeBase64 === 'function')
          ? await BoardLoadWorker.encodeBase64(bytes)
          : arrayBufferToBase64(bytes);
        if (record !== upload || record.meta.origin !== getValidatedBridgeBase()) return null;
        return { ...record.meta, base64 };
      } finally {
        bytes.fill(0);
      }
    }

    return { getVaultKey, getVaultKeyForOrigin, rotateVaultKey, sealUpload, openUpload, clearUpload };
  })();
