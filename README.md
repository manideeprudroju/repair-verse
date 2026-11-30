# RepairVerse

**A hands-free voice assistant for India's independent mechanics.** A mechanic describes the fault out loud in Hinglish or Bangla. RepairVerse asks one diagnostic question at a time and draws on fixes from a shared knowledge base. It talks the mechanic through the repair step by step and prepares the customer's bill in WhatsApp. Every repair the mechanic confirms is recorded against the fix that was used, which lifts that fix in the search for the next mechanic with the same fault. That growing, shared repair memory is **the Verse**.

Built for the Scaler × Wispr Flow hackathon by Anirban, Manideep and Rathan. Demo trades: two-wheelers (Hero Splendor is the hero flow) and inverter split ACs.

> Live demo: `https://repairverse-five.vercel.app` · Video: `https://youtu.be/_VvZH1tyU8w`

## Why

A roadside mechanic's hands are covered in grease, so typing into a phone doesn't work. What he knows is in his head, and the shop down the road solved the same fault yesterday. RepairVerse makes that shared knowledge speakable.

## The Verse: shared repair memory

One mechanic's fix becomes every mechanic's edge. The knowledge base is built from confirmed repairs, not from manuals:

1. **A repair is confirmed.** The mechanic says the vehicle runs again ("haan, chal gayi"). The outcome is recorded against the fix that was used, once per job, before any bill.
2. **The fix ranks higher.** Recall ranks fixes by their success record, so confirmations raise a fix in the search for the next mechanic who describes the same fault. Failures count against it.
3. **New knowledge waits for review.** When a mechanic fixes something the memory didn't have (or uses steps from the web), the steps are saved as `unverified` with their sources and are never used for live guidance until an expert reviews them.

In the app, the moment a repair is confirmed a **"Repair memory updated: 23 → 24"** card appears in the chat. **The Verse** tab then shows:

- **Your workshop**: the contribution you just made, with the real count from the database.
- **Repair library**: the actual knowledge base: every fix with its confirmation count, checks and numbered steps, and a *Pending review* list with source links for unverified fixes.
- **The national vision**: a map of how a network of workshops across India would share fixes. This part is an illustration, labelled *Simulated* in the app.

The seed fixes' counts (e.g. 23 for the Splendor spark-plug fix) are demo data and are labelled as such everywhere they appear. The +1 from a confirmed job is real.

## How it works

```mermaid
%%{init: {"theme": "base", "flowchart": {"rankSpacing": 40, "nodeSpacing": 28, "curve": "basis"}, "themeVariables": {"fontFamily": "Segoe UI, Helvetica, Arial, Liberation Sans, Inter, sans-serif", "fontSize": "15px", "primaryColor": "#ffffff", "primaryTextColor": "#1f2328", "primaryBorderColor": "#57606a", "lineColor": "#6e7781", "textColor": "#1f2328", "edgeLabelBackground": "#ffffff"}}}%%
flowchart TD
    M([Mechanic speaks]) --> STT[Speech to text<br/>Web Speech API]
    STT --> O{{Orchestrator<br/>phase-aware rules}}
    O -- "clear haan / nahi" --> B[Pre-computed answer<br/>0 LLM calls]
    O -- "ho gaya" --> G[Guide: next stored step<br/>0 LLM calls]
    O -- "new info" --> R[(Recall<br/>pgvector + full-text + RRF<br/>relevance-gated)]
    O -- "explicit: fixed" --> J[JobCard: parts used,<br/>labour, number, approval<br/>0 LLM calls]
    O -. "fixed / not fixed" .-> C[(Outcome: +1 success or failure<br/>new fixes go to review)]
    R --> D[Diagnosis agent<br/>1 streamed LLM call<br/>typed + validated]
    R -. "no match" .-> W{{Ask first:<br/>search the internet?}}
    W -- haan --> T[Tavily web search<br/>results marked unverified]
    T --> D
    W -- nahi --> D
    B & G & D & J --> S[Safety gate<br/>blocks speech AND progress]
    S --> TTS([Spoken reply])

    classDef voice   fill:#ddf4ff,stroke:#0969da,color:#0a3069,stroke-width:2px
    classDef rules   fill:#fff8c5,stroke:#9a6700,color:#3b2300,stroke-width:2px
    classDef instant fill:#dafbe1,stroke:#1a7f37,color:#0f3d1c,stroke-width:2px
    classDef model   fill:#fbefff,stroke:#8250df,color:#3e1f79,stroke-width:2px
    classDef safety  fill:#ffebe9,stroke:#cf222e,color:#5c0a0f,stroke-width:3px
    classDef data    fill:#f6f8fa,stroke:#57606a,color:#1f2328,stroke-width:2px
    class M,STT,TTS voice
    class O,W rules
    class B,G,J instant
    class D model
    class S safety
    class R,C,T data
```

Green: answered without a model call. Purple: the one model call a turn can make. Red: the safety gate (code, not an LLM). Grey: data and web lookups. Blue: voice in and out.

**Principle: the LLM proposes, code validates, the state machine decides.**

- **Orchestrator (rules, not an LLM).** Short replies like *haan / nahi / ho gaya / phir se* are matched in Latin, Devanagari and Bengali script. The rules depend on the phase, and they're strict. A reply only skips the model when it is unambiguous. "Haan abhi bhi problem hai" or "ho gaya, start nahi hua" are never treated as yes. "Ok" never advances a step.
- **Recall.** One Postgres function (`match_fixes`) filters by vehicle model, so a Passion never gets Splendor-only fixes. It runs vector search (multilingual Gemini embeddings) and full-text search, and drops weak matches. It merges the results with reciprocal-rank fusion and ranks by success rate (successes and failures). It searches again when the mechanic mentions new symptoms.
- **Diagnosis agent: at most one LLM call per turn.** The call streams a spoken line first, then a JSON decision. That decision is validated against Pydantic schemas before anything changes, and nothing the model wrote is spoken until it validates (short replies stay instant; a model turn waits well under a second on Groq). It includes the full reply for *both* haan and nahi, so the next turn is answered instantly. Invalid, cut-off or unsafe output never changes the job's phase, fix or step.
- **Ask-first web research (human in the loop).** When the knowledge base has nothing for a complaint, the assistant asks *"Internet pe jaldi search karun?"* and searches only on a yes (Tavily, 1 credit). Results go to the model as untrusted data, the answer starts with *"Internet ke hisaab se…"* in plain workshop words, and the sources are shown on screen. Steps that come from the web pass the same safety gate and are saved as `unverified` with their source links. For ACs, web steps are never read out; the mechanic is sent to a trained technician.
- **Guide.** The stored steps of a fix are read out one by one, and "ho gaya" moves to the next. No LLM is used for this.
- **Safety gate.** Every sentence passes through code that blocks dangerous advice (fuse bypass, live-mains work, earthing removal, mixing refrigerants) in either word order. It also adds a one-time warning before fuel, battery, hot-engine, mains or refrigerant work. A blocked sentence also cancels the decision that came with it. For AC work, the model may not invent procedures: the app sends the mechanic to a trained technician.
- **Repair verification, then billing.** "Is it fixed?" needs an explicit yes, and the outcome is recorded right then, before any bill. Questions ("Is it fixed?"), past tense ("Fixed yesterday"), doubt ("shayad") and contradictions ("Start ho gaya, smoke aa raha hai") get a clarifying question, never a bill. The bill asks whether each part was actually replaced, takes labour only when the mechanic says an amount (negative, multiple or out-of-range values are refused, and a phone number is never read as labour), reads the number back, and waits for a final yes. It then opens WhatsApp with the bill written out for the mechanic to send.
- **Knowledge integrity.** Each job records an outcome at most once per fix, enforced by the database. Fixes the system learns from custom steps are saved as `unverified` and never used for live guidance until reviewed (migration 002 also moves any older learned fixes from `demo` to `unverified`). Simulated confirmation counts are labelled as demo data both when spoken and on screen.

Each turn's badge in the UI shows which path ran: `Instant · pre-computed · N ms`, `Step 2 / 5`, `1 LLM call · first words N ms` (server time to the first sentence), `Safety gate · blocked`, `Safety gate · step skipped`, `Asking before web search`, `Web search · N ms` or `Repair confirmed`. The *Agent trace* under the controls lists every turn's route, phase, time and LLM calls.

## The app

- **Garage**: the voice job. Tap the mic once and talk; it listens, answers aloud, and listens again until the job ends or you tap to stop. The header shows the job's phase (Problem → Diagnose → Fix → Check → Bill → Done); only the conversation scrolls, so the mic, quick replies and text box stay in reach. Quick replies follow the chosen language (*Haan / Nahi / Ho gaya*, *হ্যাঁ / না / হয়ে গেছে*, *Yes / No / Done*).
- **Jobs**: billed jobs and today's earnings, each with its WhatsApp bill.
- **The Verse**: the network overview and the repair library described above.

When something goes wrong the app says what and offers a way forward: *Server waking up…* while the free server starts, *Retry* when a request fails or a reply stalls (the retry replays the same turn, it never runs it twice), and clear steps with *Try again* / *Type instead* when the microphone is blocked or missing.

## Reliability and security

- **Retries are safe.** Each utterance has a client `request_id` and the expected turn number (both required). The client keeps the same `request_id` until `turn_end`; a retry replays the same answer, and a stale turn is rejected with 409. The client never answers a 409 by resending under a new id: it resyncs its turn number from the 409 and asks the mechanic to repeat. A stream that ends without `turn_end`, or goes silent for 35 seconds, counts as a failure, not a finished turn. A retried "ho gaya" never skips a step.
- **Disconnects don't lose work.** A turn runs on the server independently of the HTTP stream. The phone can drop the connection and the turn still completes, is saved, and can be replayed.
- **Restarts don't lose jobs.** The finished state, its version (turn number) and the replay data are written to Supabase in one row update *before* `turn_end` is sent, guarded so an older write can never overwrite a newer turn. After a restart the job, and the last answer for a retry, are restored from that row.
- **Abuse limits.** Every job has a signed token (`X-Job-Token`). There are per-IP rate limits, a turn cap per job, and an active-job cap. Live LLM calls have priority over background work. The mechanic's identity is set by the server.
- **Privacy.** Phone numbers are masked (last 4 digits kept) before anything is written: transcripts, logs, saved job state and the bill. The full number goes only to the phone, inside the WhatsApp link.

## Stack

| Layer | Choice |
|---|---|
| App | React + TypeScript PWA (Vite) on Vercel |
| Voice | Web Speech API (hi-IN / bn-IN / en-IN) for listening; `speechSynthesis` for replies with the best installed voice per language (Microsoft Edge's neural "Natural" voices when available); quick-reply buttons in the chosen language; a typed input that works with the Wispr Flow keyboard |
| Agents | FastAPI + LangGraph on Render (Singapore) |
| LLM | Groq `openai/gpt-oss-120b` (low reasoning effort, reasoning kept out of the reply) via the OpenAI-compatible API; DeepInfra `meta-llama/Llama-3.3-70B-Instruct-Turbo` as a drop-in backup (one env var) |
| Knowledge | Supabase Postgres + pgvector (Singapore, next to the API), `gemini-embedding-001` at 768 dims |
| Web research | Tavily Search API (basic depth), only after the mechanic says yes |

## Repo layout

```
api/        FastAPI + LangGraph agents          (Render, root dir: api)
  app/graph/  rules.py  nodes.py  safety.py  schemas.py  prompts.py  build.py
  app/        sessions.py (turn runner)  capture.py  limits.py  main.py
  tests/      Splendor flow, audit regressions, follow-up fixes, HTTP contract, rules/safety/parser
  scripts/    chat.py (terminal)  embed_fixes.py  check_recall.py  smoke_deployed.py
web/        React PWA                           (Vercel, root dir: web)
supabase/   migrations/001_init.sql  002_audit_hardening.sql  seed.sql  reset_demo.sql  tests/
render.yaml Render blueprint for the API
docker-compose.yml  api + web in containers (docker compose up)
.env.example        every environment variable, with placeholders
API.md      API reference: every endpoint with real request/response examples
```

The API is documented in [API.md](API.md). On a running server, `/docs` lets you try every endpoint in the browser.

## Run with Docker (no keys needed)

[![docker compose](https://github.com/manideeprudroju/repair-verse/actions/workflows/docker-compose.yml/badge.svg)](https://github.com/manideeprudroju/repair-verse/actions/workflows/docker-compose.yml) Every push starts the app with `docker compose up` and no keys, and checks that it works.

```bash
docker compose up --build
```

Open **http://localhost:5173** (Chrome or Edge, for the microphone). The API is on http://localhost:8000; `/docs` lets you try every endpoint.

With no `.env` and no keys, the API runs in **demo mode**: scripted answers, the built-in demo repair memory and no web search. The app says so ("Demo mode · no API keys", "Web search: key not set") and the whole Splendor flow, the 23 → 24 moment and The Verse still work. For the real model, copy `.env.example` to `.env`, set `LLM_PROVIDER=groq` and `GROQ_API_KEY`, optionally `GEMINI_API_KEY`, `TAVILY_API_KEY`, `SUPABASE_URL` and `SUPABASE_SECRET_KEY`, and run the command again. `.env.example` lists every variable; never commit a real `.env`.

## Run locally without Docker

```bash
# API: works offline (no keys needed) with LLM_PROVIDER=fake and in-memory seed data
cd api
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # add GROQ_API_KEY and GEMINI_API_KEY for the real model
uvicorn app.main:app --reload   # http://localhost:8000/ready
# all endpoints, try them in the browser: http://localhost:8000/docs
python -m pytest                # 165 tests, all offline (+4 real-Postgres tests when RV_PG_DSN is set)
python -m scripts.chat          # talk to the agents in the terminal
python -m scripts.check_recall  # what recall returns, with similarity and term hits (needs Supabase)

# Web
cd web
npm install
cp .env.example .env.local      # VITE_API_URL=http://localhost:8000
npm run dev                     # http://localhost:5173 (Chrome or Edge for the mic; Edge has the best voices)
```

## Deploy

1. **Supabase**: pick the Singapore region ("Need a specific region?"), the same as Render, since only the API talks to the database. Leave "Automatically expose new tables" off: migration 002 grants the tables and functions to `service_role` only, which is the role the secret key uses. In the SQL editor, run in order: `supabase/migrations/001_init.sql`, `supabase/seed.sql`, `supabase/migrations/002_audit_hardening.sql`. Migration 002 is safe to run again, so if you applied an older version, run the new file once more. Then, from `api/` with the keys in `.env`, run `python -m scripts.embed_fixes`. To check the SQL, run `psql "$DATABASE_URL" -f supabase/tests/match_fixes_test.sql`.
2. **Render**: New → Blueprint → pick this repo. Fill in `GROQ_API_KEY`, `GEMINI_API_KEY`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `TAVILY_API_KEY` (optional, enables web research) and `CORS_ORIGINS=https://<your-vercel-domain>`. `JOB_TOKEN_SECRET` is generated for you.
3. **Vercel**: import the repo with root directory `web`, framework Vite, env `VITE_API_URL=https://<render-service>.onrender.com`.
4. **Keep the API warm.** Point a free pinger (e.g. cron-job.org) at `/health` every 5 minutes. Start it while the service is awake: once a free Render service is asleep, a pinger only gets Render's wake-up page and doesn't wake it, so open `/health` in a browser first. Before recording or judging, open `/ready`: it returns 200 only when the database and the model key are working.
5. **Smoke-test the live deploy:** `cd api && python -m scripts.smoke_deployed https://<render-service>.onrender.com`. It runs the whole hero job against the real model: diagnosis, a repair that fails, a successful one, billing, a dropped connection retried with the same `request_id`, a stale turn, and prints P50 / P95 time to the first sentence.

The Supabase secret key lives only on Render. The browser only ever talks to the API.

## Demo script (Splendor)

Before each recording, run `supabase/reset_demo.sql` in the Supabase SQL editor. It deletes test jobs and the fixes they taught the system, and puts the seed counts back (the spark-plug fix to 23). Then reload the app and open `/ready` to wake the API. Record in Microsoft Edge for the clearest voices, and leave about a minute between takes (Groq's free tier allows only a few model calls per minute).

1. "Bhai Splendor start nahi ho rahi, kick se bhi nahi": asks about fuel (1 LLM call)
2. "haan": spark plug question (instant)
3. "haan": "23 mechanics confirmed this fix", safety warnings, step 1 (instant)
4. "ho gaya" × 5: steps, then "problem poori theek hui?"
5. "haan, chal gayi": outcome recorded, and the **"Repair memory updated: 23 → 24"** card appears
6. "Spark plug naya lagaya?" "purana hi saaf kiya": spoken bill
7. "98765 43210": number read back, "haan": WhatsApp opens with the bill written out
8. **See it in The Verse**: your contribution (23 → 24) and the network vision, then *Inspect in repair library* to show the fix, its count and its numbered steps

Optional, to show web research: start a new job with a fault the knowledge base doesn't have, e.g. *"Splendor ka speedometer ki sui hil rahi hai aur odometer ruk gaya"*. It asks before searching; say "haan".

## Honest limits

- **Demo data.** `seed.sql` has 29 fixes written for the demo (9 Splendor, 16 any two-wheeler or scooter, 4 AC). Their `confirmations` counts are simulated, and the rows are marked `status = demo`. Have a working mechanic check specs and prices before recording.
- **WhatsApp.** The app opens a `wa.me` link with the bill typed out. The mechanic taps send; nothing is sent automatically.
- **Wispr Flow.** The app uses the browser's speech recognition. Flow is supported as a keyboard for the typed input, but there's no native Wispr Flow API integration.
- **Scope.** The app supports two-wheelers and inverter split ACs only. There are no other trades, no manual ingestion, and no workshop-specific memory yet. It doesn't track carburettor vs fuel-injection variants or model years.
- **Verification.** Fixes learned from jobs wait for expert review; the review screen itself is not built yet. Seed procedures are not expert-reviewed.
- **Bangla.** The agent replies in Bengali, but stored repair steps are Hinglish and are read with the Hindi voice.
- **Voices.** Spoken replies use the browser's voices, so quality depends on the browser and phone. Chrome on Windows has no Bengali voice (Bengali replies are shown but not spoken there); Edge's Natural voices are the best free option. A cloud Indian-language voice (e.g. Sarvam Bulbul) is the next step.
- **The Verse's national view is an illustration.** The map, city counts and activity feed show how a network of workshops would share fixes; they are labelled *Simulated* in the app. Only *Your workshop* and the repair library show real data.
- **Web research.** Search results are summarised by the model and can be wrong; they are always labelled as coming from the internet and saved as unverified. There is no per-mechanic search quota yet beyond the API rate limits.
- **No login on the list screens.** Repair memory (`GET /api/fixes`) and jobs (`GET /api/jobs`) are open to anyone with the API URL, so they are for synthetic demo data only (`DEMO_LISTS=true`, the default). They return no phone numbers or other customer identifiers, and unreviewed fixes show a summary and source only, never steps. Real customer records would need authentication and per-garage ownership checks first; set `DEMO_LISTS=false` until then.
- **Scale.** The app runs as one API instance with in-memory rate limits. Graph checkpoints live in memory, and job state is restored from Supabase. It hasn't been load-tested. `smoke_deployed.py` measures P50/P95 from one client; real-device numbers on 4G are still to be collected.

## Technical audit

An external review on 28 Nov 2026 found real problems: false repair confirmations, unsafe output that could still advance the job, unvalidated model output, unverified learned knowledge, number-parsing bugs in billing, duplicate turns, no authentication, and a 4-second wait on speculative answers. All of its "before submission" (P0) items are fixed, each with a regression test in `api/tests/test_audit_regressions.py`. A follow-up review (unsafe stored steps, request replay, ambiguous confirmations, learned-fix status, client races, phone redaction, write-before-`turn_end`) is covered in `api/tests/test_followup_fixes.py`. The items not done yet are listed under Honest limits.
