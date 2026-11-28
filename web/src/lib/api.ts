export type Lang = 'hinglish' | 'bangla' | 'english'
export type Trade = 'bike' | 'ac'
export type Bill = { parts: { name: string; price: number }[]; labour: number; total: number }
export type Phase = 'intake' | 'diagnose' | 'guide' | 'confirm' | 'jobcard' | 'done'
export type Expects = 'yes_no' | 'open' | 'done' | 'phone' | 'part' | 'approve'
export type Learned = { cause: string | null; new: boolean; confirmations: number; status?: 'demo' | 'verified' | 'unverified' }
export type TurnEnd = {
  type: 'turn_end'; turn?: number; phase: Phase; expects: Expects; route: string; llm_calls: number
  first_say_ms: number | null; total_ms: number; lock_wait_ms?: number; recall_ms?: number; llm_first_token_ms?: number | null
  model: string | null; fix: string | null; step: number | null; steps: number | null
}
export type ServerEvent =
  | { type: 'say'; text: string }
  | { type: 'bill'; bill: Bill; phone: string | null; wa_link: string; learned: Learned }
  | TurnEnd
  | { type: 'error'; message: string }
export const API = (import.meta.env.VITE_API_URL as string) || 'http://localhost:8000'
export class TurnError extends Error { constructor(public status: number, public body: any) { super(`turn ${status}`) } }
export const uuid = () => crypto.randomUUID()
export async function ping(): Promise<boolean> { try { return (await fetch(`${API}/ready`)).ok } catch { return false } }
export async function createJob(trade: Trade, lang: Lang) {
  const r = await fetch(`${API}/api/jobs`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ trade, lang }) })
  if (!r.ok) throw new TurnError(r.status, null)
  return (await r.json()) as { job_id: string; job_token: string; turn: number; greeting: string }
}
export async function* streamTurn(j: { id: string; token: string; turn: number }, text: string, requestId: string): AsyncGenerator<ServerEvent> {
  const r = await fetch(`${API}/api/jobs/${j.id}/turn`, { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Job-Token': j.token },
    body: JSON.stringify({ text, request_id: requestId, turn: j.turn + 1 }) })
  if (!r.ok) throw new TurnError(r.status, await r.json().catch(() => null))
  const rd = r.body!.getReader(), dec = new TextDecoder(); let buf = ''
  for (;;) {
    const { done, value } = await rd.read(); if (done) break
    buf += dec.decode(value, { stream: true }); let i
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const line = buf.slice(0, i).split('\n').find(l => l.startsWith('data:')); buf = buf.slice(i + 2)
      if (line) try { yield JSON.parse(line.slice(5)) } catch { /* skip */ }
    }
  }
}
