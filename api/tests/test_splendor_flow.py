"""End-to-end hero demo (Splendor no-start) through the real graph, with a scripted LLM and the
in-memory DB: routing, one-LLM-call budget, pre-computed branches, guide steps, safety warnings,
explicit repair confirmation, the bill, and outcome recording."""

import pytest
from conftest import say


@pytest.mark.asyncio
async def test_splendor_hero_flow(manager, db, llm):
    job_id, greeting, token = await manager.create("bike", "hinglish", "00000000-0000-0000-0000-000000000001")
    assert "Kaunsi gaadi" in greeting and len(token) == 32

    # 1. complaint -> recall + one streamed LLM call
    says, end, _ = await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi", turn=1)
    assert says == ["Achha, samajh gaya.", "Fuel knob ON pe hai aur tank mein petrol hai?"]
    assert (end["route"], end["llm_calls"], end["phase"], end["turn"]) == ("llm", 1, "diagnose", 1)
    assert end["model"] == "Hero Splendor Plus"

    # 2. "haan" -> pre-computed branch, zero LLM calls; schedules speculation for the next question
    says, end, _ = await say(manager, job_id, "haan", turn=2)
    assert says == ["Theek hai. Ab spark plug nikaal ke dekho, tip pe kaala carbon ya geelapan hai?"]
    assert (end["route"], end["llm_calls"]) == ("fast_yes", 0)

    # 3. "हाँ" -> speculated branch -> guide; fuel + hot-engine warnings before step 1
    says, end, _ = await say(manager, job_id, "हाँ", turn=3)
    assert (end["route"], end["llm_calls"], end["phase"], end["step"], end["steps"]) == ("fast_yes", 0, "guide", 0, 5)
    assert says[0].startswith("Toh spark plug hi problem hai")
    assert any("chingari" in s for s in says) and any("silencer" in s for s in says)
    assert says[-1].startswith("Spark plug cap nikaalo")

    # 4. "ok" is not "done": the step does not advance
    says, end, _ = await say(manager, job_id, "ok")
    assert end["route"] == "nudge" and end["step"] == 0

    # 5. "ho gaya" walks the stored steps without the LLM
    for expected in ("Plug ki tip dekho", "Gap check karo", "Plug pehle haath", "Ab kick maar"):
        says, end, _ = await say(manager, job_id, "ho gaya")
        assert says[0].startswith(expected) and end["llm_calls"] == 0
    says, end, _ = await say(manager, job_id, "हो गया")
    assert end["phase"] == "confirm" and "theek hui" in says[0]

    # 6. "ho gaya" does not say whether the fault is gone -> asked again; then an explicit yes
    says, end, _ = await say(manager, job_id, "ho gaya")
    assert end["route"] == "clarify" and end["phase"] == "confirm"
    says, end, _ = await say(manager, job_id, "haan chal gayi")
    assert (end["route"], end["phase"], end["expects"]) == ("repair_fixed", "jobcard", "part")
    assert says == ["Badhiya, kaam ho gaya!", "Spark plug naya lagaya, ya purana hi theek kiya?"]
    spark = next(f for f in db.fixes if f["symptom"].startswith("Bike start nahi ho rahi"))
    assert spark["confirmations"] == 24  # recorded at repair confirmation, before any bill

    # 7. bill only what was fitted; strict amounts; read-back; explicit approval
    says, end, _ = await say(manager, job_id, "purana hi saaf kiya")
    assert "Total 100 rupaye" in says[0] and end["expects"] == "phone"
    says, end, _ = await say(manager, job_id, "labour 100000")
    assert "Amount samajh nahi aaya" in says[0]
    says, end, _ = await say(manager, job_id, "labour 150")
    assert "naya total 150" in says[0]
    says, end, _ = await say(manager, job_id, "98765 43210")
    assert end["expects"] == "approve" and "9 8 7 6 5, 4 3 2 1 0" in says[0] and "150 rupaye" in says[0]
    says, end, _ = await say(manager, job_id, "nahi")
    assert end["expects"] == "phone"
    says, end, _ = await say(manager, job_id, "9123456780")
    says, end, bill = await say(manager, job_id, "haan")
    assert end["phase"] == "done"
    assert bill["phone"] == "9123456780" and bill["bill"] == {"parts": [], "labour": 150, "total": 150}
    assert bill["wa_link"].startswith("https://wa.me/919123456780?text=")
    assert bill["learned"] == {"cause": spark["cause"], "new": False, "status": "demo", "confirmations": 24,
                               "counted": True}

    # 8. stored state never keeps the full customer number; the job is closed in the DB
    st = await manager.state(job_id)
    assert st["bill"]["phone"] == "******6780"
    assert db.jobs[job_id]["status"] == "billed" and db.jobs[job_id]["customer_phone"] == "******6780"
    assert llm.calls == ["stream", "json"]  # one live call + one background speculation in the whole job

    says, end, _ = await say(manager, job_id, "aur kuch?")
    assert end["route"] == "closed"
