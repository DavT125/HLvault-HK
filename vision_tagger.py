import difflib
import re
from typing import Dict, Any, List, Optional

from brand_aliases import BRAND_ALIAS_DB

DISCLAIMER_TERMS = [
    "inspired", "homage", "replica", "fake", "dupe", "cl style",
    "同款", "高仿", "翻單", "磨標", "原單", "a貨",
]

FUZZY_STOPWORDS = {
    "channel", "channels", "saint", "valentines", "valentine",
    "crystal", "royal", "studio", "heels", "shoes", "brand",
    "black", "white", "cream", "beige", "brown", "suede",
}


def _keyword_hit(keyword: str, hay: str, raw_text: str = "") -> bool:
    """Strict word-boundary check; 2-letter ASCII acronyms require uppercase so '85 mm' never hits Miu Miu ('MM')."""
    kw = keyword.strip()
    if not kw:
        return False
    if kw.isascii() and len(kw) == 2 and kw.isalpha():
        source = raw_text if raw_text else hay
        return re.search(rf"(?<![A-Za-z0-9]){re.escape(kw.upper())}(?![A-Za-z0-9])", source) is not None
    kw_l = kw.lower()
    if kw_l.isascii() and len(kw_l) <= 3:
        return re.search(rf"(?<![a-z0-9]){re.escape(kw_l)}(?![a-z0-9])", hay) is not None
    if kw_l.isascii():
        return re.search(rf"(?<![a-z]){re.escape(kw_l)}(?![a-z])", hay) is not None
    return kw_l in hay


def _fuzzy_brand_hit(text: str, canonical: str, extra_typos: List[str]) -> Optional[str]:
    """Catches unindexed phonetic typos like 'Rofer Vivier' or 'Vinaigamo' using strict difflib threshold."""
    hay = text.lower()
    for t in extra_typos:
        if _keyword_hit(t, hay, text):
            return t
    tokens = re.findall(r"[A-Za-z]{5,}", text)
    brand_words = [w.lower() for w in canonical.split() if len(w) >= 5 and w.lower() not in FUZZY_STOPWORDS]
    for tok in tokens:
        tl = tok.lower()
        if tl in FUZZY_STOPWORDS:
            continue
        for bw in brand_words:
            if difflib.SequenceMatcher(None, tl, bw).ratio() >= 0.90:
                return tok
    return None


def detect_brand_and_suspect(
    title: str,
    description: str,
    image_url: Optional[str] = None,
    custom_aliases: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    """
    Dual-signal matcher combining:
      1. Official brand name
      2. Short forms / abbreviations (RV, JC, CL, SR, RC, SF, MB, YSL, BV...)
      3. Cantonese slang / nicknames (紅底, 方扣, 窩釘, 蛇鞋, 菠蘿鞋, 蝴蝶結鞋...)
      4. Known typos + strict fuzzy matching (Rofer Vivier, Vinaigamo, Vela Camo...)
      5. Visual cue boost (dual signal = higher confidence!)
    """
    full_text = f"{title or ''} {description or ''}"
    hay = full_text.lower()
    disclaimers = [t for t in DISCLAIMER_TERMS if _keyword_hit(t, hay, full_text)]

    best = None
    best_score = 0

    for canonical, info in BRAND_ALIAS_DB.items():
        signals: List[str] = []
        match_types: List[str] = []
        score = 0

        # Signal 1: Official name
        if _keyword_hit(canonical, hay, full_text):
            score += 92
            signals.append(canonical)
            match_types.append("官方名稱")
        else:
            # Signal 2: Short forms (word-boundary & uppercase-protected for 2-letter acronyms)
            for sf in info["short_forms"]:
                if _keyword_hit(sf, hay, full_text):
                    score += 78
                    signals.append(sf)
                    match_types.append("簡稱")
                    break
            # Signal 3: Cantonese slang / nicknames
            for sl in info["chinese_slang"]:
                if _keyword_hit(sl, hay, full_text):
                    score += 74
                    signals.append(sl)
                    match_types.append("花名/別稱")
                    break
            # Signal 4: Known typos & strict fuzzy match
            if score == 0:
                typo_hit = _fuzzy_brand_hit(full_text, canonical, info["common_typos"])
                if typo_hit:
                    score += 76
                    signals.append(f"近似:{typo_hit}")
                    match_types.append("拼寫誤差/別名")

        # User-added custom aliases
        if custom_aliases and canonical in custom_aliases:
            for ca in custom_aliases[canonical]:
                if _keyword_hit(ca, hay, full_text):
                    score = max(score, 85)
                    signals.append(f"自訂:{ca}")
                    match_types.append("自訂字庫")
                    break

        # Signal 5: Visual cues boost (dual-signal!)
        visual_hits = [vc for vc in info["visual_cues"] if _keyword_hit(vc, hay, full_text)]
        if visual_hits:
            if score > 0:
                score = min(99, score + 10)
            else:
                score = min(92, 76 + len(visual_hits) * 6)
            signals.extend(visual_hits)
            match_types.append("視覺特徵")

        tip = info["check_point"]
        if disclaimers and score > 0:
            score = max(45, score - 25)
            tip = f"⚠ 出現警示字詞 ({', '.join(disclaimers)})；{tip}"

        if score > best_score:
            best_score = score
            is_official_only = ("官方名稱" in match_types) and not disclaimers
            best = {
                "brand": canonical,
                "is_suspect": not is_official_only,
                "confidence": score,
                "cues": list(dict.fromkeys(signals)),
                "match_types": list(dict.fromkeys(match_types)),
                "dual_signal": (len(set(match_types)) >= 2),
                "check_point": tip if (not is_official_only or disclaimers) else "",
            }

    if best and best_score >= 45:
        return best

    return {
        "brand": "Unknown",
        "is_suspect": False,
        "confidence": 0,
        "cues": [],
        "match_types": [],
        "dual_signal": False,
        "check_point": "",
    }
