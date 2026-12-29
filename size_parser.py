import re
from typing import Optional, Dict, Any, List

CM_TO_EU = {
    "25": "39.5", "25.0": "39.5",
    "25.5": "40",
    "26": "40.5", "26.0": "40.5",
    "26.5": "41",
    "27": "42", "27.0": "42", "27.2": "42",
    "27.5": "42.5", "28": "43"
}

US_TO_EU = {
    "9": "40", "9.5": "40.5",
    "10": "41", "10.5": "41.5",
    "11": "42", "11.5": "42.5", "12": "43"
}

# Excludes currency prefixes ($, ￥, ¥) and trailing digits, %, mm, cm to prevent HK$400 / $41 false positives
EU_PATTERN = re.compile(
    r"(?<![\d$￥¥])(?:eu|eur|sz|size|碼|號)?\s*(39\.5|40\.5|41\.5|42\.5|40|41|42|43)(?:\s*(?:碼|號|eu|eur))?(?!\d|\.\d|%|mm|cm)",
    re.IGNORECASE,
)
CM_PATTERN = re.compile(r"(25(?:\.0|\.5)?|26(?:\.0|\.5)?|27(?:\.0|\.2|\.5)?|28)\s*cm", re.IGNORECASE)
US_PATTERN = re.compile(r"(?<![a-zA-Z])us\s*(9\.5|10\.5|11\.5|9|10|11|12)(?!\d|\.\d)", re.IGNORECASE)


def _is_currency_context(text: str, start: int) -> bool:
    prefix = text[max(0, start - 4):start].lower()
    return ("$" in prefix) or ("hkd" in prefix) or ("usd" in prefix) or ("￥" in prefix) or ("¥" in prefix)


def extract_sizes(structured_tag: Optional[str], title: str, description: str) -> Dict[str, Any]:
    """Extract EU sizes from both the structured Size field AND free-text title/description."""
    found: List[Dict[str, str]] = []
    seen = set()

    def add(eu: str, raw: str, origin: str):
        if eu not in seen:
            seen.add(eu)
            found.append({"eu": eu, "raw": raw.strip(), "origin": origin})

    if structured_tag:
        tag_s = str(structured_tag)
        for m in EU_PATTERN.finditer(tag_s):
            if not _is_currency_context(tag_s, m.start()):
                add(m.group(1), m.group(0), "tag")
        for m in US_PATTERN.finditer(tag_s):
            eu = US_TO_EU.get(m.group(1))
            if eu:
                add(eu, m.group(0).upper(), "tag")

    text = f"{title or ''} {description or ''}"
    for m in EU_PATTERN.finditer(text):
        if not _is_currency_context(text, m.start()):
            add(m.group(1), m.group(0), "description")
    for m in CM_PATTERN.finditer(text):
        eu = CM_TO_EU.get(m.group(1))
        if eu:
            add(eu, m.group(0), "description")
    for m in US_PATTERN.finditer(text):
        eu = US_TO_EU.get(m.group(1))
        if eu:
            add(eu, m.group(0).upper(), "description")

    has_tag = any(x["origin"] == "tag" for x in found)
    is_hidden_in_desc = (not has_tag) and any(x["origin"] == "description" for x in found)
    return {
        "eu_sizes": [x["eu"] for x in found],
        "matches": found,
        "is_hidden_in_desc": is_hidden_in_desc,
    }
