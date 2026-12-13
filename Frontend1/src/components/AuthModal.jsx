import { useState } from 'react'
import { loginUser, registerUser } from '../services/api'
import { validateAuthForm } from '../utils/validation'

export default function AuthModal({ onClose, onAuthenticated }) {
  const [mode, setMode] = useState('login')
  const [username, setUsername] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState('operator')
  const [errors, setErrors] = useState({})
  const [serverError, setServerError] = useState('')
  const [busy, setBusy] = useState(false)

  const handleSubmit = async (e) => {
    e.preventDefault()
    setServerError('')
    const check = validateAuthForm({ mode, username, email, password })
    if (!check.valid) {
      setErrors(check.errors)
      return
    }
    setErrors({})
    setBusy(true)
    try {
      const res =
        mode === 'login'
          ? await loginUser(username.trim(), password)
          : await registerUser({
              username: username.trim(),
              email: email.trim(),
              password,
              role,
            })
      onAuthenticated(res.user)
      onClose()
    } catch (err) {
      setServerError(err.message || 'Authentication failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="modal" onClick={onClose}>
      <div
        className="card"
        role="dialog"
        aria-modal="true"
        aria-label="SENTRA Authentication"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="hd">
          <h2>{mode === 'login' ? 'Sign In to SENTRA' : 'Create SENTRA Account'}</h2>
          <button type="button" className="btn" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="seg" style={{ marginBottom: 12 }}>
          <button
            type="button"
            className={mode === 'login' ? 'on' : ''}
            onClick={() => {
              setMode('login')
              setErrors({})
              setServerError('')
            }}
          >
            Sign In
          </button>
          <button
            type="button"
            className={mode === 'register' ? 'on' : ''}
            onClick={() => {
              setMode('register')
              setErrors({})
              setServerError('')
            }}
          >
            Register
          </button>
        </div>

        <form onSubmit={handleSubmit} noValidate style={{ display: 'grid', gap: 10 }}>
          <label style={{ display: 'grid', gap: 4, fontSize: 12 }}>
            <span>Username {mode === 'login' ? 'or Email' : ''}</span>
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="operator"
              style={{
                background: '#0006',
                border: '1px solid var(--line)',
                borderRadius: 8,
                color: 'var(--tx)',
                padding: '8px 10px',
              }}
            />
            {errors.username && <small className="err">{errors.username}</small>}
          </label>

          {mode === 'register' && (
            <label style={{ display: 'grid', gap: 4, fontSize: 12 }}>
              <span>Email</span>
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="user@sentra.local"
                style={{
                  background: '#0006',
                  border: '1px solid var(--line)',
                  borderRadius: 8,
                  color: 'var(--tx)',
                  padding: '8px 10px',
                }}
              />
              {errors.email && <small className="err">{errors.email}</small>}
            </label>
          )}

          <label style={{ display: 'grid', gap: 4, fontSize: 12 }}>
            <span>Password</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Min 8 chars, letters + digits"
              style={{
                background: '#0006',
                border: '1px solid var(--line)',
                borderRadius: 8,
                color: 'var(--tx)',
                padding: '8px 10px',
              }}
            />
            {errors.password && <small className="err">{errors.password}</small>}
          </label>

          {mode === 'register' && (
            <label style={{ display: 'grid', gap: 4, fontSize: 12 }}>
              <span>Role</span>
              <select value={role} onChange={(e) => setRole(e.target.value)}>
                <option value="operator">Operator</option>
                <option value="viewer">Viewer</option>
              </select>
            </label>
          )}

          {serverError && <div className="err" style={{ fontSize: 12 }}>{serverError}</div>}

          <button type="submit" className="btn" disabled={busy}>
            {busy
              ? 'Authenticating…'
              : mode === 'login'
                ? 'Sign In (JWT)'
                : 'Register & Sign In'}
          </button>
        </form>
      </div>
    </div>
  )
}
