export type Lang = 'hinglish' | 'bangla' | 'english'
export type Trade = 'bike' | 'ac'
export type Source = { title: string; url: string }
export type Bill = { parts: { name: string; price: number }[]; labour: number; total: number }
export type Phase = 'intake' | 'diagnose' | 'guide' | 'confirm' | 'jobcard' | 'done'
export type Expects = 'yes_no' | 'open' | 'done' | 'phone' | 'part' | 'approve'
// counted: this job's confirmation was recorded (+1). A bill with nothing learned carries learned: null.
export type Learned = { cause: string | null; new: boolean; confirmations: number; status?: 'demo' | 'verified' | 'unverified'; counted?: boolean }
export type TurnEnd = {
  type: 'turn_end'; turn?: number; phase: Phase; expects: Expects; route: string; llm_calls: number
  first_say_ms: number | null; total_ms: number; lock_wait_ms?: number; recall_ms?: number; llm_first_token_ms?: number | null
  model: string | null; fix: string | null; fix_status?: string | null; step: number | null; steps: number | null; research_ms?: number | null
  saved?: { outcome?: boolean; job?: boolean }
}
export type Fix = { id: string; trade: Trade; model: string | null; model_key?: string | null; symptom: string; cause: string; status: 'demo' | 'verified' | 'unverified'
  source?: string; sources?: string[]; steps?: string[]; checks?: string[]; parts?: { name: string; price?: number }[]
  confirmations?: number; counts_simulated?: boolean; in_review: boolean }
export type ServerEvent =
  | { type: 'say'; text: string }
  | { type: 'research'; query: string; sources: Source[] }
  | { type: 'bill'; bill: Bill; phone: string | null; wa_link: string; learned: Learned | null }
  | TurnEnd
  | { type: 'error'; message: string }
export const API = (import.meta.env.VITE_API_URL as string) || 'http://localhost:8000'
export class TurnError extends Error { constructor(public status: number, public body: any) { super(`turn ${status}`) } }
// The server never goes silent for long inside a turn (model <= 15 s, web search <= 8 s), so a
// request that waits past these limits is dead: fail it, and let Retry replay the same request_id.
export class Timeout extends Error {}
const CREATE_MS = 70000, HEADERS_MS = 20000, STALL_MS = 35000  // creating a job may wake a sleeping free server
async function fetchWithin(url: string, init: RequestInit, ms: number, msg: string): Promise<Response> {
  const ac = new AbortController(), t = setTimeout(() => ac.abort(), ms)
  try { return await fetch(url, { ...init, signal: ac.signal }) }
  catch (e) { if (ac.signal.aborted) throw new Timeout(msg); throw e }
  finally { clearTimeout(t) }
}
export const uuid = () => crypto.randomUUID()
// What the server can do. /health is liveness (no outside calls) and says which features have keys;
// /ready says whether the model key and the database work. null = not reachable (yet).
// A sleeping free server can hold a request for a long time: each check gives up after 12 s.
export type ServerInfo = { ready: boolean; llmKey: boolean; db: boolean; provider: string; research: boolean; embeddings: boolean }
export async function serverInfo(): Promise<ServerInfo | null> {
  try {
    const h = await fetchWithin(`${API}/health`, {}, 12000, 'timeout'); if (!h.ok) return null
    const hj = await h.json()
    const r = await fetchWithin(`${API}/ready`, {}, 12000, 'timeout'); const rj = await r.json().catch(() => ({}))
    return { ready: r.ok, llmKey: !!rj.llm_key, db: !!rj.db, provider: String(hj.llm ?? ''), research: !!hj.research, embeddings: !!hj.embeddings }
  } catch { return null }
}
// Which listed fix a job used. Events carry trade, vehicle and cause but no fix id, so a fix must
// have the same trade and cause AND fit the vehicle: a model-specific fix only matches that model
// (checked even when it is the only candidate); a generic fix (no model) fits any vehicle. An exact
// model match beats a generic one; anything still ambiguous -> no match rather than a wrong one.
const low = (x?: string | null) => (x || '').toLowerCase().trim()
const GENERIC = new Set(['type', 'scooter', 'bike', 'motorcycle', 'plus', 'split', 'inverter', 'window', 'model'])
const words = (x: string) => low(x).split(/[^a-z0-9]+/).filter(w => w.length >= 4 && !GENERIC.has(w))
function fit(f: Fix, vehicle: string): 'generic' | 'exact' | 'other' {
  if (!f.model && !f.model_key) return 'generic'
  if (!vehicle) return 'exact'  // no vehicle named: nothing contradicts the fix's model
  const keys = [low(f.model_key), ...words(f.model ?? '')].filter(Boolean), v = new Set(words(vehicle))
  return low(f.model) === vehicle || keys.some(k => v.has(k) || vehicle.includes(k)) ? 'exact' : 'other'
}
export function matchFix(fixes: Fix[], k: { trade: Trade; cause: string | null; model: string | null }): Fix | undefined {
  if (!k.cause) return undefined
  const v = low(k.model)
  const c = fixes.filter(f => f.trade === k.trade && f.cause === k.cause).map(f => ({ f, m: fit(f, v) })).filter(x => x.m !== 'other')
  const exact = c.filter(x => x.m === 'exact'), generic = c.filter(x => x.m === 'generic')
  if (exact.length === 1) return exact[0].f
  if (exact.length === 0 && generic.length === 1) return generic[0].f
  return undefined
}
export async function fetchFixes(params: Record<string, string>): Promise<Fix[]> {
  const r = await fetch(`${API}/api/fixes?` + new URLSearchParams(params))
  if (!r.ok) throw new Error(`fixes ${r.status}`)
  return (await r.json()).fixes as Fix[]
}
export async function createJob(trade: Trade, lang: Lang) {
  const r = await fetchWithin(`${API}/api/jobs`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ trade, lang }) },
    CREATE_MS, 'The server did not start the job in time. It may still be waking up.')
  if (!r.ok) throw new TurnError(r.status, null)
  return (await r.json()) as { job_id: string; job_token: string; turn: number; greeting: string }
}
export async function* streamTurn(j: { id: string; token: string; turn: number }, text: string, requestId: string): AsyncGenerator<ServerEvent> {
  const r = await fetchWithin(`${API}/api/jobs/${j.id}/turn`, { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Job-Token': j.token },
    body: JSON.stringify({ text, request_id: requestId, turn: j.turn + 1 }) }, HEADERS_MS, 'The server did not answer in time.')
  if (!r.ok) throw new TurnError(r.status, await r.json().catch(() => null))
  const rd = r.body!.getReader(), dec = new TextDecoder(); let buf = ''
  const next = () => new Promise<ReadableStreamReadResult<Uint8Array>>((res, rej) => {
    const t = setTimeout(() => { rd.cancel().catch(() => {}); rej(new Timeout('The server stopped answering mid-reply.')) }, STALL_MS)
    rd.read().then(v => { clearTimeout(t); res(v) }, e => { clearTimeout(t); rej(e) })
  })
  for (;;) {
    const { done, value } = await next(); if (done) break
    buf += dec.decode(value, { stream: true }); let i
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const line = buf.slice(0, i).split('\n').find(l => l.startsWith('data:')); buf = buf.slice(i + 2)
      if (line) try { yield JSON.parse(line.slice(5)) } catch { /* skip */ }
    }
  }
}
