import pytest

from core.spoken_text import expand_spoken_formats


@pytest.mark.parametrize(("source", "language", "expected"), [
    ("Count: 12,345.", "en-IN", "Count: twelve thousand three hundred forty-five."),
    ("Rate: −0.25; code 007.", "", "Rate: minus zero point two five; code zero zero seven."),
    ("₹1,25,000.50", "en", "one lakh twenty-five thousand rupees and fifty paise"),
    ("Budget Rs. 1.05, 3 EUR and $10.", "en",
     "Budget one rupee and five paise, three euros and ten dollars."),
    ("2024-02-29 at 09:05.", "en", "February twenty-ninth, two thousand twenty-four at nine oh five a m."),
    ("At 9:05 p.m., then 22:30.", "en", "At nine oh five p m., then ten thirty p m."),
    ("5 km/h, 1 kg; 4°C and 6%.", "en",
     "five kilometers per hour, one kilogram; four degrees Celsius and six percent."),
    ("API, CPU and `input_data()`, then A->B.", "en",
     "A P I, C P U and input underscore data parentheses, then A to B."),
    ("₹250 और 5 km; १२३.४", "hi-IN",
     "दो सौ पचास रुपये और पाँच किलोमीटर; एक सौ तेईस दशमलव चार"),
    ("₹१.०१ और 50%.", "hi", "एक रुपया और एक पैसा और पचास प्रतिशत."),
    ("शुल्क ₹250", "", "शुल्क दो सौ पचास रुपये"),
    ("2026-11-24, 18:05", "hi-Latn-IN", "चौबीस नवंबर दो हज़ार छब्बीस, शाम छह बजकर पाँच मिनट"),
    ("बैठक सुबह 10:30 पर है।", "hi", "बैठक सुबह साढ़े दस बजे है।"),
    ("शाम ६:१५ बजे और रात ११:४५ बजे।", "hi", "शाम सवा छह बजे और रात पौने बारह बजे।"),
    ("दोपहर 1:30 बजे, 14:30 पर और सुबह 25:30 पर।", "hi",
     "दोपहर डेढ़ बजे, दोपहर ढाई बजे और सुबह 25:30 पर।"),
    ("CPU → output; input ← CPU.", "hi", "सी पी यू दाईं ओर तीर output; input बाईं ओर तीर सी पी यू."),
    ("v1.2.3, B2B, APIX, -1.2.3, 2025-02-29, 25:09, 1,2,3.", "en",
     "v1.2.3, B2B, APIX, -1.2.3, 2025-02-29, 25:09, 1,2,3."),
    ("Son 12 kg y 09:05.", "es-MX", "Son 12 kg y 09:05."),
])
def test_formats_preserve_surrounding_text_and_punctuation(source, language, expected):
    assert expand_spoken_formats(source, language) == expected


@pytest.mark.parametrize(("source", "expected"), [
    ("(/Users/owner/private/Client/daily_report.txt).",
     "(Client slash daily underscore report dot txt)."),
    (r"C:\Users\owner\private\Desktop\notes.txt.", "Desktop slash notes dot txt."),
    ('"/home/owner/private/Group Folder/notes.txt"', '"Group Folder slash notes dot txt"'),
    ("Use docs/internal/audio/voice.md.", "Use audio slash voice dot md."),
    ("See /Users/owner.", "See the file path."),
    ("See /Users/O'Connor/private/report.txt.", "See private slash report dot txt."),
    ("Use /private/docs/report.txt?token=secret#detail.", "Use docs slash report dot txt."),
])
def test_paths_speak_only_the_retained_segments(source, expected):
    assert expand_spoken_formats(source) == expected


def test_url_and_inline_code_redactions_precede_other_token_rules():
    sha = "a" * 40
    uuid = "12345678-0000-0000-0000-aaaa00000000"
    link = f"https://user:password@example.org/private/{sha}?token=secret#{uuid}"
    assert expand_spoken_formats(f"Try ({link}).") == "Try (example dot org)."
    assert expand_spoken_formats(f"Try `curl {link}`!") == "Try curl example dot org!"
    assert expand_spoken_formats(f"Try `{uuid}` and `sha256:{sha}`.") == (
        "Try the identifier and the file hash."
    )
    assert expand_spoken_formats(f"Ruta {link}. Cuesta 12.", "es") == "Ruta example dot org. Cuesta 12."
    assert expand_spoken_formats("See ftp://user:password@example.org/secret.") == "See the linked page."
    assert expand_spoken_formats("See 'https://o'connor:pa'ss@example.org/hidden'.") == (
        "See 'example dot org'."
    )
