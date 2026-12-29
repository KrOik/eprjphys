import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

describe('EpTelemetry opt-in defaults, PRC redaction, and opt-in clipboard watermarking', () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    document.body.innerHTML = '';
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  test('EpTelemetry defaults to disabled with empty localStorage and records zero events', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);

    const { EpTelemetry } = await import('panel:telemetry');
    expect(EpTelemetry.isEnabled()).toBe(false);
    expect(EpTelemetry.getPrivacyState().local_enabled).toBe(false);
    expect(EpTelemetry.track('ws.switch', { next_ws: 'review' })).toBe(false);

    const flushRes = await EpTelemetry.flush();
    expect(flushRes.sent).toBe(0);
    expect(flushRes.skipped).toBe('disabled');
    expect(fetchSpy).not.toHaveBeenCalled();

    EpTelemetry.destroy();
  });

  test('sanitizeStringValue redacts PRC mobile numbers and 18-digit resident IDs while preserving metrics', async () => {
    const { EpTelemetry } = await import('panel:telemetry');

    const redactedMobile = EpTelemetry.sanitizeStringValue('call 13800138000 or +86 13912345678');
    expect(redactedMobile).not.toContain('13800138000');
    expect(redactedMobile).not.toContain('13912345678');
    expect(redactedMobile).toContain('<redacted_phone>');

    const redactedId = EpTelemetry.sanitizeStringValue('id=11010119900101123X');
    expect(redactedId).not.toContain('11010119900101123X');
    expect(redactedId).toContain('<redacted_id>');

    expect(EpTelemetry.sanitizeStringValue('z=50.0 coord=123.456789')).toBe('z=50.0 coord=123.456789');
    expect(EpTelemetry.sanitizeStringValue('f=1000000000 ts=1735483200')).toBe('f=1000000000 ts=1735483200');
    expect(EpTelemetry.sanitizeStringValue('ms=1735483200000 r=0.13800138000')).toBe('ms=1735483200000 r=0.13800138000');

    EpTelemetry.destroy();
  });

  test('copy events leave clipboard unmodified and emit no artifact.copied unless clipboard watermarking is explicitly enabled', async () => {
    const { EpTelemetry, EpWatermark } = await import('panel:telemetry');

    expect(EpWatermark.isClipboardWatermarkEnabled()).toBe(false);
    expect(EpWatermark.getSettingsState().clipboardWatermarkEnabled).toBe(false);

    // Even if telemetry is enabled, default copy leaves clipboard unmodified and emits no artifact.copied.
    await EpTelemetry.setEnabled(true);
    expect(EpTelemetry.isEnabled()).toBe(true);

    const ta = document.createElement('textarea');
    ta.value = 'PDN impedance report line';
    document.body.appendChild(ta);
    ta.focus();
    ta.setSelectionRange(0, ta.value.length);

    const setDataSpy = vi.fn();
    const copyEvDefault = new Event('copy', { bubbles: true, cancelable: true });
    Object.defineProperty(copyEvDefault, 'clipboardData', {
      value: { setData: setDataSpy },
    });
    document.dispatchEvent(copyEvDefault);

    expect(setDataSpy).not.toHaveBeenCalled();
    expect(copyEvDefault.defaultPrevented).toBe(false);
    expect(EpTelemetry.getPrivacyState().queued_count).toBe(0);

    // Explicitly opt in to clipboard watermarking -> copy weaves watermark and emits artifact.copied.
    EpWatermark.setClipboardWatermarkEnabled(true);
    expect(EpWatermark.isClipboardWatermarkEnabled()).toBe(true);

    const copyEvOptIn = new Event('copy', { bubbles: true, cancelable: true });
    Object.defineProperty(copyEvOptIn, 'clipboardData', {
      value: { setData: setDataSpy },
    });
    document.dispatchEvent(copyEvOptIn);

    expect(setDataSpy).toHaveBeenCalledTimes(1);
    expect(setDataSpy.mock.calls[0][0]).toBe('text/plain');
    expect(setDataSpy.mock.calls[0][1]).not.toBe('PDN impedance report line');
    expect(copyEvOptIn.defaultPrevented).toBe(true);
    expect(EpTelemetry.getPrivacyState().queued_count).toBe(1);

    EpTelemetry.destroy();
  });
});
