const DEFAULT_POSTHOG_TOKEN = 'phc_sk7LEZQaZk5mfjJYQkvkrxofWJgmUTNoNLqvSPaZMwct'
const DEFAULT_POSTHOG_HOST = 'https://us.i.posthog.com'
const POSTHOG_UI_HOST = 'https://us.posthog.com'

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '[::1]'])

const STUB_METHODS = [
  'init',
  'capture',
  'register',
  'register_once',
  'register_for_session',
  'unregister',
  'unregister_for_session',
  'getFeatureFlag',
  'getFeatureFlagPayload',
  'isFeatureEnabled',
  'reloadFeatureFlags',
  'updateEarlyAccessFeatureEnrollment',
  'getEarlyAccessFeatures',
  'on',
  'onFeatureFlags',
  'onSessionId',
  'getSurveys',
  'getActiveMatchingSurveys',
  'renderSurvey',
  'canRenderSurvey',
  'getNextSurveyStep',
  'identify',
  'setPersonProperties',
  'group',
  'resetGroups',
  'setPersonPropertiesForFlags',
  'resetPersonPropertiesForFlags',
  'setGroupPropertiesForFlags',
  'resetGroupPropertiesForFlags',
  'reset',
  'get_distinct_id',
  'getGroups',
  'get_session_id',
  'get_session_replay_url',
  'alias',
  'set_config',
  'startSessionRecording',
  'stopSessionRecording',
  'sessionRecordingStarted',
  'captureException',
  'loadToolbar',
  'get_property',
  'getSessionProperty',
  'createPersonProfile',
  'opt_in_capturing',
  'opt_out_capturing',
  'has_opted_in_capturing',
  'has_opted_out_capturing',
  'clear_opt_in_out_capturing',
  'debug',
]

declare global {
  interface Window {
    posthog?: any
  }
}

function loadPostHogStub(doc: Document, win: Window): any {
  const existing = win.posthog || []
  if (existing.__SV) return existing

  const ph: any = existing
  win.posthog = ph
  ph._i = []
  ph.init = function (apiKey: string, config: Record<string, any>, name?: string) {
    const bindMethod = (target: any, method: string) => {
      const parts = method.split('.')
      if (parts.length === 2) {
        target = target[parts[0]]
        method = parts[1]
      }
      target[method] = function (...args: any[]) {
        target.push([method, ...args])
      }
    }

    const script = doc.createElement('script')
    script.type = 'text/javascript'
    script.crossOrigin = 'anonymous'
    script.async = true
    script.src = `${String(config.api_host).replace('.i.posthog.com', '-assets.i.posthog.com')}/static/array.js`

    const firstScript = doc.getElementsByTagName('script')[0]
    if (firstScript?.parentNode) {
      firstScript.parentNode.insertBefore(script, firstScript)
    } else {
      doc.head.appendChild(script)
    }

    const instanceName = name ?? 'posthog'
    const instance = name !== undefined ? (ph[name] = []) : ph
    instance.people = instance.people || []
    instance.toString = function (noStub?: boolean) {
      let label = 'posthog'
      if (instanceName !== 'posthog') label += `.${instanceName}`
      if (!noStub) label += ' (stub)'
      return label
    }
    instance.people.toString = function () {
      return `${instance.toString(true)}.people (stub)`
    }

    for (const method of STUB_METHODS) {
      bindMethod(instance, method)
    }
    ph._i.push([apiKey, config, instanceName])
  }
  ph.__SV = 1
  return ph
}

export function initPostHog(): void {
  if (typeof window === 'undefined' || typeof document === 'undefined') return
  if (window.posthog?.__SV) return

  const { protocol, hostname, origin, search } = window.location
  if (protocol !== 'http:' && protocol !== 'https:') return

  const isLocalhost = LOOPBACK_HOSTS.has(hostname)
  const debugLocal = new URLSearchParams(search).get('ph_debug') === '1'
  if (isLocalhost && !debugLocal) return

  const env = (import.meta as any).env ?? {}
  const token = String(env.VITE_POSTHOG_TOKEN || DEFAULT_POSTHOG_TOKEN).trim()
  const directHost = String(env.VITE_POSTHOG_HOST || DEFAULT_POSTHOG_HOST).trim().replace(/\/+$/, '')
  if (!token) return

  const apiHost = isLocalhost && debugLocal ? directHost : `${origin}/ingest`
  const posthog = loadPostHogStub(document, window)
  posthog.init(token, {
    api_host: apiHost,
    ui_host: POSTHOG_UI_HOST,
    person_profiles: 'identified_only',
    capture_pageview: 'history_change',
    capture_pageleave: true,
  })
}
