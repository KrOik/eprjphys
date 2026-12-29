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
