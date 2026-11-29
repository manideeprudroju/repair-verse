import type { Lang } from './api'
const LC: Record<Lang, string> = { hinglish: 'hi-IN', bangla: 'bn-IN', english: 'en-IN' }
const SR: any = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition
export const canListen = !!SR
let chain: Promise<void> = Promise.resolve(), gen = 0
// Chrome on Android can skip the end event (more often for utterances it garbage-collected):
// keep a reference, and do not wait forever for an end event that never comes.
let live: SpeechSynthesisUtterance | null = null

// Speech recognition with explicit states. Only one session can exist at a time: listen() refuses
// while another session is starting, listening or stopping, and a stopped session never restarts
// by itself (the caller decides). "listening" is set from the browser's own start event, so the
// UI only says "Listening" when the mic is really open.
export type MicState = 'idle' | 'starting' | 'listening' | 'stopping'
export type ListenError = '' | 'no-speech' | 'aborted' | 'busy' | 'denied' | 'no-mic' | 'network'
let rec: any = null, micState: MicState = 'idle', finish: ((err?: ListenError) => void) | null = null
const micListeners = new Set<(s: MicState) => void>()
const setMic = (s: MicState) => { micState = s; micListeners.forEach(f => f(s)) }
export const getMicState = () => micState
export const onMicState = (f: (s: MicState) => void) => { micListeners.add(f); return () => { micListeners.delete(f) } }
const ERR: Record<string, ListenError> = { 'not-allowed': 'denied', 'service-not-allowed': 'denied', 'audio-capture': 'no-mic',
  network: 'network', aborted: 'aborted', 'no-speech': 'no-speech' }

export function listen(lang: Lang, onInterim: (t: string) => void): Promise<{ text: string; error: ListenError }> {
  return new Promise(res => {
    if (!SR) return res({ text: '', error: 'no-mic' })
    if (micState !== 'idle') return res({ text: '', error: 'busy' })
    const r = new SR(); r.lang = LC[lang]; r.continuous = false; r.interimResults = true
    let fin = '', err: ListenError = '', done = false
    finish = (e?: ListenError) => {
      if (done) return; done = true; if (e) err = e
      if (rec === r) { rec = null; finish = null }
      onInterim(''); setMic('idle')
      res(err ? { text: '', error: err } : { text: fin.trim(), error: fin.trim() ? '' : 'no-speech' })
    }
    const end = finish
    r.onstart = () => { if (micState === 'starting') setMic('listening') }
    r.onresult = (e: any) => { let t = ''; fin = ''; for (const x of e.results) { t += x[0].transcript; if (x.isFinal) fin += x[0].transcript } onInterim(fin ? '' : t) }
    r.onerror = (e: any) => { const m = ERR[e.error] ?? 'no-speech'; if (!err || m === 'denied') err = m }
    r.onend = () => end()
    rec = r; setMic('starting')
    try { r.start() } catch { end('busy') }
  })
}
// Stop = abort the open session and discard what it heard. If the browser never sends its end
// event, the session is closed anyway after 1.5 s so a new one can start.
export const stopListening = () => {
  if (!rec || micState === 'idle') return
  const r = rec, f = finish; setMic('stopping')
  try { r.abort() } catch { /* */ }
  setTimeout(() => { if (rec === r) f?.('aborted') }, 1500)
  if (f) { const orig = r.onend; r.onend = () => { f('aborted'); orig?.() } }
}

// Voice choice: the best installed voice for the language. Edge's "Online (Natural)" voices are
// neural and much clearer than the default ones, so they win; then Google's; then anything else.
// Hinglish is written in Latin script, so an Indian-English voice is an acceptable fallback;
// Bengali script needs a Bengali voice (no voice: the reply is shown, not spoken).
let voices: SpeechSynthesisVoice[] = []
const loadVoices = () => { try { voices = window.speechSynthesis?.getVoices() ?? [] } catch { voices = [] } }
if (typeof window !== 'undefined' && window.speechSynthesis) {
  loadVoices()
  try { speechSynthesis.addEventListener('voiceschanged', loadVoices) } catch { /* */ }
  try { speechSynthesis.cancel() } catch { /* */ }  // clear a queue left stuck by a reload mid-sentence
}
const FALLBACK: Record<string, string[]> = { 'hi-IN': ['hi-in', 'hi', 'en-in', 'en'], 'bn-IN': ['bn-in', 'bn'], 'en-IN': ['en-in', 'en'] }
const norm = (l?: string) => (l || '').replace('_', '-').toLowerCase()
const score = (v: SpeechSynthesisVoice) => (/natural|neural/i.test(v.name || '') ? 4 : 0) + (/google/i.test(v.name || '') ? 2 : 0) + (/online/i.test(v.name || '') ? 1 : 0)
export function pickVoice(lang: string): SpeechSynthesisVoice | null | undefined {
  if (!voices.length) loadVoices()
  if (!voices.length) return undefined  // list not available: let the browser pick by lang
  for (const want of FALLBACK[lang] ?? [norm(lang)]) {
    const c = voices.filter(v => want.includes('-') ? norm(v.lang) === want : norm(v.lang) === want || norm(v.lang).startsWith(want + '-'))
    if (c.length) return c.sort((a, b) => score(b) - score(a))[0]
  }
  return null  // no voice for this language
}

export function speak(text: string, lang: Lang) {
  if (!window.speechSynthesis) return
  const u = new SpeechSynthesisUtterance(text)
  u.lang = /[\u0980-\u09FF]/.test(text) ? 'bn-IN' : lang === 'english' ? 'en-IN' : 'hi-IN'
  const v = pickVoice(u.lang)
  if (v === null) return
  if (v) { u.voice = v; u.lang = v.lang }
  const g = gen
  chain = chain.then(() => g !== gen ? undefined : new Promise<void>(r => {
    // After 1.5 s, if the engine has gone quiet without an end event, move on. Hard cap in case
    // `speaking` itself gets stuck.
    const t0 = Date.now(), cap = 4000 + text.length * 120
    const t = setInterval(() => { const el = Date.now() - t0
      if (el > cap || (el > 1500 && !speechSynthesis.speaking && !speechSynthesis.pending)) done() }, 300)
    function done() { clearInterval(t); if (live === u) live = null; r() }
    u.onend = u.onerror = done; live = u; speechSynthesis.speak(u)
  }))
}
export const drain = () => chain
export const cancelSpeech = () => { gen++; chain = Promise.resolve(); live = null; window.speechSynthesis?.cancel() }
