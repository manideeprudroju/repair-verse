-- RepairVerse: hardening after the technical audit (28 Nov 2026). Run after 001_init.sql.
--  C3/D7  fixes carry a review status; only demo + verified fixes are used for live guidance.
--         Outcomes are recorded once per (job, fix), successes AND failures.
--  D4     recall applies relevance gates instead of always returning the nearest rows.
--  C4     jobs keep their graph state (and last-turn replay data) so a restarted server can resume them.
-- Safe to re-run.

-- Fix review status ---------------------------------------------------------
alter table fixes add column if not exists status text not null default 'demo';
alter table fixes drop constraint if exists fixes_status_check;
alter table fixes add constraint fixes_status_check check (status in ('demo', 'verified', 'unverified', 'rejected'));
alter table fixes add column if not exists failures int not null default 0;
comment on column fixes.status is 'demo = simulated seed data; verified = expert-reviewed; unverified = learned from a job, waiting for review (never used for live guidance); rejected';
comment on column fixes.confirmations is 'Successful jobs. For status=demo rows this is a simulated count, not real history.';
-- Fixes captured from jobs before this migration got the default 'demo' above: they are unreviewed.
update fixes set status = 'unverified' where source = 'captured' and status = 'demo';
-- Web-sourced fixes keep their sources for the reviewer.
alter table fixes add column if not exists sources text[] not null default '{}';

-- Job state for restore + ordered turn logs ---------------------------------
alter table jobs add column if not exists state jsonb;
alter table jobs add column if not exists turn int not null default 0;
alter table jobs add column if not exists updated_at timestamptz not null default now();
-- Replay data for the last turn: a retried request_id gets the same answer, even after a restart.
alter table jobs add column if not exists last_request_id text;
alter table jobs add column if not exists last_events jsonb;
comment on column jobs.state is 'Graph state after the last turn. Customer phone numbers are redacted before saving.';
alter table job_turns add column if not exists turn_no int;

-- One outcome per job and fix: retries and replays cannot double-count -------
create table if not exists fix_outcomes (
  job_id       uuid not null references jobs(id) on delete cascade,
  fix_id       uuid not null references fixes(id) on delete cascade,
  mechanic_id  uuid references mechanics(id),
  success      boolean not null,
  created_at   timestamptz not null default now(),
  primary key (job_id, fix_id)
);
alter table fix_outcomes enable row level security;

create or replace function record_outcome(p_job_id uuid, p_fix_id uuid, p_mechanic_id uuid, p_success boolean)
returns table (confirmations int, failures int, recorded boolean)
language plpgsql
as $$
declare
  n int;
begin
  insert into fix_outcomes (job_id, fix_id, mechanic_id, success)
  values (p_job_id, p_fix_id, p_mechanic_id, p_success)
  on conflict do nothing;
  get diagnostics n = row_count;
  if n = 1 then
    update fixes f
       set confirmations = f.confirmations + (case when p_success then 1 else 0 end),
           failures      = f.failures      + (case when p_success then 0 else 1 end)
     where f.id = p_fix_id;
  end if;
  return query select f.confirmations, f.failures, (n = 1) from fixes f where f.id = p_fix_id;
end;
$$;

-- Hybrid recall with relevance gates ----------------------------------------
-- Keyword side: a row must share at least `min_terms` query words (1 for one-word queries).
-- Vector side: cosine similarity must reach `min_similarity`.
-- Raw evidence (term hits, similarity) is returned so the API can show and log it.
-- Ranking = RRF x confirmation boost x Laplace success rate x exact-model boost.
drop function if exists match_fixes(text, vector, text, text, uuid[], int, int);
create or replace function match_fixes(
  query_text       text,
  query_embedding  vector(768) default null,
  p_trade          text default null,
  p_model_key      text default null,
  exclude_ids      uuid[] default '{}',
  match_count      int default 5,
  rrf_k            int default 10,
  min_similarity   double precision default 0.65,   -- the API passes RECALL_MIN_SIMILARITY explicitly
  min_terms        int default 2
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
  failures       int,
  status         text,
  term_hits      int,
  similarity     double precision,
  fts_rank       int,
  vec_rank       int,
  score          double precision
)
language sql stable
as $$
  with q as (
    select coalesce(tsvector_to_array(to_tsvector('simple', coalesce(query_text, ''))), '{}') as lex
  ),
  tsq as (
    select case when cardinality(lex) = 0 then null
                else to_tsquery('simple', array_to_string(array(select quote_literal(x) from unnest(lex) x), ' | '))
           end as query,
           least(min_terms, greatest(cardinality(lex), 1)) as need
    from q
  ),
  filtered as (
    select f.*
    from fixes f
    where f.status in ('demo', 'verified')
      and (p_trade is null or f.trade = p_trade)
      and (p_model_key is null or f.model_key is null or f.model_key = p_model_key)
      and not (f.id = any(coalesce(exclude_ids, '{}')))
  ),
  fts as (
    select f.id,
           cardinality(array(select unnest(q.lex) intersect select unnest(tsvector_to_array(f.search_tsv))))::int as hits,
           ts_rank_cd(f.search_tsv, tsq.query) as r
    from filtered f, q, tsq
    where tsq.query is not null and f.search_tsv @@ tsq.query
  ),
  fts_ranked as (
    select fts.id, fts.hits, (row_number() over (order by fts.hits desc, fts.r desc))::int as rnk
    from fts, tsq
    where fts.hits >= tsq.need
    order by fts.hits desc, fts.r desc
    limit 20
  ),
  vec as (
    select f.id, 1 - (f.embedding <=> query_embedding) as sim
    from filtered f
    where query_embedding is not null and f.embedding is not null
    order by f.embedding <=> query_embedding
    limit 20
  ),
  vec_ranked as (
    select vec.id, vec.sim, (row_number() over (order by vec.sim desc))::int as rnk
    from vec
    where vec.sim >= min_similarity
  ),
  fused as (
    select coalesce(a.id, b.id) as id, a.hits, b.sim, a.rnk as fts_rank, b.rnk as vec_rank,
           coalesce(1.0 / (rrf_k + a.rnk), 0) + coalesce(1.0 / (rrf_k + b.rnk), 0) as rrf
    from fts_ranked a full outer join vec_ranked b on a.id = b.id
  )
  select f.id, f.trade, f.model, f.model_key, f.symptom, f.cause, f.checks, f.steps, f.parts,
         f.labour_inr, f.safety_tags, f.confirmations, f.failures, f.status,
         coalesce(fused.hits, 0), fused.sim, fused.fts_rank, fused.vec_rank,
         fused.rrf
           * (1 + ln(1 + greatest(f.confirmations, 0)) / 8)
           * ((f.confirmations + 1.0) / (f.confirmations + f.failures + 2.0))
           * (case when p_model_key is not null and f.model_key = p_model_key then 1.2 else 1 end)
  from fused join fixes f on f.id = fused.id
  order by 19 desc
  limit match_count;
$$;

-- Superseded by record_outcome (idempotent per job).
drop function if exists confirm_fix(uuid);

-- Data API grants --------------------------------------------------------------------------
-- Projects created since mid-2026 no longer grant new public tables to the API roles by default
-- ("Automatically expose new tables" off). The API server talks to PostgREST with the secret key
-- (role service_role), so grant exactly that role; anon and authenticated get nothing.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'service_role') then
    grant usage on schema public to service_role;
    grant select, insert, update, delete on all tables in schema public to service_role;
    grant usage, select on all sequences in schema public to service_role;
    grant execute on all functions in schema public to service_role;
  end if;
end $$;
