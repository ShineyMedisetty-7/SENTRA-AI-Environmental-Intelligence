import { useCallback, useEffect, useState } from 'react'
import {
  API_BASE,
  createCheckout,
  createZone,
  getJobsStatus,
  getMongoSummary,
  getPaymentHistory,
  getPaymentPlans,
  getZones,
  listUploads,
  simulatePaymentComplete,
  uploadEvidenceFile,
} from '../services/api'
import { aggregateAsyncProbes, readSensorCallback, readSensorPromise } from '../utils/asyncPatterns'
import { runEventLoopOrderDiagnostic } from '../utils/eventLoopDemo'
import { evaluateHoistingRules } from '../utils/hoistingDemo'
import { validateUploadFile, validateZoneForm } from '../utils/validation'

export default function OperationsPanel({ user, onRequireAuth, wsConnected, wsLastMessage }) {
  const [zones, setZones] = useState([])
  const [zoneForm, setZoneForm] = useState({ zoneCode: '', name: '', floor: 'Ground', capacity: '10' })
  const [zoneErrors, setZoneErrors] = useState({})
  const [zoneStatus, setZoneStatus] = useState('')

  const [uploads, setUploads] = useState([])
  const [selectedFile, setSelectedFile] = useState(null)
  const [uploadMsg, setUploadMsg] = useState('')

  const [plans, setPlans] = useState([])
  const [txHistory, setTxHistory] = useState([])
  const [billingMsg, setBillingMsg] = useState('')

  const [mongoStats, setMongoStats] = useState(null)
  const [jobsStatus, setJobsStatus] = useState(null)
  const [jsDiag, setJsDiag] = useState(null)

  const refreshData = useCallback(async () => {
    const settled = await Promise.allSettled([
      getZones(),
      listUploads(),
      getPaymentPlans(),
      getMongoSummary(),
      getJobsStatus(),
      user ? getPaymentHistory() : Promise.resolve({ transactions: [] }),
    ])
    if (settled[0].status === 'fulfilled') setZones(settled[0].value.zones || [])
    if (settled[1].status === 'fulfilled') setUploads(settled[1].value.files || [])
    if (settled[2].status === 'fulfilled') setPlans(settled[2].value.plans || [])
    if (settled[3].status === 'fulfilled') setMongoStats(settled[3].value)
    if (settled[4].status === 'fulfilled') setJobsStatus(settled[4].value)
    if (settled[5].status === 'fulfilled') setTxHistory(settled[5].value.transactions || [])
  }, [user])

  useEffect(() => {
    let active = true
    Promise.resolve().then(() => {
      if (active) refreshData()
    })
    return () => {
      active = false
    }
  }, [refreshData])

  const handleZoneCreate = async (e) => {
    e.preventDefault()
    setZoneStatus('')
    const check = validateZoneForm(zoneForm)
    if (!check.valid) {
      setZoneErrors(check.errors)
      return
    }
    setZoneErrors({})
    if (!user) {
      onRequireAuth()
      return
    }
    try {
      await createZone({
        zone_code: zoneForm.zoneCode.trim(),
        name: zoneForm.name.trim(),
        floor: zoneForm.floor.trim(),
        capacity: Number(zoneForm.capacity),
      })
      setZoneForm({ zoneCode: '', name: '', floor: 'Ground', capacity: '10' })
      setZoneStatus('Zone created in PostgreSQL.')
      refreshData()
    } catch (err) {
      setZoneStatus(err.message)
    }
  }

  const handleUpload = async (e) => {
    e.preventDefault()
    const check = validateUploadFile(selectedFile)
    if (!check.valid) {
      setUploadMsg(check.error)
      return
    }
    if (!user) {
      onRequireAuth()
      return
    }
    try {
      const res = await uploadEvidenceFile(selectedFile)
      setUploadMsg(`Uploaded ${res.file.filename} (${res.file.size_bytes} bytes).`)
      setSelectedFile(null)
      refreshData()
    } catch (err) {
      setUploadMsg(err.message)
    }
  }

  const handleCheckout = async (planCode) => {
    if (!user) {
      onRequireAuth()
      return
    }
    try {
      const res = await createCheckout(planCode)
      const ref = res.transaction.external_ref
      if (res.transaction.status === 'pending') {
        await simulatePaymentComplete(ref)
        setBillingMsg(`Plan '${planCode}' activated (${ref}).`)
      } else {
        setBillingMsg(`Plan '${planCode}' active (${ref}).`)
      }
      refreshData()
    } catch (err) {
      setBillingMsg(err.message)
    }
  }

  const runJsDiagnostics = async () => {
    const loopOrder = await runEventLoopOrderDiagnostic()
    const hoisting = evaluateHoistingRules()
    const cbRes = await new Promise((resolve) =>
      readSensorCallback('DHT22', (err, data) => resolve(err ? { error: err.message } : data))
    )
    const promiseRes = await readSensorPromise('VL53L0X')
    const probes = await aggregateAsyncProbes({
      eventLoop: () => Promise.resolve(loopOrder),
      callbackSample: () => Promise.resolve(cbRes),
      promiseSample: () => Promise.resolve(promiseRes),
    })
    setJsDiag({ loopOrder, hoisting, probes })
  }

  return (
    <div className="full-page" style={{ gap: 16 }}>
      <div className="hd">
        <h1>SENTRA Operations, Security &amp; Integrations</h1>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <a className="btn" href={`${API_BASE}/ssr/status`} target="_blank" rel="noreferrer">
            SSR Status HTML
          </a>
          <a className="btn" href={`${API_BASE}/ssr/report`} target="_blank" rel="noreferrer">
            SSR Activity Report HTML
          </a>
          <span className="pill">
            <span className={'dot' + (wsConnected ? '' : ' off')} />
            WebSocket: {wsConnected ? 'Connected' : 'Reconnecting'}
          </span>
        </div>
      </div>

      <div className="grid">
        <section className="card c6">
          <div className="hd">
            <h2>Normalized Zones (PostgreSQL)</h2>
            <small>{zones.length} zones</small>
          </div>
          <div style={{ display: 'grid', gap: 6, marginBottom: 12 }}>
            {zones.map((z) => (
              <div key={z.zone_code} className="kv" style={{ borderBottom: '1px solid var(--line)', paddingBottom: 4 }}>
                <span>Zone {z.zone_code}</span>
                <b>{z.name} · Floor {z.floor} · {z.sensor_count} sensors · {z.event_count} events</b>
              </div>
            ))}
          </div>
          <form onSubmit={handleZoneCreate} noValidate style={{ display: 'grid', gap: 8 }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 2fr', gap: 8 }}>
              <input
                placeholder="Code (e.g. D)"
                value={zoneForm.zoneCode}
                onChange={(e) => setZoneForm({ ...zoneForm, zoneCode: e.target.value })}
                style={{ background: '#0006', border: '1px solid var(--line)', borderRadius: 8, color: 'var(--tx)', padding: 8 }}
              />
              <input
                placeholder="Zone name"
                value={zoneForm.name}
                onChange={(e) => setZoneForm({ ...zoneForm, name: e.target.value })}
                style={{ background: '#0006', border: '1px solid var(--line)', borderRadius: 8, color: 'var(--tx)', padding: 8 }}
              />
            </div>
            {(zoneErrors.zoneCode || zoneErrors.name) && (
              <small className="err">{zoneErrors.zoneCode || zoneErrors.name}</small>
            )}
            <button type="submit" className="btn">Add Zone</button>
            {zoneStatus && <small className="note">{zoneStatus}</small>}
          </form>
        </section>

        <section className="card c6">
          <div className="hd">
            <h2>Evidence File Uploads</h2>
            <small>{uploads.length} stored</small>
          </div>
          <form onSubmit={handleUpload} style={{ display: 'grid', gap: 8, marginBottom: 10 }}>
            <input
              type="file"
              accept="image/jpeg,image/png,image/webp,application/json,text/csv"
              onChange={(e) => setSelectedFile(e.target.files?.[0] || null)}
            />
            <button type="submit" className="btn">Upload Evidence (Max 5 MB)</button>
            {uploadMsg && <small className="note">{uploadMsg}</small>}
          </form>
          <div style={{ display: 'grid', gap: 4, maxHeight: 140, overflowY: 'auto' }}>
            {uploads.map((f) => (
              <div key={f.filename} style={{ fontSize: 12, display: 'flex', justifyContent: 'space-between' }}>
                <a href={`${API_BASE}${f.url}`} target="_blank" rel="noreferrer">{f.filename}</a>
                <span>{f.size_bytes} B</span>
              </div>
            ))}
          </div>
        </section>

        <section className="card c6">
          <div className="hd">
            <h2>Subscription Plans &amp; Payment Gateway</h2>
            <small>{user ? `Signed in: ${user.username}` : 'Sign in to checkout'}</small>
          </div>
          <div style={{ display: 'grid', gap: 8, marginBottom: 10 }}>
            {plans.map((p) => (
              <div key={p.code} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', border: '1px solid var(--line)', borderRadius: 8, padding: 8 }}>
                <div>
                  <b>{p.name}</b> (${(p.price_cents / 100).toFixed(2)}/{p.billing_interval})
                  <br />
                  <small style={{ color: 'var(--mut)' }}>{p.description}</small>
                </div>
                <button type="button" className="btn" onClick={() => handleCheckout(p.code)}>
                  Select
                </button>
              </div>
            ))}
          </div>
          {billingMsg && <small className="note">{billingMsg}</small>}
          {txHistory.length > 0 && (
            <small className="note">Recent transactions: {txHistory.map((t) => `${t.plan_code}:${t.status}`).join(', ')}</small>
          )}
        </section>

        <section className="card c6">
          <div className="hd">
            <h2>MongoDB, Scheduler &amp; JS Diagnostics</h2>
            <button type="button" className="btn" onClick={runJsDiagnostics}>Run JS Checks</button>
          </div>
          <div className="kv" style={{ marginBottom: 8 }}>
            <span>MongoDB</span><b>{mongoStats?.backend || 'loading'}</b>
            <span>Scheduler</span><b>{jobsStatus?.status || 'loading'} ({jobsStatus?.registered_jobs?.length || 0} jobs)</b>
            <span>Last WS</span><b>{wsLastMessage?.type || 'none'}</b>
          </div>
          {jsDiag && (
            <pre style={{ fontSize: 11, background: '#0006', padding: 8, borderRadius: 8, overflowX: 'auto', maxHeight: 160 }}>
              {JSON.stringify(jsDiag, null, 2)}
            </pre>
          )}
        </section>
      </div>
    </div>
  )
}
