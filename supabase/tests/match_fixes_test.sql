-- Run against a database with 001, seed and 002 applied:  psql "$DATABASE_URL" -f supabase/tests/match_fixes_test.sql
-- Raises an exception (and stops) on the first failed check. Runs in a transaction and rolls back.
begin;
do $$
declare
  top text; n int; j uuid; f uuid; r record;
begin
  -- the no-start fix ranks first for the hero complaint
  select symptom into top from match_fixes('splendor start nahi kick nahi', null, 'bike', 'splendor') limit 1;
  assert top like 'Bike start nahi ho rahi%', 'hero complaint should rank the spark-plug fix first, got ' || coalesce(top, 'nothing');

  -- other models never get Splendor-only fixes
  select count(*) into n from match_fixes('start nahi kick engine garam', null, 'bike', 'passion') where model_key = 'splendor';
  assert n = 0, 'Passion must not get Splendor fixes';

  -- any-model fixes reach every model
  select symptom into top from match_fixes('tyre hawa kam puncture', null, 'bike', 'passion') limit 1;
  assert top like 'Tyre ki hawa%', 'puncture fix should reach a Passion, got ' || coalesce(top, 'nothing');

  -- captured fixes are never stored as demo data (002 backfills old rows)
  select count(*) into n from fixes where source = 'captured' and status = 'demo';
  assert n = 0, 'captured fixes must be unverified, not demo';

  -- unverified fixes are never returned
  update fixes set status = 'unverified' where symptom like 'Headlight nahi%';
  select count(*) into n from match_fixes('headlight nahi jal', null, 'bike', 'splendor') where symptom like 'Headlight nahi%';
  assert n = 0, 'unverified fixes must be hidden';

  -- outcomes are idempotent per (job, fix) and failures are counted
  insert into jobs (trade) values ('bike') returning id into j;
  select id into f from fixes where symptom like 'Chain se%';
  select * into r from record_outcome(j, f, null, true);
  assert r.recorded, 'first outcome should be recorded';
  select * into r from record_outcome(j, f, null, true);
  assert not r.recorded, 'repeat outcome must be ignored';
  insert into jobs (trade) values ('bike') returning id into j;
  select * into r from record_outcome(j, f, null, false);
  assert r.failures = 1, 'failure should be counted';

  raise notice 'match_fixes tests passed';
end $$;
rollback;
