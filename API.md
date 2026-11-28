# RepairVerse API reference (for the UI)

Everything the app needs, with real responses captured from the running server.
Interactive version: open `<API_URL>/docs` in a browser (lists every endpoint, lets you try them).

- **Base URL:** `http://localhost:8000` locally, the Render URL in production. In the UI, set `VITE_API_URL`.
- **CORS:** the API only answers browsers from the origins in its `CORS_ORIGINS` setting
  (`http://localhost:5173` by default; add the Vercel URL on Render).
- **Auth:** none, except one header on per-job calls: `X-Job-Token` (returned when the job is created).
- **Ready-made client:** `web/src/lib/api.ts` (`JobSession`, `fetchFixes`, `fetchJobs`, `refreshAfterTurn`)
  already implements everything below, including retries.

| Method | Path | Token | What it is for |
|---|---|---|---|
| GET | `/health` | - | Is the server up (uptime pinger) |
| GET | `/ready` | - | Database and model key working. Call on app open; show "waking up" until 200 |
| POST | `/api/jobs` | - | Start a repair job |
| POST | `/api/jobs/{job_id}/turn` | yes | Send what the mechanic said; the reply **streams back** |
| GET | `/api/jobs/{job_id}` | yes | Current state of one job (live job panel, or after a 409) |
| GET | `/api/fixes` | - | Repair memory screen |
| GET | `/api/jobs` | - | Jobs and bills screen |

---

## GET /health

```json
{"ok": true, "llm": "groq", "model": "openai/gpt-oss-120b", "db": "supabase", "embeddings": true, "research": true}
```

## GET /ready

`200` when usable, `503` when the database or the model key is not working. Render's free server can take
up to a minute to wake up, so keep calling it (every few seconds) with a "Server waking up" message.

```json
{"ready": true, "llm_key": true, "embeddings": true, "db": true}
```

---

## POST /api/jobs: start a job

Request (both fields optional):

```json
{"trade": "bike", "lang": "hinglish"}
```

`trade`: `bike` | `ac`. `lang`: `hinglish` | `bangla` | `english`.

Response:

```json
{
  "job_id": "494fffc4-3fe6-448a-89c6-234ffb615e05",
  "job_token": "40be3833bd73e1e773820cf71c28f728",
  "greeting": "Namaste! Kaunsi gaadi hai aur kya problem hai, bataiye.",
  "turn": 0
}
```

Speak `greeting`, keep `job_id`, `job_token` and `turn`. Errors: `429` too many jobs from this device, `503` server busy.

---

## POST /api/jobs/{job_id}/turn: one utterance

Headers: `Content-Type: application/json`, `X-Job-Token: <job_token>`

```json
{"text": "Bhai Splendor start nahi ho rahi, kick se bhi nahi", "request_id": "6f1c...-uuid", "turn": 1}
```

| Field | Rule |
|---|---|
| `text` | 1-500 characters, the final speech transcript |
| `request_id` | a new `crypto.randomUUID()` per utterance. **Keep the same one if you retry this utterance** |
| `turn` | last `turn_end.turn` + 1 (first turn = 1) |

### The response is a stream (Server-Sent Events)

Content type `text/event-stream`. Each event is one line `data: {json}` followed by a blank line.
Read it with `fetch` + a stream reader (`EventSource` cannot POST). Real example:

```text
data: {"type": "say", "text": "Samajh gaya."}

data: {"type": "say", "text": "Fuel knob ON pe hai aur tank mein petrol hai?"}

data: {"type": "turn_end", "turn": 1, "phase": "diagnose", "expects": "yes_no", "route": "llm", "llm_calls": 1, "first_say_ms": 10, "lock_wait_ms": 0, "recall_ms": 0, "llm_first_token_ms": 0, "research_ms": null, "model": "Hero Splendor Plus", "fix": null, "fix_status": null, "step": null, "steps": null, "persisted": true, "saved": {}, "total_ms": 13}
```

### Event types

| `type` | When | What the UI does |
|---|---|---|
| `say` | one per sentence, as soon as it is ready | speak it (queue) and add it to the assistant bubble |
| `research` | after the mechanic agreed to a web search | show `sources` under the reply as "Web (unverified)" links |
| `bill` | once, on the final "haan" of the bill | show the bill card and the "Open in WhatsApp" button (`wa_link`) |
| `turn_end` | **last event of every turn** | save `turn`, update screen from it, then listen again |
| `error` | the turn failed | show "say it again" (new utterance = new `request_id`) |

`research` event:

```json
{"type": "research", "query": "Hero Splendor Plus speedometer ... problem cause fix India",
 "sources": [{"title": "Speedometer cable problems in bikes", "url": "https://example.com/..."}]}
```

`bill` event (real, `wa_link` shortened):

```json
{"type": "bill",
 "bill": {"parts": [{"name": "Spark plug", "price": 120}], "labour": 100, "total": 220},
 "phone": "9876543210",
 "wa_link": "https://wa.me/919876543210?text=%2ARaju%20Auto%20Works%2A%20-%20Repair%20bill...",
 "learned": {"cause": "Spark plug pe carbon jama hai ...", "new": false, "status": "demo", "confirmations": 24}}
```

- `wa_link` opens WhatsApp with the bill typed out; the mechanic presses send. Label the button "Open in WhatsApp".
- `phone` is `null` if he skipped the number.
- `learned.new: true` → "New fix sent for expert review". Otherwise "`confirmations` confirmed jobs for this fix",
  and when `status` is `demo` add "the count is simulated demo data".

### turn_end fields

| Field | Values | Use it for |
|---|---|---|
| `turn` | number | send `turn + 1` next time |
| `phase` | `intake` `diagnose` `guide` `confirm` `jobcard` `done` | progress bar; `done` = show the bill card / New job |
| `expects` | `yes_no` `open` `done` `part` `phone` `approve` | quick-reply buttons (see below) |
| `route` | `fast_yes` `fast_no` `llm` `guide_step` `clarify` `nudge` `repair_fixed` `jobcard` `research_offer` `research` `unsafe_step` `llm_blocked` `llm_invalid` `llm_error` `llm_escalate` `repeat` `resume_fix` `closed` | the small badge (agent trace) |
| `llm_calls` | 0, 1 or 2 | badge: "INSTANT" when 0 |
| `first_say_ms`, `total_ms`, `lock_wait_ms`, `recall_ms`, `llm_first_token_ms`, `research_ms` | ms or null | agent trace / latency |
| `model` | e.g. "Hero Splendor Plus" or null | live job panel |
| `fix`, `fix_status` | cause text, `demo`/`verified`/`unverified` | live job panel |
| `step`, `steps` | step index from 0, total steps | "Step 2/5" while `phase` is `guide` |
| `persisted` | true/false | false = save failed (job still works) |
| `saved` | `{}`, `{"outcome": true}`, `{"job": true}` | refetch repair memory (`outcome`) or jobs (`job`) now |

Quick replies by `expects` (label → text to send as `text`):

| `expects` | Buttons |
|---|---|
| `yes_no` | Haan → `haan`, Nahi → `nahi`, Phir se → `phir se` |
| `done` | Ho gaya → `ho gaya`, Phir se → `phir se` |
| `part` | Naya lagaya → `naya lagaya`, Purana theek kiya → `purana hi theek kiya` |
| `phone` | Skip number → `skip` |
| `approve` | Haan, bhejo → `haan`, Nahi, badlo → `nahi` |
| `open` | none (mechanic speaks) |

### Errors on /turn

| Status | Body (real) | What to do |
|---|---|---|
| 401 | `{"detail": "Missing or wrong X-Job-Token for this job."}` | job expired: start a new job |
| 404 | `{"detail": "Unknown job"}` | same |
| 409 | `{"detail": "Stale or out-of-order turn. Resync and resend.", "turn": 1}` | **don't resend**: GET the job, set `turn`/phase from it, ask the mechanic to say it again |
| 422 | `{"detail": [{"type": "missing", "loc": ["body", "request_id"], ...}]}` | bug in the request: `text`, `request_id`, `turn` are all required |
| 429 | `{"detail": "Too many requests. Slow down a little."}` | wait a few seconds |

**Retries:** if the connection drops, or the stream ends without `turn_end`, resend the **same** `request_id` and `turn`.
The server replays that turn from its first event (skip the events you already handled), so a retried "ho gaya" never runs twice.

---

## GET /api/jobs/{job_id}: one job's state

Header `X-Job-Token`. Real response:

```json
{
  "phase": "diagnose", "expects": "yes_no", "model_name": "Hero Splendor Plus",
  "complaint": "Bhai Splendor start nahi ho rahi, kick se bhi nahi", "diagnosis": "...",
  "step_idx": null, "bill": null,
  "history": [{"role": "assistant", "text": "Namaste! ..."}, {"role": "mechanic", "text": "Bhai Splendor ..."}],
  "facts": ["Mechanic said: Bhai Splendor start nahi ho rahi, kick se bhi nahi"],
  "turn": 1, "inflight": 0, "last_request_id": "01dab10a-...", "fix": null,
  "candidates": ["Bike start nahi ho rahi, kick se bhi nahi, petrol tank mein hai", "Self start kaam nahi kar raha, ..."]
}
```

`candidates` = the fixes the search found, best first (show as a ranked list in the live job panel).

---

## GET /api/fixes: repair memory

Query (all optional): `trade` (`bike`|`ac`), `model` (any spelling: "Splendor Plus" → splendor + any-model fixes),
`status` (`live` default | `review` | `all`), `q` (search words), `limit` (default 50).

```json
{"fixes": [{
  "id": "326f4186-...", "trade": "bike", "model": "Splendor Plus", "model_key": "splendor",
  "symptom": "Self start kaam nahi kar raha, kick se start ho jaati hai",
  "cause": "Battery kamzor hai ya battery terminal dheele / zang lage hue hain",
  "status": "demo", "source": null, "sources": [], "created_at": null,
  "checks": ["Horn bajao, awaaz kamzor ya dheemi hai?", "..."],
  "steps": ["Ignition band karo. Battery cover kholo.", "..."],
  "parts": [{"name": "Battery 12V (agar charge na pakde)", "price": 1400}], "labour_inr": 100,
  "safety_tags": ["battery"], "confirmations": 31, "failures": 0,
  "counts_simulated": true, "in_review": false
}]}
```

- `counts_simulated: true` → write "simulated demo count" next to the number.
- `in_review: true` (only with `status=review`/`all`) → the fix has **no** steps/checks/parts/counts in the response:
  show symptom, cause, `sources` links and a "Pending review" badge.
- `503` = database unreachable: keep the last list, offer retry.

## GET /api/jobs: jobs and bills

Query: `status` (`billed` default | `open` | `all`), `limit` (default 20). Newest first. Real response:

```json
{"jobs": [{
  "id": "b0363e45-...", "trade": "bike", "status": "billed", "phase": "done",
  "vehicle": "Hero Splendor Plus", "complaint": "Bhai Splendor start nahi ho rahi, kick se bhi nahi",
  "diagnosis": "...", "bill": {"parts": [{"name": "Spark plug", "price": 120}], "labour": 100, "total": 220},
  "created_at": "2026-11-28T16:44:01Z", "closed_at": "2026-11-28T16:44:01Z",
  "share_link": "https://wa.me/?text=%2ARaju%20Auto%20Works%2A..."
}]}
```

Demo data only: no phone number or part of one appears anywhere, so `share_link` opens WhatsApp and the
mechanic picks the contact. `503` = database unreachable.

**When to refresh these two screens:** on every `turn_end`, look at `saved`. `{"outcome": true}` → refetch
`/api/fixes` (the count went 23 → 24). `{"job": true}` → refetch `/api/jobs` (the new bill is there). If a value is
`false`, the write was slow: retry a few times, 1.5 s apart. `refreshAfterTurn()` in `api.ts` does this.

---

## Minimal stream reader (if you don't use api.ts)

```ts
const r = await fetch(`${API}/api/jobs/${jobId}/turn`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json', 'X-Job-Token': token },
  body: JSON.stringify({ text, request_id: requestId, turn: lastTurn + 1 }),
})
const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader()
let buf = ''
for (;;) {
  const { value, done } = await reader.read()
  if (done) break                       // ended without turn_end = failed turn: retry same request_id
  buf += value
  let i
  while ((i = buf.indexOf('\n\n')) >= 0) {
    const line = buf.slice(0, i).trim()
    buf = buf.slice(i + 2)
    if (!line.startsWith('data:')) continue
    const ev = JSON.parse(line.slice(5))
    if (ev.type === 'say') speak(ev.text)
    if (ev.type === 'turn_end') { lastTurn = ev.turn; /* update screen */ }
  }
}
```
