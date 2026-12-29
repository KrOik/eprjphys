  const ENGINE_SEMVER_RE = /^v?(\d+)\.(\d+)\.(\d+)(?:-(dev))?(?:\+[\w.-]+)?$/i;

  /** @param {unknown} version */
  function parseEngineSemver(version) {
    if (version == null) return null;
    const raw = String(version).trim();
    if (!raw) return null;
    const match = ENGINE_SEMVER_RE.exec(raw);
    if (!match) return null;
    const major = Number(match[1]);
    const minor = Number(match[2]);
    const patch = Number(match[3]);
    if (!Number.isSafeInteger(major) || !Number.isSafeInteger(minor) || !Number.isSafeInteger(patch)) {
      return null;
    }
    const isDev = Boolean(match[4]);
    const base = major + '.' + minor + '.' + patch;
    return {
      major,
      minor,
      patch,
      base,
      isDev,
      clean: isDev ? base + '-dev' : base,
    };
  }

  /** @param {unknown} a @param {unknown} b */
  function compareEngineSemver(a, b) {
    const pa = parseEngineSemver(a);
    const pb = parseEngineSemver(b);
    if (!pa || !pb) return null;
    if (pa.major !== pb.major) return pa.major < pb.major ? -1 : 1;
    if (pa.minor !== pb.minor) return pa.minor < pb.minor ? -1 : 1;
    if (pa.patch !== pb.patch) return pa.patch < pb.patch ? -1 : 1;
    return 0;
  }

  /** @param {unknown} daemonOrVersion */
  function formatRunningEngineVersion(daemonOrVersion) {
    if (!daemonOrVersion) return '';
    if (typeof daemonOrVersion === 'object') {
      const obj = /** @type {Record<string, unknown>} */ (daemonOrVersion);
      for (const candidate of [obj.display_version, obj.version, obj.base_version]) {
        const parsed = parseEngineSemver(candidate);
        if (parsed) {
          if (!parsed.isDev && obj.is_dev === true && candidate === obj.base_version) {
            return parsed.base + '-dev';
          }
          return parsed.clean;
        }
      }
      return '';
    }
    const parsed = parseEngineSemver(daemonOrVersion);
    return parsed ? parsed.clean : '';
  }

  /** @param {unknown} version @param {string} [required] */
  function engineVersionMismatch(version, required = MIN_ENGINE_VERSION) {
    if (!version) return false; // Unreported version retains the unknown badge.
    const parsed = parseEngineSemver(version);
    if (!parsed) return true;
    const cmp = compareEngineSemver(parsed.base, required);
    return cmp === null ? true : cmp < 0;
  }

  const WHEEL_SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ]);

  /** @param {Uint8Array} msgBytes */
  function sha256HexFallback(msgBytes) {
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
        const temp1 = (h + S1 + ch + WHEEL_SHA256_K[i] + w[i]) >>> 0;
        const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const temp2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + temp1) >>> 0;
        d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
      }
      h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }
    const words = [h0, h1, h2, h3, h4, h5, h6, h7];
    let hex = '';
    for (let i = 0; i < words.length; i += 1) {
      hex += (words[i] >>> 0).toString(16).padStart(8, '0');
    }
    return hex;
  }

  /** @param {ArrayBuffer | Uint8Array} input */
  async function computeSha256Hex(input) {
    const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
    if (typeof crypto !== 'undefined' && crypto?.subtle && typeof crypto.subtle.digest === 'function') {
      try {
        const digest = await crypto.subtle.digest('SHA-256', bytes.slice());
        return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
      } catch (_) {
        // Fall through to deterministic pure-JS SHA-256 in sandboxed WebViews.
      }
    }
    return sha256HexFallback(bytes);
  }

  /** @param {Uint8Array} bytes */
  function hasValidZipEnvelope(bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.byteLength < 22) return false;
    // Local file header magic PK\x03\x04
    if (bytes[0] !== 0x50 || bytes[1] !== 0x4b || bytes[2] !== 0x03 || bytes[3] !== 0x04) {
      return false;
    }
    // End of central directory magic PK\x05\x06 within trailing 65557 bytes
    const minPos = Math.max(0, bytes.byteLength - 65557);
    for (let i = bytes.byteLength - 22; i >= minPos; i -= 1) {
      if (bytes[i] === 0x50 && bytes[i + 1] === 0x4b && bytes[i + 2] === 0x05 && bytes[i + 3] === 0x06) {
        const commentLen = bytes[i + 20] | (bytes[i + 21] << 8);
        if (i + 22 + commentLen === bytes.byteLength) return true;
      }
    }
    return false;
  }

  /**
   * Verify a bundled wheel or archive buffer before saving or sending to `/control/upgrade`.
   * @param {ArrayBuffer | Uint8Array} buffer
   * @param {{ filename?: string, sha256: string, size_bytes?: number }} meta
   */
  async function verifyBundledArchiveBuffer(buffer, meta) {
    if (!meta || typeof meta.sha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(meta.sha256)) {
      throw Object.assign(new Error('内置包清单校验信息无效。'), { code: 'UPGRADE_PACKAGE_INVALID' });
    }
    const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
    if (bytes.byteLength < 22) {
      throw Object.assign(new Error('内置包文件内容为空或已损坏。'), { code: 'UPGRADE_PACKAGE_INVALID' });
    }
    const expectedSize = Number(meta.size_bytes) || 0;
    if (expectedSize > 0 && bytes.byteLength !== expectedSize) {
      throw Object.assign(new Error('内置包大小与校验清单不一致，已中止操作。'), { code: 'UPGRADE_PACKAGE_INVALID' });
    }
    if (!hasValidZipEnvelope(bytes)) {
      throw Object.assign(new Error('内置包压缩结构已损坏，已中止操作。'), { code: 'UPGRADE_PACKAGE_INVALID' });
    }
    const actualHash = await computeSha256Hex(bytes);
    if (actualHash !== meta.sha256.toLowerCase()) {
      throw Object.assign(new Error('内置包完整性校验失败，已中止操作。'), { code: 'UPGRADE_PACKAGE_INVALID' });
    }
    return { sha256: actualHash, sizeBytes: bytes.byteLength };
  }

  /**
   * Evaluate whether a local loopback daemon should be upgraded/switched silently.
   * @param {Record<string, any> | null | undefined} daemon
   * @param {{
   *   targetBaseVersion?: string,
   *   extIsRelease?: boolean,
   *   wheelBundle?: { filename: string, version: string, sha256: string, size_bytes?: number } | null,
   *   forceAbiRecovery?: boolean,
   *   hasBootstrapper?: boolean,
   * }} [opts]
   */
  function evaluateEngineUpgradeNeed(daemon, opts = {}) {
    const targetVersion = String(opts.targetBaseVersion || ENGINE_PACKAGE_VERSION || '').trim();
    const extIsRelease = opts.extIsRelease !== undefined ? Boolean(opts.extIsRelease) : Boolean(EXT_IS_VERIFIED_RELEASE);
    const wheel = opts.wheelBundle || null;
    const forceAbi = Boolean(opts.forceAbiRecovery);
    const hasBoot = Boolean(opts.hasBootstrapper);

    if (!daemon || typeof daemon !== 'object' || daemon.service !== 'eprjphys-daemon') {
      return {
        needed: false,
        alreadyPending: false,
        reason: 'not_daemon',
        targetVersion,
        canControlUpgrade: false,
        canUriLaunch: hasBoot,
      };
    }

    const caps = Array.isArray(daemon.capabilities) ? daemon.capabilities : [];
    const canControlUpgrade = caps.includes('control-upgrade');
    const canUriLaunch = Boolean(hasBoot || daemon.ownership === 'managed' || caps.includes('uri-launcher'));

    const pending = daemon.pending_update && typeof daemon.pending_update === 'object'
      ? daemon.pending_update
      : null;
    const upState = String(pending?.state || daemon.update_state || '').toUpperCase();
    if (pending || upState === 'DEFERRED' || upState === 'STAGING' || upState === 'SWITCHING') {
      return {
        needed: false,
        alreadyPending: true,
        pendingState: upState || 'DEFERRED',
        reason: String(pending?.reason || 'daemon_pending'),
        targetVersion: String(pending?.target_version || targetVersion),
        canControlUpgrade,
        canUriLaunch,
      };
    }

    if (forceAbi) {
      return {
        needed: true,
        alreadyPending: false,
        reason: 'abi_mismatch',
        targetVersion,
        canControlUpgrade,
        canUriLaunch,
      };
    }

    if (upState === 'UPDATE_READY' && canUriLaunch) {
      return {
        needed: true,
        alreadyPending: false,
        reason: 'managed_update_ready',
        targetVersion,
        canControlUpgrade,
        canUriLaunch,
      };
    }

    const daemonBase = daemon.base_version || parseEngineSemver(daemon.version)?.base || daemon.version;
    const cmp = compareEngineSemver(daemonBase, targetVersion);
    if (cmp === null) {
      return {
        needed: false,
        alreadyPending: false,
        reason: 'unparsed_version',
        targetVersion,
        canControlUpgrade,
        canUriLaunch,
      };
    }

    if (cmp > 0) {
      // Never downgrade a newer local dev/test daemon.
      return {
        needed: false,
        alreadyPending: false,
        reason: 'daemon_newer',
        targetVersion,
        canControlUpgrade,
        canUriLaunch,
      };
    }

    const installKind = String(daemon.install_kind || '').toLowerCase();
    if (cmp < 0) {
      if (installKind === 'editable') {
        return {
          needed: false,
          alreadyPending: false,
          reason: 'editable_dev',
          targetVersion,
          canControlUpgrade,
          canUriLaunch,
        };
      }
      // A newer installer can ship with a panel-only update. Keep compatible engines
      // running unless an ABI failure or an already staged update took precedence above.
      if (!engineVersionMismatch(daemonBase, ENGINE_AUTO_UPGRADE_BELOW) &&
          !engineVersionMismatch(daemonBase)) {
        return {
          needed: false,
          alreadyPending: false,
          reason: 'compatible_version',
          targetVersion,
          canControlUpgrade,
          canUriLaunch,
        };
      }
      return {
        needed: true,
        alreadyPending: false,
        reason: 'version_drift',
        targetVersion,
        canControlUpgrade,
        canUriLaunch,
      };
    }

    // cmp === 0 (same major.minor.patch, e.g. 0.4.2 vs 0.4.2 or 0.4.2-dev)
    if (installKind === 'editable') {
      return {
        needed: false,
        alreadyPending: false,
        reason: 'editable_dev',
        targetVersion,
        canControlUpgrade,
        canUriLaunch,
      };
    }

    if (wheel && wheel.sha256) {
      const installedSha = typeof daemon.installed_wheel_sha256 === 'string'
        ? daemon.installed_wheel_sha256.trim().toLowerCase()
        : '';
      if (installedSha) {
        if (installedSha !== wheel.sha256.toLowerCase()) {
          return {
            needed: true,
            alreadyPending: false,
            reason: 'version_drift',
            targetVersion,
            canControlUpgrade,
            canUriLaunch,
          };
        }
        return {
          needed: false,
          alreadyPending: false,
          reason: 'wheel_sha_match',
          targetVersion,
          canControlUpgrade,
          canUriLaunch,
        };
      }
      if (extIsRelease && daemon.is_dev === true && installKind === 'wheel') {
        return {
          needed: true,
          alreadyPending: false,
          reason: 'version_drift',
          targetVersion,
          canControlUpgrade,
          canUriLaunch,
        };
      }
    }

    return {
      needed: false,
      alreadyPending: false,
      reason: 'up_to_date',
      targetVersion,
      canControlUpgrade,
      canUriLaunch,
    };
  }
