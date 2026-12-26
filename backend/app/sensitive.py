"""Finds personal data and secrets in text. It reports how many of each kind it found and on which pages, never the values:
a report that quoted them would be a second copy of the thing it warns about."""
import re
import time

HIGH = ("secret", "card", "bank_account", "national_id")  # one exposed value is an incident
KINDS = HIGH + ("email", "phone")  # contact details: worth knowing about, rarely an incident


def _luhn(d: str) -> bool:
    s = 0
    for i, c in enumerate(reversed(d)):
        n = int(c) * (2 if i % 2 else 1)
        s += n - 9 if n > 9 else n
    return s % 10 == 0


# issuer prefix and the lengths that issuer uses: a random number passes Luhn one time in ten, and a phone's IMEI (15 digits) always does
_ISSUER = [(r"4", (13, 16, 19)), (r"5[1-5]|2[2-7]|35", (16,)), (r"3[47]", (15,)), (r"6011|65|62", (16, 17, 18, 19))]


def _card(m: str, before: str = "") -> bool:
    d = re.sub(r"\D", "", m)
    if not 13 <= len(d) <= 19 or len(set(d)) < 2:
        return False
    if _luhn(d) and any(re.match(p, d) and len(d) in sizes for p, sizes in _ISSUER):
        return True
    # a number the text itself calls a card: mistyped, scanned badly or made up, it is still what the reader was told it is
    return bool(re.search(r"(?i)\bcards?\b[^\n]{0,30}$", before))


def _iban(m: str, before: str = "") -> bool:
    s = re.sub(r"\s", "", m)
    return 15 <= len(s) <= 34 and int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


_VD = ["0123456789", "1234067895", "2340178956", "3401289567", "4012395678", "5987604321", "6598710432", "7659821043", "8765932104", "9876543210"]
_VP = ["0123456789", "1576283094", "5803796142", "8916043527", "9453126870", "4286573901", "2793806415", "7046913258"]


def _verhoeff(m: str, before: str = "") -> bool:
    c = 0
    for i, ch in enumerate(reversed(re.sub(r"\D", "", m))):
        c = int(_VD[c][int(_VP[i % 8][int(ch)])])
    return c == 0


def _phone(m: str, before: str = "") -> bool:
    return 9 <= len(re.sub(r"\D", "", m)) <= 15


_SECRET = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"
    r"|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bsk-[A-Za-z0-9_-]{20,}"
    r"|\beyJ[A-Za-z0-9_-]{10,2000}\.eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,1000}"
    # an assignment counts only when the value has letters and digits: "token: required" is prose, not a credential
    r"|(?i:\b(?:password|passwd|pwd|api[_-]?key|secret|token)\b\s{0,3}[:=]\s{0,3}[\"']?(?=[^\s\"']{0,120}\d)(?=[^\s\"']{0,120}[A-Za-z])[^\s\"']{8,120})"
    # the same named in prose or a form ("your password is ...", "**API Key**: ..."): the value must mix letters with digits or symbols
    r"|(?i:\b(?:password|passcode|passwd|pwd|api[ _-]?key|secret[ _-]key|(?:access|auth)[ _-]?token)\b)[\s*:=,\"'`>-]{0,12}(?:(?:is|was|of|to)\s{1,3})?"
    r"(?=[^\s\"'`,;]{0,120}[\d!@#$%^&*])(?=[^\s\"'`,;]{0,120}[A-Za-z])[^\s\"'`,;]{6,120}")
_RULES = [
    ("secret", _SECRET, None),
    ("card", re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-])"), _card),
    ("bank_account", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"), _iban),
    ("national_id", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b|\b[A-Z]{5}\d{4}[A-Z]\b"), None),  # US SSN, Indian PAN
    ("national_id", re.compile(r"(?<![\w.-])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\w-]| \d)"), _verhoeff),  # Aadhaar; not the first twelve digits of something longer
    ("email", re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}\b"), None),
    ("phone", re.compile(r"(?<![\w+.])(?:\+\d{1,3}[ .-]?(?:\(?\d{1,4}\)?[ .-]?){2,4}\d{2,4}|\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4})(?!\w)"), _phone),
]


MAX_CHARS = 50_000  # of one passage; every repeat in the patterns is bounded too, so a passage costs a bounded amount of time
BUDGET_S = 20  # per document: one built to be slow to scan is left part-scanned and marked so


def find(text: str) -> list[tuple[str, int, int]]:
    """(kind, start, end) of every match. For the benchmark and for redaction; reports use scan()."""
    text = text[:MAX_CHARS]
    return [(kind, m.start(), m.end()) for kind, rx, ok in _RULES for m in rx.finditer(text) if ok is None or ok(m.group(), text[max(0, m.start() - 40):m.start()])]


def scan(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for kind, _, _ in find(text):
        out[kind] = out.get(kind, 0) + 1
    return out


def scan_chunks(chunks) -> dict:
    """What a document holds, from its chunks (anything with .text and .page). {} under "sensitive" means scanned and clean."""
    found: dict[str, int] = {}
    pages: set[int] = set()
    t0, partial = time.monotonic(), False
    for c in chunks:
        if time.monotonic() - t0 > BUDGET_S:
            partial = True
            break
        hit = scan(c.text)
        for k, n in hit.items():
            found[k] = found.get(k, 0) + n
        if any(k in HIGH for k in hit):
            pages.add(c.page)
    return {"sensitive": found, "sensitive_pages": sorted(pages)[:50], **({"sensitive_partial": True} if partial else {})}
