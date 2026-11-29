import { useCallback, useEffect, useState } from 'react'
import { API, Bill, Fix, matchFix } from './lib/api'
import { VerseOverview } from './Verse'

type ApiJob = { id: string; trade: string; status: string; vehicle: string | null; complaint: string; diagnosis: string | null; bill: (Bill & { parts: { name: string | null; price: number }[] }) | null; created_at: string; closed_at: string | null; share_link: string | null }
export type Highlight = { cause: string; model: string | null; trade: 'bike' | 'ac'; fixId?: string; from: number; to: number; simulated: boolean; at: number; isNew?: boolean }
export type VerseView = 'overview' | 'library'

function useGet<T>(path: string) {
  const [data, setData] = useState<T | null>(null); const [err, setErr] = useState(''); const [n, setN] = useState(0)
  useEffect(() => {
    const ac = new AbortController(); setErr('')
    fetch(API + path, { signal: ac.signal }).then(async r => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `Error ${r.status}`); setData(await r.json()) })
      .catch(e => { if (e.name !== 'AbortError') setErr(e.message || 'Cannot reach the server') })
    return () => ac.abort()
  }, [path, n])
  return { data, err, retry: useCallback(() => setN(x => x + 1), []) }
}
const when = (s: string) => new Date(s).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })
const Err = ({ m, retry }: { m: string; retry: () => void }) => <div className="notice" role="alert"><p>Could not load: {m}</p><div className="acts"><button onClick={retry}>Retry</button></div></div>
// Shown while a list loads; after 4 s it explains the free server's wake-up delay.
function Loading() {
  const [slow, setSlow] = useState(false)
  useEffect(() => { const t = setTimeout(() => setSlow(true), 4000); return () => clearTimeout(t) }, [])
  return <div className="loading" role="status"><span className="spin" />{slow ? 'Still loading. The free server can take up to a minute to wake.' : 'Loading…'}</div>
}
const safeUrl = (u: unknown): u is string => typeof u === 'string' && /^https?:\/\//i.test(u)  // never javascript: or data: links
const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, '') } catch { return u } }

export function JobsScreen() {
  const { data, err, retry } = useGet<{ jobs: ApiJob[] }>('/api/jobs?status=billed&limit=30')
  const jobs = data?.jobs ?? []; const day = new Date().toDateString()
  const today = jobs.filter(j => new Date(j.closed_at || j.created_at).toDateString() === day)
  return (<div className="app screen"><header><div><h1>Jobs</h1><p className="mu">Billed jobs, newest first</p></div></header>
    <div className="stats"><div><b>{today.length}</b><span>Jobs today</span></div><div><b>₹{today.reduce((s, j) => s + (j.bill?.total ?? 0), 0)}</b><span>Earned today</span></div></div>
    {err && <Err m={err} retry={retry} />}
    {!data && !err && <Loading />}
    {data && !jobs.length && <div className="empty"><h2>No billed jobs yet</h2><p>Finish a repair in the Garage tab and it shows up here.</p></div>}
    <div className="list">{jobs.map(j => (<details key={j.id} className="card">
      <summary><div><b>{j.vehicle ?? 'Vehicle'}</b><span className="mu">{when(j.closed_at || j.created_at)}</span></div><b className="amt">₹{j.bill?.total ?? 0}</b></summary>
      <p className="sym">{j.complaint}</p>{j.diagnosis && <p className="cause">{j.diagnosis}</p>}
      {j.bill?.parts.map((p, i) => <div className="ln" key={i}><span>{p.name}</span><span>₹{p.price}</span></div>)}
      {j.bill && <div className="ln"><span>Labour</span><span>₹{j.bill.labour}</span></div>}
      {j.share_link && <a className="wa" href={j.share_link} target="_blank" rel="noopener noreferrer">Share bill on WhatsApp</a>}</details>))}</div></div>)
}

export function MemoryScreen({ highlight, view, setView }: { highlight: Highlight | null; view: VerseView; setView: (v: VerseView) => void }) {
  const [trade, setTrade] = useState<'' | 'bike' | 'ac'>(''); const [status, setStatus] = useState<'live' | 'review'>('live'); const [q, setQ] = useState(''); const [dq, setDq] = useState('')
  useEffect(() => { const t = setTimeout(() => setDq(q), 350); return () => clearTimeout(t) }, [q])
  const qs = new URLSearchParams({ status }); if (trade) qs.set('trade', trade); if (dq.trim()) qs.set('q', dq.trim())
  const { data, err, retry } = useGet<{ fixes: Fix[] }>('/api/fixes?' + qs)
  const fixes = data?.fixes ?? []
  // By id when the Garage found the fix in the list; otherwise trade + cause (+ model), never cause alone
  const hl = !highlight || highlight.isNew ? undefined
    : highlight.fixId ? fixes.find(f => f.id === highlight.fixId) : matchFix(fixes, highlight)
  const list = hl ? [hl, ...fixes.filter(f => f !== hl)] : fixes  // the fix just confirmed comes first
  const chip = (on: boolean, l: string, f: () => void) => <button key={l} className={'chipb' + (on ? ' on' : '')} onClick={f}>{l}</button>
  return (<div className="app screen verse-screen"><header><div><h1>The Verse</h1><p className="mu">Shared repair intelligence</p></div><span className="pill">Prototype</span></header>
    <div className="verse-switch" aria-label="Verse views"><button className={view === 'overview' ? 'on' : ''} aria-pressed={view === 'overview'} onClick={() => setView('overview')}>Network overview</button><button className={view === 'library' ? 'on' : ''} aria-pressed={view === 'library'} onClick={() => setView('library')}>Repair library</button></div>
    {view === 'overview' ? <VerseOverview contribution={highlight} onLibrary={() => setView('library')} /> : <section className="verse-library"><div><h2>Repair library</h2><p className="mu">What mechanics have fixed before · demo counts labelled · reviews kept apart</p></div>
    <input className="search" value={q} onChange={e => setQ(e.target.value)} placeholder="Search symptom, cause, model…" aria-label="Search" maxLength={60} />
    <div className="chips">{([['', 'All'], ['bike', 'Bike'], ['ac', 'AC']] as const).map(([v, l]) => chip(trade === v, l, () => setTrade(v)))}<i />
      {([['live', 'In use'], ['review', 'Pending review']] as const).map(([v, l]) => chip(status === v, l, () => setStatus(v)))}</div>
    {err && <Err m={err} retry={retry} />}{!data && !err && <Loading />}
    <div className="list">{list.map(f => { const on = f === hl && !!highlight; const n = f.confirmations ?? 0
      return (<details className={'card fix' + (on ? ' hl' : '')} key={f.id} open={on || undefined}>
      <summary><div className="who"><b>{f.model ?? (f.trade === 'ac' ? 'AC' : 'Bike')}</b><span className="mu">{f.symptom}</span></div>
        {f.in_review ? <span className="tag review">Pending review</span>
          : <div className="count" aria-label={`${n} mechanics confirmed${f.counts_simulated ? ', simulated demo count' : ''}`}><b>{n}</b><span>confirmed</span>{f.counts_simulated && <em>demo count</em>}</div>}</summary>
      {on && highlight && <p className="bump"><s>{highlight.from}</s> → <b>{highlight.to}</b> mechanics · confirmed just now</p>}
      <p className="cause">{f.cause}</p>
      {f.in_review ? <p className="note">Found on the web. The steps stay hidden until an expert verifies this fix.</p> : <>
        <div className="meta"><span>Confirmed by {n} mechanics</span>
          {f.counts_simulated && <span className="tag demo">Demo data · sample count</span>}
          {f.status === 'verified' && <span className="tag verified">Verified</span>}</div>
        {!!f.checks?.length && <><p className="lbl">Checks</p><ol className="st">{f.checks.map((c, i) => <li key={i}>{c}</li>)}</ol></>}
        {!!f.steps?.length && <><p className="lbl">Repair steps</p><ol className="st">{f.steps.map((c, i) => <li key={i}>{c}</li>)}</ol></>}
        {!!f.parts?.length && <p className="mu">Parts: {f.parts.map(p => p.name).join(', ')}</p>}</>}
      {!!f.sources?.filter(safeUrl).length && <div className="srcs"><p className="lbl">Sources</p>{f.sources.filter(safeUrl).map((u, i) => <a key={i} href={u} target="_blank" rel="noopener noreferrer">{host(u)}</a>)}</div>}
    </details>) })}
      {data && !fixes.length && <div className="empty"><p>{status === 'review' ? 'Nothing waiting for review.' : 'No matching fixes.'}</p></div>}</div></section>}</div>)
}
