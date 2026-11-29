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
# "The problem is solved": phrases that contain a problem word but mean FIXED.
_SOLVED = [normalise(p) for p in (
    "problem solved", "problem solve ho gaya", "problem solve ho gayi", "problem khatam ho gayi", "problem khatam",
    "problem theek ho gayi", "problem theek ho gaya", "प्रॉब्लम सॉल्व हो गई", "प्रॉब्लम खत्म", "समस्या हल हो गई",
    "সমস্যা মিটে গেছে",
)]
# After "problem nahi", these verbs mean the problem did NOT go away ("problem nahi gayi").
_RESOLVE_VERBS = _n({"gayi", "gaya", "gai", "gya", "hati", "hata", "hatti", "sudhri", "sudhra", "miti", "mita",
                     "गई", "गया", "हटी", "हटा", "सुधरी", "सुधरा", "मिटी", "গেল", "গেছে", "যায়নি", "মেটেনি"})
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


# English negation, including contractions: normalise() turns "isn't" into "isn t".
_EN_NEG = re.compile(r"\b(?:not|never|cannot|(?:isn|doesn|didn|wasn|weren|won|can|hasn|haven|hadn|aren|don|couldn|"
                     r"wouldn|shouldn|ain)\s+t|isnt|doesnt|didnt|wasnt|wont|cant|dont|hasnt|havent|arent)\b")


def _flags(norm: str) -> tuple[bool, bool, bool]:
    words = set(norm.split())
    neg = bool(words & _NEG) or bool(_EN_NEG.search(norm))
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
                 "লাগছে", "হয়তো",
                 # future claims are not a present-tense fix: "theek ho jayega", "it'll be fine", "should work"
                 "should", "might", "will", "ll", "would", "hopefully", "guess", "hoga", "hogi", "jayega", "jayegi",
                 "jaayega", "jaayegi", "chalega", "chalegi", "होगा", "होगी", "जाएगा", "जाएगी", "चलेगा", "चलेगी", "হবে"})
_UNCERTAIN_PHRASES = [normalise(p) for p in (
    "pata nahi", "lag raha hai", "i think", "not sure", "sure nahi", "पता नहीं", "लग रहा है", "জানি না", "মনে হয়",
)]
# A new or remaining symptom in the same breath as "it works" is a contradiction, not a confirmation.
_SYMPTOM = _n({
    "dhuaan", "dhuan", "dhua", "smoke", "awaaz", "aawaz", "awaz", "noise", "sound", "leak", "tapak", "garam",
    "hot", "heat", "smell", "badboo", "vibration", "jhatka", "kaanp", "trip", "error", "blink", "misfire",
    "धुआं", "धुआँ", "आवाज़", "आवाज", "लीक", "गरम", "झटका", "ধোঁয়া", "আওয়াজ", "শব্দ", "গরম", "লিক",
    "jhatke", "kamzor", "weak", "slow", "dheere", "dheemi", "mileage", "pickup", "overheat", "ruk", "bujh",
    "कमज़ोर", "कमजोर", "धीमी", "धीरे", "माइलेज", "पिकअप", "रुक", "झटके", "দুর্বল", "আস্তে",
})
# "It works for now": temporary success is not a fix.
_TEMPORARY = [normalise(p) for p in (
    "abhi ke liye", "abhi to", "abhi toh", "filhaal", "for now", "temporarily", "thodi der", "kuch der", "ek baar",
    "kabhi kabhi", "sometimes", "अभी के लिए", "फिलहाल", "थोड़ी देर", "कुछ देर", "एक बार", "कभी कभी",
    "এখনকার মতো", "কিছুক্ষণ", "একবার", "মাঝে মাঝে",
    "so far", "for the moment", "for the time being", "till now", "abhi tak", "ab tak", "अभी तक", "अब तक",
    "এখন পর্যন্ত",
)]
# Partial repair claims: "thoda theek hua", "mostly working", "pehle se better".
_PARTIAL = _n({"thoda", "thodi", "thora", "aadha", "adha", "partially", "partly", "mostly", "almost", "nearly",
               "lagbhag", "better", "improve", "improved", "behtar", "थोड़ा", "थोड़ी", "आधा", "बेहतर", "लगभग",
               "কিছুটা", "একটু", "প্রায়", "অর্ধেক"})
_PARTIAL_PHRASES = [normalise(p) for p in ("kuch had tak", "kuch hadd tak", "kind of", "sort of", "more or less",
                                           "pehle se", "पहले से", "कुछ हद तक", "আগের চেয়ে")]  # "phir se band ho gayi" is a failure report (problem word "band"), not a temporary success
_ONE_GO = [normalise(p) for p in ("ek baar mein", "ek hi baar mein", "एक बार में", "একবারেই")]  # "in one go" is fine
# A real yes word (not "hai"/"ji"), to spot "haan ... nahi" contradictions.
_STRONG_YES = _n({"haan", "han", "ha", "haa", "haanji", "yes", "yeah", "yep", "yup", "हाँ", "हां", "हा",
                  "হ্যাঁ", "হ্যা", "হাঁ"})


def _is_question(raw: str, norm: str) -> bool:
    words = norm.split()
    if "?" in (raw or "") or "؟" in (raw or ""):
        return True
    return bool(words) and (words[0] in _QUESTION_START or words[-1] in _QUESTION_END)


def _negated_success(norm: str) -> bool:
    """An English negation (up to three words) right before a success phrase: "isn't working now"."""
    toks = norm.split()
    for phrases in (_WORKED, _WORKING_NOW, _WORKED_REPLY):
        for p in phrases:
            pt = p.split()
            for i in range(len(toks) - len(pt) + 1):
                if toks[i:i + len(pt)] == pt and _EN_NEG.search(" ".join(toks[max(0, i - 3):i])):
                    return True
    return False


# Confirmation fast paths use full utterances, not keyword presence. Keep these small: an
# unfamiliar report is clarified rather than silently marked fixed or used as learning evidence.
_CONFIRM_YES = _STRONG_YES | _n({"bilkul", "ji", "jee", "बिल्कुल", "जी", "অবশ্যই", "জি"})
_CONFIRM_POLITE = _n({"bhai", "bhaiya", "sir", "boss", "dada", "ji", "jee", "भाई", "भैया", "सर", "जी", "দাদা", "ভাই", "জি"})
_SUCCESS_PREFIX = _CONFIRM_YES | _CONFIRM_POLITE | _n({
    "ab", "abhi", "now", "bike", "gaadi", "gadi", "motorcycle", "scooter", "ac", "engine", "it", "the",
    "अब", "अभी", "गाड़ी", "बाइक", "इंजन", "এখন", "বাইক", "গাড়ি", "এসি", "ইঞ্জিন",
    # "yes, it's fixed" (normalise: "it s"), "it is fixed now"
    "s", "is",
    # the vehicle by name: "Splendor start ho gayi", "meri Activa chal gayi"
    "meri", "mera", "मेरी", "मेरा", "আমার", "hero", "honda", "bajaj", "splendor", "splender", "plus", "passion",
    "hf", "deluxe", "shine", "activa", "pulsar", "platina", "स्प्लेंडर", "स्प्लैंडर", "पैशन", "शाइन", "एक्टिवा",
    "पल्सर", "प्लेटिना", "হিরো", "হোন্ডা", "স্প্লেন্ডার", "স্প্লেন্ডর", "প্যাশন", "শাইন", "অ্যাক্টিভা", "পালসার",
})
# Thanks after the success is not residue: "haan chal gayi, thank you".
_SUCCESS_TAIL = _CONFIRM_POLITE | _n({"hai", "hain", "now", "ab", "है", "हैं", "अब", "এখন", "thanks", "thank", "you",
                                      "thankyou", "shukriya", "dhanyavad", "dhanyawad", "शुक्रिया", "धन्यवाद",
                                      "ধন্যবাদ"})
# The final start-test report in the existing Splendor flow is an explicit allowed lead-in.
_SUCCESS_LEAD_IN = _n({"kick maari", "kick mari", "किक मारी", "kick lagayi", "किक लगाई",
                       "ho gaya", "हो गया", "হয়ে গেছে"}) | set(_ONE_GO)  # "ho gaya, chal gayi"


def _clean_yes(norm: str) -> bool:
    words = norm.split()
    return bool(set(words) & _CONFIRM_YES) and all(w in (_CONFIRM_YES | _CONFIRM_POLITE) for w in words)


def _whole_phrase(norm: str, phrases, prefix: set[str], suffix: set[str]) -> bool:
    """Find a complete phrase with only explicitly permitted surrounding words."""
    words = norm.split()
    for phrase in phrases:
        part = phrase.split()
        for i in range(len(words) - len(part) + 1):
            if (words[i:i + len(part)] == part and all(w in prefix for w in words[:i])
                    and all(w in suffix for w in words[i + len(part):])):
                return True
    return False


def _clean_success(norm: str, phrases) -> bool:
    if _whole_phrase(norm, phrases, _SUCCESS_PREFIX, _SUCCESS_TAIL):
        return True
    # Allow a bounded, known start-test lead-in; never discard arbitrary clauses.
    words = norm.split()
    for lead in _SUCCESS_LEAD_IN:
        part = lead.split()
        for i in range(len(words) - len(part) + 1):
            if words[i:i + len(part)] == part and all(w in _SUCCESS_PREFIX for w in words[:i]):
                if _whole_phrase(" ".join(words[i + len(part):]), phrases, _SUCCESS_PREFIX, _SUCCESS_TAIL):
                    return True
    return False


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
    if _has_phrase(_strip_phrases(norm, _ONE_GO), _TEMPORARY):
        return ASK_AGAIN  # "abhi ke liye chal gayi", "ek baar start hui", "so far so good"
    if words & _PARTIAL or _has_phrase(norm, _PARTIAL_PHRASES):
        return ASK_AGAIN  # "thoda theek hua", "it's mostly working": partial is not fixed
    if _negated_success(norm):
        return NOT_FIXED  # "it isn't working now", "it's not fixed", "it hasn't been fixed"
    neg, contrast, problem = _flags(norm)
    for phrases, negated in ((_NO_PROBLEM, True), (_SOLVED, False)):
        if _has_phrase(norm, phrases):
            rest = _strip_phrases(norm, phrases)
            if negated and set(rest.split()) & _RESOLVE_VERBS:
                return NOT_FIXED  # "problem nahi gayi": the problem did not go away
            r_neg, r_contrast, r_problem = _flags(rest)
            if not (r_neg or r_contrast or r_problem or set(rest.split()) & _SYMPTOM):
                return FIXED if _clean_success(norm, phrases) else ASK_AGAIN
            return ASK_AGAIN  # "nahi, koi problem nahi", "problem khatam par awaaz": mixed, ask again
    if contrast or words & _SYMPTOM:
        return ASK_AGAIN  # "chal gayi par awaaz hai", "start ho gaya smoke aa raha hai"
    if neg and not problem and (words & _STRONG_YES or _has_phrase(norm, _WORKED_REPLY)
                                or _has_phrase(norm, _WORKING_NOW)):
        return ASK_AGAIN  # "nahi, sab theek hai", "haan nahi hua": contradictory, ask again
    if neg or problem:
        return NOT_FIXED  # "ho gaya start nahi hua", "haan abhi bhi problem hai"
    intent = classify(text)
    if _clean_yes(norm) or _clean_success(norm, _WORKED + _WORKING_NOW + _WORKED_REPLY):
        return FIXED  # "haan chal gayi", "हाँ, सब ठीक है", "yes it's working"
    if intent == YES or _has_phrase(norm, _WORKED + _WORKING_NOW + _WORKED_REPLY):
        return ASK_AGAIN  # success language plus unexplained words: do not assume the whole fault is gone
    if intent == NO:
        return NOT_FIXED
    if intent in (DONE, ACK, REPEAT):
        return ASK_AGAIN  # "ho gaya" / "ok" does not say whether the fault is gone
    return OTHER


# --- Live-test follow-up (29 Nov): a job must always be able to reach "is it fixed?" and the bill,
# and must never advance a step, bill, or learn on a reply that does not clearly say so.
_QWORDS = _n({"kya", "kaise", "kyun", "kyu", "kaun", "kaunsa", "kitna", "kitni", "kahan", "kab", "what", "how", "why",
              "which", "where", "when", "क्या", "कैसे", "क्यों", "कौन", "कितना", "कितनी", "कहाँ", "कब",
              "কি", "কী", "কেন", "কিভাবে", "কত", "কখন", "কোথায়"})
# Information questions ("bill kitna hua?"); a yes/no "kya" can still be a polite request.
_INFO_Q = _QWORDS - _n({"kya", "क्या", "কি", "কী"})

# "I did it" phrases. A step report advances without the LLM only if it says it was DONE, never what was
# found: measurements and conditions ("12 volt hai", "plug kaala hai") are judged against the step by the LLM.
_COMPLETE = [normalise(p) for p in (
    "ho gaya", "ho gayi", "ho gai", "ho gya", "kar diya", "kar diye", "kar di", "kar dia", "kar liya", "kar liye",
    "kar li", "laga diya", "laga diye", "laga di", "lagaya", "lagaye", "badal diya", "badal diye", "badal di",
    "badla", "badle", "nikaal diya", "nikal diya", "nikala", "saaf kiya", "tight kiya", "check kiya", "dekh liya",
    "done", "finished", "fitted", "replaced", "cleaned", "tightened", "checked",
    "हो गया", "हो गई", "कर दिया", "कर दिए", "कर दी", "कर लिया", "कर ली", "लगा दिया", "लगाया", "बदल दिया",
    "बदला", "निकाल दिया", "निकाला", "साफ किया", "टाइट किया", "चेक किया", "देख लिया",
    "হয়ে গেছে", "করেছি", "করে দিয়েছি", "লাগিয়েছি", "বদলেছি", "খুলেছি", "পরিষ্কার করেছি", "দেখেছি",
)]
# Action words that may sit next to a completion verb without being a finding ("saaf kar diya").
_ACTION = _n({"saaf", "tight", "fit", "clean", "check", "badal", "laga", "nikaal", "nikal", "naya", "nayi", "new",
              "साफ", "टाइट", "फिट", "चेक", "नया", "नई", "পরিষ্কার", "টাইট", "নতুন"})


def _words_of(text: str) -> set[str]:
    return set(normalise(text).split())


def completion_report(text: str, step: str = "") -> bool:
    """Guide phase: "haan ho gaya, terminals saaf kar diye" = the step was done. True only for a completion
    phrase plus words that come from the current step itself (or plain action words). Digits, conditions,
    negation, contrast, problems, symptoms, doubt and questions all go to the LLM, which judges them
    against the step."""
    norm = normalise(text)
    if not norm or any(ch.isdigit() for ch in norm) or not _has_phrase(norm, _COMPLETE):
        return False
    words = set(norm.split())
    if _is_question(text, norm) or words & (_QWORDS | _SYMPTOM | _UNCERTAIN | _HISTORICAL):
        return False
    neg, contrast, problem = _flags(norm)
    if neg or contrast or problem or _has_phrase(norm, _UNCERTAIN_PHRASES):
        return False
    rest = set(_strip_phrases(norm, _COMPLETE).split()) - _FILLERS - _YES - _SOFT_TAIL - _STOP - _ACTION - _DONE
    step_words = _words_of(step)
    return all(w in step_words or any(len(w) >= 4 and (s.startswith(w) or w.startswith(s)) for s in step_words
                                      if len(s) >= 4) for w in rest)


def is_question(text: str) -> bool:
    """ "ho gaya?", "ho gaya kya", "kitna tight karna hai": asking, not reporting."""
    norm = normalise(text)
    return _is_question(text, norm) or bool(set(norm.split()) & _INFO_Q)


# Steps whose result is a value (voltage, pressure...) need the reading itself, not just "ho gaya".
# A step that also says to set / adjust / fix something ("gap check karo... set karo") is an action.
_MEASURE = re.compile(r"volt|multimeter|\bmeter\b|pressure|reading|\bpsi\b|\bamps?\b|ampere|\bohms?\b|naap|"
                      r"measure|वोल्ट|मीटर|प्रेशर|ভোল্ট|মিটার|প্রেশার|\d\s*v\b", re.I)
_ADJUST = re.compile(r"\bset\b|adjust|badal|bhar|\bdho\b|saaf|tight|लगा|बदल|साफ|टाइट|বদল|পরিষ্কার", re.I)


def needs_reading(step: str) -> bool:
    return bool(step) and bool(_MEASURE.search(step)) and not _ADJUST.search(step)


def has_reading(text: str) -> bool:
    return any(ch.isdigit() for ch in normalise(text))


# "Everything is closed up": a done form of putting back / fitting / closing.
_CLOSED_UP = [normalise(p) for p in (
    "laga diya", "laga diye", "laga di", "laga dia", "lagaya", "lagaye", "band kar diya", "fit kar diya", "kas diya",
    "tight kar diya", "wapas laga diya", "ho gaya", "kar diya", "lag gaya", "lag gaye",
    "लगा दिया", "लगा दिए", "लगाया", "बंद कर दिया", "फिट कर दिया", "कस दिया", "टाइट कर दिया", "हो गया", "कर दिया",
    "লাগিয়ে দিয়েছি", "লাগিয়েছি", "লাগানো হয়েছে", "হয়ে গেছে", "বন্ধ করেছি",
    "put it back", "put everything back", "put back", "closed up", "all closed", "everything is back", "all back", "done",
)]
# Words allowed next to it: what was closed up, and how ("sab wapas theek se", "cap aur cover").
_CLOSE_OK = _n({
    "sab", "sabkuch", "saara", "sara", "wapas", "waapas", "theek", "thik", "se", "sahi", "poora", "pura", "dhang",
    "achhe", "acche", "aur", "cap", "cover", "terminal", "terminals", "bolt", "bolts", "nut", "nuts", "plug", "pipe",
    "wire", "clamp", "panel", "everything", "all", "back", "properly", "and", "it", "s", "is", "are", "i", "ve",
    "have", "has", "been", "the", "सब", "वापस", "ठीक", "से", "सही", "पूरा", "ढंग", "और", "কভার", "সব", "আবার",
    "ঠিকমতো", "ভালো", "করে", "আর",
})


# A close-up acknowledgement is deliberately narrower than a guide-step DONE. Navigation,
# removal, opening and historical reports must never count as reassembly.
_CLOSE_DONE = _n({"ho gaya", "ho gya", "hogaya", "hogya", "ho gayi", "ho gai", "ho gaya hai",
                  "done", "finished", "kar diya", "kar liya", "kar diya hai", "all done",
                  "हो गया", "हो गई", "हो गया है", "कर दिया", "कर लिया", "হয়ে গেছে", "হয়েছে", "করেছি",
                  "hoye geche", "hoyeche", "korechi"})
_CLOSE_ACTIONS = [p for p in _CLOSED_UP if p not in _n({"ho gaya", "kar diya", "done", "lag gaya", "lag gaye", "हो गया", "कर दिया", "হয়ে গেছে"})]
_CLOSE_PREFIX = _CONFIRM_YES | _CONFIRM_POLITE | (_CLOSE_OK - _n({"s", "is", "are", "has", "been"}))
_CLOSE_TAIL = _CONFIRM_POLITE | _n({"hai", "hain", "now", "है", "हैं", "properly", "ঠিকমতো"})


def affirms(text: str) -> bool:
    """Accept only a clean yes, a complete done reply, or a specific reassembly statement."""
    norm = normalise(text)
    if not norm or is_question(text):
        return False
    neg, contrast, problem = _flags(norm)
    if neg or contrast or problem or set(norm.split()) & (_HISTORICAL | _UNCERTAIN):
        return False
    return (_clean_yes(norm)
            or _whole_phrase(norm, _CLOSE_DONE, _CONFIRM_YES | _CONFIRM_POLITE, _CONFIRM_POLITE)
            or _whole_phrase(norm, _CLOSE_ACTIONS, _CLOSE_PREFIX, _CLOSE_TAIL))


# Strong "it works now" phrases, recognised in the diagnose and guide phases too (there they only lead
# to the explicit "is it fully fixed?" question, never straight to the bill).
_WORKING_NOW = [normalise(p) for p in (
    "start ho gaya", "start ho gayi", "start ho gai", "chal gaya", "chal gayi", "chalne laga", "chalne lagi",
    "theek ho gaya", "theek ho gayi", "thik ho gaya", "thik ho gayi", "sahi ho gaya", "sahi ho gayi",
    "fix ho gaya", "fixed", "it works", "working now", "it started", "cooling aa rahi", "thanda kar raha",
    "स्टार्ट हो गया", "स्टार्ट हो गई", "चल गया", "चल गई", "ठीक हो गया", "ठीक हो गई", "सही हो गया",
    "ঠিক হয়ে গেছে", "স্টার্ট হয়েছে", "স্টার্ট হয়ে গেছে", "চালু হয়েছে", "চালু হয়ে গেছে",
)]
# Natural answers to "is the problem fully fixed?" that only count as yes in the confirm step.
_WORKED_REPLY = [normalise(p) for p in (
    "sab theek hai", "sab thik hai", "sab sahi hai", "ab theek hai", "ab thik hai", "ekdum theek", "bilkul theek",
    "ek dum theek", "ekdum theek hai", "ek dum theek hai", "ekdum sahi", "ek dum sahi",
    "all good", "all ok", "all okay", "it s working", "its working", "working fine", "working properly",
    "problem solved", "solved", "yes it is", "it is fixed", "it is working",
    "सब ठीक है", "सब सही है", "अब ठीक है", "एकदम ठीक", "बिल्कुल ठीक",
    "সব ঠিক আছে", "সব ঠিক", "এখন ঠিক আছে", "একদম ঠিক",
)]


def says_working(text: str) -> bool:
    """The mechanic volunteers that the vehicle works now ("start ho gaya")."""
    return _has_phrase(normalise(text), _WORKING_NOW) and outcome(text) == FIXED


_BILL = _n({"bill", "बिल", "বিল", "invoice"})  # whole words: "बिल्कुल" (bilkul) is not a bill
_DONT = _n({"mat", "मत", "নয়", "don", "dont"})
# Request forms. Bare "do" / "दो" / "दे" only count after a verb stem ("bana do") or as the last word right
# after the bill word ("bill do"): "bill do sau ka hai" is "the bill is two hundred".
_IMPER = _n({
    "dedo", "banao", "banado", "banaiye", "banaye", "banayiye", "chahiye", "bhejo", "bhejiye", "nikalo", "karo",
    "kijiye", "dijiye", "doge", "denge", "please", "plz", "pls",
    "बनाओ", "बनाइए", "बनाइये", "बनाएं", "बनाये", "बनादो", "चाहिए", "भेजो", "भेजिए", "निकालो", "करो", "कीजिए",
    "दीजिए", "दोगे", "देंगे", "দাও", "দিন", "বানাও", "বানান", "পাঠাও", "পাঠান", "চাই", "করুন",
})
_ENG_ASK = _n({"make", "create", "send", "generate", "prepare", "need", "want"})
_BARE_DO = _n({"do", "दो", "दे"})
_STEMS = _n({"bana", "banaa", "de", "kar", "bhej", "nikal", "likh", "बना", "दे", "कर", "भेज", "निकाल", "लिख"})
_ASK_PHRASES = [normalise(p) for p in ("banana hai", "banani hai", "बनाना है", "बनानी है")]
# Past / done forms: "bill send kar diya", "bill ban gaya" are statements, not requests.
_PAST = _n({"diya", "diye", "dia", "kiya", "gaya", "gayi", "gai", "bana", "दिया", "दिए", "किया", "गया", "गई",
            "बना", "দিয়েছি", "করেছি", "হয়ে"})


def _clauses(text: str) -> list[list[str]]:
    return [w for w in (normalise(part).split() for part in re.split(r"[,.;:!?।॥|]+", text or "")) if w]


def _bill_clause(text: str) -> tuple[list[str], int] | None:
    for words in _clauses(text):
        at = next((i for i, w in enumerate(words) if w in _BILL), None)
        if at is not None:
            return words, at
    return None


def wants_bill(text: str) -> bool:
    """An affirmative request for the bill ("bill bana do", "नहीं, हो गया, बिल बना दो", "bill please").
    Judged on the clause that holds the bill word. Not a mention or a question ("bill kitna hua?"), not a
    statement ("bill bana diya", "bill do sau ka hai"), and not with a negation after the bill word, just
    before it, or right before the request verb ("bill mat banao", "nahi chahiye bill")."""
    if set(normalise(text).split()) & _INFO_Q:
        return False
    found = _bill_clause(text)
    if not found:
        return False
    words, at = found
    negs = _NEG | _DONT
    if set(words[at + 1:]) & negs or set(words[max(0, at - 2):at]) & negs:
        return False
    for i, w in enumerate(words):
        if (w in _IMPER or w in _ENG_ASK or w in _BARE_DO) and set(words[max(0, i - 2):i]) & negs:
            return False  # "nahi chahiye", "don't make"
    if any(w in _IMPER for w in words) or _has_phrase(" ".join(words), _ASK_PHRASES):
        return True
    for i, w in enumerate(words):
        if w in _BARE_DO and ((i > 0 and words[i - 1] in _STEMS) or (i == at + 1 == len(words) - 1)):
            return True
    return bool(set(words) & _ENG_ASK) and not set(words) & _PAST


# Explicit request shapes. Do not remove arbitrary tokens from a mixed utterance: e.g.
# "haan bill bana do clutch slipping" must stay in confirm, not enter billing.
_BILL_REQUEST_ACTIONS = _n({
    "bana do", "banaa do", "de do", "bhej do", "kar do", "nikal do", "likh do", "banana hai", "banani hai",
    "बना दो", "दे दो", "भेज दो", "कर दो", "निकाल दो", "बनाना है", "बनानी है", "করে দাও", "বানিয়ে দাও",
    "make", "create", "generate", "prepare", "send", "need", "want", "do", "दो", "दे",
}) | (_IMPER - _n({"please", "plz", "pls"}))
_BILL_POLITE = _CONFIRM_POLITE | _n({"please", "plz", "pls", "jaldi", "ab", "abhi", "now", "quickly",
                                    "कृपया", "जल्दी", "अब", "দয়া করে", "তাড়াতাড়ি", "এখন"})
_BILL_REQUESTS = ({f"{bill} {action}" for bill in _BILL for action in _BILL_REQUEST_ACTIONS}
                  | {f"{action} {article}{bill}" for bill in _BILL for action in _BILL_REQUEST_ACTIONS
                     for article in ("", "the ", "a ", "my ")}
                  | {f"{bill} {please}" for bill in _BILL for please in ("please", "plz", "pls")}
                  | {f"{please} {bill}" for bill in _BILL for please in ("please", "plz", "pls")})


def confirms_before_bill(text: str) -> bool:
    """A complete success report followed by a complete billing request; no unexplained residue."""
    if is_question(text) or not wants_bill(text):
        return False
    words = normalise(text).split()
    for i in range(1, len(words)):
        if (outcome(" ".join(words[:i])) == FIXED
                and _whole_phrase(" ".join(words[i:]), _BILL_REQUESTS, _BILL_POLITE, _BILL_POLITE)):
            return True
    return False


# Vehicles and machines RepairVerse does not handle. Checked before recall, guidance or learning.
_CARS = _n({
    "car", "cars", "sedan", "hatchback", "suv", "jeep", "truck", "lorry", "tractor", "tempo", "rickshaw", "toto",
    "creta", "hyundai", "maruti", "swift", "alto", "wagonr", "baleno", "dzire", "brezza", "ertiga", "celerio",
    "eeco", "santro", "i10", "i20", "verna", "venue", "innova", "fortuner", "toyota", "scorpio", "bolero", "thar",
    "xuv", "xuv700", "xuv500", "xylo", "sumo", "indica", "nexon", "tiago", "tigor", "altroz", "harrier",
    "seltos", "sonet", "kia", "kwid", "duster", "ecosport",
    "कार", "क्रेटा", "हुंडई", "ह्युंडई", "हुंडाई", "मारुति", "मारुती", "स्विफ्ट", "ऑल्टो", "आल्टो", "अल्टो",
    "बलेनो", "डिजायर", "ब्रेज़ा", "ब्रेजा", "अर्टिगा", "इनोवा", "फॉर्च्यूनर", "स्कॉर्पियो", "स्कार्पियो", "बोलेरो",
    "थार", "नेक्सन", "टियागो", "सेल्टोस", "सोनेट", "किआ", "वरना", "क्विड", "डस्टर", "टोयोटा", "सैंट्रो",
    "ट्रक", "लॉरी", "ट्रैक्टर", "टेम्पो", "जीप", "रिक्शा",
    "কার", "ক্রেটা", "হুন্ডাই", "মারুতি", "সুইফট", "অল্টো", "ইনোভা", "স্কর্পিও", "বোলেরো", "ট্রাক", "লরি",
    "ট্রাক্টর", "টেম্পো", "জিপ", "রিকশা", "টোটো",
})
_CAR_PHRASES = [normalise(p) for p in ("honda city", "wagon r", "होंडा सिटी", "वैगन आर", "हौंडा सिटी")]
_APPLIANCES = _n({"fridge", "refrigerator", "फ्रिज", "রেফ্রিজারেটর", "ফ্রিজ"})
_APPLIANCE_PHRASES = [normalise(p) for p in ("washing machine", "वॉशिंग मशीन", "ওয়াশিং মেশিন")]
# Speech-to-text sometimes writes Hinglish "kar diya" as "car diya": "car" followed by a verb is not a car.
_VERB_AFTER = _n({"diya", "di", "diye", "do", "dena", "liya", "li", "lo", "raha", "rahi", "rahe", "dijiye", "sakte",
                  "sakta", "chuka", "dia"})


def unsupported_vehicle(text: str, trade: str = "bike") -> bool:
    """A car, truck, tractor... (or, for the AC trade, a fridge or washing machine)."""
    norm = normalise(text)
    words = norm.split()
    for i, w in enumerate(words):
        if w in _CARS and not (w == "car" and i + 1 < len(words) and words[i + 1] in _VERB_AFTER):
            return True
    if _has_phrase(norm, _CAR_PHRASES):
        return True
    return trade == "ac" and bool(set(words) & _APPLIANCES or _has_phrase(norm, _APPLIANCE_PHRASES))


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
