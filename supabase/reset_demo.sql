-- RepairVerse: reset the demo database before recording (or after any test runs).
-- Run the whole file in the Supabase SQL editor. Safe to re-run.
--
--   1. Deletes every job, with its turn log and fix outcomes. seed.sql creates no jobs,
--      so every job in the database comes from a test run.
--   2. Deletes the fixes learned from jobs (source = 'captured'), including the unverified
--      ones written from web results.
--   3. Puts every seed fix's counts back to the seed values (confirmations as in seed.sql,
--      failures 0). The Splendor spark-plug fix goes back to 23.
--
-- Seed text, embeddings, mechanics and the schema are not touched.
-- Afterwards: reload the app so it starts a new job, and open <API_URL>/ready to wake Render.

begin;

delete from fix_outcomes;
delete from job_turns;
delete from jobs;                                -- before the fixes: jobs.matched_fix_id points at them
delete from fixes where source = 'captured';

update fixes f
   set confirmations = s.confirmations,
       failures      = 0
  from (values
  ('bike', 'Bike start nahi ho rahi, kick se bhi nahi, petrol tank mein hai', 23),
  ('bike', 'Start nahi ho rahi, spark aa raha hai par petrol nahi pahunch raha', 11),
  ('bike', 'Self start kaam nahi kar raha, kick se start ho jaati hai', 31),
  ('bike', 'Self dabane pe sirf tik tik awaaz aati hai, engine nahi ghoomta', 9),
  ('bike', 'Mileage kam ho gaya hai aur pickup bhi kam hai', 18),
  ('bike', 'Bike idle pe band ho jaati hai, traffic mein ruk jaati hai', 12),
  ('bike', 'Chain se awaaz aa rahi hai, chalate waqt jhatka lagta hai', 14),
  ('bike', 'Bike race hoti hai par speed nahi badhti, clutch slip ho raha hai', 7),
  ('bike', 'Headlight nahi jal rahi', 10),
  ('bike', 'Engine garam ho raha hai aur awaaz zyada aa rahi hai', 8),
  ('bike', 'Engine ke neeche se oil tapak raha hai', 7),
  ('ac', 'AC thanda nahi kar raha, outdoor ka fan chal raha hai', 27),
  ('ac', 'Indoor unit se paani tapak raha hai', 19),
  ('ac', 'Indoor chal raha hai par outdoor unit start nahi ho raha, light blink kar rahi hai', 8),
  ('ac', 'Cooling kam hai aur pipe pe barf jam rahi hai', 13),
  ('bike', 'Scooter ka self start nahi ho raha, kick se ho jaata hai', 16),
  ('bike', 'Scooter race karne pe awaaz aati hai par speed aur pickup nahi badhta', 12),
  ('bike', 'Tyre ki hawa baar baar kam ho jaati hai, puncture lag raha hai', 24),
  ('bike', 'Brake kam lag raha hai, lever ya pedal bahut neeche tak jaata hai', 20),
  ('bike', 'Brake lagane pe cheekh jaisi awaaz aati hai', 9),
  ('bike', 'Horn nahi baj raha', 11),
  ('bike', 'Indicator bahut tez blink kar raha hai ya ek taraf ka nahi jal raha', 13),
  ('bike', 'Battery baar baar discharge ho jaati hai, nayi battery bhi down ho jaati hai', 14),
  ('bike', 'Thand mein subah bike start nahi hoti, garam hone ke baad theek chalti hai', 18),
  ('bike', 'Accelerator dene pe bike jhatke khaati hai, beech beech mein band hoti hai', 15),
  ('bike', 'Chain baar baar dheeli ho jaati hai aur sprocket ke daant ghise dikh rahe hain', 10),
  ('bike', 'Carburettor se petrol tapak raha hai, petrol ki smell aa rahi hai', 8),
  ('bike', 'Accelerator chhodne pe wapas nahi aata, race atak jaati hai', 6),
  ('bike', 'Headlight dhundhli jal rahi hai ya race dene pe tez-dheemi hoti hai', 9)

  ) as s(trade, symptom, confirmations)
 where f.source = 'seed'
   and f.trade = s.trade
   and f.symptom = s.symptom;

commit;

-- Expect: jobs 0, captured_fixes 0, seed_fixes 29, seed_confirmations 402, seed_failures 0,
-- spark_plug_splendor 23, seed_missing_embeddings 0 (if not 0, run `python -m scripts.embed_fixes`).
select
  (select count(*) from jobs)                                   as jobs,
  (select count(*) from fixes where source = 'captured')        as captured_fixes,
  (select count(*) from fixes where source = 'seed')            as seed_fixes,
  (select sum(confirmations) from fixes where source = 'seed')  as seed_confirmations,
  (select sum(failures) from fixes where source = 'seed')       as seed_failures,
  (select confirmations from fixes
    where source = 'seed' and model_key = 'splendor'
      and symptom = 'Bike start nahi ho rahi, kick se bhi nahi, petrol tank mein hai') as spark_plug_splendor,
  (select count(*) from fixes
    where source = 'seed' and embedding is null)                as seed_missing_embeddings;
