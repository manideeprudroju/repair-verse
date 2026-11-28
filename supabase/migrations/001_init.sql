-- RepairVerse schema: shared repair knowledge + jobs.
-- Run in the Supabase SQL editor (or `supabase db push`). Safe to re-run on an empty project.

create extension if not exists vector;

-- ---------------------------------------------------------------------------
-- Mechanics (demo: a handful of seeded workshops so "other mechanics" exist)
-- ---------------------------------------------------------------------------
create table if not exists mechanics (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,
  phone       text,
  city        text,
  trades      text[] not null default '{}',
  created_at  timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- Fixes: the shared knowledge base. One row = one fault -> fix recipe.
-- confirmations = how many jobs (by any mechanic) ended "fixed" with this recipe.
-- ---------------------------------------------------------------------------
create table if not exists fixes (
  id               uuid primary key default gen_random_uuid(),
  trade            text not null check (trade in ('bike', 'ac')),
  make             text,                       -- 'Hero'
  model            text,                       -- display name, e.g. 'Splendor Plus'
  model_key        text,                       -- canonical lowercase key, e.g. 'splendor'; null = any model of this trade
  symptom          text not null,              -- how a mechanic would say it (Hinglish, Latin script)
  symptom_aliases  text,                       -- other phrasings: Devanagari, Bangla, English
  cause            text not null,
  checks           text[] not null default '{}',  -- diagnostic questions that confirm this cause
  steps            text[] not null,               -- guide steps, spoken one at a time
  parts            jsonb not null default '[]',   -- [{"name": "...", "price": 120}]
  labour_inr       int,
  safety_tags      text[] not null default '{}',  -- fuel | battery | hot_engine | mains | refrigerant
  confirmations    int not null default 0,
  source           text not null default 'seed' check (source in ('seed', 'captured')),
  created_by       uuid references mechanics(id),
  embedding        vector(768),                -- gemini-embedding-001 @ 768 dims, L2-normalised
  search_tsv       tsvector generated always as (
                     setweight(to_tsvector('simple', coalesce(symptom, '') || ' ' || coalesce(symptom_aliases, '')), 'A') ||
                     setweight(to_tsvector('simple', coalesce(cause, '')), 'B')
                   ) stored,
  created_at       timestamptz not null default now()
);

create index if not exists fixes_tsv_idx       on fixes using gin (search_tsv);
create index if not exists fixes_embedding_idx on fixes using hnsw (embedding vector_cosine_ops);
create index if not exists fixes_trade_model   on fixes (trade, model_key);

-- ---------------------------------------------------------------------------
-- Jobs + turn log
-- ---------------------------------------------------------------------------
create table if not exists jobs (
  id              uuid primary key default gen_random_uuid(),
  mechanic_id     uuid references mechanics(id),
  trade           text not null check (trade in ('bike', 'ac')),
  lang            text not null default 'hinglish',
  vehicle_model   text,
  complaint       text,
  status          text not null default 'open' check (status in ('open', 'fixed', 'billed', 'abandoned')),
  matched_fix_id  uuid references fixes(id),
  diagnosis       text,
  bill            jsonb,
  customer_phone  text,
  created_at      timestamptz not null default now(),
  closed_at       timestamptz
);

create table if not exists job_turns (
  id          bigserial primary key,
  job_id      uuid not null references jobs(id) on delete cascade,
  role        text not null check (role in ('mechanic', 'assistant')),
  text        text not null,
  route       text,          -- fast_yes | fast_no | guide_step | llm | jobcard ...
  latency_ms  int,
  created_at  timestamptz not null default now()
);
create index if not exists job_turns_job_idx on job_turns (job_id, id);

-- RLS on, no policies: only the backend (service-role key) can read/write.
alter table mechanics enable row level security;
alter table fixes     enable row level security;
alter table jobs      enable row level security;
alter table job_turns enable row level security;

-- ---------------------------------------------------------------------------
-- Hybrid recall: model filter + full-text + vector, fused with RRF,
-- then weighted by confirmations and an exact-model boost.
-- Full-text uses OR semantics ("any word matches") because spoken Hinglish
-- queries are long and noisy; ranking sorts out the rest.
-- ---------------------------------------------------------------------------
create or replace function match_fixes(
  query_text       text,
  query_embedding  vector(768) default null,
  p_trade          text default null,
  p_model_key      text default null,
  exclude_ids      uuid[] default '{}',
  match_count      int default 5,
  rrf_k            int default 10
)
returns table (
  id             uuid,
  trade          text,
  model          text,
  model_key      text,
  symptom        text,
  cause          text,
  checks         text[],
  steps          text[],
  parts          jsonb,
  labour_inr     int,
  safety_tags    text[],
  confirmations  int,
  fts_rank       int,
  vec_rank       int,
  score          double precision
)
language sql stable
as $$
  with q as (
    select case
             when coalesce(trim(query_text), '') = '' then null
             else nullif(array_to_string(tsvector_to_array(to_tsvector('simple', query_text)), ' | '), '')
           end as qstr
  ),
  tsq as (
    select case when qstr is null then null else to_tsquery('simple', qstr) end as query from q
  ),
  filtered as (
    select f.*
    from fixes f
    where (p_trade is null or f.trade = p_trade)
      and (p_model_key is null or f.model_key is null or f.model_key = p_model_key)
      and not (f.id = any(coalesce(exclude_ids, '{}')))
  ),
  fts as (
    select f.id, (row_number() over (order by ts_rank_cd(f.search_tsv, tsq.query) desc))::int as rnk
    from filtered f, tsq
    where tsq.query is not null and f.search_tsv @@ tsq.query
    order by ts_rank_cd(f.search_tsv, tsq.query) desc
    limit 20
  ),
  vec as (
    select f.id, (row_number() over (order by f.embedding <=> query_embedding))::int as rnk
    from filtered f
    where query_embedding is not null and f.embedding is not null
    order by f.embedding <=> query_embedding
    limit 20
  ),
  fused as (
    select coalesce(fts.id, vec.id) as id, fts.rnk as fts_rank, vec.rnk as vec_rank,
           coalesce(1.0 / (rrf_k + fts.rnk), 0) + coalesce(1.0 / (rrf_k + vec.rnk), 0) as rrf
    from fts full outer join vec on fts.id = vec.id
  )
  select f.id, f.trade, f.model, f.model_key, f.symptom, f.cause, f.checks, f.steps, f.parts,
         f.labour_inr, f.safety_tags, f.confirmations, fused.fts_rank, fused.vec_rank,
         fused.rrf
           * (1 + ln(1 + greatest(f.confirmations, 0)) / 8)                       -- confirmed fixes float up
           * (case when p_model_key is not null and f.model_key = p_model_key then 1.2 else 1 end)
           as score
  from fused join fixes f on f.id = fused.id
  order by score desc
  limit match_count;
$$;

-- Called by the Capture agent when a job ends "fixed" with an existing recipe.
create or replace function confirm_fix(p_fix_id uuid)
returns int
language sql
as $$
  update fixes set confirmations = confirmations + 1 where id = p_fix_id returning confirmations;
$$;
