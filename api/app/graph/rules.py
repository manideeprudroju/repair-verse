"""Deterministic orchestrator rules: short-reply intents, repair outcome, model detection,
phone/amount parsing.

Speech engines return Hinglish in Latin or Devanagari and Bangla in Bengali script, so every
rule covers all three. Nothing here calls an LLM.

Design rule (audit C1): a reply only takes a fast path when it is UNAMBIGUOUS. Anything that
carries extra evidence, a negation, a contrast ("par", "but") or a problem word goes to the LLM
(or, for "is it fixed?", is treated as not fixed / asked again). False positives here skip checks
and confirm unresolved repairs, so the rules err towards OTHER.
"""

from __future__ import annotations

import re
import unicodedata

YES, NO, DONE, ACK, REPEAT, OTHER = "YES", "NO", "DONE", "ACK", "REPEAT", "OTHER"
FIXED, NOT_FIXED, ASK_AGAIN = "FIXED", "NOT_FIXED", "ASK_AGAIN"

_DIGITS = str.maketrans("०१२३४५६७८९০১২৩৪৫৬৭৮৯", "01234567890123456789")


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "").lower().translate(_DIGITS)
    text = re.sub(r"(?<=\d),(?=\d)", "", text)  # 1,500 -> 1500
    # Drop punctuation (incl. । and ?) but keep letters, digits and Indic vowel signs (category M).
    text = "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in text)
    return re.sub(r"\s+", " ", text).strip()


def _n(words) -> set[str]:
    return {normalise(w) for w in words}


# Words with no meaning for intent ("haan bhai", "ji sir").
_FILLERS = _n({
    "bhai", "bhaiya", "sir", "boss", "dada", "toh", "to", "ok", "okay", "acha", "achha", "accha", "hmm", "hm",
    "please", "plz", "ab", "abhi", "बस", "भाई", "भैया", "सर", "तो", "अच्छा", "ओके", "দাদা", "ভাই", "আচ্ছা",
})
# Pure affirmations. Nothing here may carry new information.
_YES = _n({
    "haan", "han", "ha", "haa", "haanji", "ji", "jee", "yes", "yeah", "yep", "yup", "bilkul", "sahi", "hai",
    "haan hai", "ji haan", "haan ji", "hain", "hyan", "hya", "ache", "achhe", "ho raha", "aa raha", "aa rahi",
    "हाँ", "हां", "हा", "जी", "जी हाँ", "हाँ जी", "बिल्कुल", "है", "हाँ है", "सही",
    "হ্যাঁ", "হ্যা", "হাঁ", "হুম", "আছে", "হ্যাঁ আছে",
})
_NO = _n({
    "nahi", "nahin", "nai", "na", "naa", "no", "nope", "nahi hai", "bilkul nahi", "nhi", "nehi", "nei", "na na",
    "नहीं", "नही", "ना", "नहीं है", "बिल्कुल नहीं",
    "না", "নেই", "নাহ", "না না",
})
# Step finished. Said after an instruction; never treated as "the repair worked".
_DONE = _n({
    "ho gaya", "ho gya", "hogaya", "hogya", "ho gayi", "ho gai", "kar diya", "kar liya", "kar diya hai", "done",
    "finished", "next", "aage", "agla", "agla step", "next step", "lag gaya", "nikal gaya", "khul gaya",
    "ho gaya hai", "haan ho gaya", "hoye geche", "hoyeche", "korechi", "hoye gechhe",
    "kiya", "kiya hai", "kar di", "kardi", "kardiya", "kar diya maine", "karliya", "ho chuka", "ho chuka hai",
    "ho gya hai", "korlam", "किया", "कर दी", "हो चुका",
    "हो गया", "हो गई", "कर दिया", "कर लिया", "अगला", "हो गया है", "लग गया", "निकल गया", "खुल गया", "हाँ हो गया",
    "হয়ে গেছে", "হয়েছে", "করেছি", "পরেরটা", "পরের",
})
# Acknowledgements: "ok, I heard you" - never "done" and never "yes".
_ACK = _n({
    "theek hai", "thik hai", "theek", "thik", "ok", "okay", "achha", "acha", "accha", "samajh gaya", "samjha",
    "chalo", "got it", "ठीक है", "ओके", "अच्छा", "समझ गया", "ঠিক আছে", "আচ্ছা", "বুঝেছি",
})
_REPEAT = _n({
    "phir se", "fir se", "dobara", "repeat", "again", "kya bola", "kya", "samjha nahi", "samajh nahi aaya",
    "phir se bolo", "dobara bolo", "abar", "abar bolo",
    "फिर से", "दोबारा", "क्या बोला", "क्या", "समझ नहीं आया", "फिर से बोलो",
    "আবার", "আবার বলো", "কী বললে", "বুঝিনি",
})
_CONTRAST = _n({"par", "lekin", "magar", "but", "kintu", "however", "पर", "लेकिन", "मगर", "কিন্তু", "তবে"})
_NEG = _n({"nahi", "nahin", "nai", "na", "no", "not", "nhi", "nehi", "never", "नहीं", "नही", "ना", "না", "নেই", "নি"})
# Words that mean the fault is still there.
_PROBLEM = _n({
    "problem", "prablam", "dikkat", "pareshani", "issue", "still", "wahi", "same", "kharab", "samasya", "band",
    "समस्या", "दिक्कत", "प्रॉब्लम", "खराब", "বন্ধ", "সমস্যা", "প্রবলেম", "খারাপ", "এখনও",
})
_PROBLEM_PHRASES = [normalise(p) for p in ("abhi bhi", "ab bhi", "phir se", "अभी भी", "फिर से", "এখনও", "আবার")]
# Words allowed after "haan"/"nahi"/"ho gaya" without turning the reply into new evidence.
_SOFT_TAIL = _n({
    "hai", "hain", "ji", "sahi", "bilkul", "raha", "rahi", "rahe", "aa", "ho", "dikh", "laga", "lagi", "tha",
    "thi", "hua", "hui", "h", "hu", "gaya", "gayi", "है", "हैं", "जी", "रहा", "रही", "था", "थी", "हुआ", "আছে", "হ্যাঁ",
})
# "No problem now" style phrases: a negated problem word that means FIXED.
_NO_PROBLEM = [normalise(p) for p in (
    "koi problem nahi", "problem nahi hai", "problem nahi", "no problem", "koi dikkat nahi", "dikkat nahi",
    "koi issue nahi", "कोई प्रॉब्लम नहीं", "कोई दिक्कत नहीं", "कोई समस्या नहीं", "কোনো সমস্যা নেই", "সমস্যা নেই",
)]
# Explicit "the repair worked" phrases.
_WORKED = [normalise(p) for p in (
    "chal gayi", "chal gaya", "chalne lagi", "chalne laga", "start ho gayi", "start ho gaya", "start ho rahi",
    "start ho raha", "theek ho gaya", "theek ho gayi", "thik ho gaya", "thik ho gayi", "sahi ho gaya",
    "sahi ho gayi", "fixed", "fix ho gaya", "kaam kar raha", "kaam kar rahi", "thanda kar raha", "cooling aa rahi",
    "चल गई", "चल गया", "ठीक हो गया", "ठीक हो गई", "स्टार्ट हो गई", "स्टार्ट हो गया",
    "ঠিক হয়ে গেছে", "চলছে", "স্টার্ট হয়েছে", "চালু হয়েছে",
)]


def _has_phrase(norm: str, phrases) -> bool:
    padded = f" {norm} "
    return any(f" {p} " in padded for p in phrases)


def _strip_phrases(norm: str, phrases) -> str:
    padded = f" {norm} "
    for p in phrases:
        padded = padded.replace(f" {p} ", " ")
    return re.sub(r"\s+", " ", padded).strip()


def _flags(norm: str) -> tuple[bool, bool, bool]:
    words = set(norm.split())
    neg = bool(words & _NEG)
    contrast = bool(words & _CONTRAST)
    problem = bool(words & _PROBLEM) or _has_phrase(norm, _PROBLEM_PHRASES)
    return neg, contrast, problem


def classify(text: str) -> str:
    """Map an utterance to YES / NO / DONE / ACK / REPEAT / OTHER without an LLM. Strict: when in
    doubt, OTHER (the LLM reads it) - a wrong fast answer is worse than a slower right one."""
    norm = normalise(text)
    if not norm:
        return REPEAT
    words = norm.split()
    core_words = [w for w in words if w not in _FILLERS]
    if not core_words:  # only fillers: "ok", "achha bhai"
        return ACK if (set(words) & _ACK or norm in _ACK) else REPEAT
    core = " ".join(core_words)

    if core in _DONE or norm in _DONE:
        return DONE
    if (core in _REPEAT or norm in _REPEAT) and len(words) <= 4:
        return REPEAT
    if core in _NO or norm in _NO:
        return NO
    if core in _YES or norm in _YES:
        return YES
    if core in _ACK or norm in _ACK:
        return ACK

    neg, contrast, problem = _flags(norm)
    if contrast or len(core_words) > 6:
        return OTHER
    first, two, rest = core_words[0], " ".join(core_words[:2]), core_words[1:]
    soft = lambda ws: all(w in _SOFT_TAIL or w in _YES for w in ws)  # noqa: E731
    if first in _NO and soft(rest) and not problem:
        return NO  # "nahi aa raha", "nahi hai ji"
    if neg or problem:
        return OTHER  # "ho gaya start nahi hua", "haan abhi bhi problem hai"
    if two in _DONE and soft(core_words[2:]):
        return DONE  # "ho gaya hai ji"
    if first in _YES and soft(rest):
        return YES  # "haan aa raha hai"
    return OTHER  # "haan relay badla" carries evidence: the LLM must read it


# Words that make an outcome report unusable as a confirmation (audit follow-up: "Is it fixed?",
# "Fixed yesterday", "Start ho gaya, smoke aa raha hai" must never bill).
_QUESTION_START = _n({"is", "did", "does", "has", "was", "are", "will", "can", "kya", "क्या", "কি"})
_QUESTION_END = _n({"kya", "na", "ki", "kyun", "kaise", "क्या", "ना", "কি", "কিনা"})
_HISTORICAL = _n({
    "kal", "yesterday", "pehle", "pahle", "earlier", "pichhle", "pichle", "last", "parso", "tha", "thi", "thhe",
    "before", "previously", "कल", "पहले", "था", "थी", "थे", "পরশু", "কাল", "আগে", "ছিল",
})
_UNCERTAIN = _n({"shayad", "sayad", "lagta", "lagti", "maybe", "probably", "perhaps", "doubt", "शायद", "लगता",
                 "লাগছে", "হয়তো"})
_UNCERTAIN_PHRASES = [normalise(p) for p in (
    "pata nahi", "lag raha hai", "i think", "not sure", "sure nahi", "पता नहीं", "लग रहा है", "জানি না", "মনে হয়",
)]
# A new or remaining symptom in the same breath as "it works" is a contradiction, not a confirmation.
_SYMPTOM = _n({
    "dhuaan", "dhuan", "dhua", "smoke", "awaaz", "aawaz", "awaz", "noise", "sound", "leak", "tapak", "garam",
    "hot", "heat", "smell", "badboo", "vibration", "jhatka", "kaanp", "trip", "error", "blink", "misfire",
    "धुआं", "धुआँ", "आवाज़", "आवाज", "लीक", "गरम", "झटका", "ধোঁয়া", "আওয়াজ", "শব্দ", "গরম", "লিক",
})


def _is_question(raw: str, norm: str) -> bool:
    words = norm.split()
    if "?" in (raw or "") or "؟" in (raw or ""):
        return True
    return bool(words) and (words[0] in _QUESTION_START or words[-1] in _QUESTION_END)


def outcome(text: str) -> str:
    """Answer to "is the problem fixed?": FIXED only on an explicit, unqualified, present-tense yes.
    Questions, past events, doubt and contradictions are asked again (never billed)."""
    norm = normalise(text)
    if not norm:
        return ASK_AGAIN
    words = set(norm.split())
    if _is_question(text, norm):
        return ASK_AGAIN  # "Is it fixed?", "theek hua kya"
    if words & _HISTORICAL:
        return ASK_AGAIN  # "Fixed yesterday", "pehle chal rahi thi"
    if words & _UNCERTAIN or _has_phrase(norm, _UNCERTAIN_PHRASES):
        return ASK_AGAIN  # "shayad theek ho gaya", "pata nahi"
    neg, contrast, problem = _flags(norm)
    if _has_phrase(norm, _NO_PROBLEM):
        rest = _strip_phrases(norm, _NO_PROBLEM)
        r_neg, r_contrast, r_problem = _flags(rest)
        if not (r_neg or r_contrast or r_problem or set(rest.split()) & _SYMPTOM):
            return FIXED  # "haan, ab koi problem nahi"
    if contrast or words & _SYMPTOM:
        return ASK_AGAIN  # "chal gayi par awaaz hai", "start ho gaya smoke aa raha hai"
    if neg or problem:
        return NOT_FIXED  # "ho gaya start nahi hua", "haan abhi bhi problem hai"
    intent = classify(text)
    if intent == YES or _has_phrase(norm, _WORKED):
        return FIXED
    if intent == NO:
        return NOT_FIXED
    if intent in (DONE, ACK, REPEAT):
        return ASK_AGAIN  # "ho gaya" / "ok" does not say whether the fault is gone
    return OTHER


_RESEARCH = re.compile(r"\b(internet|google|online|research|search|net pe|khoj|dhoondo|dhundo)\b"
                       r"|इंटरनेट|गूगल|ইন্টারনেট|গুগল", re.I)


def wants_research(text: str) -> bool:
    """Mechanic explicitly asks to look it up ("internet pe dekho")."""
    return bool(_RESEARCH.search(text or ""))


# ---------------------------------------------------------------------------
# Vehicle model detection
# ---------------------------------------------------------------------------
_MODELS = {
    "splendor": ("Hero Splendor Plus", r"spl[ea]nd[eo]r|splender|स्प्लेंडर|स्प्लैंडर|স্প্লেন্ডার|স্প্লেন্ডর"),
    "passion": ("Hero Passion", r"passion|पैशन|প্যাশন"),
    "hf_deluxe": ("Hero HF Deluxe", r"hf\s*deluxe|एचएफ"),
    "shine": ("Honda Shine", r"\bshine\b|शाइन|শাইন"),
    "activa": ("Honda Activa", r"activa|एक्टिवा|অ্যাক্টিভা"),
    "pulsar": ("Bajaj Pulsar", r"pulsar|पल्सर|পালসার"),
    "platina": ("Bajaj Platina", r"platina|प्लेटिना"),
}


def detect_model(text: str) -> tuple[str | None, str | None]:
    low = (text or "").lower()
    for key, (name, pattern) in _MODELS.items():
        if re.search(pattern, low):
            return key, name
    return None, None


# ---------------------------------------------------------------------------
# Recall query cleanup: drop Hinglish/Bangla glue words so full-text matches meaningful terms.
# ---------------------------------------------------------------------------
_STOP = _n({
    "hai", "hain", "ho", "raha", "rahi", "rahe", "ka", "ki", "ke", "ko", "se", "me", "mein", "pe", "par", "aur",
    "ek", "ye", "yeh", "wo", "woh", "kya", "bhi", "toh", "to", "tha", "thi", "hua", "hui", "gaya", "gayi", "jo",
    "the", "is", "a", "an", "of", "and", "it", "my", "bhai", "bhaiya", "sir", "ji", "ab", "kuch", "bahut", "meri",
    "mera", "hamara", "aap", "please", "haan", "han", "ha", "theek", "achha", "ok", "okay",
    "baar", "jaati", "jaata", "jaate", "jati", "jata", "roz", "bilkul", "abhi", "kabhi", "wala", "wali",
    "है", "हैं", "हो", "रहा", "रही", "का", "की", "के", "को", "से", "में", "पे",
    "और", "भी", "तो", "था", "थी", "भाई", "জী", "আর", "এর", "তে", "টা", "হচ্ছে", "দাদা",
})


def recall_query(text: str) -> str:
    words = [w for w in normalise(text).split() if w not in _STOP]
    return " ".join(dict.fromkeys(words))  # de-duplicated, order kept


def content_words(text: str) -> int:
    return len(recall_query(text).split())


def new_terms(text: str, known: str) -> set[str]:
    """Content words in `text` that the last recall query did not have (audit D1)."""
    return set(recall_query(text).split()) - set(recall_query(known).split()) - _NEG


# ---------------------------------------------------------------------------
# Job card parsing (audit: billing). Numbers are parsed as WHOLE tokens with explicit ranges;
# the phone number and amounts never share digits.
# ---------------------------------------------------------------------------
MAX_AMOUNT_INR = 20000
_PHONE_SPAN = re.compile(r"\+?\d[\d\s\-]{8,24}\d")


def _phone_match(text: str) -> tuple[str | None, str]:
    """Return (10-digit mobile, text with that number removed)."""
    t = normalise(text)
    for m in _PHONE_SPAN.finditer(t):
        d = re.sub(r"\D", "", m.group(0))
        if len(d) == 12 and d.startswith("91"):
            d = d[2:]
        elif len(d) == 11 and d.startswith("0"):
            d = d[1:]
        if len(d) == 10 and d[0] in "6789":
            return d, (t[: m.start()] + " " + t[m.end():]).strip()
    return None, t


def parse_phone(text: str) -> str | None:
    """A valid Indian mobile number (exactly 10 digits after an optional +91 / 0), else None."""
    return _phone_match(text)[0]


def has_long_number(text: str) -> bool:
    """True when the text holds 7+ digits that are not a valid phone number (likely a misheard one)."""
    phone, rest = _phone_match(text)
    return phone is None and len(re.sub(r"\D", "", rest)) >= 7


_LABOUR_WORDS = re.compile(r"\b(labou?r|mazdoori|majdoori|majuri|charge|मजदूरी|लेबर|चार्ज|লেবার|মজুরি|চার্জ)\b")
_CURRENCY = re.compile(r"₹|\brs\b|\brupaye\b|\brupees?\b|\brupay\b|रुपये|रुपए|টাকা", re.I)
_NEGATIVE = re.compile(r"(^|[^\w])[-−–]\s*[\d०-९০-৯]|\b(minus|negative)\b|माइनस", re.I)


def mentions_labour(text: str) -> bool:
    return bool(_LABOUR_WORDS.search(normalise(text)))


def mentions_amount(text: str) -> bool:
    """Labour keyword or a currency word: the number in this utterance is money, never a phone."""
    return mentions_labour(text) or bool(_CURRENCY.search(text or ""))


def parse_labour(text: str) -> int | str | None:
    """Field-specific labour amount: exactly one whole number, 0..MAX_AMOUNT_INR.
    Never reads a phone number: in a labour utterance every number is money, so
    'labour 9876543210' is out of range (invalid), not a phone. Negative amounts are invalid.
    Returns None if there is no number, 'invalid' if negative, out of range or ambiguous."""
    if _NEGATIVE.search(text or ""):
        return "invalid"
    nums = [tok for tok in normalise(text).split() if tok.isdigit()]
    if not nums:
        return None
    if len(nums) > 1:
        return "invalid"
    value = int(nums[0])
    return value if 0 <= value <= MAX_AMOUNT_INR else "invalid"


# Phone numbers never reach logs, stored transcripts or persisted state (privacy).
_PHONE_LIKE = re.compile(r"\+?\d[\d\s\-,]{8,30}\d")


def redact_phones(text: str, keep_last: int = 4) -> str:
    """'call 98765 43210' -> 'call ******3210' (keep_last=0: 'call [number removed]'). Works on
    Devanagari/Bengali digits and on the spaced read-back form ('9 8 7 6 5, 4 3 2 1 0'). Short
    numbers (amounts) are left alone."""
    if not text:
        return text
    translated = text.translate(_DIGITS)  # same length, so match positions map back 1:1
    out, last = [], 0
    for m in _PHONE_LIKE.finditer(translated):
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 13:
            out.append(text[last:m.start()])
            out.append("******" + digits[-keep_last:] if keep_last else "[number removed]")
            last = m.end()
    out.append(text[last:])
    return "".join(out)


_SKIP = re.compile(r"\b(skip|chhodo|rehne do|baad mein|later|number nahi|no number)\b|छोड़ो|रहने दो|বাদ দাও|থাক", re.I)
_REPLACED = re.compile(
    r"\b(badla|badli|badal diya|badal di|naya|nayi|new|replace|replaced|lagaya|lagayi|daala|daali)\b"
    r"|बदला|बदली|नया|नई|लगाया|লাগিয়েছি|বদলেছি|নতুন", re.I)
_NOT_REPLACED = re.compile(
    r"\b(saaf|clean|cleaned|purana|purani|old|repair kiya|theek kiya)\b|साफ|पुराना|পরিষ্কার|পুরনো", re.I)


def says_skip(text: str) -> bool:
    return bool(_SKIP.search(text or ""))


def part_used(text: str) -> bool | None:
    """Answer to "did you replace <part>?": True / False / None (unclear)."""
    norm = normalise(text)
    neg, contrast, _ = _flags(norm)
    if contrast:
        return None
    if neg or _NOT_REPLACED.search(norm) or classify(text) == NO:
        return False
    if _REPLACED.search(norm) or classify(text) == YES:
        return True
    return None
