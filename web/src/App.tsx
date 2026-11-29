import { useCallback, useEffect, useRef, useState } from 'react'
import { API, Bill, Expects, Lang, Learned, Phase, Source, Timeout, Trade, TurnEnd, TurnError, createJob, fetchFixes, matchFix, ServerInfo, serverInfo, streamTurn, uuid } from './lib/api'
import { Highlight, JobsScreen, MemoryScreen, VerseView } from './Screens'
import { canListen, cancelSpeech, drain, listen, onMicState, speak, stopListening } from './lib/speech'

type Msg = { id: number; who: 'me' | 'ai' | 'mem'; text: string; badge?: string; warn?: boolean; sources?: Source[]; mem?: Highlight }
type BillData = { bill: Bill; phone: string | null; wa: string; learned: Learned | null }
type Status = 'idle' | 'starting' | 'listening' | 'thinking' | 'speaking'
type MicIssue = 'denied' | 'no-mic' | 'network' | 'unsupported'
type Server = 'checking' | 'waking' | 'ready' | 'demo' | 'nokey' | 'nodb' | 'down'
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms))

const PHASES: { k: Phase; label: string }[] = [
  { k: 'intake', label: 'Problem' }, { k: 'diagnose', label: 'Diagnose' }, { k: 'guide', label: 'Fix' },
  { k: 'confirm', label: 'Check' }, { k: 'jobcard', label: 'Bill' }, { k: 'done', label: 'Done' }]
// [label, text sent]. The text is what the backend's word lists understand in that language.
const QR: Record<Lang, Partial<Record<Expects, [string, string][]>>> = {
  hinglish: { yes_no: [['Haan', 'haan'], ['Nahi', 'nahi'], ['Phir se', 'phir se']], done: [['Ho gaya', 'ho gaya'], ['Phir se', 'phir se']],
    phone: [['Skip', 'skip']], part: [['Naya lagaya', 'naya lagaya'], ['Purana theek kiya', 'purana theek kiya']], approve: [['Haan', 'haan'], ['Nahi', 'nahi']] },
  bangla: { yes_no: [['হ্যাঁ', 'হ্যাঁ'], ['না', 'না'], ['আবার বলো', 'আবার বলো']], done: [['হয়ে গেছে', 'হয়ে গেছে'], ['আবার বলো', 'আবার বলো']],
    phone: [['বাদ দাও', 'বাদ দাও']], part: [['নতুন লাগিয়েছি', 'নতুন লাগিয়েছি'], ['পুরনোটা ঠিক করেছি', 'পুরনোটা ঠিক করেছি']], approve: [['হ্যাঁ', 'হ্যাঁ'], ['না', 'না']] },
  english: { yes_no: [['Yes', 'yes'], ['No', 'no'], ['Say again', 'again']], done: [['Done', 'done'], ['Say again', 'again']],
    phone: [['Skip', 'skip']], part: [['Fitted new', 'new one fitted'], ['Repaired old', 'repaired the old one']], approve: [['Yes', 'yes'], ['No', 'no']] },
}
const FILLER: Record<Lang, string> = { hinglish: 'Achha…', bangla: 'আচ্ছা…', english: 'Okay…' }
const AGAIN: Record<Lang, string> = { hinglish: 'Phir se boliye.', bangla: 'আবার বলুন।', english: 'Please say that again.' }
const STATUS: Record<Status, string> = { idle: canListen ? 'Tap to talk' : 'Type below', starting: 'Starting mic…', listening: 'Listening… tap to stop', thinking: 'Thinking…', speaking: 'Speaking…' }
const MIC_MSG: Record<MicIssue, string> = {
  denied: 'Microphone is blocked. Tap the lock icon next to the web address, allow Microphone, then try again. Or type below.',
  'no-mic': 'No microphone found. Connect one and try again, or type below.',
  network: 'Speech recognition could not connect. Check the internet and try again, or type below.',
  unsupported: 'This browser cannot listen. Use Chrome or Edge, or type below.' }
const SERVER: Record<Server, string> = { checking: 'Connecting…', waking: 'Server waking up…', ready: 'Server ready', demo: 'Demo mode · no API keys',
  nokey: 'Model key not set', nodb: 'Database unavailable · Retry', down: 'Server offline · Retry' }
const RETRYABLE: Server[] = ['down', 'nodb']

function badge(e: TurnEnd): string {
  switch (e.route) {
    case 'fast_yes': case 'fast_no': return `Instant · pre-computed · ${e.total_ms} ms`
    case 'llm': return `1 LLM call · first words ${e.first_say_ms} ms`
    case 'guide_step': return e.phase === 'confirm' ? 'Check' : `Step ${(e.step ?? 0) + 1} / ${e.steps}`
    case 'check_fixed': return 'Check'
    case 'resume_guide': case 'ask_reading': return `Step ${(e.step ?? 0) + 1} / ${e.steps}`
    case 'close_up': return 'Check'
    case 'unsupported': return 'Not supported'
    case 'repair_fixed': return 'Repair confirmed'
    case 'llm_blocked': return 'Safety gate · blocked'
    case 'unsafe_step': return 'Safety gate · step skipped'
    case 'research_offer': return 'Asking before web search'
    case 'research': return `Web search${e.research_ms != null ? ` · ${e.research_ms} ms` : ''}`
    case 'llm_invalid': return 'Retry · nothing changed'
    case 'jobcard': return 'Job card'
    case 'llm_error': case 'llm_down': return 'Network slow · nothing changed'
    case 'closed': return 'Job closed'
    default: return e.route.replace(/_/g, ' ')
  }
}

function Garage({ hidden, onLearned, openVerse }: { hidden: boolean; onLearned: (h: Highlight) => void; openVerse: () => void }) {
  const [lang, setLang] = useState<Lang>('hinglish'); const [trade, setTrade] = useState<Trade>('bike')
  const [msgs, setMsgs] = useState<Msg[]>([]); const [status, setStatus] = useState<Status>('idle')
  const [interim, setInterim] = useState(''); const [end, setEnd] = useState<TurnEnd | null>(null)
  const [bill, setBill] = useState<BillData | null>(null); const [notice, setNotice] = useState('')
  const [failed, setFailed] = useState<{ text: string; msg: string } | null>(null); const [micIssue, setMicIssue] = useState<MicIssue | null>(null)
  const [server, setServer] = useState<Server>('checking'); const [pingN, setPingN] = useState(0); const [micOn, setMicOn] = useState(false)
  const [info, setInfo] = useState<ServerInfo | null>(null)
  const [typed, setTyped] = useState(''); const [trace, setTrace] = useState<TurnEnd[]>([]); const [inflight, setInflight] = useState(false)
  const job = useRef<{ id: string; token: string; turn: number } | null>(null)
  const active = useRef(false), busy = useRef(false), looping = useRef(false), wantMic = useRef(false), pending = useRef<string | null>(null)
  const rid = useRef<{ text: string; id: string } | null>(null), mid = useRef(0), lastModel = useRef<string | null>(null)
  const turnSeq = useRef(0), learnedFor = useRef<unknown>(null)  // turn ownership; job whose 23 -> 24 was shown
  const chatRef = useRef<HTMLElement>(null), inputRef = useRef<HTMLInputElement>(null)
  const phase = end?.phase ?? 'intake'
  const want = (v: boolean) => { wantMic.current = v; setMicOn(v) }

  // Render's free plan sleeps when idle and takes up to a minute to wake: keep checking for 90 s.
  useEffect(() => {
    let stop = false; const t0 = Date.now(); setServer('checking')
    ;(async () => {
      for (;;) {
        const i = await serverInfo()
        if (stop) return
        if (i) { setInfo(i)  // up: say what works and which keys are missing, instead of "offline"
          setServer(i.ready ? (i.provider === 'fake' ? 'demo' : 'ready') : !i.llmKey ? 'nokey' : 'nodb'); return }
        if (stop) return
        if (Date.now() - t0 > 90000) { setServer('down'); return }
        setServer('waking'); await sleep(4000)
      }
    })()
    return () => { stop = true }
  }, [pingN])
  useEffect(() => { const c = chatRef.current; if (c) c.scrollTo({ top: c.scrollHeight, behavior: 'smooth' }) }, [msgs, interim, bill, status])
  useEffect(() => onMicState(s => {
    if (s === 'listening') setStatus('listening')
    else if (s === 'starting') setStatus('starting')
    else if (s === 'idle' && !busy.current) setStatus(wantMic.current ? 'starting' : 'idle')
  }), [])

  useEffect(() => { if (hidden && wantMic.current) { want(false); pending.current = null; stopListening(); setInterim(''); if (!busy.current) setStatus('idle') } }, [hidden])

  const push = (who: Msg['who'], text: string, extra: Partial<Msg> = {}) => { const id = ++mid.current; setMsgs(m => [...m, { id, who, text, ...extra }]); return id }
  const reset = useCallback((n = '') => { turnSeq.current++; learnedFor.current = null; lastModel.current = null; active.current = false; want(false); pending.current = null; stopListening(); cancelSpeech(); job.current = null; rid.current = null
    busy.current = false; setInflight(false); setMsgs([]); setEnd(null); setBill(null); setTrace([]); setInterim(''); setStatus('idle'); setNotice(n); setFailed(null); setMicIssue(null) }, [])

  // After a confirmed repair the +1 is already written (turn_end.saved.outcome): fetch the new count.
  const showLearning = useCallback(async (cause: string, t: Trade, model: string | null, j0: unknown) => {
    for (let i = 0; i < 2; i++) {
      try {
        const f = matchFix(await fetchFixes({ status: 'live', trade: t, limit: '200' }), { trade: t, cause, model })
        if (f?.confirmations != null) {
          if (job.current !== j0 || learnedFor.current === j0) return  // new job, or the bill fallback already showed it
          const h: Highlight = { cause, model: f.model ?? model, trade: t, fixId: f.id, from: f.confirmations - 1, to: f.confirmations, simulated: !!f.counts_simulated, at: Date.now() }
          learnedFor.current = j0; push('mem', '', { mem: h }); onLearned(h); return
        }
      } catch { /* list unavailable: the bill card still shows the count */ }
      await sleep(1500)
    }
  }, [onLearned])

  const sendTurn = useCallback(async (text: string) => {
    if (busy.current || !text) return; busy.current = true; setNotice(''); setFailed(null)
    const my = ++turnSeq.current; setInflight(true)  // a reset (New job) bumps turnSeq: this turn then stops touching state
    let j: typeof job.current = null
    try {
      setStatus('thinking')
      if (!job.current) { const c = await createJob(trade, lang); job.current = { id: c.job_id, token: c.job_token, turn: c.turn }; push('ai', c.greeting); speak(c.greeting, lang) }
      j = job.current; active.current = true; push('me', text); setInterim('')
      if (text.split(/\s+/).length > 3) speak(FILLER[lang], lang)
      if (rid.current?.text !== text) rid.current = { text, id: uuid() }
      let aiId = 0, got = false, src: Source[] | undefined
      for await (const e of streamTurn(job.current!, text, rid.current.id)) {
        if (job.current !== j) break  // "New job" was pressed: drop the rest of this turn
        if (e.type === 'say') { speak(e.text, lang); setStatus('speaking')
          if (!aiId) aiId = push('ai', e.text, { sources: src }); else { const id = aiId; setMsgs(m => m.map(x => x.id === id ? { ...x, text: x.text + ' ' + e.text } : x)) } }
        else if (e.type === 'research') { src = e.sources; const id = aiId; if (id) setMsgs(m => m.map(x => x.id === id ? { ...x, sources: src } : x)) }
        else if (e.type === 'bill') { setBill({ bill: e.bill, phone: e.phone, wa: e.wa_link, learned: e.learned })
          const Lr = e.learned
          // A repair the memory did not have (no matched fix): sent for review, shown in The Verse.
          if (Lr?.new) onLearned({ cause: Lr.cause ?? 'New repair', model: lastModel.current, trade, from: 0, to: 0, simulated: false, at: Date.now(), isNew: true })
          // Existing fix whose list lookup did not land: the bill's count is (count when retrieved) + 1.
          else if (Lr && Lr.cause && Lr.counted !== false && learnedFor.current !== j && Lr.confirmations > 0) {
            learnedFor.current = j
            onLearned({ cause: Lr.cause, model: lastModel.current, trade, from: Lr.confirmations - 1, to: Lr.confirmations, simulated: Lr.status === 'demo', at: Date.now() }) } }
        else if (e.type === 'turn_end') { got = true; if (e.model) lastModel.current = e.model; job.current!.turn = e.turn ?? job.current!.turn + 1; setEnd(e); setTrace(t => [...t, e])
          if (aiId) { const id = aiId, w = /^(llm_blocked|unsafe_step)$/.test(e.route); setMsgs(m => m.map(x => x.id === id ? { ...x, badge: badge(e), warn: w } : x)) }
          if (e.phase === 'done') active.current = false
          if (e.route === 'repair_fixed' && e.fix && e.saved?.outcome) showLearning(e.fix, trade, e.model ?? lastModel.current, j) }
        else if (e.type === 'error') { got = true; setNotice('Something went wrong on that turn. Say it again.'); speak(AGAIN[lang], lang) }
      }
      if (job.current !== j || turnSeq.current !== my) return
      if (got) rid.current = null
      else setFailed({ text, msg: 'Connection dropped before the reply finished.' })  // same request_id: a retry replays
    } catch (x) {
      if (turnSeq.current !== my || (j && job.current !== j)) return
      const s = x instanceof TurnError ? x.status : 0
      if (s === 404) reset('Job expired. Start a new job.')
      else if (s === 401) reset('Session invalid. Start a new job.')
      else if (s === 409) { const t = x instanceof TurnError ? (x.body?.turn ?? x.body?.detail?.turn) : null; if (t != null && job.current) job.current.turn = t; rid.current = null; setNotice('Back in sync. Please say that again.') }
      else if (s === 429) setFailed({ text, msg: 'The server is busy. Wait a few seconds, then retry.' })
      else if (s >= 500) setFailed({ text, msg: `Server error (${s}).` })
      else if (x instanceof Timeout) { setFailed({ text, msg: x.message }); setPingN(n => n + 1) }
      else { setFailed({ text, msg: `Cannot reach the server${server === 'ready' || server === 'demo' ? '' : ' (it may still be waking up)'}.` }); if (server !== 'waking') setPingN(n => n + 1) }
    }
    finally { if (turnSeq.current === my) setInflight(false) }
    if (turnSeq.current !== my) return
    setStatus('speaking'); await drain()
    if (turnSeq.current !== my) return  // New job pressed while the reply was being spoken
    busy.current = false; setStatus(wantMic.current ? 'starting' : 'idle')
  }, [trade, lang, reset, showLearning, server, onLearned])

  // Hands-free loop. It runs only while the user wants the mic on, waits for the reply to finish
  // before listening again (so the mic never hears the app), and never opens a second session.
  const loop = useCallback(async () => {
    if (looping.current) return; looping.current = true; let silent = 0, busyTries = 0
    try {
      while (wantMic.current) {
        while (busy.current) await sleep(150)
        if (!wantMic.current) break
        let text = pending.current ?? ''
        if (text) pending.current = null
        else {
          const r = await listen(lang, setInterim)
          if (pending.current) { text = pending.current; pending.current = null }
          else {
            if (!wantMic.current) break  // stopped by the user: do not restart
            if (r.error === 'denied' || r.error === 'no-mic' || r.error === 'network') { want(false); setMicIssue(r.error); break }
            if (r.error === 'busy') { if (++busyTries > 10) stopListening(); await sleep(300); continue }
            busyTries = 0; text = r.text
            if (!text) { if (++silent >= 4) { want(false); setNotice('Mic paused after a long silence. Tap the mic to talk again.'); break } continue }
          }
        }
        silent = 0; setMicIssue(null)
        await sendTurn(text)
        if (job.current && !active.current) { want(false); break }  // job finished
      }
    } finally { looping.current = false; if (!busy.current) setStatus(wantMic.current ? 'starting' : 'idle') }
  }, [lang, sendTurn])

  const submit = (t: string) => { t = t.trim(); if (!t || busy.current) return; setTyped('')
    if (looping.current) { pending.current = t; stopListening() } else sendTurn(t) }
  const mic = () => {
    if (!canListen) { setMicIssue('unsupported'); return }
    cancelSpeech()
    if (wantMic.current) { want(false); pending.current = null; stopListening(); if (!busy.current) setStatus('idle'); return }
    setMicIssue(null); setNotice(''); want(true); loop()
  }
  const retryTurn = () => { const t = failed?.text; setFailed(null); if (t) submit(t) }

  const pi = PHASES.findIndex(p => p.k === phase)
  const sub = phase === 'guide' && end?.step != null ? `Step ${end.step + 1} of ${end.steps}` : phase === 'confirm' ? 'Is it fixed?' : phase === 'intake' ? 'Describe the fault' : phase === 'jobcard' ? 'Bill being drafted' : phase === 'done' ? 'All complete' : end?.model ?? ''
  const L = bill?.learned
  const learnt = !!L && (L.new || L.counted !== false)  // the bill only claims learning that happened
  const qr = phase !== 'done' ? (QR[lang][end?.expects ?? 'open'] ?? []) : []

  return (<div className={'app garage' + (job.current ? ' injob' : '') + (hidden ? ' hide' : '')}>
    <header>
      <div className="brand"><span className="logo">R</span><div><h1>RepairVerse</h1><p>Raju Motors · Ranchi</p></div></div>
      <button className={`pill ${server}`} onClick={() => RETRYABLE.includes(server) && setPingN(n => n + 1)} disabled={!RETRYABLE.includes(server)} title={RETRYABLE.includes(server) ? 'Check again' : undefined}>{SERVER[server]}</button>
    </header>
    <div className="opts">
      <select value={lang} disabled={!!job.current} onChange={e => setLang(e.target.value as Lang)} aria-label="Language"><option value="hinglish">Hinglish</option><option value="bangla">বাংলা</option><option value="english">English</option></select>
      <select value={trade} disabled={!!job.current} onChange={e => setTrade(e.target.value as Trade)} aria-label="Trade"><option value="bike">Bike</option><option value="ac">AC</option></select>
    </div>
    <section className="steps" aria-label="Job progress">
      <ol>{PHASES.map((p, i) => <li key={p.k} className={i < pi ? 'past' : i === pi ? 'now' : ''}><i />{p.label}</li>)}</ol>
      <p className="sub">{sub}{phase === 'guide' && end?.fix ? <em> · {end.fix}</em> : null}</p>
    </section>
    <main className="chat" ref={chatRef}>
      {!msgs.length && <div className="empty"><h2>Hands busy? Just talk.</h2><p>Tap the mic and describe the fault, like “Splendor start nahi ho rahi”.</p>
        {server === 'waking' && <p className="mu">The free server sleeps when idle. The first start can take up to a minute.</p>}
        {server === 'demo' && <p className="keynote">Running without API keys: the assistant uses scripted answers and built-in demo data. Add keys to <code>.env</code> for the real model (see <code>.env.example</code>).</p>}
        {server === 'nokey' && <p className="keynote">Model key not set, so the assistant can't answer yet. Add <code>GROQ_API_KEY</code> to <code>.env</code>, or set <code>LLM_PROVIDER=fake</code> for the scripted demo.</p>}
        {server === 'nodb' && <p className="keynote">The database is not reachable. Check <code>SUPABASE_URL</code> and <code>SUPABASE_SECRET_KEY</code>, or leave them empty to use the built-in demo data.</p>}
        {info && (server === 'ready' || server === 'demo') && !info.research && <p className="mu">Web search: key not set.</p>}</div>}
      {msgs.map(m => m.who === 'mem' && m.mem ? (
        <div key={m.id} className="memup" role="status">
          <div className="memtop"><span className="dot" /><b>Repair memory updated</b></div>
          <p className="mcause">{m.mem.model ? `${m.mem.model} · ` : ''}{m.mem.cause}</p>
          <div className="mcount"><s>{m.mem.from}</s><span>→</span><b>{m.mem.to}</b><small>mechanics have confirmed this fix</small></div>
          <div className="mfoot">{m.mem.simulated && <span className="tag demo">Demo data · sample count</span>}<button className="ghost" onClick={openVerse}>See it in The Verse ↗</button></div>
        </div>) : (
        <div key={m.id} className={`msg ${m.who}`}><p>{m.text}</p>
          {!!m.sources?.length && <p className="src">Web (unverified): {m.sources.filter(s => /^https?:\/\//i.test(s.url)).map((s, i) => <a key={i} href={s.url} target="_blank" rel="noopener noreferrer">{s.title || s.url}</a>)}</p>}
          {m.badge && <small className={m.warn ? 'warn' : undefined}>{m.badge}</small>}</div>))}
      {status === 'thinking' && <div className="msg ai typing" aria-label="Thinking"><i /><i /><i /></div>}
      {interim && <div className="msg me ghost"><p>{interim}</p></div>}
      {bill && <div className="bill"><h3>Job card</h3>
        {bill.bill.parts.map((p, i) => <div key={i}><span>{p.name}</span><b>₹{p.price}</b></div>)}
        <div><span>Labour</span><b>₹{bill.bill.labour}</b></div><div className="tot"><span>Total</span><b>₹{bill.bill.total}</b></div>
        <a className="wa" href={bill.wa} target="_blank" rel="noopener noreferrer">Send bill on WhatsApp</a>
        {learnt && L && <><p className="learn">{L.new ? 'New fix sent for expert review' : `${L.confirmations} mechanics have now confirmed this fix`}
          {L.status && <span className={`tag ${L.status}`}>{L.status === 'demo' ? 'Demo data' : L.status}</span>}</p>
        <button className="verse-bill-link" onClick={openVerse}>See your contribution in The Verse ↗</button></>}</div>}
    </main>
    <footer>
      {micIssue && <div className="notice" role="alert"><p>{MIC_MSG[micIssue]}</p><div className="acts">
        {micIssue !== 'unsupported' && <button onClick={mic}>Try again</button>}
        <button className="ghost" onClick={() => { setMicIssue(null); inputRef.current?.focus() }}>Type instead</button></div></div>}
      {failed && <div className="notice" role="alert"><p>{failed.msg}</p><div className="acts"><button onClick={retryTurn}>Retry</button>
        <button className="ghost" onClick={() => setFailed(null)}>Dismiss</button></div></div>}
      {notice && <p className="notice info" role="status">{notice}</p>}
      {!!qr.length && <div className="qr">{qr.map(([l, v]) => <button key={l} onClick={() => submit(v)}>{l}</button>)}</div>}
      <div className="dock">
        <div className="state" aria-live="polite">{STATUS[status]}</div>
        <button className={`mic ${status}${micOn ? ' on' : ''}`} onClick={mic} aria-pressed={micOn} aria-label={micOn ? 'Stop listening' : 'Start listening'}>
          <span className="bars">{[0, 1, 2, 3, 4].map(i => <i key={i} style={{ animationDelay: `${i * 0.12}s` }} />)}</span></button>
        <button className="ghost newjob" onClick={() => { if (!inflight) reset() }} disabled={inflight} title={inflight ? 'Wait for this reply to finish' : undefined}>New job</button>
      </div>
      <form className="type" onSubmit={e => { e.preventDefault(); submit(typed) }}>
        <input ref={inputRef} value={typed} onChange={e => setTyped(e.target.value)} placeholder="Type instead…" maxLength={500} aria-label="Type a message" />
        <button type="submit">Send</button>
      </form>
      <details className="trace"><summary>Agent trace ({trace.length})</summary>
        <div className="tw"><table><tbody>{trace.map((t, i) => <tr key={i}><td>{i + 1}</td><td>{t.route}</td><td>{t.phase}</td><td>{t.total_ms} ms</td><td>{t.llm_calls} LLM</td></tr>)}</tbody></table></div></details>
    </footer></div>)
}

type Tab = 'garage' | 'jobs' | 'memory'
const TABS: [Tab, string, string][] = [['garage', 'Garage', 'M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3'], ['jobs', 'Jobs', 'M8 4h8l3 3v13H5V7zM9 12h6M9 16h6'], ['memory', 'The Verse', 'M12 3v4M4 9l5 3M20 9l-5 3M12 16v5M12 7a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM2 7h4v4H2zM18 7h4v4h-4zM10 19h4v3h-4z']]
export default function App() {
  const [tab, setTab] = useState<Tab>('garage'); const [hl, setHl] = useState<Highlight | null>(null); const [view, setView] = useState<VerseView>('overview')
  const openVerse = useCallback(() => { setView('overview'); setTab('memory') }, [])
  return (<>
    <Garage hidden={tab !== 'garage'} onLearned={setHl} openVerse={openVerse} />
    {tab === 'jobs' && <JobsScreen />}
    {tab === 'memory' && <MemoryScreen highlight={hl} view={view} setView={setView} />}
    <nav className="tabs">{TABS.map(([k, l, d]) => <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)} aria-label={l}>
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>{l}</button>)}</nav></>)
}
