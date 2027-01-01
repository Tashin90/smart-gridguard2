import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity, AlertTriangle, ArrowDownRight, ArrowRight, ArrowUpRight, Bell, Check, CheckCircle2,
  ChevronDown, ChevronRight, CircleHelp, Clock3, Gauge, Grid2X2, History, Lightbulb, MapPin,
  Download, Menu, Network, Radio, RefreshCw, Shield, ShieldAlert, Sparkles, Thermometer, Zap,
  X, XCircle,
} from 'lucide-react'
import {
  Area, AreaChart, CartesianGrid, Line, ReferenceDot, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import FeatureSuite from './Features'

type Zone = {
  id: string; name: string; substation: string; load_pct: number; voltage: number
  frequency: number; temperature_c: number; power_factor: number; status: string
}
type Explanation = { feature: string; key: string; contribution_pct: number; direction: string }
type Prediction = { zone_id: string; overload_probability: number; risk_level: string; explanations: Explanation[] }
type Scenario = { id: string; label: string; stabilization_minutes: number | null; avoided_overload_mw: number; projected_peak_load_pct: number; risk: string }
type Recommendation = { zone_id: string; priority: string; action: string; rationale: string; alternative_action: string; scenarios: Scenario[] }
type HistoryPoint = { timestamp: string; load_pct: number; frequency: number; anomaly: boolean }
type HistoryData = { points: HistoryPoint[]; anomaly_count: number }

const API = import.meta.env.VITE_API_URL || (import.meta.env.DEV ? 'http://localhost:8000' : '')
const WS = API ? API.replace(/^http/, 'ws') + '/ws/telemetry' : ''
const seedZones: Zone[] = [
  { id: 'north', name: 'North Hub', substation: 'N-04', load_pct: 68.2, voltage: 231.6, frequency: 50.01, temperature_c: 54.8, power_factor: 0.96, status: 'online' },
  { id: 'east', name: 'East Industrial', substation: 'E-12', load_pct: 83.7, voltage: 226.8, frequency: 49.96, temperature_c: 71.2, power_factor: 0.91, status: 'online' },
  { id: 'south', name: 'South Feeder', substation: 'S-07', load_pct: 57.4, voltage: 233.1, frequency: 50.02, temperature_c: 48.5, power_factor: 0.98, status: 'online' },
  { id: 'west', name: 'West Storage', substation: 'W-03', load_pct: 74.1, voltage: 229.4, frequency: 49.99, temperature_c: 61.3, power_factor: 0.94, status: 'maintenance' },
]
const riskText = (risk: string) => risk.charAt(0).toUpperCase() + risk.slice(1)
const percentage = (n: number) => `${Math.round(n * 100)}%`
const chartTime = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

function localPrediction(zone: Zone): Prediction {
  const pressure = Math.max(0, zone.load_pct - 68) / 32 + Math.abs(zone.voltage - 230) / 8 +
    Math.abs(zone.frequency - 50) / 0.13 + Math.max(0, zone.temperature_c - 55) / 55 +
    Math.max(0, 0.99 - zone.power_factor) / 0.2
  const probability = Math.min(0.98, Math.max(0.05, 1 / (1 + Math.exp(-(-2.2 + pressure)))))
  const features = [
    { feature: 'Load utilization', contribution_pct: Math.max(0, zone.load_pct - 65) },
    { feature: 'Voltage deviation', contribution_pct: Math.abs(zone.voltage - 230) * 5 },
    { feature: 'Frequency deviation', contribution_pct: Math.abs(zone.frequency - 50) * 160 },
    { feature: 'Transformer temperature', contribution_pct: Math.max(0, zone.temperature_c - 48) },
    { feature: 'Power factor', contribution_pct: Math.max(0, 0.99 - zone.power_factor) * 250 },
  ]
  const total = features.reduce((sum, item) => sum + item.contribution_pct, 0) || 1
  return {
    zone_id: zone.id, overload_probability: probability,
    risk_level: probability >= 0.82 ? 'critical' : probability >= 0.64 ? 'high' : probability >= 0.38 ? 'elevated' : 'low',
    explanations: features.sort((a, b) => b.contribution_pct - a.contribution_pct)
      .map(item => ({ ...item, key: item.feature, contribution_pct: Math.round(item.contribution_pct / total * 1000) / 10, direction: 'increases risk' })),
  }
}

function localRecommendation(zone: Zone, prediction: Prediction): Recommendation {
  const high = prediction.risk_level === 'high' || prediction.risk_level === 'critical'
  const avoided = Math.max(2, (zone.load_pct - 70) * 0.35)
  return {
    zone_id: zone.id,
    priority: prediction.risk_level,
    action: high ? 'Redispatch 12 MW to North Hub and defer flexible industrial demand.' : 'Hold reserve generation ready and rebalance 4 MW from West Storage.',
    alternative_action: 'Switch in standby voltage support and request a 5% voluntary demand response.',
    rationale: `${zone.name} is at ${zone.load_pct.toFixed(1)}% load with ${percentage(prediction.overload_probability)} modeled overload probability. Check switching constraints and local procedures before acting.`,
    scenarios: [
      { id: 'hold', label: 'Do nothing', stabilization_minutes: null, avoided_overload_mw: 0, projected_peak_load_pct: Math.min(115, zone.load_pct + 9), risk: 'Rising' },
      { id: 'recommended', label: 'Recommended action', stabilization_minutes: high ? 8 : 14, avoided_overload_mw: avoided, projected_peak_load_pct: Math.max(50, zone.load_pct - 13), risk: 'Contained' },
      { id: 'alternative', label: 'Alternative action', stabilization_minutes: high ? 14 : 20, avoided_overload_mw: avoided * 0.72, projected_peak_load_pct: Math.max(50, zone.load_pct - 8), risk: 'Managed' },
    ],
  }
}

function buildDemoHistory(zone: Zone): HistoryData {
  return {
    anomaly_count: 2,
    points: Array.from({ length: 48 }, (_, index) => {
      const base = zone.load_pct + Math.sin(index / 5.2) * 6 + Math.sin(index / 2.7) * 2 + Math.sin(index * 2.11) * 1.5
      return {
        timestamp: new Date(Date.now() - (47 - index) * 15 * 60_000).toISOString(),
        load_pct: Number((base + ([14, 33].includes(index) ? 8 : 0)).toFixed(1)),
        frequency: Number((50 - Math.max(0, base - 78) * 0.002 + Math.sin(index) * 0.012).toFixed(3)),
        anomaly: [14, 33].includes(index),
      }
    }),
  }
}

function App() {
  const [zones, setZones] = useState<Zone[]>(seedZones)
  const [selectedId, setSelectedId] = useState('east')
  const [prediction, setPrediction] = useState<Prediction | null>(null)
  const [recommendation, setRecommendation] = useState<Recommendation | null>(null)
  const [history, setHistory] = useState<HistoryData | null>(null)
  const [live, setLive] = useState(false)
  const [demoMode, setDemoMode] = useState(false)
  const [loading, setLoading] = useState(false)
  const [log, setLog] = useState<string[]>(['Operator review acknowledged · East Industrial', 'Reserve margin monitored · North Hub', 'Shift handover completed · 09:42'])
  const [mobileMenu, setMobileMenu] = useState(false)
  const [toast, setToast] = useState('')

  const zone = zones.find(item => item.id === selectedId) ?? zones[0]
  const zoneRef = useRef(zone)
  zoneRef.current = zone
  const safePrediction = demoMode ? localPrediction(zone) : prediction?.zone_id === selectedId ? prediction : localPrediction(zone)
  const safeRecommendation = demoMode ? localRecommendation(zone, safePrediction) :
    recommendation?.zone_id === selectedId && recommendation.priority === safePrediction.risk_level
      ? recommendation : localRecommendation(zone, safePrediction)
  const risk = safePrediction.risk_level
  const activeCount = zones.filter(item => item.status === 'online').length
  const averageLoad = zones.reduce((sum, item) => sum + item.load_pct, 0) / zones.length

  const refreshZoneData = useCallback(async (currentZone: Zone, allowDemo = true) => {
    if (!API) {
      const demoPrediction = localPrediction(currentZone)
      setPrediction(demoPrediction)
      setRecommendation(localRecommendation(currentZone, demoPrediction))
      setHistory(buildDemoHistory(currentZone))
      setDemoMode(true)
      return
    }
    try {
      const [predictionResponse, recommendationResponse, historyResponse] = await Promise.all([
        fetch(`${API}/api/prediction/${currentZone.id}`),
        fetch(`${API}/api/recommendation/${currentZone.id}`),
        fetch(`${API}/api/history/${currentZone.id}?hours=12`),
      ])
      if (![predictionResponse, recommendationResponse, historyResponse].every(response => response.ok)) throw new Error('API unavailable')
      const [predictionData, recommendationData, historyData] = await Promise.all([
        predictionResponse.json(), recommendationResponse.json(), historyResponse.json(),
      ])
      setPrediction(predictionData)
      setRecommendation(recommendationData)
      setHistory(historyData)
      setDemoMode(false)
    } catch {
      if (allowDemo) {
        const demoPrediction = localPrediction(currentZone)
        setPrediction(demoPrediction)
        setRecommendation(localRecommendation(currentZone, demoPrediction))
        setHistory(buildDemoHistory(currentZone))
        setDemoMode(true)
      }
    }
  }, [])

  useEffect(() => {
    let active = true
    if (!API) {
      setDemoMode(true)
      return () => { active = false }
    }
    fetch(`${API}/api/telemetry`)
      .then(response => { if (!response.ok) throw new Error(); return response.json() })
      .then(data => { if (active && Array.isArray(data.zones)) setZones(data.zones) })
      .catch(() => { if (active) setDemoMode(true) })
    let socket: WebSocket | null = null
    try {
      socket = new WebSocket(WS)
      socket.onopen = () => { if (active) setLive(true) }
      socket.onmessage = event => {
        if (!active) return
        try {
          const message = JSON.parse(event.data)
          if (message.type === 'telemetry' && Array.isArray(message.zones)) setZones(message.zones)
        } catch { /* ignore malformed demo frames */ }
      }
      socket.onclose = () => { if (active) setLive(false) }
      socket.onerror = () => { if (active) { setLive(false); setDemoMode(true) } }
    } catch { setDemoMode(true) }
    return () => { active = false; socket?.close() }
  }, [])

  useEffect(() => {
    void refreshZoneData(zoneRef.current)
    const timer = window.setInterval(() => void refreshZoneData(zoneRef.current), 10_000)
    return () => window.clearInterval(timer)
  }, [selectedId, refreshZoneData])

  useEffect(() => {
    if (!demoMode) return
    const timer = window.setInterval(() => {
      setZones(previous => previous.map(item => ({
        ...item,
        load_pct: Number(Math.max(35, Math.min(110, item.load_pct + (Math.random() - 0.49) * 0.65)).toFixed(1)),
        voltage: Number((item.voltage + (Math.random() - 0.5) * 0.12).toFixed(1)),
        frequency: Number((item.frequency + (Math.random() - 0.5) * 0.005).toFixed(3)),
        temperature_c: Number((item.temperature_c + (Math.random() - 0.5) * 0.1).toFixed(1)),
      })))
    }, 2200)
    return () => window.clearInterval(timer)
  }, [demoMode])

  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast(''), 3500)
    return () => window.clearTimeout(timer)
  }, [toast])

  const chartData = useMemo(() => history?.points.map((point, index) => ({
    ...point, time: chartTime(point.timestamp), index,
  })) ?? [], [history])
  const overloadCount = zones.filter(item => localPrediction(item).overload_probability >= 0.64).length

  async function injectOverload() {
    setLoading(true)
    try {
      const response = await fetch(`${API}/api/simulate/overload`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ zone_id: selectedId }),
      })
      if (!response.ok) throw new Error()
      const data = await response.json()
      setZones(current => current.map(item => item.id === selectedId ? data.zone : item))
      setPrediction(data.prediction)
      setRecommendation(null)
      void refreshZoneData(data.zone)
      setToast(`Synthetic overload injected · ${zone.name}`)
    } catch {
      setZones(current => current.map(item => item.id === selectedId ? {
        ...item, load_pct: Math.min(110, Number((item.load_pct + 14).toFixed(1))),
        voltage: Number((item.voltage - 2.4).toFixed(1)), frequency: Number((item.frequency - 0.035).toFixed(3)),
        temperature_c: Number((item.temperature_c + 4.5).toFixed(1)),
      } : item))
      setDemoMode(true)
      setToast(`Synthetic overload injected · ${zone.name}`)
    } finally { setLoading(false) }
  }

  async function decide(decision: 'accepted' | 'rejected') {
    const event = `${decision === 'accepted' ? 'Recommendation accepted' : 'Recommendation rejected'} · ${zone.name} · ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
    setLog(previous => [event, ...previous].slice(0, 6))
    setToast(decision === 'accepted' ? 'Decision recorded · verify field conditions before action' : 'Recommendation declined · decision recorded')
    if (API) try {
      await fetch(`${API}/api/feedback`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ zone_id: selectedId, recommendation: safeRecommendation.action, decision }),
      })
    } catch { /* local operator log remains available offline */ }
  }

  function exportTelemetry() {
    const escapeCell = (value: string | number) => `"${String(value).replace(/"/g, '""')}"`
    const timestamp = new Date().toISOString()
    const rows = [
      ['timestamp_utc', 'zone', 'substation', 'load_pct', 'voltage_v', 'frequency_hz', 'temperature_c', 'power_factor', 'status', 'overload_probability'],
      ...zones.map(item => [
        timestamp, item.name, item.substation, item.load_pct, item.voltage, item.frequency,
        item.temperature_c, item.power_factor, item.status, localPrediction(item).overload_probability,
      ]),
    ]
    const csv = rows.map(row => row.map(escapeCell).join(',')).join('\r\n')
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `gridguard-telemetry-${new Date().toISOString().slice(0, 10)}.csv`
    link.click()
    URL.revokeObjectURL(url)
    setToast('Current zone telemetry exported as CSV')
  }

  return (
    <div className="app-shell">
      <aside className={`sidebar ${mobileMenu ? 'sidebar-open' : ''}`}>
        <div className="brand">
          <div className="brand-mark"><Shield size={20} strokeWidth={2.2} /><span /></div>
          <div><strong>GRIDGUARD</strong><small>OPERATIONS INTELLIGENCE</small></div>
          <button className="icon-btn close-mobile" onClick={() => setMobileMenu(false)} aria-label="Close menu"><X size={18} /></button>
        </div>
        <div className="workspace-label">WORKSPACE</div>
        <nav className="nav-links">
          <a className="nav-active"><Grid2X2 size={17} /> Overview <span className="nav-pip" /></a>
          <a href="#digital-twin"><Network size={17} /> Digital twin</a>
          <a href="#ai-copilot"><Sparkles size={17} /> AI Copilot</a>
          <a href="#bd-predictor"><History size={17} /> BD predictor</a>
        </nav>
        <div className="side-divider" />
        <div className="workspace-label zone-heading"><span>GRID ZONES</span><button aria-label="Add zone"><span className="plus">+</span></button></div>
        <div className="zone-nav">
          {zones.map(item => <button key={item.id} className={`zone-nav-item ${item.id === selectedId ? 'zone-nav-active' : ''}`} onClick={() => { setSelectedId(item.id); setMobileMenu(false) }}>
            <span className={`zone-dot ${item.status === 'maintenance' ? 'dot-muted' : ''}`} />
            <span>{item.name}</span><span className="zone-value">{item.load_pct.toFixed(0)}%</span>
          </button>)}
        </div>
        <div className="sidebar-bottom">
          <div className="operator-card">
            <div className="operator-avatar">AM</div>
            <div><strong>Alex Morgan</strong><small>Shift operator</small></div>
            <ChevronDown size={15} className="muted-icon" />
          </div>
          <div className="sidebar-foot"><span>GRIDGUARD <b>v0.1.0</b></span><CircleHelp size={15} /></div>
        </div>
      </aside>

      <main className="main-content">
        <header className="topbar">
          <button className="icon-btn menu-toggle" aria-label="Open menu" onClick={() => setMobileMenu(true)}><Menu size={20} /></button>
          <div className="breadcrumbs"><span>Operations</span><ChevronRight size={14} /><strong>Overview</strong></div>
          <div className="topbar-right">
            <div className={`connection ${live ? 'connected' : 'demo-connection'}`}><span className="pulse-dot" />{live ? 'LIVE TELEMETRY' : 'DEMO MODE'}</div>
            <div className="topbar-time"><span className="time-dot" />UTC−07:00 <span className="time-divider">·</span> {new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</div>
            <button className="icon-btn notification-btn" aria-label="Notifications"><Bell size={18} /><i /></button>
          </div>
        </header>

        <div className="page-wrap">
          <section className="page-title-row">
            <div><div className="eyebrow"><span className="eyebrow-line" /> POWER SYSTEMS / LIVE MONITORING</div>
              <h1>Grid overview <span className="title-period">.</span></h1>
              <p className="subtitle">Real-time visibility. Predictive intelligence. Confident decisions.</p></div>
            <div className="page-actions">
              <span className="last-updated"><RefreshCw size={13} /> Updated just now</span>
              <button className="button button-outline" onClick={() => void refreshZoneData(zone)}><RefreshCw size={15} /> Refresh</button>
              <button className="button button-outline export-button" onClick={exportTelemetry}><Download size={15} /><span>Export CSV</span></button>
              <button className="button button-primary" onClick={() => void injectOverload()} disabled={loading}><Zap size={15} /> {loading ? 'Injecting…' : 'Inject overload'}</button>
            </div>
          </section>

          {(demoMode || !live) && <div className="demo-banner"><Radio size={15} /><span><b>SIMULATION</b> {live ? 'Synthetic seed telemetry is active.' : 'Backend unavailable — showing a self-running demo feed.'}</span><span className="banner-right">No live grid connection</span></div>}

          <section className="summary-grid">
            <article className="summary-card">
              <div className="card-topline"><span className="summary-label">SYSTEM LOAD</span><div className="summary-icon load-icon"><Activity size={17} /></div></div>
              <div className="summary-value">{averageLoad.toFixed(1)}<small>%</small></div>
              <div className="summary-foot"><span className="trend-positive"><ArrowDownRight size={14} /> 2.4%</span><span>vs. last 15 min</span><div className="mini-spark"><span /><span /><span /><span /><span /><span /><span /></div></div>
            </article>
            <article className="summary-card">
              <div className="card-topline"><span className="summary-label">ACTIVE SUBSTATIONS</span><div className="summary-icon sub-icon"><Network size={17} /></div></div>
              <div className="summary-value">{activeCount}<small className="value-denom"> / {zones.length}</small></div>
              <div className="summary-foot"><span className="dot-text"><i className="status-dot" /> {zones.length - activeCount} in scheduled maintenance</span></div>
            </article>
            <article className="summary-card">
              <div className="card-topline"><span className="summary-label">ZONES AT RISK</span><div className="summary-icon risk-icon"><ShieldAlert size={17} /></div></div>
              <div className="summary-value">{overloadCount}<small className="value-denom"> / {zones.length}</small></div>
              <div className="summary-foot"><span className={overloadCount ? 'risk-foot' : 'trend-positive'}><span className="tiny-alert">{overloadCount ? '!' : '✓'}</span> {overloadCount ? 'Requires attention' : 'All within limits'}</span></div>
            </article>
            <article className="summary-card">
              <div className="card-topline"><span className="summary-label">GRID FREQUENCY</span><div className="summary-icon freq-icon"><Gauge size={17} /></div></div>
              <div className="summary-value">{zone.frequency.toFixed(2)}<small> Hz</small></div>
              <div className="summary-foot"><span className="frequency-range"><span /> Nominal range 49.95 – 50.05 Hz</span></div>
            </article>
          </section>

          <section className="primary-grid">
            <article className="panel trend-panel">
              <div className="panel-header">
                <div><div className="section-kicker">LOAD PROFILE</div><h2>Demand over time</h2></div>
                <div className="chart-controls"><span className="chart-legend"><i /> Load</span><button className="select-button">Last 12 hours <ChevronDown size={14} /></button></div>
              </div>
              <div className="chart-metric">{zone.load_pct.toFixed(1)}<span>%</span> <small><ArrowUpRight size={13} /> Peak {Math.max(...(chartData.map(point => point.load_pct)), zone.load_pct).toFixed(0)}%</small></div>
              <div className="load-chart">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={chartData} margin={{ top: 8, right: 7, bottom: 0, left: -20 }}>
                    <defs><linearGradient id="loadGradient" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#49d6aa" stopOpacity={0.22} /><stop offset="95%" stopColor="#49d6aa" stopOpacity={0} /></linearGradient></defs>
                    <CartesianGrid stroke="#202a34" strokeDasharray="3 5" vertical={false} />
                    <XAxis dataKey="time" tick={{ fill: '#778491', fontSize: 10 }} tickLine={false} axisLine={false} interval={7} />
                    <YAxis domain={[35, 110]} tick={{ fill: '#778491', fontSize: 10 }} tickLine={false} axisLine={false} ticks={[40, 60, 80, 100]} />
                    <Tooltip contentStyle={{ background: '#111921', border: '1px solid #293540', borderRadius: 8, color: '#e8eff4', fontSize: 12 }} formatter={(value: number) => [`${value.toFixed(1)}%`, 'Load']} />
                    <Area type="monotone" dataKey="load_pct" stroke="#55d6aa" strokeWidth={2} fill="url(#loadGradient)" dot={false} activeDot={{ r: 4, fill: '#68e2b4', stroke: '#111921', strokeWidth: 2 }} />
                    <Line type="monotone" dataKey={() => 90} stroke="#c28c43" strokeDasharray="5 6" strokeWidth={1} dot={false} />
                    {chartData.filter(point => point.anomaly).map(point => <ReferenceDot key={point.timestamp} x={point.time} y={point.load_pct} r={3} fill="#e9b760" stroke="#111921" strokeWidth={1} />)}
                  </AreaChart>
                </ResponsiveContainer>
              </div>
              <div className="chart-footnote"><span><i className="threshold-line" /> 90% operating threshold</span><span><i className="anomaly-mark" /> {history?.anomaly_count ?? 2} detected anomalies</span></div>
            </article>

            <article className="panel zone-panel">
              <div className="panel-header"><div><div className="section-kicker">NETWORK STATUS</div><h2>Grid zones</h2></div><button className="more-button">View topology <ArrowRight size={14} /></button></div>
              <div className="zone-table">
                <div className="zone-table-head"><span>ZONE / SUBSTATION</span><span>LOAD</span><span>STATUS</span></div>
                {zones.map(item => {
                  const zoneRisk = localPrediction(item).risk_level
                  return <button className={`zone-row ${item.id === selectedId ? 'zone-row-selected' : ''}`} key={item.id} onClick={() => setSelectedId(item.id)}>
                    <div className="zone-name-cell"><div className={`station-icon ${item.id === selectedId ? 'station-selected' : ''}`}><Zap size={15} /></div><div><strong>{item.name}</strong><small>{item.substation}</small></div></div>
                    <div className="zone-load-cell"><span>{item.load_pct.toFixed(1)}%</span><div className="load-track"><i style={{ width: `${Math.min(100, item.load_pct)}%` }} className={item.load_pct > 80 ? 'load-high' : ''} /></div></div>
                    <span className={`status-pill ${item.status === 'maintenance' ? 'status-maintenance' : zoneRisk === 'critical' || zoneRisk === 'high' ? 'status-warning' : 'status-normal'}`}><i />{item.status === 'maintenance' ? 'Service' : zoneRisk === 'critical' ? 'Critical' : zoneRisk === 'high' ? 'At risk' : 'Normal'}</span>
                  </button>
                })}
              </div>
              <div className="zone-panel-foot"><span><i className="legend-green" /> Normal</span><span><i className="legend-amber" /> Elevated</span><span><i className="legend-red" /> Critical</span></div>
            </article>
          </section>

          <section className="insight-grid">
            <article className={`panel risk-panel risk-${risk}`}>
              <div className="panel-header risk-header"><div><div className="section-kicker">AI-ASSISTED FORECAST <span className="forecast-live"><i /> MODEL OUTPUT</span></div><h2>Overload risk</h2></div><div className={`risk-badge risk-badge-${risk}`}><span />{riskText(risk)} risk</div></div>
              <div className="risk-content">
                <div className="risk-score-wrap"><div className={`risk-ring ring-${risk}`}><div className="ring-inner"><strong>{percentage(safePrediction.overload_probability)}</strong><small>PROBABILITY</small></div></div><span className="forecast-window"><Clock3 size={12} /> NEXT 60 MIN</span></div>
                <div className="risk-description"><div className={`risk-message-icon message-${risk}`}>{risk === 'low' ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}</div><div><strong>{risk === 'critical' ? 'Immediate operator review advised' : risk === 'high' ? 'Potential overload developing' : risk === 'elevated' ? 'Watch conditions closely' : 'Operating within expected range'}</strong><p>{safeRecommendation.rationale}</p></div></div>
              </div>
              <div className="risk-footnote"><Shield size={13} /> Decision support only · Operator approval required</div>
            </article>

            <article className="panel explain-panel">
              <div className="panel-header"><div><div className="section-kicker">MODEL INTERPRETABILITY</div><h2>What’s driving risk?</h2></div><span className="explain-tag"><Sparkles size={12} /> Explainable AI</span></div>
              <p className="explain-subtitle">Relative contribution to the current risk score</p>
              <div className="explanation-list">
                {safePrediction.explanations.slice(0, 5).map((item, index) => <div className="explanation-item" key={item.key}>
                  <div className="explanation-label"><span>{item.feature}</span><strong>{item.contribution_pct.toFixed(0)}%</strong></div>
                  <div className="explanation-track"><i style={{ width: `${item.contribution_pct}%` }} className={`contribution-${index}`} /></div>
                </div>)}
              </div>
              <div className="explain-note"><Lightbulb size={14} /> Larger bars indicate stronger modeled risk drivers.</div>
            </article>
          </section>

          <section className="bottom-grid">
            <article className="panel recommendation-panel">
              <div className="panel-header"><div><div className="section-kicker">OPERATOR DECISION SUPPORT</div><h2>Recommended action</h2></div><span className="priority-label"><span /> PRIORITY: {riskText(risk).toUpperCase()}</span></div>
              <div className="recommendation-body">
                <div className="recommendation-icon"><Zap size={18} /></div>
                <div className="recommendation-copy"><strong>{safeRecommendation.action}</strong><p>{safeRecommendation.rationale}</p></div>
              </div>
              <div className="recommendation-meta"><span><MapPin size={13} /> Applies to <b>{zone.name}</b></span><span><Clock3 size={13} /> Est. stabilization <b>{safeRecommendation.scenarios[1]?.stabilization_minutes ?? 8} min</b></span><span className="confidence"><Activity size={13} /> Forecast confidence <b>High</b></span></div>
              <div className="operator-actions"><span>OPERATOR RESPONSE</span><div><button className="button button-reject" onClick={() => void decide('rejected')}><XCircle size={15} /> Reject</button><button className="button button-accept" onClick={() => void decide('accepted')}><CheckCircle2 size={15} /> Accept recommendation</button></div></div>
            </article>

            <article className="panel scenarios-panel">
              <div className="panel-header"><div><div className="section-kicker">PROJECTED OUTCOMES</div><h2>Scenario comparison</h2></div><button className="help-button" title="Simulated projections, not a dispatch command"><CircleHelp size={16} /></button></div>
              <div className="scenario-list">
                {safeRecommendation.scenarios.map((scenario, index) => <div className={`scenario-row scenario-${scenario.id}`} key={scenario.id}>
                  <div className="scenario-index">{index + 1}</div><div className="scenario-copy"><strong>{scenario.label}</strong><small>{scenario.id === 'hold' ? 'Current trajectory' : scenario.id === 'recommended' ? 'Suggested response' : 'Lower-impact option'}</small></div>
                  <div className="scenario-metrics"><span>{scenario.stabilization_minutes == null ? '—' : `${scenario.stabilization_minutes}m`}<small>STABILIZE</small></span><span>{scenario.avoided_overload_mw.toFixed(1)}<small>MW AVOIDED</small></span></div>
                  <span className={`scenario-risk scenario-risk-${scenario.id}`}><i />{scenario.risk}</span>
                </div>)}
              </div>
              <div className="scenario-caption"><span><ArrowDownRight size={13} /> Impact estimated against do-nothing trajectory</span></div>
            </article>
          </section>

          <FeatureSuite api={API} zones={zones} selectedId={selectedId} onSelect={setSelectedId} />

          <section className="footer-grid">
            <article className="panel metric-panel"><div className="panel-header"><div><div className="section-kicker">ASSET HEALTH</div><h2>Substation metrics <span className="selected-label">{zone.substation}</span></h2></div></div>
              <div className="asset-metrics">
                <div><span><Zap size={14} /> Voltage</span><strong className={Math.abs(zone.voltage - 230) > 5 ? 'metric-warning' : ''}>{zone.voltage.toFixed(1)} <small>V</small></strong><em>Nominal 230 V</em></div>
                <div><span><Gauge size={14} /> Frequency</span><strong>{zone.frequency.toFixed(2)} <small>Hz</small></strong><em>Nominal 50.00 Hz</em></div>
                <div><span><Thermometer size={14} /> Transformer temp.</span><strong className={zone.temperature_c > 75 ? 'metric-warning' : ''}>{zone.temperature_c.toFixed(1)} <small>°C</small></strong><em>Alert threshold 85°C</em></div>
                <div><span><Activity size={14} /> Power factor</span><strong>{zone.power_factor.toFixed(2)}</strong><em>Target &gt; 0.95</em></div>
              </div>
              <div className="asset-foot"><span className="asset-online"><i /> {zone.status === 'online' ? 'SUBSTATION ONLINE' : 'SCHEDULED MAINTENANCE'}</span><span>Last inspection <b>Today, 08:15</b></span></div>
            </article>
            <article className="panel activity-panel"><div className="panel-header"><div><div className="section-kicker">AUDIT TRAIL</div><h2>Operator action log</h2></div><button className="more-button">Full history <ArrowRight size={14} /></button></div>
              <div className="activity-list">{log.slice(0, 4).map((entry, index) => <div className="activity-item" key={`${entry}-${index}`}><div className={`activity-icon activity-${index}`}><Check size={13} /></div><span>{entry}</span><small>{index === 0 ? 'Now' : `${index * 8}m ago`}</small></div>)}</div>
              <div className="activity-note"><Shield size={13} /> All operator decisions are recorded locally in this demo.</div>
            </article>
          </section>
          <footer className="page-footer"><span>GRIDGUARD <b>OPERATIONS INTELLIGENCE</b></span><span>SYNTHETIC DEMO DATA <i /> NOT FOR LIVE GRID CONTROL</span></footer>
        </div>
      </main>
      {mobileMenu && <button className="sidebar-scrim" onClick={() => setMobileMenu(false)} aria-label="Close menu" />}
      {toast && <div className="toast"><CheckCircle2 size={17} />{toast}<button onClick={() => setToast('')} aria-label="Dismiss"><X size={15} /></button></div>}
    </div>
  )
}

export default App
