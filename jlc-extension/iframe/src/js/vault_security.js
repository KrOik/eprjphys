  const VaultSecurity = (() => {
    const storageKey = 'eprjphys_vault_key_v1';
    let sessionKey = null;
    let upload = null;
    let generation = 0;
    let aes = null;

    function randomBytes(size) {
      const bytes = new Uint8Array(size);
      for (let i = 0; i < size; i += 65536) crypto.getRandomValues(bytes.subarray(i, i + 65536));
      return bytes;
    }

    function rotateVaultKey() {
      const key = Array.from(randomBytes(32), b => b.toString(16).padStart(2, '0')).join('');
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

    async function sealUpload({ filename, base64, sample, identity }, valid = () => true) {
      const version = ++generation;
      const meta = { filename, sample, identity, sealed: true };
      const bytes = decodeUpload(base64);
      let next;
      if (crypto.subtle) {
        if (!aes) aes = crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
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
      if (version !== generation || !valid()) return false;
      if (upload && upload.pad) upload.pad.fill(0);
      upload = next;
      state.lastUpload = meta;
      return true;
    }

    async function openUpload() {
      const record = upload;
      if (!record) return null;
      const buffer = record.pad ? record.data.slice(0) :
        await crypto.subtle.decrypt({ name: 'AES-GCM', iv: record.iv }, record.key, record.data);
      const bytes = new Uint8Array(buffer);
      try {
        if (record !== upload) return null;
        if (record.pad) for (let i = 0; i < bytes.length; i++) bytes[i] ^= record.pad[i];
        return { ...record.meta, base64: arrayBufferToBase64(buffer) };
      } finally {
        bytes.fill(0);
      }
    }

    return { getVaultKey, rotateVaultKey, sealUpload, openUpload, clearUpload };
  })();
