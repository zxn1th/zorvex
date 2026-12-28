"""Token-level pronunciation rules used by the existing spoken sanitizer."""
from datetime import date
import re
from urllib.parse import urlsplit


_EN = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
       "fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_HI = (
    "शून्य एक दो तीन चार पाँच छह सात आठ नौ "
    "दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस "
    "बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस "
    "तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस "
    "चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास "
    "पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ "
    "साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर "
    "सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उन्नासी "
    "अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी "
    "नब्बे इक्यानवे बानवे तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे"
).split()
_MONTHS = (
    "January February March April May June July August September October November December".split(),
    "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split(),
)
_ORDINALS = (
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
    "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth"
).split()
_DIGITS = str.maketrans("०१२३४५६७८९−", "0123456789-")
_NUMBER = r"[+\-−]?[0-9०-९]+(?:,[0-9०-९]+)*(?:\.[0-9०-९]+)?"
_CURRENCY = r"₹|\$|€|रु\.?|(?i:INR|Rs\.?|USD|EUR)"
_CURRENCY_NAMES = {
    "₹": (("rupee", "rupees", "paisa", "paise"), ("रुपया", "रुपये", "पैसा", "पैसे")),
    "$": (("dollar", "dollars", "cent", "cents"), ("डॉलर", "डॉलर", "सेंट", "सेंट")),
    "€": (("euro", "euros", "cent", "cents"), ("यूरो", "यूरो", "सेंट", "सेंट")),
}
_CURRENCY_ALIASES = {"inr": "₹", "rs": "₹", "रु": "₹", "usd": "$", "eur": "€"}
_UNITS = {
    "km/h": ("kilometer per hour", "kilometers per hour", "किलोमीटर प्रति घंटा"),
    "m/s": ("meter per second", "meters per second", "मीटर प्रति सेकंड"),
    "km": ("kilometer", "kilometers", "किलोमीटर"),
    "m": ("meter", "meters", "मीटर"),
    "cm": ("centimeter", "centimeters", "सेंटीमीटर"),
    "mm": ("millimeter", "millimeters", "मिलीमीटर"),
    "kg": ("kilogram", "kilograms", "किलोग्राम"),
    "g": ("gram", "grams", "ग्राम"),
    "mg": ("milligram", "milligrams", "मिलीग्राम"),
    "L": ("liter", "liters", "लीटर"),
    "mL": ("milliliter", "milliliters", "मिलीलीटर"),
    "ms": ("millisecond", "milliseconds", "मिलीसेकंड"),
    "s": ("second", "seconds", "सेकंड"),
    "min": ("minute", "minutes", "मिनट"),
    "hr": ("hour", "hours", "घंटे"),
    "KB": ("kilobyte", "kilobytes", "किलोबाइट"),
    "MB": ("megabyte", "megabytes", "मेगाबाइट"),
    "GB": ("gigabyte", "gigabytes", "गीगाबाइट"),
    "TB": ("terabyte", "terabytes", "टेराबाइट"),
    "Hz": ("hertz", "hertz", "हर्ट्ज़"),
    "kHz": ("kilohertz", "kilohertz", "किलोहर्ट्ज़"),
    "°C": ("degree Celsius", "degrees Celsius", "डिग्री सेल्सियस"),
    "°F": ("degree Fahrenheit", "degrees Fahrenheit", "डिग्री फ़ारेनहाइट"),
    "%": ("percent", "percent", "प्रतिशत"),
}
_ABBREVIATIONS = {
    "API", "CPU", "GPU", "GPS", "HTTP", "HTTPS", "PDF", "RAM", "SQL", "UI", "URL", "USB", "UTC",
}
_HI_LETTERS = dict(zip(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ए बी सी डी ई एफ जी एच आई जे के एल एम एन ओ पी क्यू आर एस टी यू वी डब्ल्यू एक्स वाई ज़ेड".split(),
))
_ARROWS = {
    "->": ("to", "दाईं ओर तीर"), "→": ("to", "दाईं ओर तीर"),
    "<-": ("from", "बाईं ओर तीर"), "←": ("from", "बाईं ओर तीर"),
    "<->": ("both ways", "दोनों दिशाओं में"), "↔": ("both ways", "दोनों दिशाओं में"),
}
_CODE_SYMBOLS = {
    **_ARROWS,
    "_": ("underscore", "अंडरस्कोर"), ".": ("dot", "डॉट"),
    "()": ("parentheses", "कोष्ठक"), "(": ("open parenthesis", "कोष्ठक शुरू"),
    ")": ("close parenthesis", "कोष्ठक बंद"), "[": ("open bracket", "ब्रैकेट शुरू"),
    "]": ("close bracket", "ब्रैकेट बंद"), ":": ("colon", "कोलन"),
    "/": ("slash", "स्लैश"), "=": ("equals", "बराबर"),
    "==": ("equals equals", "दो बराबर चिह्न"), "!=": ("not equal", "बराबर नहीं"),
    "+": ("plus", "प्लस"), "-": ("minus", "माइनस"), "*": ("asterisk", "तारांकन"),
    "#": ("hash", "हैश"), "@": ("at", "ऐट"),
}
_URL = r"(?i:(?:[a-z][a-z0-9+.-]*://|www\.|(?:javascript|data|mailto|file):))[^\s<>`\"]+"
_PATH_START = r"(?:[A-Za-z]:[\\/]|\.\.?/|~/|/)"
_RELATIVE_PATH = r"[A-Za-z_][\w.-]*(?:/[^\s<>`\"|/]+)+\.[A-Za-z0-9]{1,10}(?:[?#][^\s<>`\"|]*)?"
_PATH = rf"(?:{_PATH_START}[^\s<>`\"|]+|{_RELATIVE_PATH})"
_LEFT = r"(?<![\w./:@-])"
_RIGHT = r"(?![\w/:@-]|[.,][0-9०-९])"
_CLOCK = r"[0-9०-९]{1,2}:[0-9०-९]{2}(?:[ \t]+(?i:[ap]\.?m))?"
_CLOCK_PERIOD = r"सुबह|सवेरे|दोपहर|शाम|रात"
_CLOCK_AFTER = r"बजे(?:[ \t]+पर)?|पर"
_UUID = r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b"
_HASH = r"(?i:\b(?:0x|sha256:)?[0-9a-f]{32,}\b)"
_PRIVATE_TOKENS = (
    rf"(?P<url>{_LEFT}{_URL})|"
    rf"(?P<quoted_path>\"{_PATH_START}[^\n\"`]+\"|'{_PATH_START}[^\n'`]+')|"
    rf"(?P<path>{_LEFT}{_PATH})|(?P<uuid>{_UUID})|(?P<hash>{_HASH})"
)
_IDENTIFIERS = re.compile(rf"(?P<uuid>{_UUID})|(?P<hash>{_HASH})")
_CLOSERS = {")": "(", "]": "[", "}": "{"}
_DEVANAGARI_LETTER = re.compile(r"[\u0904-\u0939\u0958-\u0961\u0972-\u097f]")


def spoken_language(text: str, language: str | None = None) -> str:
    """Use Hindi for a Devanagari reply when the turn supplied no specific locale."""
    language = (language or "").strip().replace("_", "-")
    primary = language.partition("-")[0].casefold()
    if primary in {"", "en", "eng", "auto", "und"} and _DEVANAGARI_LETTER.search(text):
        return "hi-IN"
    return language


def _alternatives(items):
    return "|".join(re.escape(item) for item in sorted(items, key=lambda item: (-len(item), item)))


_TOKENS = re.compile(
    rf"(?P<code>`[^`\n]+`)|{_PRIVATE_TOKENS}|"
    rf"(?P<date>{_LEFT}[0-9०-९]{{4}}-[0-9०-९]{{2}}-[0-9०-९]{{2}}{_RIGHT})|"
    rf"(?P<clock>{_LEFT}(?:(?P<clock_period>{_CLOCK_PERIOD})[ \t]+)?"
    rf"(?P<clock_value>{_CLOCK}){_RIGHT}(?:[ \t]+(?:{_CLOCK_AFTER})(?![\w\u0900-\u0903\u093a-\u094f\u0951-\u0957\u0962-\u0963]))?)|"
    rf"(?P<money>{_LEFT}(?:(?P<currency_before>{_CURRENCY})[ \t]*(?P<value_after>{_NUMBER})|"
    rf"(?P<value_before>{_NUMBER})[ \t]+(?P<currency_after>{_CURRENCY})){_RIGHT})|"
    rf"(?P<unit>{_LEFT}(?P<quantity>{_NUMBER})[ \t]*(?P<unit_name>{_alternatives(_UNITS)}){_RIGHT})|"
    rf"(?P<number>{_LEFT}{_NUMBER}{_RIGHT})|"
    rf"(?P<abbreviation>\b(?:{_alternatives(_ABBREVIATIONS)})\b)|"
    rf"(?P<arrow>{_alternatives(_ARROWS)})"
)
_CODE = re.compile(_alternatives(_CODE_SYMBOLS))
_CODE_TOKENS = re.compile(rf"{_PRIVATE_TOKENS}|(?P<symbol>{_alternatives(_CODE_SYMBOLS)})")


def _integer(value, hindi, indian):
    names = _HI if hindi else _EN
    if value < len(names):
        return names[value]
    if value < 100:
        tens, rest = divmod(value, 10)
        return _TENS[tens - 2] + ("-" + names[rest] if rest else "")
    if hindi or indian:
        scales = ((10**7, "करोड़", "crore"), (10**5, "लाख", "lakh"),
                  (10**3, "हज़ार", "thousand"), (100, "सौ", "hundred"))
    else:
        scales = ((10**9, "", "billion"), (10**6, "", "million"),
                  (10**3, "", "thousand"), (100, "", "hundred"))
    for magnitude, local, english in scales:
        if value >= magnitude:
            leading, rest = divmod(value, magnitude)
            words = f"{_integer(leading, hindi, indian)} {local if hindi else english}"
            return words + (" " + _integer(rest, hindi, indian) if rest else "")


def _number_parts(raw):
    raw = raw.translate(_DIGITS)
    sign = raw[0] if raw.startswith(("+", "-")) else ""
    whole, _, fraction = raw.removeprefix(sign).partition(".")
    western = re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+", whole)
    indian = re.fullmatch(r"[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3}", whole)
    if "," in whole and not (western or indian):
        return None
    return sign, whole.replace(",", ""), fraction, bool(indian and not western)


def _digits(value, hindi):
    names = _HI if hindi else _EN
    return " ".join(names[int(digit)] for digit in value)


def _sign(sign, hindi):
    return {"+": ("plus ", "प्लस "), "-": ("minus ", "माइनस ")}[sign][hindi] if sign else ""


def _number(parts, hindi):
    sign, whole, fraction, indian = parts
    if len(whole) > 12 or (len(whole) > 1 and whole.startswith("0")):
        body = _digits(whole, hindi)
    else:
        body = _integer(int(whole), hindi, indian)
    if fraction:
        body += (" दशमलव " if hindi else " point ") + _digits(fraction, hindi)
    return _sign(sign, hindi) + body


def _money(currencies, raw, hindi):
    parts = _number_parts(raw)
    if parts is None:
        return None
    sign, whole, fraction, indian = parts
    if len(whole) > 12 or len(fraction) > 2:
        return None
    currency = currencies.casefold().rstrip(".")
    currency = _CURRENCY_ALIASES.get(currency, currency)
    major, majors, minor, minors = _CURRENCY_NAMES[currency][hindi]
    count = int(whole)
    words = _sign(sign, hindi) + _integer(count, hindi, indian or currency == "₹")
    words += " " + (major if count == 1 else majors)
    if fraction and (coins := int(fraction.ljust(2, "0"))):
        words += (" और " if hindi else " and ") + _integer(coins, hindi, indian)
        words += " " + (minor if coins == 1 else minors)
    return words


def _date(raw, hindi):
    try:
        value = date.fromisoformat(raw.translate(_DIGITS))
    except ValueError:
        return raw
    day = value.day
    month = _MONTHS[hindi][value.month - 1]
    year = _integer(value.year, hindi, False)
    if hindi:
        return f"{_HI[day]} {month} {year}"
    if day <= 20:
        spoken_day = _ORDINALS[day - 1]
    elif day == 30:
        spoken_day = "thirtieth"
    else:
        spoken_day = _TENS[day // 10 - 2] + "-" + _ORDINALS[day % 10 - 1]
    return f"{month} {spoken_day}, {year}"


def _time(raw, hindi, period=None):
    clock, *suffix = raw.translate(_DIGITS).casefold().replace(".", "").split()
    hour, minute = map(int, clock.split(":"))
    if minute >= 60 or hour >= 24 or (suffix and not 1 <= hour <= 12):
        return raw
    if suffix:
        hour = hour % 12 + (12 if suffix[0] == "pm" else 0)
    short_hour = _integer(hour % 12 or 12, hindi, False)
    if hindi:
        if period is None:
            period = "रात" if hour < 5 or hour >= 21 else "सुबह" if hour < 12 else "दोपहर" if hour < 17 else "शाम"
        if minute == 15:
            clock_words = f"सवा {short_hour} बजे"
        elif minute == 30:
            half = {1: "डेढ़", 2: "ढाई"}.get(hour % 12, f"साढ़े {short_hour}")
            clock_words = f"{half} बजे"
        elif minute == 45:
            clock_words = f"पौने {_HI[(hour + 1) % 12 or 12]} बजे"
        elif minute:
            clock_words = f"{short_hour} बजकर {_HI[minute]} मिनट"
        else:
            clock_words = f"{short_hour} बजे"
        return f"{period} {clock_words}"
    extra = (" oh " if minute < 10 else " ") + _integer(minute, False, False) if minute else ""
    return short_hour + extra + (" a m" if hour < 12 else " p m")


def _detach_punctuation(token):
    end = len(token)
    excess = None
    while end:
        char = token[end - 1]
        if char not in ",.;:!?।)]}'":
            break
        if char in _CLOSERS:
            if excess is None:
                excess = {closing: token.count(closing) - token.count(opening)
                          for closing, opening in _CLOSERS.items()}
            if excess[char] <= 0:
                break
            excess[char] -= 1
        end -= 1
    return token[:end], token[end:]


def _url(raw, hindi):
    value, trailing = _detach_punctuation(raw)
    if value.casefold().startswith("www."):
        value = "https://" + value
    try:
        parsed = urlsplit(value)
        host = parsed.hostname if parsed.scheme in {"http", "https"} else None
    except ValueError:
        host = None
    if not host or not re.fullmatch(r"[a-z0-9.-]+", host):
        return ("लिंक किया गया पेज" if hindi else "the linked page") + trailing
    return host.rstrip(".").replace(".", " डॉट " if hindi else " dot ") + trailing


def _path(raw, hindi):
    value, trailing = _detach_punctuation(raw)
    value = re.split(r"[?#]", value, maxsplit=1)[0]
    parts = [part for part in value.replace("\\", "/").split("/")
             if part and part not in {".", "..", "~"} and not re.fullmatch(r"[A-Za-z]:", part)]
    if parts and parts[0].casefold() in {"home", "users"}:
        parts = parts[2:]
    if not parts:
        return ("फ़ाइल का पथ" if hindi else "the file path") + trailing
    spoken = (" स्लैश " if hindi else " slash ").join(
        _IDENTIFIERS.sub(lambda m: _identifier(m.lastgroup, hindi), part)
        for part in parts[-2:]
    )
    spelled = _CODE.sub(lambda m: " " + _CODE_SYMBOLS[m[0]][hindi] + " ", spoken)
    return " ".join(spelled.split()) + trailing


def _identifier(kind, hindi):
    if kind == "uuid":
        return "पहचान संख्या" if hindi else "the identifier"
    return "फ़ाइल का हैश" if hindi else "the file hash"


def _private_token(raw, kind, hindi):
    if kind == "url":
        return _url(raw, hindi)
    if kind == "path":
        return _path(raw, hindi)
    if kind == "quoted_path":
        return raw[0] + _path(raw[1:-1], hindi) + raw[-1]
    if kind in {"uuid", "hash"}:
        return _identifier(kind, hindi)
    return None


def _code(raw, hindi, supported):
    value = raw[1:-1].strip()
    if re.fullmatch(_PATH_START + r".+", value) and "://" not in value:
        return _path(value, hindi)

    def replace(match):
        private = _private_token(match[0], match.lastgroup, hindi)
        if private is not None:
            return " " + private + " "
        if supported:
            return " " + _CODE_SYMBOLS[match[0]][hindi] + " "
        return match[0]

    return " ".join(_CODE_TOKENS.sub(replace, value).split())


def expand_spoken_formats(text: str, language: str = "") -> str:
    """Speak explicit text formats while preserving ordinary words and punctuation."""
    code = language.strip().casefold().replace("_", "-").split("-", 1)[0]
    supported = code in {"", "en", "eng", "hi", "hin"}
    hindi = code in {"hi", "hin"} or (not code and bool(_DEVANAGARI_LETTER.search(text)))

    def expand(match):
        raw, kind = match[0], match.lastgroup
        private = _private_token(raw, kind, hindi)
        if private is not None:
            return private
        if kind == "code":
            return _code(raw, hindi, supported)
        if not supported:
            return raw
        if kind == "date":
            return _date(raw, hindi)
        if kind == "clock":
            value = match["clock_value"]
            spoken = _time(value, hindi, match["clock_period"])
            if spoken == value:
                return raw
            if not hindi:
                start = match.start("clock_value") - match.start()
                return raw[:start] + spoken + raw[start + len(value):]
            return spoken
        if kind == "money":
            currency = match["currency_before"] or match["currency_after"]
            value = match["value_after"] or match["value_before"]
            return _money(currency, value, hindi) or raw
        if kind in {"number", "unit"}:
            parts = _number_parts(match["quantity"] if kind == "unit" else raw)
            if parts is None:
                return raw
            words = _number(parts, hindi)
            if kind == "unit":
                one = parts[1] == "1" and not parts[2].strip("0")
                words += " " + _UNITS[match["unit_name"]][2 if hindi else int(not one)]
            return words
        if kind == "abbreviation":
            return " ".join(_HI_LETTERS[letter] for letter in raw) if hindi else " ".join(raw)
        before = " " if match.start() and not text[match.start() - 1].isspace() else ""
        after = " " if match.end() < len(text) and not text[match.end()].isspace() else ""
        return before + _ARROWS[raw][hindi] + after

    return _TOKENS.sub(expand, text)
