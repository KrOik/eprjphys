  // ===== EDS.Shortcuts: centralized shortcut parsing, matching, conflict & editable-target guard =====
  (() => {
    const MODIFIER_KEYS = new Set([
      'Control', 'Shift', 'Alt', 'Meta', 'AltGraph',
      'CapsLock', 'NumLock', 'ScrollLock', 'Fn', 'FnLock',
    ]);

    const SPECIAL_KEY_MAP = new Map([
      ['escape', 'Escape'],
      ['esc', 'Escape'],
      ['enter', 'Enter'],
      ['return', 'Enter'],
      ['space', 'Space'],
      [' ', 'Space'],
      ['tab', 'Tab'],
      ['backspace', 'Backspace'],
      ['delete', 'Delete'],
      ['del', 'Delete'],
      ['arrowup', 'ArrowUp'],
      ['up', 'ArrowUp'],
      ['arrowdown', 'ArrowDown'],
      ['down', 'ArrowDown'],
      ['arrowleft', 'ArrowLeft'],
      ['left', 'ArrowLeft'],
      ['arrowright', 'ArrowRight'],
      ['right', 'ArrowRight'],
      ['home', 'Home'],
      ['end', 'End'],
      ['pageup', 'PageUp'],
      ['pagedown', 'PageDown'],
    ]);
    for (let i = 1; i <= 12; i += 1) {
      SPECIAL_KEY_MAP.set('f' + i, 'F' + i);
    }

    const CODE_KEY_FALLBACK = {
      Slash: '/',
      BracketLeft: '[',
      BracketRight: ']',
      Backslash: '\\',
      Minus: '-',
      Equal: '=',
      Comma: ',',
      Period: '.',
      Semicolon: ';',
      Quote: "'",
      Backquote: '`',
      Space: 'Space',
    };

    // Browser-reserved chords that must be blocked/warned to avoid closing tabs or reloading.
    const BROWSER_RESERVED_CHORDS = new Set([
      'Ctrl+W',
      'Ctrl+T',
      'Ctrl+R',
      'Ctrl+N',
      'Ctrl+Q',
      'Ctrl+L',
      'Ctrl+Tab',
      'Ctrl+Shift+Tab',
      'Ctrl+Shift+T',
      'Ctrl+Shift+W',
      'Ctrl+Shift+N',
      'Ctrl+Shift+R',
      'Alt+F4',
    ]);

    // Fixed workbench chords that should trigger a conflict warning if bound to another action.
    const WORKBENCH_FIXED_CHORDS = new Set([
      'Ctrl+F',
      'Ctrl+/',
      'Ctrl+=',
      'Ctrl+-',
      'Ctrl+0',
      'Alt+1', 'Alt+2', 'Alt+3', 'Alt+4', 'Alt+5',
      'Alt+6', 'Alt+7', 'Alt+8', 'Alt+9',
    ]);

    const SHORTCUT_SCOPE_META = {
      helpToggleKey: { scope: 'global', label: '打开快捷键速查' },
      fitKey: { scope: 'canvas', label: '适应画布快捷键' },
      probeKey: { scope: 'canvas', label: '切换探针模式快捷键' },
      searchKey: { scope: 'canvas', label: '查找元件或网络快捷键' },
      clearKey: { scope: 'canvas', label: '取消选中快捷键' },
      reviewPrevEcnKey: { scope: 'review', label: '审查：上一条 ECN' },
      reviewNextEcnKey: { scope: 'review', label: '审查：下一条 ECN' },
      reviewRulerKey: { scope: 'review', label: '审查：切换测距尺' },
    };

    function isEditableNode(node) {
      if (!node) return false;
      if (typeof HTMLElement !== 'undefined' && node instanceof HTMLElement && node.isContentEditable) {
        return true;
      }
      if (node.isContentEditable === true) return true;
      const tag = typeof node.tagName === 'string' ? node.tagName.toUpperCase() : '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
      if (typeof node.closest === 'function') {
        if (node.closest('input, textarea, select, [role="textbox"], [contenteditable=""], [contenteditable="true"]')) {
          return true;
        }
      }
      return false;
    }

    function isEditableTarget(target) {
      if (isEditableNode(target)) return true;
      if (typeof document !== 'undefined' && document && document.activeElement) {
        return isEditableNode(document.activeElement);
      }
      return false;
    }

    function isComposingOrDeadEvent(ev) {
      if (!ev) return true;
      if (ev.isComposing) return true;
      if (ev.key === 'Process' || ev.key === 'Dead') return true;
      if (ev.keyCode === 229) return true;
      return false;
    }

    function codeToFallbackKey(code) {
      const c = String(code || '');
      if (!c) return '';
      if (/^Key([A-Z])$/.test(c)) return c.slice(3);
      if (/^Digit([0-9])$/.test(c)) return c.slice(5);
      return CODE_KEY_FALLBACK[c] || '';
    }

    function normalizeKeyToken(rawKey, hasPrimaryModifier) {
      const k = String(rawKey || '');
      if (!k) return '';
      const trimmed = k === ' ' ? ' ' : k.trim();
      if (!trimmed) return '';
      const lower = trimmed.toLowerCase();
      if (SPECIAL_KEY_MAP.has(lower)) {
        return SPECIAL_KEY_MAP.get(lower);
      }
      if (trimmed.length === 1) {
        if (/^[a-z]$/i.test(trimmed)) {
          return hasPrimaryModifier ? trimmed.toUpperCase() : trimmed.toLowerCase();
        }
        return trimmed;
      }
      return trimmed;
    }

    function parseChord(raw) {
      if (raw == null) return null;
      if (typeof raw === 'object' && typeof raw.key === 'string') {
        const key = normalizeKeyToken(raw.key, Boolean(raw.ctrl || raw.alt));
        if (!key) return null;
        return {
          ctrl: Boolean(raw.ctrl),
          alt: Boolean(raw.alt),
          shift: Boolean(raw.shift),
          key,
        };
      }
      const str = String(raw).trim();
      if (!str) return null;

      // Single '+' character binding
      if (str === '+') {
        return { ctrl: false, alt: false, shift: false, key: '+' };
      }

      // Split on '+' while preserving a trailing '+' key (e.g. 'Ctrl++')
      const tokens = [];
      let cur = '';
      for (let i = 0; i < str.length; i += 1) {
        const ch = str[i];
        if (ch === '+' && cur.length > 0) {
          tokens.push(cur.trim());
          cur = '';
        } else {
          cur += ch;
        }
      }
      if (cur.length > 0) tokens.push(cur.trim());

      let ctrl = false;
      let alt = false;
      let shift = false;
      let keyToken = '';

      for (let i = 0; i < tokens.length; i += 1) {
        const tok = tokens[i];
        if (!tok) continue;
        const lower = tok.toLowerCase();
        const isLast = i === tokens.length - 1;
        if (!isLast && (lower === 'ctrl' || lower === 'control' || lower === 'cmd' || lower === 'command' || lower === 'meta' || lower === 'mod')) {
          ctrl = true;
        } else if (!isLast && (lower === 'alt' || lower === 'option' || lower === 'opt')) {
          alt = true;
        } else if (!isLast && lower === 'shift') {
          shift = true;
        } else {
          keyToken = tok;
        }
      }

      const key = normalizeKeyToken(keyToken, ctrl || alt);
      if (!key) return null;
      if (MODIFIER_KEYS.has(key)) return null;
      return { ctrl, alt, shift, key };
    }

    function serializeChord(parsed) {
      if (!parsed || !parsed.key) return '';
      const hasPrimary = Boolean(parsed.ctrl || parsed.alt);
      const parts = [];
      if (parsed.ctrl) parts.push('Ctrl');
      if (parsed.alt) parts.push('Alt');
      if (parsed.shift) parts.push('Shift');
      parts.push(normalizeKeyToken(parsed.key, hasPrimary));
      return parts.join('+');
    }

    function normalizeChord(raw) {
      const str = String(raw == null ? '' : raw).trim();
      if (!str) return '';
      const parsed = parseChord(str);
      if (!parsed) return '';
      return serializeChord(parsed);
    }

    function isSingleCharBinding(rawOrParsed) {
      const parsed = typeof rawOrParsed === 'string' ? parseChord(rawOrParsed) : parseChord(rawOrParsed);
      if (!parsed || !parsed.key) return false;
      if (parsed.ctrl || parsed.alt) return false;
      return parsed.key.length === 1;
    }

    function formatLabel(raw) {
      const norm = normalizeChord(raw);
      if (!norm) return '';
      if (norm === 'Escape') return 'Esc';
      return norm;
    }

    function eventToChord(ev) {
      if (!ev || isComposingOrDeadEvent(ev)) return '';
      const rawKey = String(ev.key || '');
      if (!rawKey || MODIFIER_KEYS.has(rawKey)) return '';
      if (rawKey === 'Tab' || rawKey === 'Escape') return '';

      const ctrl = Boolean(ev.ctrlKey || ev.metaKey);
      const alt = Boolean(ev.altKey);
      let shift = Boolean(ev.shiftKey);

      let key = rawKey;
      // On macOS, Option/Alt + letter produces non-ASCII characters (e.g. Option+K -> '˚').
      // Fall back to physical ev.code when Alt is held and ev.key is non-ASCII.
      if (alt && (key.length !== 1 || key.charCodeAt(0) > 126)) {
        const fb = codeToFallbackKey(ev.code);
        if (fb) key = fb;
      }
      if ((ctrl || alt) && key === 'Unidentified') {
        const fb = codeToFallbackKey(ev.code);
        if (fb) key = fb;
      }

      // For unmodified single-character keys like '?' (Shift+/) or 'M', drop redundant Shift
      // so the binding is stored as the character itself rather than 'Shift+?'.
      if (!ctrl && !alt && key.length === 1) {
        shift = false;
      }

      const normKey = normalizeKeyToken(key, ctrl || alt);
      if (!normKey || MODIFIER_KEYS.has(normKey)) return '';
      return serializeChord({ ctrl, alt, shift, key: normKey });
    }

    function eventMatchesKey(ev, chord) {
      const rawKey = String(ev.key || '');
      const target = chord.key;

      if (target === 'Space') {
        return rawKey === ' ' || rawKey === 'Spacebar' || ev.code === 'Space';
      }
      if (target === '/') {
        return rawKey === '/' || ev.code === 'Slash';
      }
      if (target.length === 1) {
        if (rawKey.length === 1 && rawKey.toLowerCase() === target.toLowerCase()) {
          return true;
        }
        // macOS Option+letter fallback via ev.code
        if (chord.alt && (rawKey.length !== 1 || rawKey.charCodeAt(0) > 126)) {
          const fb = codeToFallbackKey(ev.code);
          if (fb && fb.toLowerCase() === target.toLowerCase()) return true;
        }
        return false;
      }
      return rawKey.toLowerCase() === target.toLowerCase();
    }

    function matchesEvent(ev, binding, opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      if (!ev || ev.defaultPrevented || isComposingOrDeadEvent(ev)) return false;
      if (!o.allowEditable && isEditableTarget(ev.target)) return false;

      const chord = parseChord(binding);
      if (!chord) return false;
      if (o.singleCharEnabled === false && isSingleCharBinding(chord)) return false;

      const evCtrl = Boolean(ev.ctrlKey || ev.metaKey);
      const evAlt = Boolean(ev.altKey);
      const evShift = Boolean(ev.shiftKey);

      if (evCtrl !== chord.ctrl) return false;
      if (evAlt !== chord.alt) return false;

      if (chord.ctrl || chord.alt) {
        // Modifier chords require exact Shift match (except when the target key itself is shifted punctuation like '?').
        if (chord.shift !== evShift) return false;
      } else if (chord.shift && !evShift) {
        return false;
      }

      return eventMatchesKey(ev, chord);
    }

    function isReservedChord(binding) {
      const norm = normalizeChord(binding);
      if (!norm) return false;
      return BROWSER_RESERVED_CHORDS.has(norm);
    }

    function isWorkbenchFixedChord(binding) {
      const norm = normalizeChord(binding);
      if (!norm) return false;
      return WORKBENCH_FIXED_CHORDS.has(norm);
    }

    function scopesOverlap(a, b) {
      return a === b || a === 'global' || b === 'global';
    }

    function findConflicts(controls) {
      const src = controls && typeof controls === 'object' ? controls : {};
      const entries = [];
      const warnings = [];

      for (const key of Object.keys(SHORTCUT_SCOPE_META)) {
        const meta = SHORTCUT_SCOPE_META[key];
        const norm = normalizeChord(src[key]);
        if (!norm) continue;
        if (isReservedChord(norm)) {
          warnings.push({
            kind: 'reserved',
            key,
            chord: norm,
            message: `${meta.label} (${norm}) 与浏览器保留快捷键冲突，请改用其他组合键。`,
          });
        } else if (isWorkbenchFixedChord(norm) && !(key === 'searchKey' && norm === 'Ctrl+F')) {
          warnings.push({
            kind: 'builtin',
            key,
            chord: norm,
            message: `${meta.label} (${norm}) 与工作台内置快捷键冲突，可能导致重复触发。`,
          });
        }
        entries.push({ key, scope: meta.scope, label: meta.label, chord: norm, lower: norm.toLowerCase() });
      }

      for (let i = 0; i < entries.length; i += 1) {
        for (let j = i + 1; j < entries.length; j += 1) {
          const a = entries[i];
          const b = entries[j];
          if (a.lower === b.lower && scopesOverlap(a.scope, b.scope)) {
            warnings.push({
              kind: 'duplicate',
              keys: [a.key, b.key],
              chord: a.chord,
              message: `快捷键 ${a.chord} 同时绑定了「${a.label}」与「${b.label}」。`,
            });
          }
        }
      }

      return warnings;
    }

    const api = {
      isEditableTarget,
      parseChord,
      serializeChord,
      normalizeChord,
      isSingleCharBinding,
      formatLabel,
      eventToChord,
      matchesEvent,
      isReservedChord,
      isWorkbenchFixedChord,
      findConflicts,
      BROWSER_RESERVED_CHORDS,
      WORKBENCH_FIXED_CHORDS,
    };

    if (typeof EDS !== 'undefined' && EDS) {
      EDS.Shortcuts = api;
    }
    if (typeof globalThis !== 'undefined') {
      globalThis.__EDS_SHORTCUTS__ = api;
    }
  })();
