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

# Excludes currency prefixes and trailing digits/units (including 成新/折/年/月/日/pics)
EU_PATTERN = re.compile(
    r"(?<![\d$￥¥.])(?:eu|eur|sz|size|碼|號)?\s*(39\.5|40\.5|41\.5|42\.5|40|41|42|43)(?:\s*(?:碼|號|eu|eur))?(?!\d|\.\d|\s*(?:元|蚊|hkd|usd|sgd|ntd|aud|cad|rm|%|mm|cm|pics?|mins?|hrs?|km|g|kg|ml|成新|新|折|年|月|日))",
    re.IGNORECASE,
)
# Explicit small EU sizes (34 to 39) so we reject clearly too-small listings
SMALL_EU_PATTERN = re.compile(
    r"(?<![\d$￥¥.])(?:(?:eu|eur|sz|size|尺碼|鞋碼)\s*[:：]?\s*(3[4-9](?:\.5)?)|(?<![\d.])(3[4-9](?:\.5)?)\s*(?:碼|號|eu|eur)\b|(?<![\d.])(3[4-9](?:\.5)?)\s*[-–~至到]\s*(3[5-9](?:\.5)?)(?!\d|\.\d))",
    re.IGNORECASE,
)
BARE_SMALL_TAG_RE = re.compile(r"^\s*(3[4-9](?:\.5)?)\s*$")
RANGE_PATTERN = re.compile(
    r"(?:eu|eur|sz|size|碼|尺碼)?\s*(3[4-9]|4[0-3])\s*[-–~至到]\s*(\d{2,4})(?!\d|\.\d)",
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
_UNIT_SUFFIX_RE = re.compile(
    r"^\s*(?:元|蚊|hkd|usd|sgd|ntd|aud|cad|rm|%|mm|cm|成新|新|折|年|月|日|mins?|hrs?|km|pics?)",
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
    return [s for s in TARGET_EU_POOL if lo <= float(s) <= hi and float(s).is_integer()]


def _has_small_eu_only(text: str, found_target: bool, structured_tag: Optional[str]) -> bool:
    if found_target:
        return False
    if structured_tag and BARE_SMALL_TAG_RE.match(str(structured_tag)):
        return True
    if not text:
        return False
    for m in SMALL_EU_PATTERN.finditer(text):
        if _is_currency_context(text, m.start()):
            continue
        suffix = text[m.end():m.end() + 8]
        if _UNIT_SUFFIX_RE.search(suffix):
            continue
        return True
    return False


def _mask_span(chars: List[str], start: int, end: int) -> None:
    for i in range(start, end):
        chars[i] = " "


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
        chars = list(text)
        # 1. Process ranges first and mask their spans so EU_PATTERN never re-parses rejected currency/unit ranges
        for rm in RANGE_PATTERN.finditer(text):
            suffix = text[rm.end():rm.end() + 8]
            is_bad = _is_currency_context(text, rm.start()) or bool(_UNIT_SUFFIX_RE.search(suffix))
            hi_val = int(rm.group(2))
            if is_bad or hi_val > 45:
                _mask_span(chars, rm.start(), rm.end())
                continue
            for eu in _expand_range_sizes(rm.group(1), rm.group(2)):
                add(eu, rm.group(0), origin)
            _mask_span(chars, rm.start(), rm.end())

        masked = "".join(chars)
        for m in EU_PATTERN.finditer(masked):
            if not _is_currency_context(masked, m.start()):
                add(m.group(1), m.group(0), origin)
        for m in CM_PATTERN.finditer(masked):
            eu = CM_TO_EU.get(m.group(1))
            if eu:
                add(eu, m.group(0), origin)
        for m in US_PATTERN.finditer(masked):
            eu = US_TO_EU.get(m.group(1))
            if eu:
                add(eu, m.group(0).upper(), origin)

    if structured_tag:
        scan(str(structured_tag), "tag")
    combined_text = f"{title or ''} {description or ''}"
    scan(combined_text, "description")

    has_tag = any(x["origin"] == "tag" for x in found)
    is_hidden_in_desc = (not has_tag) and any(x["origin"] == "description" for x in found)
    eu_sizes = sorted([x["eu"] for x in found], key=lambda v: float(v))
    is_small_only = _has_small_eu_only(f"{structured_tag or ''} {combined_text}", bool(eu_sizes), structured_tag)
    return {
        "eu_sizes": eu_sizes,
        "matches": found,
        "is_hidden_in_desc": is_hidden_in_desc,
        "is_small_only": is_small_only,
    }
