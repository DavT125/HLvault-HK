"""
Search-index fetcher for HLvault HK (v0.6).
Discovers public Carousell HK single-post listings (`site:carousell.com.hk/p/`)
through search APIs (Serper.dev, SerpApi, or Google Custom Search JSON API)
without connecting directly from GitHub Actions IPs to Carousell HK.
"""

import logging
import os
import re
from typing import Any, Dict, List

import httpx

from size_parser import extract_sizes
from vision_tagger import detect_brand_and_suspect

logger = logging.getLogger("hlvault.search_fallback")

DEFAULT_SHIPPING_HKD = 30
ALLOWED_CH_HOSTS = {"www.carousell.com.hk", "carousell.com.hk"}

DEFAULT_QUERIES = [
    'site:carousell.com.hk/p/ "Roger Vivier" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Christian Louboutin" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Valentino" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Jimmy Choo" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Miu Miu" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Sergio Rossi" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Rene Caovilla" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Salvatore Ferragamo" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Manolo Blahnik" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Gianvito Rossi" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ "Aquazzura" (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ ("Chanel" OR "Dior" OR "YSL") (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ ("Prada" OR "Gucci" OR "Bottega Veneta") (40 OR 41 OR 42) heels',
    'site:carousell.com.hk/p/ ("RV" OR "JC" OR "CL" OR "SR" OR "RC" OR "SF") (40 OR 41 OR 42) 高跟鞋',
]

REVIEW_NUM_RE = re.compile(r"\b\d{1,4}\s*(?:評價|reviews?|讚好|likes?)\b", re.IGNORECASE)
ORIGINAL_PRICE_CTX_RE = re.compile(r"(?:原價|original|retail|rrp)(?:\s*price)?\s*[:：]?\s*$", re.IGNORECASE)
NON_HKD_CURRENCY_RE = re.compile(r"(?:US|SG|NT|AU|CA|NZ|TW|RM|USD|SGD|NTD|AUD|CAD|EUR|GBP|£|€)", re.IGNORECASE)


def _extract_price(text: str) -> int:
    from scraper import HKD_PRICE_RE

    s = text or ""
    non_original: List[int] = []
    all_valid: List[int] = []
    for m in HKD_PRICE_RE.finditer(s):
        try:
            val = int(round(float(m.group(1).replace(",", ""))))
        except ValueError:
            continue
        if val < 50:
            continue
        all_valid.append(val)
        prefix = s[max(0, m.start() - 18):m.start()]
        if not ORIGINAL_PRICE_CTX_RE.search(prefix):
            non_original.append(val)
    if non_original:
        return non_original[0]
    return all_valid[0] if all_valid else 0


def _result_to_item(
    title: str,
    link: str,
    snippet: str,
    image_url: str = "",
) -> Dict[str, Any] | None:
    from scraper import NOISE_BRAND_RE, SKIP_SOLD, _normalize_image_url, canonicalize_listing_url, classify_shoe_type, detect_sale_status, deterministic_id, sanitize_http_url

    href = sanitize_http_url(link, allowed_hosts=ALLOWED_CH_HOSTS)
    if not href or "/p/" not in href:
        return None
    href = canonicalize_listing_url(href) or href
    text_all = f"{title} | {snippet}"
    if NOISE_BRAND_RE.search(text_all):
        return None
    price_hkd = _extract_price(text_all)
    cleaned_for_size = REVIEW_NUM_RE.sub("", snippet)

    sale_status = detect_sale_status(snippet, title, allow_unknown=True)
    if SKIP_SOLD and sale_status in ("sold", "reserved"):
        return None
    sz = extract_sizes(None, title, cleaned_for_size)
    if sz.get("is_small_only"):
        return None
    vis = detect_brand_and_suspect(title, cleaned_for_size, image_url)
    img_clean = _normalize_image_url(image_url) if image_url else ""
    shipping_val = DEFAULT_SHIPPING_HKD if price_hkd > 0 else 0
    total_val = (price_hkd + shipping_val) if price_hkd > 0 else None
    if sale_status == "sold":
        status_reason = "sold_marker"
    elif sale_status == "reserved":
        status_reason = "reserved_marker"
    elif sale_status == "on_sale":
        status_reason = "active_marker"
    else:
        status_reason = "search_snippet_only"

    return {
        "id": deterministic_id("cs", href),
        "source": "Carousell HK",
        "title": title.strip(),
        "brand": vis["brand"],
        "is_suspect": vis["is_suspect"],
        "confidence": vis["confidence"],
        "cues": vis["cues"],
        "check_point": vis["check_point"],
        "price_hkd": price_hkd,
        "shipping_hkd": shipping_val,
        "total_hkd": total_val,
        "status_reason": status_reason,
        "sort_origin": "buried",
        "listed_at": None,
        "image_url": img_clean,
        "listing_url": href,
        "description": snippet.strip(),
        "eu_sizes": sz["eu_sizes"],
        "is_hidden_in_desc": sz["is_hidden_in_desc"],
        "shoe_type": classify_shoe_type(title, "", cleaned_for_size),
        "sale_status": sale_status,
        "status_source": "search_index",
    }


async def _fetch_serper(client: httpx.AsyncClient, api_key: str, query: str) -> List[Dict[str, Any]]:
    res = await client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
        json={"q": query, "gl": "hk", "hl": "zh-tw", "num": 10},
    )
    res.raise_for_status()
    data = res.json()
    items = []
    for row in data.get("organic", []):
        it = _result_to_item(
            row.get("title", ""),
            row.get("link", ""),
            row.get("snippet", ""),
            row.get("imageUrl", ""),
        )
        if it:
            items.append(it)
    return items


async def _fetch_serpapi(client: httpx.AsyncClient, api_key: str, query: str) -> List[Dict[str, Any]]:
    res = await client.get(
        "https://serpapi.com/search.json",
        params={"engine": "google", "q": query, "gl": "hk", "hl": "zh-tw", "num": 10, "api_key": api_key},
    )
    res.raise_for_status()
    data = res.json()
    items = []
    for row in data.get("organic_results", []):
        img = row.get("thumbnail", "") or ""
        rich_price = ""
        rich = row.get("rich_snippet") or {}
        detected = (rich.get("top") or {}).get("detected_extensions") or {}
        if detected.get("price") is not None:
            raw_p = str(detected["price"]).strip()
            currency_str = str(detected.get("currency") or "").strip()
            if not NON_HKD_CURRENCY_RE.search(f"{currency_str} {raw_p}"):
                rich_price = f" HK${raw_p}" if raw_p and raw_p[0].isdigit() else f" {raw_p}"
        it = _result_to_item(
            row.get("title", ""),
            row.get("link", ""),
            (row.get("snippet", "") or "") + rich_price,
            img,
        )
        if it:
            items.append(it)
    return items


async def _fetch_google_cse(client: httpx.AsyncClient, api_key: str, cx: str, query: str) -> List[Dict[str, Any]]:
    res = await client.get(
        "https://www.googleapis.com/customsearch/v1",
        params={"key": api_key, "cx": cx, "q": query, "gl": "hk", "num": 10},
    )
    res.raise_for_status()
    data = res.json()
    items = []
    for row in data.get("items", []):
        pagemap = row.get("pagemap") or {}
        thumbs = pagemap.get("cse_thumbnail") or []
        img = thumbs[0].get("src", "") if thumbs else ""
        it = _result_to_item(
            row.get("title", ""),
            row.get("link", ""),
            row.get("snippet", ""),
            img,
        )
        if it:
            items.append(it)
    return items


async def fetch_via_search_index(
    max_price: int = 3000,
    target_sizes: List[str] | None = None,
    cursor: int = 0,
    batch_size: int = 4,
) -> Dict[str, Any]:
    from scraper import canonicalize_listing_url, redact_error

    target_sizes = target_sizes or ["40", "40.5", "41", "41.5", "42"]
    serper_key = os.getenv("SERPER_API_KEY", "").strip()
    serpapi_key = os.getenv("SERPAPI_KEY", "").strip()
    google_key = os.getenv("GOOGLE_CSE_KEY", "").strip()
    google_cx = os.getenv("GOOGLE_CSE_CX", "").strip()

    providers: List[tuple[str, Any]] = []
    if serper_key:
        providers.append(("serper", lambda c, q: _fetch_serper(c, serper_key, q)))
    if serpapi_key:
        providers.append(("serpapi", lambda c, q: _fetch_serpapi(c, serpapi_key, q)))
    if google_key and google_cx:
        providers.append(("google_cse", lambda c, q: _fetch_google_cse(c, google_key, google_cx, q)))

    if not providers:
        return {
            "items": [],
            "used": False,
            "provider": None,
            "next_cursor": cursor,
            "errors": [],
        }

    n_q = len(DEFAULT_QUERIES)
    start = int(cursor) % n_q
    step = max(1, min(batch_size, n_q))
    selected_queries = [DEFAULT_QUERIES[(start + i) % n_q] for i in range(step)]
    next_cursor = (start + step) % n_q

    all_items: List[Dict[str, Any]] = []
    errors: List[str] = []
    seen = set()
    active_provider = providers[0][0]
    provider_idx = 0

    async with httpx.AsyncClient(timeout=20.0) as client:
        for q in selected_queries:
            batch = None
            while provider_idx < len(providers):
                pname, pfn = providers[provider_idx]
                active_provider = pname
                try:
                    batch = await pfn(client, q)
                    break
                except httpx.HTTPStatusError as e:
                    errors.append(redact_error(e, pname))
                    if e.response is not None and e.response.status_code in (401, 403, 429) and provider_idx + 1 < len(providers):
                        provider_idx += 1
                        continue
                    break
                except Exception as e:
                    errors.append(redact_error(e, pname))
                    break

            if not batch:
                continue
            for it in batch:
                canon = canonicalize_listing_url(it["listing_url"])
                if not canon or canon in seen:
                    continue
                seen.add(canon)
                if max_price and it["total_hkd"] is not None and it["total_hkd"] > max_price:
                    continue
                if it["eu_sizes"] and not any(s in target_sizes for s in it["eu_sizes"]):
                    continue
                all_items.append(it)

    if not all_items and errors:
        next_cursor = cursor

    logger.info("Search index (%s) returned %d matching items", active_provider, len(all_items))
    return {
        "items": all_items,
        "used": True,
        "provider": active_provider,
        "next_cursor": next_cursor,
        "errors": errors,
    }
