"""ISO 639-2 language codes -> English names (common subset)."""

LANGUAGES = {
    "rum": "Romanian", "ron": "Romanian", "ro": "Romanian",
    "eng": "English", "en": "English",
    "ara": "Arabic", "bul": "Bulgarian", "cat": "Catalan", "cze": "Czech", "ces": "Czech",
    "dan": "Danish", "ger": "German", "deu": "German", "gre": "Greek", "ell": "Greek",
    "spa": "Spanish", "baq": "Basque", "eus": "Basque", "fin": "Finnish",
    "fre": "French", "fra": "French", "glg": "Galician", "heb": "Hebrew", "hin": "Hindi",
    "hrv": "Croatian", "hun": "Hungarian", "ind": "Indonesian", "ita": "Italian",
    "jpn": "Japanese", "kan": "Kannada", "kor": "Korean", "mal": "Malayalam",
    "may": "Malay", "msa": "Malay", "nob": "Norwegian", "nor": "Norwegian",
    "dut": "Dutch", "nld": "Dutch", "pol": "Polish", "por": "Portuguese",
    "rus": "Russian", "scc": "Serbian", "srp": "Serbian", "slo": "Slovak", "slk": "Slovak",
    "slv": "Slovenian", "swe": "Swedish", "tam": "Tamil", "tel": "Telugu", "tha": "Thai",
    "tur": "Turkish", "ukr": "Ukrainian", "vie": "Vietnamese", "chi": "Chinese",
    "zho": "Chinese", "fil": "Filipino", "est": "Estonian", "lav": "Latvian",
    "lit": "Lithuanian", "ice": "Icelandic", "isl": "Icelandic", "per": "Persian",
    "fas": "Persian", "und": "Unknown",
}


def language_name(code):
    if not code:
        return "Unknown"
    code = code.lower()
    base = code.split("-")[0]
    return LANGUAGES.get(code) or LANGUAGES.get(base) or code


# Languages shown in the "preferred subtitle" setting
PREFERRED_CHOICES = [
    ("rum", "Romanian"), ("eng", "English"), ("fre", "French"), ("ger", "German"),
    ("ita", "Italian"), ("spa", "Spanish"), ("hun", "Hungarian"), ("", "None (no subtitles)"),
]

SAME_LANGUAGE = {
    "rum": {"rum", "ron", "ro"}, "eng": {"eng", "en"}, "fre": {"fre", "fra", "fr"},
    "ger": {"ger", "deu", "de"}, "ita": {"ita", "it"}, "spa": {"spa", "es"},
    "hun": {"hun", "hu"},
}


def matches_language(code, preferred):
    if not code or not preferred:
        return False
    code = code.lower().split("-")[0]
    return code in SAME_LANGUAGE.get(preferred, {preferred})
