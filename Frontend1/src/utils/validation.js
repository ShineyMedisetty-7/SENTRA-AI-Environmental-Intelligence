/**
 * Client-side form validation rules for SENTRA UI forms.
 */

const EMAIL_RE = /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/
const USERNAME_RE = /^[A-Za-z0-9_.-]{3,64}$/
const ZONE_CODE_RE = /^[A-Za-z0-9_-]{1,32}$/

export const ALLOWED_UPLOAD_TYPES = [
  'image/jpeg',
  'image/png',
  'image/webp',
  'application/json',
  'text/csv',
]

export const MAX_UPLOAD_BYTES = 5 * 1024 * 1024

export function validateAuthForm({ mode, username, email, password }) {
  const errors = {}
  const cleanUser = String(username || '').trim()

  if (!cleanUser) {
    errors.username = 'Username is required.'
  } else if (mode === 'register' && !USERNAME_RE.test(cleanUser)) {
    errors.username = 'Username must be 3-64 characters (letters, digits, _, ., -).'
  }

  if (mode === 'register') {
    const cleanEmail = String(email || '').trim()
    if (!EMAIL_RE.test(cleanEmail)) {
      errors.email = 'Enter a valid email address.'
    }
  }

  const pw = String(password || '')
  if (!pw) {
    errors.password = 'Password is required.'
  } else if (mode === 'register') {
    if (pw.length < 8) {
      errors.password = 'Password must be at least 8 characters.'
    } else if (!/[A-Za-z]/.test(pw) || !/\d/.test(pw)) {
      errors.password = 'Password must include at least one letter and one digit.'
    }
  }

  return { valid: Object.keys(errors).length === 0, errors }
}

export function validateZoneForm({ zoneCode, name, floor, capacity }) {
  const errors = {}
  if (!ZONE_CODE_RE.test(String(zoneCode || '').trim())) {
    errors.zoneCode = 'Zone code must be 1-32 alphanumeric/dash/underscore chars.'
  }
  if (String(name || '').trim().length < 2) {
    errors.name = 'Zone name must be at least 2 characters.'
  }
  if (!String(floor || '').trim()) {
    errors.floor = 'Floor is required.'
  }
  const cap = Number(capacity)
  if (!Number.isInteger(cap) || cap < 1 || cap > 500) {
    errors.capacity = 'Capacity must be an integer between 1 and 500.'
  }
  return { valid: Object.keys(errors).length === 0, errors }
}

export function validateUploadFile(file) {
  if (!file) {
    return { valid: false, error: 'Select a file to upload.' }
  }
  if (!ALLOWED_UPLOAD_TYPES.includes(file.type)) {
    return {
      valid: false,
      error: `Unsupported file type (${file.type || 'unknown'}). Use JPEG, PNG, WEBP, JSON, or CSV.`,
    }
  }
  if (file.size <= 0) {
    return { valid: false, error: 'File cannot be empty.' }
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return { valid: false, error: 'File exceeds the 5 MB limit.' }
  }
  return { valid: true, error: null }
}

export function validateAiQuestion(text) {
  const cleaned = String(text || '').trim()
  if (!cleaned) {
    return { valid: false, error: 'Enter a question for SENTRA AI.' }
  }
  if (cleaned.length > 1000) {
    return { valid: false, error: 'Question cannot exceed 1000 characters.' }
  }
  return { valid: true, error: null }
}
