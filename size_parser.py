import re
from typing import Optional, Dict, Any, List

TARGET_EU_POOL = ["39.5", "40", "40.5", "41", "41.5", "42", "42.5", "43"]

CM_TO_EU = {
    "25": "39.5", "25.0": "39.5",
    "25.5": "40",
    "26": "40.5", "26.0": "40.5",
    "26.5": "41",
    "27": "42", "27.0": "42", "27.2": "42",
    "27.5": "42.5", "28": "43",
}

US_TO_EU = {
    "9": "40", "9.5": "40.5",
    "10": "41", "10.5": "41.5",
    "11": "42", "11.5": "42.5", "12": "43",
}

# Excludes currency prefixes ($, ￥, ¥) and trailing digits/units to prevent HK$400, 40元, 85mm false positives
EU_PATTERN = re.compile(
    r"(?<![\d$￥¥.])(?:eu|eur|sz|size|碼|號)?\s*(39\.5|40\.5|41\.5|42\.5|40|41|42|43)(?:\s*(?:碼|號|eu|eur))?(?!\d|\.\d|\s*(?:元|蚊|hkd|usd|sgd|ntd|aud|cad|rm|%|mm|cm|picks?|mins?|hrs?|km|g|kg|ml))",
    re.IGNORECASE,
)
RANGE_PATTERN = re.compile(
    r"(?:eu|eur|sz|size|碼|尺碼)?\s*(3[4-9]|4[0-3])\s*[-–~至到]\s*(3[5-9]|4[0-5])\b",
    re.IGNORECASE,
)
CM_PATTERN = re.compile(
    r"(?<![\d.])(25(?:\.0|\.5)?|26(?:\.0|\.5)?|27(?:\.0|\.2|\.5)?|28)\s*cm\b",
    re.IGNORECASE,
)
US_PATTERN = re.compile(
    r"(?<![a-zA-Z])us\s*(9\.5|10\.5|11\.5|9|10|11|12)(?!\d|\.\d)",
    re.IGNORECASE,
)

_CURRENCY_PREFIX_RE = re.compile(
    r"(?:\$|￥|¥|hkd|usd|sgd|ntd|aud|cad|nzd|twd|rm|eur|gbp)\s*$",
    re.IGNORECASE,
)


def _is_currency_context(text: str, start: int) -> bool:
    prefix = text[max(0, start - 6):start]
    return bool(_CURRENCY_PREFIX_RE.search(prefix))


def _expand_range_sizes(lo_s: str, hi_s: str) -> List[str]:
    try:
        lo, hi = int(lo_s), int(hi_s)
    except ValueError:
        return []
    if lo > hi or (hi - lo) > 12:
        return []
    return [s for s in TARGET_EU_POOL if lo <= float(s) <= hi and s.endswith(("0", "1", "2", "3", "4", "5", "6", "7", "8", "9")) and float(s).is_integer()]


def extract_sizes(structured_tag: Optional[str], title: str, description: str) -> Dict[str, Any]:
    """Extract EU sizes from both the structured Size field AND free-text title/description."""
    found: List[Dict[str, str]] = []
    seen = set()

    def add(eu: str, raw: str, origin: str):
        if eu not in seen:
            seen.add(eu)
            found.append({"eu": eu, "raw": raw.strip(), "origin": origin})

    def scan(text: str, origin: str):
        if not text:
            return
        for rm in RANGE_PATTERN.finditer(text):
            if _is_currency_context(text, rm.start()):
                continue
            for eu in _expand_range_sizes(rm.group(1), rm.group(2)):
                add(eu, rm.group(0), origin)
        for m in EU_PATTERN.finditer(text):
            if not _is_currency_context(text, m.start()):
                add(m.group(1), m.group(0), origin)
        for m in CM_PATTERN.finditer(text):
            eu = CM_TO_EU.get(m.group(1))
            if eu:
                add(eu, m.group(0), origin)
        for m in US_PATTERN.finditer(text):
            eu = US_TO_EU.get(m.group(1))
            if eu:
                add(eu, m.group(0).upper(), origin)

    if structured_tag:
        scan(str(structured_tag), "tag")
    scan(f"{title or ''} {description or ''}", "description")

    has_tag = any(x["origin"] == "tag" for x in found)
    is_hidden_in_desc = (not has_tag) and any(x["origin"] == "description" for x in found)
    return {
        "eu_sizes": sorted([x["eu"] for x in found], key=lambda v: float(v)),
        "matches": found,
        "is_hidden_in_desc": is_hidden_in_desc,
    }
