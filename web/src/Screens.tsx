import { useCallback, useEffect, useState } from 'react'
import { API, Bill } from './lib/api'

type ApiJob = { id: string; trade: string; status: string; vehicle: string | null; complaint: string; diagnosis: string | null; bill: (Bill & { parts: { name: string | null; price: number }[] }) | null; created_at: string; closed_at: string | null; share_link: string | null }
type Fix = { id: string; trade: 'bike' | 'ac'; model: string | null; symptom: string; cause: string; status: 'demo' | 'verified' | 'unverified'; sources?: string[]; steps?: string[]; checks?: string[]; parts?: { name: string; price?: number }[]; confirmations?: number; counts_simulated?: boolean; in_review: boolean }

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
const Err = ({ m, retry }: { m: string; retry: () => void }) => <div className="notice" role="alert">{m} <button className="ghost" onClick={retry}>Retry</button></div>

export function JobsScreen() {
  const { data, err, retry } = useGet<{ jobs: ApiJob[] }>('/api/jobs?status=billed&limit=30')
  const jobs = data?.jobs ?? []; const day = new Date().toDateString()
  const today = jobs.filter(j => new Date(j.closed_at || j.created_at).toDateString() === day)
  return (<div className="app screen"><header><div><h1>Jobs</h1><p className="mu">Billed jobs, newest first</p></div></header>
    <div className="stats"><div><b>{today.length}</b><span>Jobs today</span></div><div><b>₹{today.reduce((s, j) => s + (j.bill?.total ?? 0), 0)}</b><span>Earned today</span></div></div>
    {err && <Err m={err} retry={retry} />}
    {!data && !err && <p className="mu">Loading…</p>}
    {data && !jobs.length && <div className="empty"><h2>No billed jobs yet</h2><p>Finish a repair in the Garage tab and it shows up here.</p></div>}
    <div className="list">{jobs.map(j => (<details key={j.id} className="card">
      <summary><div><b>{j.vehicle ?? 'Vehicle'}</b><span className="mu">{when(j.closed_at || j.created_at)}</span></div><b className="amt">₹{j.bill?.total ?? 0}</b></summary>
      <p className="sym">{j.complaint}</p>{j.diagnosis && <p className="cause">{j.diagnosis}</p>}
      {j.bill?.parts.map((p, i) => <div className="ln" key={i}><span>{p.name}</span><span>₹{p.price}</span></div>)}
      {j.bill && <div className="ln"><span>Labour</span><span>₹{j.bill.labour}</span></div>}
      {j.share_link && <a className="wa" href={j.share_link} target="_blank" rel="noopener noreferrer">Share bill on WhatsApp</a>}</details>))}</div></div>)
}

export function MemoryScreen() {
  const [trade, setTrade] = useState<'' | 'bike' | 'ac'>(''); const [status, setStatus] = useState<'live' | 'review'>('live'); const [q, setQ] = useState(''); const [dq, setDq] = useState('')
  useEffect(() => { const t = setTimeout(() => setDq(q), 350); return () => clearTimeout(t) }, [q])
  const qs = new URLSearchParams({ status }); if (trade) qs.set('trade', trade); if (dq.trim()) qs.set('q', dq.trim())
  const { data, err, retry } = useGet<{ fixes: Fix[] }>('/api/fixes?' + qs)
  const chip = (on: boolean, l: string, f: () => void) => <button key={l} className={'chipb' + (on ? ' on' : '')} onClick={f}>{l}</button>
  return (<div className="app screen"><header><div><h1>Repair memory</h1><p className="mu">What mechanics have fixed before</p></div></header>
    <input className="search" value={q} onChange={e => setQ(e.target.value)} placeholder="Search symptom, cause, model…" aria-label="Search" maxLength={60} />
    <div className="chips">{([['', 'All'], ['bike', 'Bike'], ['ac', 'AC']] as const).map(([v, l]) => chip(trade === v, l, () => setTrade(v)))}<i />
      {([['live', 'In use'], ['review', 'In review']] as const).map(([v, l]) => chip(status === v, l, () => setStatus(v)))}</div>
    {err && <Err m={err} retry={retry} />}{!data && !err && <p className="mu">Loading…</p>}
    <div className="list">{data?.fixes.map(f => (<details className="card" key={f.id}>
      <summary><div><b>{f.model ?? (f.trade === 'ac' ? 'AC' : 'Bike')}</b><span className="mu">{f.symptom}</span></div>
        <span className={'tag ' + (f.status === 'unverified' ? '' : f.status)}>{f.status === 'demo' ? 'Demo' : f.status === 'verified' ? 'Verified' : 'In review'}</span></summary>
      <p className="cause">{f.cause}</p>
      {f.in_review ? <p className="note">Under review. Steps are hidden until a fix is verified.</p> : <>
        <div className="meta"><b>Confirmed by {f.confirmations ?? 0} mechanics{f.counts_simulated ? ' (sample count)' : ''}</b></div>
        {!!f.checks?.length && <><p className="mu">Checks</p><ol className="st">{f.checks.map((c, i) => <li key={i}>{c}</li>)}</ol></>}
        {!!f.steps?.length && <><p className="mu">Steps</p><ol className="st">{f.steps.map((c, i) => <li key={i}>{c}</li>)}</ol></>}
        {!!f.parts?.length && <p className="mu">Parts: {f.parts.map(p => p.name).join(', ')}</p>}</>}
    </details>))}
      {data && !data.fixes.length && <div className="empty"><p>No matching fixes.</p></div>}</div></div>)
}
