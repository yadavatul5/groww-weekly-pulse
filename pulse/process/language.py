"""Language detection and review-length checks."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from langdetect import DetectorFactory, LangDetectException, detect_langs

DetectorFactory.seed = 0

MIN_WORDS = 8

_WORD = re.compile(r"(?:[^\W_]|[\u0300-\u036f\u0900-\u0963\u0966-\u0dff])+(?:['’][^\W_]+)*")

HINGLISH_WORDS = {
    "aabi", "aadmi", "aaega", "aaj", "aapka", "aapke", "aapki", "aasan", "aata", "aati", "aaya",
    "aaye", "aayega", "aayegi", "aayi", "abhi", "accha", "acche", "acchi", "acha", "achcha",
    "ache", "achha", "achhe", "achhi", "achi", "admi", "agar", "apka", "apke", "apki", "apna",
    "apne", "apni", "asan", "aur", "baad", "baaki", "baar", "badhiya", "badiya", "bahoot",
    "bahot", "bahut", "baki", "bakwaas", "baut", "bekaar", "bhaiya", "bhi", "bhot", "bhut",
    "bhuut", "bilkul", "bohot", "bohut", "bolna", "bolne", "bolta", "bolte", "bolti", "chahie",
    "chahiye", "chaiya", "chala", "chali", "chalta", "chalte", "chalti", "chutiya", "dega",
    "degi", "dekha", "dekhe", "dekhna", "dekhne", "dekho", "dekhta", "dekhte", "dekhti", "deta",
    "dete", "deti", "dhanyavad", "dhanyawad", "dhokha", "dijiye", "diya", "diye", "dono",
    "dost", "ekdm", "ekdum", "eska", "etna", "filhal", "galat", "gaya", "gaye", "gayi", "gya",
    "gye", "gyi", "hai", "hain", "hajar", "hamara", "hamare", "hamari", "hame", "hamein",
    "hamko", "hazaar", "hoga", "hogi", "honge", "hoon", "hota", "hote", "hoti", "hua", "huaa",
    "hui", "humara", "humare", "humari", "humein", "humko", "hun", "hunn", "huye", "inke",
    "iska", "iske", "iski", "isliye", "isme", "ismein", "itna", "itne", "jaana", "jaane",
    "jaankari", "jaata", "jaate", "jaati", "jab", "jabardast", "jabki", "jabse", "jada",
    "jaega", "jaegi", "jaldi", "jankari", "jata", "jate", "jati", "jayega", "jayegi", "jitna",
    "jyada", "kab", "kabhi", "kaha", "kahan", "kaise", "karega", "karegi", "karein", "karenge",
    "kariye", "karke", "karna", "karne", "karo", "karta", "karti", "karunga", "karungi",
    "karwa", "karwate", "kaun", "kaunsa", "kbhi", "kehna", "kehta", "kehte", "kehti", "kese",
    "khud", "kijiye", "kitna", "kitne", "kiya", "kiye", "koi", "konsa", "kripya", "krke",
    "krna", "krne", "kro", "krta", "krte", "krti", "kucch", "kuch", "kuchh", "kya", "kyon",
    "kyu", "kyuki", "kyun", "kyunki", "laga", "lagate", "lagega", "lagegi", "lagta", "lagte",
    "lagti", "lekin", "leta", "lete", "leti", "lgta", "lgte", "lgti", "lijiye", "liya", "liye",
    "logon", "magar", "matlab", "mein", "mera", "meri", "mila", "milega", "milegi", "mili",
    "milta", "milte", "milti", "muje", "mujh", "mujhe", "mujhko", "nahi", "nahin", "namaste",
    "nhai", "nhi", "pahle", "paisa", "paisaa", "paise", "pehle", "phir", "raat", "raha", "rahe",
    "rahega", "rahegi", "rahi", "raho", "rehta", "rehte", "rehti", "rhta", "rhte", "rhti",
    "roj", "roz", "rupay", "rupaye", "rupiya", "saal", "saare", "saath", "sabhi", "sabse",
    "sahab", "sahi", "saka", "saki", "sakta", "sakte", "sakti", "samajh", "samjh", "samjha",
    "sare", "sb", "sbse", "shaam", "shandar", "shukriya", "sirf", "subah", "sunta", "sunte",
    "sunti", "tabhi", "taraf", "tarah", "tera", "tere", "teri", "theek", "thik", "thoda",
    "thodi", "tum", "tumhara", "tumhare", "unka", "unke", "unki", "uska", "uske", "uski",
    "usme", "usmein", "utna", "vajah", "vapas", "vapis", "varna", "waha", "wahan", "wajah",
    "wala", "wale", "wali", "wapas", "wapis", "warna", "yah", "yaha", "yahaan", "yahan", "yeh",
    "zabardast", "zyaada", "zyada",
}  # fmt: skip

# Weaker signals: typos, short particles, or slang that also appear in English reviews.
WEAK_HINGLISH_WORDS = {
    "aap", "aate", "ab", "ata", "ati", "aya", "bakwas", "bas", "bekar", "bhai", "bi", "bina",
    "bol", "bola", "bolo", "chal", "chale", "de", "dena", "dene", "din", "do", "ek", "faltu",
    "farji", "farzi", "gatiya", "ghatiya", "h", "ham", "har", "he", "hi", "ho", "hona", "hone",
    "hu", "hue", "hum", "jana", "jane", "ji", "k", "ka", "kal", "kam", "kar", "kare", "ke",
    "kharab", "ki", "kia", "kie", "ko", "kon", "kr", "lage", "lagi", "le", "lena", "lene", "lo",
    "mai", "mast", "mat", "me", "mere", "na", "nai", "ne", "ni", "par", "pata", "pe", "pr",
    "rha", "rhe", "rhi", "sab", "sath", "se", "suna", "suno", "tab", "tak", "tha", "thi", "toh",
    "tu", "vala", "vali", "yaar", "yar", "ye", "yr",
}  # fmt: skip

ENGLISH_WORDS = {
    "the", "is", "are", "was", "were", "and", "or", "but", "not", "no", "to", "of", "in",
    "on", "for", "with", "my", "i", "you", "it", "this", "that", "app", "good", "bad",
    "very", "best", "worst", "nice", "great", "money", "please", "can", "cannot", "have",
    "has", "from", "after", "when", "why", "what", "how", "all", "so", "be", "been",
    "will", "would", "should", "they", "we", "me", "your", "our", "their", "there",
    "service", "support", "customer", "stock", "stocks", "trading", "trade", "invest",
    "investment", "account", "payment", "issue", "problem", "experience", "excellent",
    "awesome", "super", "love", "like", "use", "using", "used", "easy", "slow", "fast",
    "poor", "fraud", "scam", "charges", "brokerage", "update", "working",
    "works", "work", "time", "days", "day", "now", "still", "even", "just", "only",
    "more", "much", "too", "really", "thanks", "thank", "helpful", "useful", "simple",
    "user", "friendly", "interface", "features", "feature", "option", "options", "order",
    "orders", "buy", "sell", "fund", "funds", "sip", "mutual", "kyc", "upi", "withdraw",
    "withdrawal", "bank", "login", "open", "opening", "market", "groww", "dont", "don't",
    "can't", "cant", "didn't", "didnt", "doesn't", "doesnt", "isn't", "isnt", "it's",
    "its", "i'm", "im", "am", "do", "did", "does", "get", "got", "getting", "make",
    "made", "take", "taken", "give", "given", "need", "want", "see", "show", "showing",
    "again", "always", "never", "every", "many", "some", "any", "one", "two", "also",
    "because", "if", "then", "than", "as", "at", "by", "about", "into", "out", "up",
    "down", "over", "under", "before", "while", "since", "until", "till", "here",
    "where", "which", "who", "whom", "whose", "ok", "okay", "fine", "cool",
    "wow", "amazing", "fantastic", "wonderful", "perfect", "satisfied", "happy",
    "disappointed", "disappointing", "terrible", "horrible", "pathetic", "useless",
    "waste", "loss", "profit", "returns", "portfolio", "chart", "charts", "platform",
    "broker", "demat", "ipo", "fno", "f&o", "intraday", "delivery", "price", "prices",
    "amount", "balance", "refund", "deducted", "deduct", "charged", "charge", "fees",
    "fee", "high", "low", "new", "old", "latest", "version", "bug", "bugs", "glitch",
    "lag", "lagging", "hang", "hanging", "crash", "crashing", "fix", "fixed", "resolve",
    "resolved", "response", "reply", "team", "care", "help", "call", "email", "ticket",
    "complaint", "request", "process", "processing", "pending", "failed", "failure",
    "error", "unable", "able", "available", "recommend", "recommended", "beginners",
    "beginner", "investors", "investor", "traders", "trader", "india", "indian",
    "add", "remove", "change", "allow", "enable", "disable", "provide", "improve",
    "volume", "profile", "range", "indicator", "indicators", "candle", "candles",
    "screen", "page", "button", "section", "settings", "setting", "search", "filter",
    "started", "start", "stop", "close", "closed", "hold", "holding", "holdings",
    "limit", "target", "exit", "entry", "position", "positions", "margin", "leverage",
    "pls", "plz", "kindly", "sir", "dear", "guys", "people", "customers", "users",
    "could", "might", "must", "may", "shall", "let", "keep", "put", "set", "try",
    "tried", "trying", "going", "go", "went", "come", "came", "coming", "back",
    "today", "yesterday", "tomorrow", "week", "weeks", "month", "months", "year",
    "years", "hour", "hours", "minutes", "minute", "seconds", "daily", "monthly",
}  # fmt: skip


def words(text: str) -> list[str]:
    return _WORD.findall(text)


def word_count(text: str) -> int:
    return len(words(text))


def is_too_short(text: str) -> bool:
    """Reviews with fewer than eight words are discarded."""
    return word_count(text) < MIN_WORDS


def latin_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 1.0
    latin = sum(1 for c in letters if unicodedata.name(c, "").startswith("LATIN"))
    return latin / len(letters)


def _detect(text: str) -> tuple[str | None, float]:
    try:
        langs = detect_langs(text)
    except LangDetectException:
        return None, 0.0
    top = langs[0]
    return top.lang, top.prob


def _is_hinglish(tokens: list[str]) -> bool:
    strong = sum(t in HINGLISH_WORDS for t in tokens)
    weak = sum(t in WEAK_HINGLISH_WORDS for t in tokens)
    if strong >= 2:
        return True
    if strong == 1:
        return weak >= 1 or len(tokens) <= 10
    return weak >= 3 and weak / len(tokens) >= 0.2


def detect_language(text: str) -> str:
    """Return a language code, or `hinglish` for Hindi written in Latin script."""
    # Fold stylized Unicode letters (e.g. 𝓼𝓾𝓹𝓮𝓻) for detection only.
    text = unicodedata.normalize("NFKC", text)
    tokens = [w.casefold() for w in words(text) if any(c.isalpha() for c in w)]
    if not tokens:
        return "und"

    if latin_ratio(text) < 0.95:
        lang, _ = _detect(text)
        return lang if lang and lang != "en" else "other"

    if _is_hinglish(tokens):
        return "hinglish"
    if len(tokens) < 6 or len(text) < 30:
        # langdetect is unreliable on short Latin-script text.
        return "en"

    english = sum(t in ENGLISH_WORDS for t in tokens)
    if english / len(tokens) < 0.2:
        # Romanized regional languages and gibberish that langdetect often misses.
        return "other"
    lang, prob = _detect(text)
    if lang is None or lang == "en":
        return "en"
    if english >= 2 or english / len(tokens) >= 0.2 or prob < 0.95:
        return "en"
    return lang


def keep_language(language: str, allowed: Sequence[str]) -> bool:
    return language in allowed
