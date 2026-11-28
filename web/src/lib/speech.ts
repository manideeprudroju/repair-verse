import type { Lang } from './api'
const LC: Record<Lang, string> = { hinglish: 'hi-IN', bangla: 'bn-IN', english: 'en-IN' }
const SR: any = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition
export const canListen = !!SR
let rec: any = null, chain: Promise<void> = Promise.resolve()
export function listen(lang: Lang, onInterim: (t: string) => void): Promise<{ text: string; denied: boolean }> {
  return new Promise(res => {
    if (!SR) return res({ text: '', denied: true })
    const r = new SR(); r.lang = LC[lang]; r.continuous = false; r.interimResults = true
    let fin = '', denied = false
    r.onresult = (e: any) => { let t = ''; fin = ''; for (const x of e.results) { t += x[0].transcript; if (x.isFinal) fin += x[0].transcript } onInterim(fin ? '' : t) }
    r.onerror = (e: any) => { denied = e.error === 'not-allowed' }
    r.onend = () => res({ text: fin.trim(), denied }); rec = r
    try { r.start() } catch { res({ text: '', denied: false }) }
  })
}
export const stopListening = () => { try { rec?.abort() } catch { /* */ } }
export function speak(text: string, lang: Lang) {
  if (!window.speechSynthesis) return
  const u = new SpeechSynthesisUtterance(text)
  u.lang = /[\u0980-\u09FF]/.test(text) ? 'bn-IN' : lang === 'english' ? 'en-IN' : 'hi-IN'
  chain = chain.then(() => new Promise<void>(r => { u.onend = u.onerror = () => r(); speechSynthesis.speak(u) }))
}
export const drain = () => chain
export const cancelSpeech = () => { chain = Promise.resolve(); window.speechSynthesis?.cancel() }
