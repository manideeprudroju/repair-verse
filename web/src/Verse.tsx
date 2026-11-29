import { useState } from 'react'
import type { Highlight } from './Screens'

// The workshop's latest contribution: a confirmed repair (from -> to, from the confirm turn) or a
// new repair experience sent for review (from the bill event). Real backend data, not simulated.
export type Contribution = Highlight
const cities = [
  { name: 'Delhi', x: 125, y: 58, repairs: 1840, example: 'Starting and ignition faults' },
  { name: 'Jaipur', x: 87, y: 99, repairs: 760, example: 'Two-wheeler servicing' },
  { name: 'Lucknow', x: 179, y: 91, repairs: 970, example: 'Electrical and charging faults' },
  { name: 'Mumbai', x: 52, y: 190, repairs: 2120, example: 'AC cooling diagnostics' },
  { name: 'Pune', x: 99, y: 208, repairs: 1160, example: 'Engine troubleshooting' },
  { name: 'Ranchi', x: 225, y: 147, repairs: 310, example: 'Bike starting faults' },
  { name: 'Kolkata', x: 283, y: 167, repairs: 1520, example: 'Ignition and cooling repairs' },
  { name: 'Guwahati', x: 321, y: 74, repairs: 420, example: 'Electrical troubleshooting' },
  { name: 'Hyderabad', x: 158, y: 226, repairs: 1280, example: 'Compressor diagnostics' },
  { name: 'Bengaluru', x: 124, y: 282, repairs: 1300, example: 'Bike and AC repairs' },
  { name: 'Chennai', x: 192, y: 296, repairs: 800, example: 'Cooling and ignition faults' },
]
const examples = [
  { city: 'Kolkata', title: 'Bike · Spark plug fault', state: 'Confirmed', kind: 'confirmed' },
  { city: 'Pune', title: 'AC · Capacitor failure', state: 'Contributed', kind: 'contributed' },
  { city: 'Delhi', title: 'Bike · Intermittent starting', state: 'Pending review', kind: 'review' },
]
const total = cities.reduce((sum, city) => sum + city.repairs, 0)
const fmt = (n: number) => n.toLocaleString('en-IN')

export function VerseOverview({ contribution, onLibrary }: { contribution: Contribution | null; onLibrary: () => void }) {
  const isNew = !!contribution?.isNew
  const [selected, setSelected] = useState('Ranchi')
  const city = cities.find(c => c.name === selected) ?? cities[5]
  const origin = cities[5]
  return <>
    <section className="verse-hero">
      <div className="verse-eyebrow"><span className="verse-dot"/> THE SHARED REPAIR INTELLIGENCE NETWORK</div>
      <h2>One mechanic's fix.<br/><em>Every mechanic's edge.</em></h2>
      <p>Local expertise becomes reusable repair knowledge. Every confirmed repair can strengthen the Verse.</p>
      <button className="verse-link" onClick={onLibrary}>Explore actual repair memory <span aria-hidden="true">↗</span></button>
    </section>
    <section className="verse-contribution" aria-live="polite">
      <div className="verse-section-top"><span className="verse-kicker">YOUR WORKSHOP · LIVE</span><span className={'verse-mini '+ (contribution ? 'ok' : '')}>{contribution ? 'Received' : 'Awaiting repair'}</span></div>
      {contribution ? <div className="verse-received" key={contribution.at}>
        <h3>{isNew ? 'New repair experience received' : 'Your fix just strengthened the Verse'}</h3>
        <p>{contribution.model || 'Repair'} · {contribution.cause || 'Repair experience'}</p>
        {isNew ? <p className="verse-event-note">Sent for expert review. It is shared with other mechanics only after it is verified.</p> : <>
          <div className="verse-change"><s>{fmt(contribution.from)}</s><span className="arr">→</span><strong>{fmt(contribution.to)}</strong><span>mechanics have confirmed this fix<br/><small>{contribution.simulated ? 'Includes simulated demo data' : 'Real confirmations'}</small></span></div>
          <p className="verse-event-note">Confirmations raise this fix in the repair search, so mechanics who describe this fault are more likely to see it.</p></>}
        <button className="verse-link" onClick={onLibrary}>Inspect in repair library ↗</button>
      </div> : <><h3>Your next fix starts here.</h3><p>Complete a repair in Garage and confirm it is fixed. Your contribution appears here automatically.</p></>}
    </section>
    <section className="verse-network">
      <div className="verse-section-top"><div><span className="verse-kicker">THE NATIONAL VISION</span><h3>Knowledge without borders</h3></div><span className="verse-mini">Simulated</span></div>
      <p className="verse-muted">Illustrative network, not current adoption or usage.</p>
      <div className="verse-metrics"><div><strong>{fmt(total)}</strong><span>Example repair experiences</span></div><div><strong>846</strong><span>Example mechanics</span></div><div><strong>{cities.length}</strong><span>Illustrative cities</span></div></div>
      <div className="verse-map">
        <svg viewBox="0 0 360 328" role="img" aria-label="Schematic network of eleven Indian cities, illustrative only">
          <defs><pattern id="verse-grid" width="20" height="20" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r=".8" fill="#395161" opacity=".45"/></pattern><radialGradient id="verse-glow"><stop stopColor="#35c4b0" stopOpacity=".20"/><stop offset="1" stopColor="#35c4b0" stopOpacity="0"/></radialGradient></defs>
          <rect width="360" height="328" fill="url(#verse-grid)"/>
          {cities.filter(c => c.name !== origin.name).map(c => <line key={c.name} x1={origin.x} y1={origin.y} x2={c.x} y2={c.y} className={'verse-edge '+(selected === c.name ? 'active' : '')}/>)}
          {cities.map(c => <g key={c.name} className="verse-map-node" role="button" tabIndex={0} aria-label={`Preview ${c.name}`} aria-pressed={selected === c.name} onClick={() => setSelected(c.name)} onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setSelected(c.name) } }}>
            <circle cx={c.x} cy={c.y} r="20" fill="transparent"/><circle cx={c.x} cy={c.y} r="19" fill="url(#verse-glow)"/><circle cx={c.x} cy={c.y} r={selected === c.name ? 10 : 6} className={'verse-node-ring '+(selected === c.name ? 'active' : '')}/><circle cx={c.x} cy={c.y} r="3.5" fill={selected === c.name ? '#f5b83d' : '#35c4b0'}/><text x={c.x} y={c.y - 15} textAnchor="middle" className={selected === c.name ? 'active' : ''}>{c.name}</text>
          </g>)}
        </svg>
        <div className="verse-map-caption"><span>● Workshop network concept</span><span>Schematic · not to scale</span></div>
      </div>
      <div className="verse-city"><div><strong>{city.name}</strong><p>{city.example}</p></div><div><b>{fmt(city.repairs)}</b><small>example records</small></div></div>
      <div className="verse-city-select"><label htmlFor="verse-city">Explore a city</label><select id="verse-city" value={selected} onChange={e => setSelected(e.target.value)}>{cities.map(c => <option key={c.name}>{c.name}</option>)}</select></div>
      <div className="verse-feed-title"><h4>Community activity</h4><span>Sample events</span></div>
      <div className="verse-feed">{examples.map(e => <div key={e.city}><span className={'verse-feed-icon '+e.kind}>{e.kind === 'confirmed' ? '✓' : e.kind === 'review' ? '…' : '+'}</span><div><strong>{e.title}</strong><small>{e.city} · {e.state}</small></div></div>)}</div>
    </section>
    <section className="verse-pipeline"><span className="verse-kicker">HOW THE VERSE GROWS</span><h3>Experience → shared expertise</h3><div>{['Repair confirmed','Extract fix','Review & verify','Reuse knowledge'].map((s,i) => <span key={s}><b>0{i+1}</b>{s}</span>)}</div><p>Conceptual lifecycle. Unverified fixes are not presented as verified instructions.</p></section>
  </>
}
