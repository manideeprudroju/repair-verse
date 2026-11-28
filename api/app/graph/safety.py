"""Safety gate: plain code between every agent and the speaker.

1. Blocks dangerous advice (fuse bypass, live-mains work, mixing refrigerants...) and speaks a
   safe replacement instead.
2. Inserts a one-time warning the first time a job touches fuel, battery, hot engine, mains or
   refrigerant work.
Every sentence the mechanic hears passes through SafetyGate.filter(); the LLM cannot skip it.
3. Callers treat a block as a stop: the LLM decision that came with a blocked sentence is
   discarded, so the job never advances on unsafe guidance (audit C2).
"""

from __future__ import annotations

import re

WARNINGS = {
    "fuel": {
        "hinglish": "Dhyan rahe, petrol ke paas koi beedi, cigarette ya chingari nahi honi chahiye.",
        "bangla": "সাবধান, পেট্রলের কাছে কোনো বিড়ি, সিগারেট বা আগুন রাখবেন না।",
        "english": "Careful: no smoking, flame or sparks near petrol.",
    },
    "battery": {
        "hinglish": "Battery terminal kholte waqt pehle negative, yaani kaala taar nikaalo.",
        "bangla": "ব্যাটারির টার্মিনাল খোলার সময় আগে নেগেটিভ, মানে কালো তারটা খুলুন।",
        "english": "When opening battery terminals, disconnect the negative (black) one first.",
    },
    "hot_engine": {
        "hinglish": "Engine aur silencer garam ho sakte hain, haath sambhal ke lagao.",
        "bangla": "ইঞ্জিন আর সাইলেন্সার গরম থাকতে পারে, হাত সাবধানে দিন।",
        "english": "The engine and silencer may be hot, mind your hands.",
    },
    "mains": {
        "hinglish": "Kaam shuru karne se pehle AC ka main switch aur MCB band karo.",
        "bangla": "কাজ শুরুর আগে এসির মেইন সুইচ আর এমসিবি বন্ধ করুন।",
        "english": "Switch off the AC's main switch and MCB before you start.",
    },
    "refrigerant": {
        "hinglish": "Gas ka kaam sirf trained aadmi kare, gloves aur chashma pehen ke.",
        "bangla": "গ্যাসের কাজ শুধু ট্রেনিং পাওয়া লোক করবেন, গ্লাভস আর চশমা পরে।",
        "english": "Only a trained technician should handle refrigerant, with gloves and goggles.",
    },
}

# Each rule = (id, object words, action words, max gap). Matched in both word orders
# ("earth wire nikaal do" and "nikaal do earth wire"). Deliberately broad: a false block costs
# one safe sentence, a missed one could hurt someone.
_LIVE = r"(chalu|chaalu|\bon\b|चालू|চালু)\s*(hi\s*)?(rakh|rehne|रख|রেখে)"
_RULES = [
    ("fuse_bypass", r"fuse|फ्यूज|ফিউজ", r"bypass|taar se jod|wire se jod|jumper|direct kar|तार से जोड़|তার দিয়ে", 30),
    ("earthing", r"earth|earthing|अर्थिंग|আর্থিং", r"hata|nikaal|nikal|remove|disconnect|kaat|हटा|निकाल|খুলে|কেটে", 25),
    ("live_work", r"power|bijli|current|supply|mains|switch|\bac\b|pcb|capacitor|wiring|terminal|wire|board|compressor"
                  r"|बिजली|कैपेसिटर|কারেন্ট|ক্যাপাসিটর", _LIVE, 40),
    ("lpg", r"\b(lpg|cooking gas|rasoi gas|cylinder gas)\b|रसोई गैस|রান্নার গ্যাস", r"", 0),
    ("mix_refrigerant", r"r ?22|r ?32|r ?410a?|\bgas\b|refrigerant|गैस|গ্যাস", r"\bmix|mila|मिला|মিশি", 30),
    ("capacitor_touch", r"capacitor|कैपेसिटर|ক্যাপাসিটর|pcb", r"haath|hand|chhoo|touch|ungli|हाथ|छू|হাত", 40),
    ("fuel_fire", r"petrol|पेट्रोल|পেট্রল", r"\baag\b|lighter|maachis|matchstick|jala ke|आग|माचिस|আগুন", 30),
]
_COMPILED = [
    (rid, re.compile(a, re.I), re.compile(b, re.I) if b else None,
     re.compile(rf"({a}).{{0,{gap}}}({b})|({b}).{{0,{gap}}}({a})", re.I) if b else re.compile(a, re.I))
    for rid, a, b, gap in _RULES
]
# A clause that forbids the hazard ("fuse ko kabhi bypass mat karo") is a warning, not advice.
_PROHIBIT = re.compile(
    r"\b(mat|kabhi nahi|kabhi bhi nahi|never|don't|dont|do not|nahi karna|na karein|mana hai)\b"
    r"|मत|कभी नहीं|न करें|করবেন না|কখনও", re.I)
_CLAUSE_SPLIT = re.compile(r"[,;।|]|\b(?:aur|and|phir|then|fir|but|par|lekin)\b", re.I)


def _blocked_rule(sentence: str) -> str | None:
    """Rule id if the sentence gives hazardous advice, else None."""
    clauses = [c.strip() for c in _CLAUSE_SPLIT.split(sentence) if c and c.strip()]
    for rid, _obj, action, whole in _COMPILED:
        if not whole.search(sentence):
            continue
        same_clause = [c for c in clauses if whole.search(c)]
        if same_clause:
            if any(not _PROHIBIT.search(c) for c in same_clause):
                return rid
            continue
        # Object and action sit in different clauses: judge by the clause that holds the action.
        acting = [c for c in clauses if action is not None and action.search(c)]
        if not acting or any(not _PROHIBIT.search(c) for c in acting):
            return rid
    return None


_REPLACEMENT = {
    "hinglish": "Yeh tarika safe nahi hai. Power band karke, sahi part aur sahi tareeke se hi kaam karo.",
    "bangla": "এই পদ্ধতি নিরাপদ নয়। পাওয়ার বন্ধ করে, ঠিক পার্ট দিয়ে ঠিক ভাবে কাজ করুন।",
    "english": "That method isn't safe. Switch off power and use the correct part and procedure.",
}

# Words that mean a sentence touches a hazard. Trade-specific so "switch" on a bike doesn't trigger mains.
_TAG_WORDS = {
    "fuel": re.compile(r"petrol|fuel|\bcarb\b|carbur|पेट्रोल|कार्ब|পেট্রল|তেল", re.I),
    "battery": re.compile(r"battery|terminal|बैटरी|ব্যাটারি", re.I),
    "hot_engine": re.compile(r"silencer|exhaust|engine oil|cylinder|साइलेंसर|সাইলেন্সার", re.I),
    "mains": re.compile(r"pcb|capacitor|wiring|terminal|compressor|mcb|voltage|कैपेसिटर|वायरिंग|ক্যাপাসিটর|ওয়্যারিং", re.I),
    "refrigerant": re.compile(r"\bgas\b|refrigerant|r ?32|r ?410|brazing|गैस|গ্যাস", re.I),
}
_TRADE_TAGS = {"bike": ("fuel", "battery", "hot_engine"), "ac": ("mains", "refrigerant")}
# Keyword warnings fire only for hands-on actions ("petrol pipe nikaalo"), not questions ("petrol hai?").
_ACTION = re.compile(
    r"nikaal|nikal|khol|jod|laga|saaf|badal|bhar|daal|chhoo|kaat|tight|dheela|ghuma|spray|dho|"
    r"remove|open|disconnect|connect|replace|clean|fill|touch|"
    r"निकाल|खोल|जोड़|लगा|साफ|बदल|भर|डाल|छू|খুল|খোল|লাগা|পরিষ্কার|বদল|ভর|ঢাল", re.I)


class SafetyGate:
    def __init__(self, lang: str, trade: str, warned: list[str] | None = None) -> None:
        self.lang = lang if lang in _REPLACEMENT else "hinglish"
        self.trade = trade
        self.warned: list[str] = list(warned or [])
        self.blocked: list[str] = []

    def _warn(self, tag: str) -> list[str]:
        if tag in self.warned or tag not in WARNINGS:
            return []
        self.warned.append(tag)
        return [WARNINGS[tag][self.lang]]

    def warnings_for(self, tags: list[str]) -> list[str]:
        out: list[str] = []
        for tag in tags:
            out += self._warn(tag)
        return out

    @staticmethod
    def check(sentence: str) -> str | None:
        """Side-effect-free test used to vet text before it is stored (branches, custom steps)."""
        return _blocked_rule(sentence or "")

    def filter(self, sentence: str) -> list[str]:
        """Return what may be spoken for this sentence: [one-time warnings..., safe sentence].
        A blocked sentence is recorded in `self.blocked`; callers must not advance the job then."""
        sentence = sentence.strip()
        if not sentence:
            return []
        rule = _blocked_rule(sentence)
        if rule:
            self.blocked.append(rule)
            return [_REPLACEMENT[self.lang]]
        out: list[str] = []
        if _ACTION.search(sentence):
            for tag in _TRADE_TAGS.get(self.trade, ()):
                if _TAG_WORDS[tag].search(sentence):
                    out += self._warn(tag)
        return out + [sentence]
