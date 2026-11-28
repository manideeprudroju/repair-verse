import { useCallback, useEffect, useRef, useState } from 'react'
import { API, Bill, Expects, Lang, Learned, Phase, Trade, TurnEnd, TurnError, createJob, ping, streamTurn, uuid } from './lib/api'
import { JobsScreen, MemoryScreen } from './Screens'
import { canListen, cancelSpeech, drain, listen, speak, stopListening } from './lib/speech'

type Msg = { id: number; who: 'me' | 'ai'; text: string; badge?: string }
type BillData = { bill: Bill; phone: string | null; wa: string; learned: Learned }
type Status = 'idle' | 'listening' | 'thinking' | 'speaking'

const PHASES: { k: Phase; label: string }[] = [
  { k: 'intake', label: 'Problem' }, { k: 'diagnose', label: 'Diagnose' }, { k: 'guide', label: 'Fix' },
  { k: 'confirm', label: 'Check' }, { k: 'jobcard', label: 'Bill' }, { k: 'done', label: 'Done' }]
const QR: Partial<Record<Expects, [string, string][]>> = {
  yes_no: [['Haan', 'haan'], ['Nahi', 'nahi'], ['Phir se', 'phir se']], done: [['Ho gaya', 'ho gaya'], ['Phir se', 'phir se']],
  phone: [['Skip', 'skip']], part: [['Naya lagaya', 'naya lagaya'], ['Purana theek kiya', 'purana theek kiya']], approve: [['Haan', 'haan'], ['Nahi', 'nahi']] }
const STATUS: Record<Status, string> = { idle: 'Tap to talk', listening: 'Listening…', thinking: 'Thinking…', speaking: 'Speaking…' }

function badge(e: TurnEnd): string {
  switch (e.route) {
    case 'fast_yes': case 'fast_no': return `Instant · pre-computed · ${e.total_ms} ms`
    case 'llm': return `1 LLM call · first words ${e.first_say_ms} ms`
    case 'guide_step': return e.phase === 'confirm' ? 'Check' : `Step ${(e.step ?? 0) + 1} / ${e.steps}`
    case 'jobcard': return 'Job card'
    case 'llm_error': return 'Network slow'
    case 'closed': return 'Job closed'
    default: return e.route.replace(/_/g, ' ')
  }
}

function Garage({ hidden }: { hidden: boolean }) {
  const [lang, setLang] = useState<Lang>('hinglish'); const [trade, setTrade] = useState<Trade>('bike')
  const [msgs, setMsgs] = useState<Msg[]>([]); const [status, setStatus] = useState<Status>('idle')
  const [interim, setInterim] = useState(''); const [end, setEnd] = useState<TurnEnd | null>(null)
  const [bill, setBill] = useState<BillData | null>(null); const [notice, setNotice] = useState('')
  const [server, setServer] = useState<'checking' | 'waking' | 'ready' | 'down'>('checking')
  const [typed, setTyped] = useState(''); const [trace, setTrace] = useState<TurnEnd[]>([])
  const job = useRef<{ id: string; token: string; turn: number } | null>(null)
  const active = useRef(false), busy = useRef(false), looping = useRef(false), pending = useRef<string | null>(null)
  const rid = useRef<{ text: string; id: string } | null>(null), mid = useRef(0), endRef = useRef<HTMLDivElement>(null)
  const lastEnd = useRef<TurnEnd | null>(null)
  const phase = end?.phase ?? 'intake'

  useEffect(() => { const w = setTimeout(() => setServer(s => s === 'checking' ? 'waking' : s), 3000)
    ping().then(ok => { clearTimeout(w); setServer(ok ? 'ready' : 'down') }); return () => clearTimeout(w) }, [])
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [msgs])

  const push = (who: Msg['who'], text: string) => { const id = ++mid.current; setMsgs(m => [...m, { id, who, text }]); return id }
  const reset = useCallback((n = '') => { active.current = false; pending.current = null; stopListening(); cancelSpeech(); job.current = null
    busy.current = false; looping.current = false; setMsgs([]); setEnd(null); setBill(null); setTrace([]); setInterim(''); setStatus('idle'); setNotice(n) }, [])

  const sendTurn = useCallback(async (text: string) => {
    if (busy.current || !text) return; busy.current = true; setNotice('')
    try {
      if (!job.current) { const j = await createJob(trade, lang); job.current = { id: j.job_id, token: j.job_token, turn: j.turn }; push('ai', j.greeting); speak(j.greeting, lang) }
      active.current = true; push('me', text); setInterim(''); setStatus('thinking')
      if (text.split(/\s+/).length > 3) speak('Achha…', lang)
      if (rid.current?.text !== text) rid.current = { text, id: uuid() }
      let aiId = 0, got = false
      for await (const e of streamTurn(job.current!, text, rid.current.id)) {
        if (e.type === 'say') { speak(e.text, lang); setStatus('speaking')
          if (!aiId) aiId = push('ai', e.text); else setMsgs(m => m.map(x => x.id === aiId ? { ...x, text: x.text + ' ' + e.text } : x)) }
        else if (e.type === 'bill') setBill({ bill: e.bill, phone: e.phone, wa: e.wa_link, learned: e.learned })
        else if (e.type === 'turn_end') { got = true; lastEnd.current = e; job.current!.turn = e.turn ?? job.current!.turn + 1; setEnd(e); setTrace(t => [...t, e])
          if (aiId) setMsgs(m => m.map(x => x.id === aiId ? { ...x, badge: badge(e) } : x)); if (e.phase === 'done') active.current = false }
        else if (e.type === 'error') { got = true; setNotice('Say that again.'); speak('Phir se boliye.', lang) }
      }
      rid.current = null
      if (!got) setNotice('Connection dropped. Say it again; it was not re-sent.')
    } catch (x) {
      const s = x instanceof TurnError ? x.status : 0
      if (s === 404) reset('Job expired. Start a new job.')
      else if (s === 401) reset('Session invalid. Start a new job.')
      else if (s === 409) { const t = x instanceof TurnError ? (x.body?.turn ?? x.body?.detail?.turn) : null; if (t != null && job.current) job.current.turn = t; rid.current = null; setNotice('Back in sync. Please say that again.') }
      else if (s === 429) setNotice('Too many requests. Wait a moment.')
      else setNotice(`Cannot reach the server at ${API}.`)
    }
    setStatus('speaking'); await drain(); busy.current = false; setStatus(active.current ? 'listening' : 'idle')
  }, [trade, lang, reset])

  const loop = useCallback(async () => {
    if (looping.current) return; looping.current = true; let silent = 0
    while (active.current || !job.current) {
      setStatus('listening'); let { text, denied } = await listen(lang, setInterim)
      if (pending.current) { text = pending.current; pending.current = null; denied = false }
      if (denied) { setNotice('Mic unavailable. Type below. Chrome on Android works best.'); break }
      if (!text) { if (++silent >= 5) break; continue }
      silent = 0; await sendTurn(text); if (!active.current) break
    }
    looping.current = false; setStatus('idle')
  }, [lang, sendTurn])

  const submit = (t: string) => { t = t.trim(); if (!t || busy.current) return; setTyped('')
    if (looping.current) { pending.current = t; stopListening() } else sendTurn(t).then(() => { if (active.current && canListen) loop() }) }
  const mic = () => { cancelSpeech(); if (looping.current) return stopListening()
    if (!canListen) return setNotice('No speech recognition here. Type below.'); active.current = true; loop() }

  const pi = PHASES.findIndex(p => p.k === phase)
  const sub = phase === 'guide' && end?.step != null ? `Step ${end.step + 1} of ${end.steps}` : phase === 'confirm' ? 'Is it fixed?' : phase === 'intake' ? 'Describe the fault' : phase === 'jobcard' ? 'Bill being drafted' : phase === 'done' ? 'All complete' : end?.model ?? ''
  const L = bill?.learned

  return (<div className={'app' + (hidden ? ' hide' : '')}>
    <header>
      <div className="brand"><span className="logo">R</span><div><h1>RepairVerse</h1><p>Raju Motors · Ranchi</p></div></div>
      <span className={`pill ${server}`}>{{ checking: 'Checking…', waking: 'Server waking up', ready: 'Server ready', down: 'Server offline' }[server]}</span>
    </header>
    <div className="opts">
      <select value={lang} disabled={!!job.current} onChange={e => setLang(e.target.value as Lang)} aria-label="Language"><option value="hinglish">Hinglish</option><option value="bangla">বাংলা</option><option value="english">English</option></select>
      <select value={trade} disabled={!!job.current} onChange={e => setTrade(e.target.value as Trade)} aria-label="Trade"><option value="bike">Bike</option><option value="ac">AC</option></select>
    </div>
    <section className="steps" aria-label="Job progress">
      <ol>{PHASES.map((p, i) => <li key={p.k} className={i < pi ? 'past' : i === pi ? 'now' : ''}><i />{p.label}</li>)}</ol>
      <p className="sub">{sub}{phase === 'guide' && end?.fix ? <em> · {end.fix}</em> : null}</p>
    </section>
    <main className="chat">
      {!msgs.length && <div className="empty"><h2>Hands busy? Just talk.</h2><p>Tap the mic and describe the fault, like “Splendor start nahi ho rahi”.</p></div>}
      {msgs.map(m => <div key={m.id} className={`msg ${m.who}`}><p>{m.text}</p>{m.badge && <small>{m.badge}</small>}</div>)}
      {interim && <div className="msg me ghost"><p>{interim}</p></div>}
      {bill && <div className="bill"><h3>Job card</h3>
        {bill.bill.parts.map((p, i) => <div key={i}><span>{p.name}</span><b>₹{p.price}</b></div>)}
        <div><span>Labour</span><b>₹{bill.bill.labour}</b></div><div className="tot"><span>Total</span><b>₹{bill.bill.total}</b></div>
        <a className="wa" href={bill.wa} target="_blank" rel="noopener noreferrer">Send bill on WhatsApp</a>
        <p className="learn">{L?.new ? 'New fix saved for every mechanic' : `${L?.confirmations} mechanics have now confirmed this fix`}
          {L?.status && <span className={`tag ${L.status}`}>{L.status === 'demo' ? 'Demo data' : L.status}</span>}</p></div>}
      <div ref={endRef} />
    </main>
    {notice && <p className="notice" role="alert">{notice}</p>}
    <footer>
      <div className="qr">{phase !== 'done' && (QR[end?.expects ?? 'open'] ?? []).map(([l, v]) => <button key={l} onClick={() => submit(v)}>{l}</button>)}</div>
      <div className="dock">
        <button className={`mic ${status}`} onClick={mic} aria-label="Microphone"><span className="bars">{[0, 1, 2, 3, 4].map(i => <i key={i} style={{ animationDelay: `${i * 0.12}s` }} />)}</span></button>
        <div className="state">{STATUS[status]}</div>
      </div>
      <form className="type" onSubmit={e => { e.preventDefault(); submit(typed) }}>
        <input value={typed} onChange={e => setTyped(e.target.value)} placeholder="Type instead…" maxLength={500} aria-label="Type a message" />
        <button type="submit">Send</button>
      </form>
      <div className="foot"><button className="ghost" onClick={() => reset()}>New job</button>
        <details><summary>Agent trace ({trace.length})</summary>
          <table><tbody>{trace.map((t, i) => <tr key={i}><td>{i + 1}</td><td>{t.route}</td><td>{t.phase}</td><td>{t.total_ms} ms</td><td>{t.llm_calls} LLM</td></tr>)}</tbody></table></details></div>
    </footer></div>)
}

type Tab = 'garage' | 'jobs' | 'memory'
const TABS: [Tab, string, string][] = [['garage', 'Garage', 'M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3'], ['jobs', 'Jobs', 'M8 4h8l3 3v13H5V7zM9 12h6M9 16h6'], ['memory', 'Memory', 'M4 5h7a3 3 0 0 1 3 3v12a2 2 0 0 0-2-2H4zM20 5h-3a3 3 0 0 0-3 3']]
export default function App() {
  const [tab, setTab] = useState<Tab>('garage')
  return (<>
    <Garage hidden={tab !== 'garage'} />
    {tab === 'jobs' && <JobsScreen />}
    {tab === 'memory' && <MemoryScreen />}
    <nav className="tabs">{TABS.map(([k, l, d]) => <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)} aria-label={l}>
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>{l}</button>)}</nav></>)
}
