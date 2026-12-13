const BASE = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8765'
const AI_PATH = import.meta.env.VITE_AI_PATH || '/ai/ask'
const TOKEN_KEY = 'sentra_jwt_token'
const USER_KEY = 'sentra_user_profile'

const sig = (ms) =>
  typeof AbortSignal !== 'undefined' && AbortSignal.timeout
    ? AbortSignal.timeout(ms)
    : undefined

export const API_BASE = BASE

export function getAuthToken() {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

export function getStoredUser() {
  try {
    const raw = localStorage.getItem(USER_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

export function setAuthSession(token, user) {
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token)
    } else {
      localStorage.removeItem(TOKEN_KEY)
    }
    if (user) {
      localStorage.setItem(USER_KEY, JSON.stringify(user))
    } else {
      localStorage.removeItem(USER_KEY)
    }
  } catch {
    // Ignore storage quota errors
  }
}

async function req(path, opts = {}) {
  const token = getAuthToken()
  const headers = {
    ...(opts.headers || {}),
  }
  if (token && !headers.Authorization) {
    headers.Authorization = `Bearer ${token}`
  }

  const r = await fetch(BASE + path, {
    signal: sig(10000),
    ...opts,
    headers,
  })

  if (!r.ok) {
    let detail = `HTTP ${r.status}`
    try {
      const errBody = await r.json()
      if (errBody?.detail) {
        detail =
          typeof errBody.detail === 'string'
            ? errBody.detail
            : JSON.stringify(errBody.detail)
      }
    } catch {
      // Keep status text
    }
    throw new Error(detail)
  }

  if (r.status === 204) return null

  try {
    return await r.json()
  } catch {
    throw new Error('Invalid JSON from server')
  }
}

export function normalizeEvent(e, i) {
  const personId = e.person_id ?? null
  const rawType = String(
    e.event_type || e.type || e.category || 'event'
  )
  const description = e.description || e.details || null

  let title =
    e.title || e.label || description || rawType.replaceAll('_', ' ')

  if (
    !e.title &&
    !e.label &&
    rawType === 'person_detected' &&
    personId !== null
  ) {
    title = `Person ${personId} detected`
  }

  return {
    id: e.id ?? i,
    title,
    type: String(
      e.category || e.event_type || e.type || 'event'
    ).toLowerCase(),
    zone: e.zone || e.location || '—',
    ts:
      e.timestamp ||
      e.created_at ||
      e.time ||
      e.detected_at ||
      null,
    severity: String(e.severity || 'normal').toLowerCase(),
    confidence: e.confidence ?? null,
    image: e.image_url || e.snapshot || e.snapshot_path || e.thumbnail || null,
    detail: description,
    personId,
    eventType: rawType,
  }
}

export async function getEvents() {
  const d = await req('/events/')
  const list = Array.isArray(d)
    ? d
    : d.events || d.items || []

  return list
    .map(normalizeEvent)
    .sort(
      (a, b) =>
        new Date(b.ts || 0) - new Date(a.ts || 0)
    )
    .slice(0, 200)
}

export async function health() {
  for (const p of ['/health', '/openapi.json']) {
    try {
      const response = await fetch(BASE + p, {
        signal: sig(3000),
      })
      if (response.ok) return true
    } catch {
      // Try next endpoint
    }
  }
  return false
}

// Camera endpoints
export const cameraStreamUrl = (n) =>
  `${BASE}/camera/stream?n=${n}`

export const cameraStatus = () => req('/camera/status')
export const getDetections = () => req('/camera/detections')
export const startCamera = () => req('/camera/start', { method: 'POST' })
export const stopCamera = () => req('/camera/stop', { method: 'POST' })

// Sensors endpoint
export async function getSensors() {
  try {
    return await req('/sensors/latest')
  } catch (e) {
    if (e.message.includes('404')) return null
    throw e
  }
}

// AI Assistant endpoint (handles both structured AIResponse objects and legacy strings)
export async function askAI(question, eventId) {
  if (!AI_PATH) {
    throw new Error('AI endpoint not configured (set VITE_AI_PATH).')
  }

  const d = await req(AI_PATH, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      question,
      event_id: eventId,
    }),
  })

  const rawAnswer = d.answer ?? d.explanation ?? d.response ?? ''
  const structured =
    rawAnswer && typeof rawAnswer === 'object' ? rawAnswer : null

  const formattedText = structured
    ? [
        structured.summary,
        structured.facts?.length
          ? `\nFacts:\n- ${structured.facts.join('\n- ')}`
          : '',
        structured.interpretation
          ? `\nInterpretation:\n${structured.interpretation}`
          : '',
        structured.limitations?.length
          ? `\nLimitations:\n- ${structured.limitations.join('\n- ')}`
          : '',
      ]
        .filter(Boolean)
        .join('\n')
    : String(rawAnswer)

  return {
    answer: formattedText,
    structured,
    mode: d.mode || 'unknown',
    evidence: d.evidence || [],
    snapshot_url: d.snapshot_url || null,
    snapshot_timestamp: d.snapshot_timestamp || null,
    trace_id: d.trace_id || null,
  }
}

// Auth & RBAC endpoints
export async function loginUser(username, password) {
  const res = await req('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  })
  setAuthSession(res.access_token, res.user)
  return res
}

export async function registerUser({ username, email, password, role = 'operator' }) {
  const res = await req('/auth/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, email, password, role }),
  })
  setAuthSession(res.access_token, res.user)
  return res
}

export async function logoutUser() {
  try {
    await req('/auth/logout', { method: 'POST' })
  } finally {
    setAuthSession(null, null)
  }
}

// Zones endpoints
export const getZones = () => req('/zones/')
export const createZone = (payload) =>
  req('/zones/', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })

// Uploads endpoints
export const listUploads = () => req('/uploads/')
export async function uploadEvidenceFile(file, eventId = null, notes = '') {
  const form = new FormData()
  form.append('file', file)
  if (eventId) form.append('event_id', String(eventId))
  if (notes) form.append('notes', notes)
  return req('/uploads/evidence', { method: 'POST', body: form })
}

// Payments endpoints
export const getPaymentPlans = () => req('/payments/plans')
export const createCheckout = (planCode) =>
  req('/payments/checkout', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ plan_code: planCode }),
  })
export const simulatePaymentComplete = (externalRef) =>
  req(`/payments/simulate-complete/${encodeURIComponent(externalRef)}`, {
    method: 'POST',
  })
export const getPaymentHistory = () => req('/payments/history')

// MongoDB & Scheduled Jobs endpoints
export const getMongoSummary = () => req('/mongo/analytics/summary')
export const getJobsStatus = () => req('/jobs/status')
