import json
import re

import pytest

from app.services.db import MemoryDB, set_db
from app.services.llm import FakeLLM, set_llm


def sid(ctx: str, symptom_start: str) -> str:
    m = re.search(rf"^(F\d) \[[^\]]*\] symptom: {re.escape(symptom_start)}", ctx, flags=re.M)
    assert m, f"candidate '{symptom_start}' not recalled:\n{ctx}"
    return m.group(1)


def splendor_script(messages, mode):
    """A well-behaved model for the Splendor no-start demo."""
    ctx = messages[-1]["content"]
    if mode == "json":  # pre-computed answers for "spark plug kaala hai?"
        return {
            "yes": {"say": "Toh spark plug hi problem hai, 23 mechanics ne yahi fix confirm kiya hai.",
                    "phase": "guide", "fix": sid(ctx, "Bike start nahi ho rahi"), "expects": "done"},
            "no": {"say": "Achha. Petrol pipe se petrol barabar aa raha hai?", "phase": "diagnose",
                   "fix": None, "expects": "yes_no"},
        }
    data = {
        "phase": "diagnose", "fix": None, "expects": "yes_no", "diagnosis": "no start: fuel or spark",
        "vehicle_model": "Hero Splendor Plus", "custom_steps": None,
        "yes": {"say": "Theek hai. Ab spark plug nikaal ke dekho, tip pe kaala carbon ya geelapan hai?",
                "phase": "diagnose", "fix": None, "expects": "yes_no"},
        "no": {"say": "Toh petrol hi nahi pahunch raha.", "phase": "guide",
               "fix": sid(ctx, "Start nahi ho rahi, spark aa raha hai"), "expects": "done"},
    }
    return "SAY: Achha, samajh gaya. Fuel knob ON pe hai aur tank mein petrol hai?\nJSON: " + json.dumps(data)


_OFFLINE = {"gemini_api_key": "", "tavily_api_key": "", "supabase_url": "", "supabase_service_key": ""}


@pytest.fixture(autouse=True)
def offline_settings():
    """The suite runs offline even when api/.env holds real keys: no Gemini, Tavily or Supabase calls."""
    from app.config import settings

    saved = {k: getattr(settings, k) for k in _OFFLINE}
    for k, v in _OFFLINE.items():
        object.__setattr__(settings, k, v)  # Settings is frozen; tests restore it afterwards
    yield
    for k, v in saved.items():
        object.__setattr__(settings, k, v)


@pytest.fixture
def db():
    d = MemoryDB()
    set_db(d)
    return d


@pytest.fixture
def llm():
    fake = FakeLLM(splendor_script)
    set_llm(fake)
    return fake


@pytest.fixture
def manager(db, llm):
    from app.sessions import JobManager

    return JobManager()


async def say(manager, job_id, text, request_id=None, turn=None):
    """One turn; returns (spoken sentences, turn_end event, bill event)."""
    import uuid

    job = await manager.get_job(job_id)
    run = await manager.submit(job_id, text, request_id or str(uuid.uuid4()), turn or job.turn + 1)
    says, end, bill = [], None, None
    async for ev in manager.replay(run):
        if ev["type"] == "say":
            says.append(ev["text"])
        elif ev["type"] == "turn_end":
            end = ev
        elif ev["type"] == "bill":
            bill = ev
        elif ev["type"] == "error":
            raise AssertionError("turn failed")
    await manager.drain()  # background saves / speculation / capture, as a real pause would allow
    return says, end, bill
