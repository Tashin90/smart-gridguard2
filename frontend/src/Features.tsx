import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Bot, CloudSun, Leaf, Map as MapIcon, Play, Send, ShieldCheck, SlidersHorizontal, Sun, Wrench,
} from 'lucide-react'

export type FeatureZone = {
  id: string; name: string; substation: string; load_pct: number; voltage: number
  frequency: number; temperature_c: number; power_factor: number; status: string
}

type TwinZone = FeatureZone & {
  x: number; y: number; capacity_mw: number; current_mw: number
  solar_capacity_mw: number; solar_mw: number; overload_probability: number
  risk_level: string; fault: boolean
}
type TwinLink = { id: string; from: string; to: string; capacity_mw: number; flow_mw: number; utilization_pct: number; status: string }
type TwinData = { zones: TwinZone[]; links: TwinLink[]; total_load_mw: number; total_solar_mw: number }

const ZONE_META: Record<string, { capacity_mw: number; solar_capacity_mw: number; x: number; y: number }> = {
  north: { capacity_mw: 420, solar_capacity_mw: 60, x: 50, y: 14 },
  east: { capacity_mw: 520, solar_capacity_mw: 45, x: 86, y: 46 },
  south: { capacity_mw: 380, solar_capacity_mw: 80, x: 50, y: 86 },
  west: { capacity_mw: 340, solar_capacity_mw: 110, x: 14, y: 46 },
}
const LINK_DEFS = [
  { id: 'north-east', from: 'north', to: 'east', capacity_mw: 260 },
  { id: 'east-south', from: 'east', to: 'south', capacity_mw: 220 },
  { id: 'south-west', from: 'south', to: 'west', capacity_mw: 200 },
  { id: 'west-north', from: 'west', to: 'north', capacity_mw: 240 },
  { id: 'north-south', from: 'north', to: 'south', capacity_mw: 300 },
]
const riskColor = (risk: string) =>
  risk === 'critical' ? '#e5605a' : risk === 'high' ? '#e08a4c' : risk === 'elevated' ? '#e9b760' : '#55d6aa'
const localRisk = (zone: FeatureZone) => {
  const pressure = Math.max(0, zone.load_pct - 68) / 32 + Math.abs(zone.voltage - 230) / 8 +
    Math.abs(zone.frequency - 50) / 0.13 + Math.max(0, zone.temperature_c - 55) / 55
  const probability = Math.min(0.98, Math.max(0.05, 1 / (1 + Math.exp(-(-2.2 + pressure)))))
  return {
    probability,
    level: probability >= 0.82 ? 'critical' : probability >= 0.64 ? 'high' : probability >= 0.38 ? 'elevated' : 'low',
  }
}
const solarNow = (zoneId: string) => {
  const hour = new Date().getHours()
  const daylight = hour >= 6 && hour <= 18 ? Math.max(0, Math.sin(Math.PI * (hour - 6) / 12)) : 0
  return Math.round((ZONE_META[zoneId]?.solar_capacity_mw ?? 0) * daylight * 0.82 * 10) / 10
}

function buildLocalTwin(zones: FeatureZone[]): TwinData {
  const twinZones = zones.map(zone => {
    const meta = ZONE_META[zone.id]
    const risk = localRisk(zone)
    return {
      ...zone, ...meta,
      current_mw: Math.round(meta.capacity_mw * zone.load_pct) / 100,
      solar_mw: solarNow(zone.id),
      overload_probability: risk.probability, risk_level: risk.level,
      fault: zone.status !== 'online',
    }
  })
  const loads = Object.fromEntries(twinZones.map(zone => [zone.id, zone.current_mw]))
  return {
    zones: twinZones,
    links: LINK_DEFS.map(link => {
      const flow = Math.round((Math.abs(loads[link.from] - loads[link.to]) * 0.55 + 40) * 10) / 10
      const utilization = Math.min(130, Math.round(flow / link.capacity_mw * 1000) / 10)
      return { ...link, flow_mw: flow, utilization_pct: utilization, status: utilization >= 85 ? 'congested' : 'normal' }
    }),
    total_load_mw: Math.round(twinZones.reduce((sum, zone) => sum + zone.current_mw, 0) * 10) / 10,
    total_solar_mw: Math.round(twinZones.reduce((sum, zone) => sum + zone.solar_mw, 0) * 10) / 10,
  }
}

/* ---------------- Digital Twin + Self-Healing ---------------- */

type HealingStep = { step: number; phase: string; offset_seconds: number; detail: string }
type HealingResult = {
  fault_zone_id: string; fault_zone_name: string; fault_links: string[]
  fault_load_mw: number; restored_mw: number; unserved_mw: number; restored_pct: number
  reroutes: { from: string; to: string; mw: number }[]
  steps: HealingStep[]
  before: Record<string, { name: string; load_pct: number; mw: number }>
  after: Record<string, { name: string; load_pct: number; mw: number; status: string }>
}

function localHealing(zones: FeatureZone[], faultId: string): HealingResult {
  const fault = zones.find(zone => zone.id === faultId) ?? zones[0]
  const faultMw = ZONE_META[fault.id].capacity_mw * fault.load_pct / 100
  const neighbours = LINK_DEFS.filter(link => link.from === fault.id || link.to === fault.id)
    .map(link => zones.find(zone => zone.id === (link.from === fault.id ? link.to : link.from))!)
  const headrooms = Object.fromEntries(neighbours.map(zone => [
    zone.id, Math.max(0, ZONE_META[zone.id].capacity_mw * 0.92 - ZONE_META[zone.id].capacity_mw * zone.load_pct / 100),
  ]))
  const totalHeadroom = Object.values(headrooms).reduce((sum, value) => sum + value, 0) || 1
  const restored = Math.min(faultMw * 0.85, totalHeadroom)
  const before: HealingResult['before'] = {}
  const after: HealingResult['after'] = {}
  const reroutes: HealingResult['reroutes'] = []
  zones.forEach(zone => {
    const mw = ZONE_META[zone.id].capacity_mw * zone.load_pct / 100
    before[zone.id] = { name: zone.name, load_pct: zone.load_pct, mw: Math.round(mw * 10) / 10 }
    if (zone.id === fault.id) {
      after[zone.id] = { name: zone.name, load_pct: 0, mw: 0, status: 'isolated' }
      return
    }
    const received = headrooms[zone.id] ? restored * headrooms[zone.id] / totalHeadroom : 0
    if (received > 0) reroutes.push({ from: fault.id, to: zone.id, mw: Math.round(received * 10) / 10 })
    after[zone.id] = {
      name: zone.name,
      load_pct: Math.round((mw + received) / ZONE_META[zone.id].capacity_mw * 1000) / 10,
      mw: Math.round((mw + received) * 10) / 10,
      status: received > 0 ? 'supporting' : zone.status,
    }
  })
  const faultLinks = LINK_DEFS.filter(link => link.from === fault.id || link.to === fault.id).map(link => link.id)
  return {
    fault_zone_id: fault.id, fault_zone_name: fault.name, fault_links: faultLinks,
    fault_load_mw: Math.round(faultMw * 10) / 10,
    restored_mw: Math.round(restored * 10) / 10,
    unserved_mw: Math.round((faultMw - restored) * 10) / 10,
    restored_pct: Math.round(restored / faultMw * 1000) / 10,
    reroutes, before, after,
    steps: [
      { step: 1, phase: 'detect', offset_seconds: 0, detail: `Protection relay trips at ${fault.name} (${fault.substation}); fault current detected.` },
      { step: 2, phase: 'isolate', offset_seconds: 2, detail: `Breakers open on links ${faultLinks.join(', ')}; ${fault.name} isolated.` },
      { step: 3, phase: 'reroute', offset_seconds: 6, detail: 'Automatic transfer scheme reroutes load to neighbouring zones by headroom.' },
      { step: 4, phase: 'stabilize', offset_seconds: 14, detail: 'Frequency and voltage settle within nominal band.' },
      { step: 5, phase: 'restore', offset_seconds: 45, detail: `${restored.toFixed(1)} MW restored via reroute; ${(faultMw - restored).toFixed(1)} MW unserved pending repair.` },
    ],
  }
}

function DigitalTwinPanel({ api, zones, selectedId, onSelect }: {
  api: string; zones: FeatureZone[]; selectedId: string; onSelect: (id: string) => void
}) {
  const [twin, setTwin] = useState<TwinData>(() => buildLocalTwin(zones))
  const [healing, setHealing] = useState<HealingResult | null>(null)
  const [activeStep, setActiveStep] = useState(0)
  const [running, setRunning] = useState(false)
  const timers = useRef<number[]>([])

  useEffect(() => { setTwin(buildLocalTwin(zones)) }, [zones])
  useEffect(() => {
    if (!api) return
    let active = true
    const load = () => fetch(`${api}/api/digital-twin`).then(response => response.ok ? response.json() : null)
      .then(data => { if (active && data?.zones) setTwin(data) }).catch(() => undefined)
    void load()
    const timer = window.setInterval(load, 10_000)
    return () => { active = false; window.clearInterval(timer) }
  }, [api])
  useEffect(() => () => timers.current.forEach(timer => window.clearTimeout(timer)), [])

  const selected = twin.zones.find(zone => zone.id === selectedId) ?? twin.zones[0]
  const faultActive = healing !== null && activeStep >= 1 && activeStep < 5
  const rerouteActive = healing !== null && activeStep >= 3

  async function runHealing() {
    timers.current.forEach(timer => window.clearTimeout(timer))
    timers.current = []
    setRunning(true)
    setActiveStep(0)
    let result: HealingResult
    try {
      const response = await fetch(`${api}/api/self-healing/simulate`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ zone_id: selectedId }),
      })
      if (!response.ok) throw new Error()
      result = await response.json()
    } catch {
      result = localHealing(zones, selectedId)
    }
    setHealing(result)
    result.steps.forEach((_step, index) => {
      timers.current.push(window.setTimeout(() => {
        setActiveStep(index + 1)
        if (index === result.steps.length - 1) setRunning(false)
      }, 700 * (index + 1)))
    })
  }

  const byId = Object.fromEntries(twin.zones.map(zone => [zone.id, zone]))
  return (
    <article className="panel feature-panel twin-panel" id="digital-twin">
      <div className="panel-header">
        <div><div className="section-kicker"><MapIcon size={12} /> DIGITAL TWIN</div><h2>Live grid map</h2></div>
        <span className="feature-tag">{twin.total_load_mw.toFixed(0)} MW · <Sun size={12} /> {twin.total_solar_mw.toFixed(0)} MW solar</span>
      </div>
      <div className="twin-wrap">
        <svg viewBox="0 0 100 100" className="twin-svg" role="img" aria-label="Digital twin map of grid zones">
          {twin.links.map(link => {
            const a = byId[link.from]; const b = byId[link.to]
            if (!a || !b) return null
            const isFault = faultActive && healing?.fault_links.includes(link.id)
            const isReroute = rerouteActive && healing?.reroutes.some(route =>
              (route.from === link.from && route.to === link.to) || (route.from === link.to && route.to === link.from))
            return (
              <g key={link.id}>
                <line x1={a.x} y1={a.y} x2={b.x} y2={b.y}
                  className={`twin-link ${isFault ? 'twin-link-fault' : ''} ${isReroute ? 'twin-link-reroute' : ''}`}
                  strokeWidth={0.6 + link.utilization_pct / 60} />
                <text x={(a.x + b.x) / 2} y={(a.y + b.y) / 2 - 1.5} className="twin-link-label">
                  {link.flow_mw.toFixed(0)} MW
                </text>
              </g>
            )
          })}
          {twin.zones.map(zone => (
            <g key={zone.id} className="twin-node" onClick={() => onSelect(zone.id)}>
              <circle cx={zone.x} cy={zone.y} r={zone.id === selectedId ? 8.5 : 7.5}
                fill="#101a23" stroke={riskColor(zone.risk_level)} strokeWidth={zone.id === selectedId ? 1.4 : 0.9} />
              <text x={zone.x} y={zone.y - 0.5} className="twin-node-load">{zone.load_pct.toFixed(0)}%</text>
              <text x={zone.x} y={zone.y + 3.4} className="twin-node-sub">{zone.substation}</text>
              <text x={zone.x} y={zone.y + 12.5} className="twin-node-name">{zone.name}</text>
              {zone.solar_mw > 0 && <text x={zone.x} y={zone.y - 10.5} className="twin-solar">☀ {zone.solar_mw.toFixed(0)} MW</text>}
              {faultActive && healing?.fault_zone_id === zone.id &&
                <text x={zone.x} y={zone.y - 10.5} className="twin-fault-label">⚠ FAULT</text>}
            </g>
          ))}
        </svg>
        <div className="twin-detail">
          <strong>{selected.name}</strong>
          <span>{selected.substation} · {selected.status}</span>
          <div className="twin-detail-grid">
            <div><small>LOAD</small><b>{selected.current_mw.toFixed(0)} / {selected.capacity_mw} MW</b></div>
            <div><small>RISK</small><b style={{ color: riskColor(selected.risk_level) }}>{Math.round(selected.overload_probability * 100)}% {selected.risk_level}</b></div>
            <div><small>SOLAR</small><b>{selected.solar_mw.toFixed(0)} MW</b></div>
            <div><small>VOLTAGE</small><b>{selected.voltage.toFixed(1)} V</b></div>
          </div>
          <button className="button button-primary healing-button" onClick={() => void runHealing()} disabled={running}>
            <Wrench size={14} /> {running ? 'Self-healing…' : `Simulate fault at ${selected.name}`}
          </button>
          <p className="feature-note">Click a zone to inspect. Fault simulation is a demo — no real switching.</p>
        </div>
      </div>
      {healing && (
        <div className="healing-result">
          <div className="healing-steps">
            {healing.steps.map((step, index) => (
              <div key={step.step} className={`healing-step ${index < activeStep ? 'healing-step-done' : ''}`}>
                <span className="healing-phase">{step.phase}</span>
                <span>{step.detail}</span>
                <small>+{step.offset_seconds}s</small>
              </div>
            ))}
          </div>
          {activeStep >= healing.steps.length && (
            <div className="healing-summary">
              <ShieldCheck size={15} />
              <span><b>{healing.restored_pct}% restored</b> · {healing.restored_mw.toFixed(1)} MW rerouted
                ({healing.reroutes.map(route => `${route.to} +${route.mw.toFixed(0)} MW`).join(', ')}) ·
                {' '}{healing.unserved_mw.toFixed(1)} MW unserved</span>
            </div>
          )}
        </div>
      )}
    </article>
  )
}

/* ---------------- AI Copilot ---------------- */

type ChatMessage = { role: 'user' | 'copilot'; text: string }
const COPILOT_SUGGESTIONS = [
  'East zone e risk keno beshi?',
  'Ajke Dhaka te load shedding hobe ki?',
  'What should the operator do now?',
  'Carbon emission koto hocche?',
]

function CopilotPanel({ api, zones, selectedId }: { api: string; zones: FeatureZone[]; selectedId: string }) {
  const [messages, setMessages] = useState<ChatMessage[]>([
    { role: 'copilot', text: 'Assalamu alaikum! Ami GridGuard Copilot. Zone er risk, load shedding ba carbon niye Bangla/English e jiggesh koro.' },
  ])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' })
  }, [messages])

  const ask = useCallback(async (question: string) => {
    const trimmed = question.trim()
    if (trimmed.length < 2 || busy) return
    setMessages(previous => [...previous, { role: 'user', text: trimmed }])
    setInput('')
    setBusy(true)
    try {
      const response = await fetch(`${api}/api/copilot`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: trimmed, zone_id: selectedId }),
      })
      if (!response.ok) throw new Error()
      const data = await response.json()
      setMessages(previous => [...previous, { role: 'copilot', text: data.answer }])
    } catch {
      const zone = zones.find(item => item.id === selectedId) ?? zones[0]
      const risk = localRisk(zone)
      setMessages(previous => [...previous, {
        role: 'copilot',
        text: `${zone.name} e load ${zone.load_pct.toFixed(1)}%, overload risk ${Math.round(risk.probability * 100)}% (${risk.level}). ` +
          `Voltage ${zone.voltage.toFixed(1)} V, transformer ${zone.temperature_c.toFixed(1)}°C. (Offline demo answer — API unavailable.)`,
      }])
    } finally { setBusy(false) }
  }, [api, busy, selectedId, zones])

  return (
    <article className="panel feature-panel copilot-panel" id="ai-copilot">
      <div className="panel-header">
        <div><div className="section-kicker"><Bot size={12} /> AI COPILOT</div><h2>Ask the grid</h2></div>
        <span className="feature-tag">Bangla · English</span>
      </div>
      <div className="copilot-messages" ref={scrollRef}>
        {messages.map((message, index) => (
          <div key={index} className={`copilot-msg copilot-${message.role}`}>{message.text}</div>
        ))}
        {busy && <div className="copilot-msg copilot-copilot copilot-typing">Bhabchi…</div>}
      </div>
      <div className="copilot-chips">
        {COPILOT_SUGGESTIONS.map(suggestion => (
          <button key={suggestion} onClick={() => void ask(suggestion)} disabled={busy}>{suggestion}</button>
        ))}
      </div>
      <div className="copilot-input-row">
        <input
          value={input} onChange={event => setInput(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') void ask(input) }}
          placeholder="Proshno lekho… e.g. East zone e risk keno beshi?"
          maxLength={500} aria-label="Ask the copilot"
        />
        <button className="button button-primary" onClick={() => void ask(input)} disabled={busy || input.trim().length < 2}>
          <Send size={14} /> Ask
        </button>
      </div>
      <p className="feature-note">Deterministic explanation engine over live telemetry — no external LLM key needed.</p>
    </article>
  )
}

/* ---------------- Bangladesh load-shedding predictor ---------------- */

type BdCity = {
  id: string; name: string; temperature_c: number; humidity_pct: number
  weather_source: string; current_demand_mw: number; supply_mw: number; gap_mw: number
  risk_level: string; probability: number
  peak_window: { hour_bdt: number; probability: number; risk_level: string }
  windows: { hour_bdt: number; probability: number; risk_level: string }[]
}

const BD_FALLBACK: BdCity[] = [
  { id: 'dhaka', name: 'Dhaka', temperature_c: 31, humidity_pct: 72, weather_source: 'seasonal-estimate', current_demand_mw: 4450, supply_mw: 5050, gap_mw: -150, risk_level: 'elevated', probability: 0.34, peak_window: { hour_bdt: 20, probability: 0.68, risk_level: 'high' }, windows: [] },
  { id: 'chattogram', name: 'Chattogram', temperature_c: 30, humidity_pct: 76, weather_source: 'seasonal-estimate', current_demand_mw: 1470, supply_mw: 1680, gap_mw: -80, risk_level: 'elevated', probability: 0.3, peak_window: { hour_bdt: 20, probability: 0.6, risk_level: 'elevated' }, windows: [] },
  { id: 'khulna', name: 'Khulna', temperature_c: 31, humidity_pct: 74, weather_source: 'seasonal-estimate', current_demand_mw: 650, supply_mw: 745, gap_mw: -50, risk_level: 'elevated', probability: 0.28, peak_window: { hour_bdt: 20, probability: 0.55, risk_level: 'elevated' }, windows: [] },
  { id: 'rajshahi', name: 'Rajshahi', temperature_c: 32, humidity_pct: 68, weather_source: 'seasonal-estimate', current_demand_mw: 620, supply_mw: 695, gap_mw: -20, risk_level: 'high', probability: 0.44, peak_window: { hour_bdt: 20, probability: 0.72, risk_level: 'high' }, windows: [] },
  { id: 'sylhet', name: 'Sylhet', temperature_c: 29, humidity_pct: 80, weather_source: 'seasonal-estimate', current_demand_mw: 480, supply_mw: 560, gap_mw: -40, risk_level: 'elevated', probability: 0.26, peak_window: { hour_bdt: 20, probability: 0.5, risk_level: 'elevated' }, windows: [] },
]

function BdPredictorPanel({ api }: { api: string }) {
  const [cities, setCities] = useState<BdCity[]>(BD_FALLBACK)
  const [liveWeather, setLiveWeather] = useState(false)

  useEffect(() => {
    if (!api) return
    let active = true
    const load = () => fetch(`${api}/api/bd/load-shedding`).then(response => response.ok ? response.json() : null)
      .then(data => {
        if (active && data?.cities?.length) {
          setCities(data.cities)
          setLiveWeather(data.cities.some((city: BdCity) => city.weather_source === 'open-meteo-live'))
        }
      }).catch(() => undefined)
    void load()
    const timer = window.setInterval(load, 300_000)
    return () => { active = false; window.clearInterval(timer) }
  }, [api])

  return (
    <article className="panel feature-panel bd-panel" id="bd-predictor">
      <div className="panel-header">
        <div><div className="section-kicker"><CloudSun size={12} /> BANGLADESH PREDICTOR 🇧🇩</div><h2>Load-shedding risk by city</h2></div>
        <span className="feature-tag">{liveWeather ? 'Live weather · Open-Meteo' : 'Seasonal estimate'}</span>
      </div>
      <div className="bd-grid">
        {cities.map(city => (
          <div key={city.id} className="bd-city">
            <div className="bd-city-head"><strong>{city.name}</strong><span>{city.temperature_c}°C · {city.humidity_pct}%</span></div>
            <div className="bd-risk" style={{ color: riskColor(city.risk_level) }}>
              {Math.round(city.probability * 100)}% <small>{city.risk_level} risk</small>
            </div>
            <div className="bd-bar"><i style={{ width: `${city.probability * 100}%`, background: riskColor(city.risk_level) }} /></div>
            <small>Demand {city.current_demand_mw.toFixed(0)} MW · Supply {city.supply_mw} MW</small>
            <small>Peak risk {city.peak_window.hour_bdt}:00 BDT ({Math.round(city.peak_window.probability * 100)}%)</small>
            {city.windows.length > 0 && (
              <div className="bd-windows" title="Next 12 hours">
                {city.windows.map(window => (
                  <i key={window.hour_bdt} style={{ height: `${Math.max(12, window.probability * 100)}%`, background: riskColor(window.risk_level) }} />
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
      <p className="feature-note">Real weather from Open-Meteo (free, no key); supply figures are synthetic assumptions.</p>
    </article>
  )
}

/* ---------------- What-If simulator ---------------- */

type WhatIfResult = {
  before: { load_pct: number; overload_probability: number; risk_level: string }
  after: { load_pct: number; overload_probability: number; risk_level: string }
  verdict: string; recommendation: string
  series: { hour_offset: number; baseline_load_pct: number; scenario_load_pct: number }[]
}

function WhatIfPanel({ api, zones, selectedId }: { api: string; zones: FeatureZone[]; selectedId: string }) {
  const [tempDelta, setTempDelta] = useState(3)
  const [outage, setOutage] = useState(0)
  const [growth, setGrowth] = useState(5)
  const [solar, setSolar] = useState(0)
  const [result, setResult] = useState<WhatIfResult | null>(null)
  const zone = zones.find(item => item.id === selectedId) ?? zones[0]

  const run = useCallback(async () => {
    const payload = {
      zone_id: selectedId, temperature_delta_c: tempDelta,
      plant_outage_mw: outage, load_growth_pct: growth, solar_change_pct: solar,
    }
    try {
      const response = await fetch(`${api}/api/what-if`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      })
      if (!response.ok) throw new Error()
      setResult(await response.json())
    } catch {
      const capacity = ZONE_META[selectedId].capacity_mw
      const delta = growth + tempDelta * 1.8 + outage / capacity * 100 - solarNow(selectedId) * solar / 100 / capacity * 100
      const adjusted = { ...zone, load_pct: Math.min(130, Math.max(20, zone.load_pct + delta)) }
      const before = localRisk(zone); const after = localRisk(adjusted)
      setResult({
        before: { load_pct: zone.load_pct, overload_probability: before.probability, risk_level: before.level },
        after: { load_pct: Math.round(adjusted.load_pct * 10) / 10, overload_probability: after.probability, risk_level: after.level },
        verdict: after.level === 'critical' ? 'critical' : after.level === 'low' ? 'stable' : 'stressed',
        recommendation: 'Offline estimate — connect the API for the full model result.',
        series: Array.from({ length: 12 }, (_, index) => ({
          hour_offset: index,
          baseline_load_pct: Math.round((zone.load_pct + 6 * Math.sin(index / 2.4)) * 10) / 10,
          scenario_load_pct: Math.round((adjusted.load_pct + 6 * Math.sin(index / 2.4)) * 10) / 10,
        })),
      })
    }
  }, [api, growth, outage, selectedId, solar, tempDelta, zone])

  useEffect(() => {
    const timer = window.setTimeout(() => void run(), 350)
    return () => window.clearTimeout(timer)
  }, [run])

  const sliders: [string, number, (value: number) => void, number, number, string][] = [
    ['Temperature change', tempDelta, setTempDelta, -10, 15, '°C'],
    ['Plant outage', outage, setOutage, 0, 500, ' MW'],
    ['Load growth', growth, setGrowth, -20, 50, '%'],
    ['Solar change', solar, setSolar, -100, 200, '%'],
  ]
  const maxLoad = Math.max(115, ...(result?.series.map(point => point.scenario_load_pct) ?? [115]))

  return (
    <article className="panel feature-panel whatif-panel" id="what-if">
      <div className="panel-header">
        <div><div className="section-kicker"><SlidersHorizontal size={12} /> WHAT-IF SIMULATOR</div><h2>Scenario: {zone.name}</h2></div>
        {result && <span className={`feature-tag verdict-${result.verdict}`}>{result.verdict.toUpperCase()}</span>}
      </div>
      <div className="whatif-grid">
        <div className="whatif-sliders">
          {sliders.map(([label, value, setter, min, max, unit]) => (
            <label key={label} className="whatif-slider">
              <span>{label} <b>{value > 0 ? '+' : ''}{value}{unit}</b></span>
              <input type="range" min={min} max={max} value={value}
                onChange={event => setter(Number(event.target.value))} aria-label={label} />
            </label>
          ))}
          <button className="button button-outline" onClick={() => { setTempDelta(0); setOutage(0); setGrowth(0); setSolar(0) }}>
            <Play size={13} /> Reset scenario
          </button>
        </div>
        <div className="whatif-result">
          {result ? (
            <>
              <div className="whatif-compare">
                <div><small>NOW</small><strong>{result.before.load_pct.toFixed(0)}% load</strong>
                  <span style={{ color: riskColor(result.before.risk_level) }}>{Math.round(result.before.overload_probability * 100)}% risk</span></div>
                <div className="whatif-arrow">→</div>
                <div><small>SCENARIO</small><strong>{result.after.load_pct.toFixed(0)}% load</strong>
                  <span style={{ color: riskColor(result.after.risk_level) }}>{Math.round(result.after.overload_probability * 100)}% risk · {result.after.risk_level}</span></div>
              </div>
              <div className="whatif-chart" aria-label="Projected load next 12 hours">
                {result.series.map(point => (
                  <div key={point.hour_offset} className="whatif-bar-wrap" title={`+${point.hour_offset}h scenario ${point.scenario_load_pct}%`}>
                    <i className="whatif-bar-baseline" style={{ height: `${point.baseline_load_pct / maxLoad * 100}%` }} />
                    <i className="whatif-bar-scenario" style={{ height: `${point.scenario_load_pct / maxLoad * 100}%` }} />
                  </div>
                ))}
              </div>
              <p className="feature-note">{result.recommendation}</p>
            </>
          ) : <p className="feature-note">Running scenario…</p>}
        </div>
      </div>
    </article>
  )
}

/* ---------------- Carbon Tracker ---------------- */

type CarbonData = {
  total_load_mw: number; total_tco2_per_hour: number; intensity_kg_per_kwh: number
  renewable_share_pct: number; solar_mw: number
  sources: { source: string; mw: number; share_pct: number; tco2_per_hour: number; renewable: boolean }[]
  potential_savings: { tco2_saved_per_hour: number; trees_equivalent_per_year: number }
}

function CarbonPanel({ api, zones }: { api: string; zones: FeatureZone[] }) {
  const [carbon, setCarbon] = useState<CarbonData | null>(null)

  useEffect(() => {
    let active = true
    const localEstimate = (): CarbonData => {
      const total = zones.reduce((sum, zone) => sum + ZONE_META[zone.id].capacity_mw * zone.load_pct / 100, 0)
      const solarMw = zones.reduce((sum, zone) => sum + solarNow(zone.id), 0)
      const solarShare = Math.min(0.35, solarMw / total)
      const base: [string, number, number, boolean][] = [
        ['gas', 0.52, 0.49, false], ['coal', 0.20, 0.95, false], ['import', 0.15, 0.60, false],
        ['oil', 0.08, 0.75, false], ['hydro', 0.04, 0.024, true], ['wind', 0.01, 0.011, true],
      ]
      const sources = base.map(([source, share, factor, renewable]) => {
        const mw = total * share * (1 - solarShare)
        return { source, mw: Math.round(mw), share_pct: Math.round(share * (1 - solarShare) * 1000) / 10, tco2_per_hour: Math.round(mw * factor * 100) / 100, renewable }
      })
      sources.push({ source: 'solar', mw: Math.round(total * solarShare), share_pct: Math.round(solarShare * 1000) / 10, tco2_per_hour: Math.round(total * solarShare * 0.045 * 100) / 100, renewable: true })
      const totalCo2 = sources.reduce((sum, source) => sum + source.tco2_per_hour, 0)
      const renewableMw = sources.filter(source => source.renewable).reduce((sum, source) => sum + source.mw, 0)
      const savings = Math.min(solarMw, sources[0].mw) * 0.445
      return {
        total_load_mw: Math.round(total), total_tco2_per_hour: Math.round(totalCo2 * 100) / 100,
        intensity_kg_per_kwh: Math.round(totalCo2 / total * 1000) / 1000,
        renewable_share_pct: Math.round(renewableMw / total * 1000) / 10,
        solar_mw: Math.round(solarMw),
        sources: sources.sort((a, b) => b.mw - a.mw),
        potential_savings: { tco2_saved_per_hour: Math.round(savings * 100) / 100, trees_equivalent_per_year: Math.round(savings * 8 * 365 / 0.021) },
      }
    }
    if (!api) { setCarbon(localEstimate()); return }
    const load = () => fetch(`${api}/api/carbon`).then(response => response.ok ? response.json() : null)
      .then(data => { if (active) setCarbon(data ?? localEstimate()) })
      .catch(() => { if (active) setCarbon(localEstimate()) })
    void load()
    const timer = window.setInterval(load, 30_000)
    return () => { active = false; window.clearInterval(timer) }
  }, [api, zones])

  return (
    <article className="panel feature-panel carbon-panel" id="carbon">
      <div className="panel-header">
        <div><div className="section-kicker"><Leaf size={12} /> CARBON TRACKER</div><h2>Live emissions estimate</h2></div>
        <span className="feature-tag">Synthetic mix</span>
      </div>
      {carbon ? (
        <>
          <div className="carbon-headline">
            <div><strong>{carbon.total_tco2_per_hour.toFixed(1)}</strong><span> tCO₂/hour</span></div>
            <div className="carbon-stats">
              <span>Intensity <b>{carbon.intensity_kg_per_kwh} kg/kWh</b></span>
              <span>Renewable <b>{carbon.renewable_share_pct}%</b></span>
              <span>Solar now <b>{carbon.solar_mw.toFixed(0)} MW</b></span>
            </div>
          </div>
          <div className="carbon-mix">
            {carbon.sources.map(source => (
              <div key={source.source} className="carbon-source">
                <span className="carbon-source-name">{source.renewable ? '🌱' : '🏭'} {source.source}</span>
                <div className="carbon-track"><i className={source.renewable ? 'carbon-green' : 'carbon-grey'} style={{ width: `${source.share_pct}%` }} /></div>
                <span>{source.share_pct}% · {source.tco2_per_hour.toFixed(1)} t/h</span>
              </div>
            ))}
          </div>
          <p className="feature-note">
            Doubling solar could save ~{carbon.potential_savings.tco2_saved_per_hour.toFixed(1)} tCO₂/hour
            (≈ {carbon.potential_savings.trees_equivalent_per_year.toLocaleString()} trees/year).
            Estimate from synthetic mix + published emission factors.
          </p>
        </>
      ) : <p className="feature-note">Calculating emissions…</p>}
    </article>
  )
}

/* ---------------- Section wrapper ---------------- */

export default function FeatureSuite({ api, zones, selectedId, onSelect }: {
  api: string; zones: FeatureZone[]; selectedId: string; onSelect: (id: string) => void
}) {
  return (
    <>
      <section className="feature-grid feature-grid-wide">
        <DigitalTwinPanel api={api} zones={zones} selectedId={selectedId} onSelect={onSelect} />
        <CopilotPanel api={api} zones={zones} selectedId={selectedId} />
      </section>
      <section className="feature-grid">
        <BdPredictorPanel api={api} />
        <WhatIfPanel api={api} zones={zones} selectedId={selectedId} />
      </section>
      <section className="feature-grid feature-grid-single">
        <CarbonPanel api={api} zones={zones} />
      </section>
    </>
  )
}
