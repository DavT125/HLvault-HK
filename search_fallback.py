"""
Search-index fetcher for HLvault HK (v0.4).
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
    'site:carousell.com.hk/p/ "Roger Vivier" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Christian Louboutin" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Valentino" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Jimmy Choo" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Miu Miu" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Sergio Rossi" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Rene Caovilla" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Salvatore Ferragamo" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Manolo Blahnik" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Gianvito Rossi" (40 OR 41) heels',
    'site:carousell.com.hk/p/ "Aquazzura" (40 OR 41) heels',
    'site:carousell.com.hk/p/ ("Chanel" OR "Dior" OR "YSL") (40 OR 41) heels',
    'site:carousell.com.hk/p/ ("Prada" OR "Gucci" OR "Bottega Veneta") (40 OR 41) heels',
    'site:carousell.com.hk/p/ ("RV" OR "JC" OR "CL" OR "SR" OR "RC" OR "SF") (40 OR 41) 高跟鞋',
]

# Anchor to HKD / bare '$' while excluding US$, NT$, SG$, AU$, CA$, NZ$, TW$
PRICE_RE = re.compile(
    r"(?<!US)(?<!NT)(?<!SG)(?<!AU)(?<!CA)(?<!NZ)(?<!TW)(?:HK\$|HKD\s*|\$\s*)([\d,]+(?:\.\d+)?)",
    re.IGNORECASE,
)
NOISE_BRAND_RE = re.compile(
    r"(?:\bcl\s+style\b|\bcharles\s*&?\s*keith\b|\bzara\b|\boriental\s+traffic\b|\bstaccato\b)",
    re.IGNORECASE,
)
REVIEW_NUM_RE = re.compile(r"\b\d{1,4}\s*(?:評價|reviews?|讚好|likes?)\b", re.IGNORECASE)

ORIGINAL_PRICE_CTX_RE = re.compile(r"(?:原價|original|retail|rrp)(?:\s*price)?\s*[:：]?\s*$", re.IGNORECASE)


def _extract_price(text: str) -> int:
    s = text or ""
    non_original: List[int] = []
    all_valid: List[int] = []
    for m in PRICE_RE.finditer(s):
        try:
            val = int(round(float(m.group(1).replace(",", ""))))
        except ValueError:
            continue
        if val < 50:
            continue
        all_valid.append(val)
        prefix = s[max(0, m.start() - 18) : m.start()]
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
    from scraper import detect_sale_status, deterministic_id, sanitize_http_url

    href = sanitize_http_url(link, allowed_hosts=ALLOWED_CH_HOSTS)
    if not href or "/p/" not in href:
        return None
    text_all = f"{title} | {snippet}"
    if NOISE_BRAND_RE.search(text_all):
        return None
    price_hkd = _extract_price(text_all)
    cleaned_for_size = REVIEW_NUM_RE.sub("", snippet)

    sale_status = detect_sale_status(snippet, title, allow_unknown=True)
    sz = extract_sizes(None, title, cleaned_for_size)
    vis = detect_brand_and_suspect(title, cleaned_for_size, image_url)
    img_clean = sanitize_http_url(image_url, strip_query=False) if image_url else ""
    shipping_val = DEFAULT_SHIPPING_HKD if price_hkd > 0 else 0
    total_val = (price_hkd + shipping_val) if price_hkd > 0 else None
    status_reason = "sold_marker" if sale_status == "sold" else ("reserved_marker" if sale_status == "reserved" else "search_snippet_only")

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
        "image_url": img_clean,
        "listing_url": href,
        "description": snippet.strip(),
        "eu_sizes": sz["eu_sizes"],
        "is_hidden_in_desc": sz["is_hidden_in_desc"],
        "review_status": "pending",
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
    from scraper import redact_error

    target_sizes = target_sizes or ["40", "40.5", "41", "41.5", "42"]
    serper_key = os.getenv("SERPER_API_KEY", "").strip()
    serpapi_key = os.getenv("SERPAPI_KEY", "").strip()
    google_key = os.getenv("GOOGLE_CSE_KEY", "").strip()
    google_cx = os.getenv("GOOGLE_CSE_CX", "").strip()

    if not serper_key and not serpapi_key and not (google_key and google_cx):
        return {
            "items": [],
            "used": False,
            "provider": None,
            "next_cursor": cursor,
            "errors": [],
        }

    provider = "serper" if serper_key else ("serpapi" if serpapi_key else "google_cse")
    n_q = len(DEFAULT_QUERIES)
    start = int(cursor) % n_q
    step = max(1, min(batch_size, n_q))
    selected_queries = [DEFAULT_QUERIES[(start + i) % n_q] for i in range(step)]
    next_cursor = (start + step) % n_q

    all_items: List[Dict[str, Any]] = []
    errors: List[str] = []
    seen = set()

    async with httpx.AsyncClient(timeout=20.0) as client:
        for q in selected_queries:
            try:
                if serper_key:
                    batch = await _fetch_serper(client, serper_key, q)
                elif serpapi_key:
                    batch = await _fetch_serpapi(client, serpapi_key, q)
                else:
                    batch = await _fetch_google_cse(client, google_key, google_cx, q)

                for it in batch:
                    if it["listing_url"] in seen:
                        continue
                    seen.add(it["listing_url"])
                    if max_price and it["total_hkd"] is not None and it["total_hkd"] > max_price:
                        continue
                    if it["eu_sizes"] and not any(s in target_sizes for s in it["eu_sizes"]):
                        continue
                    all_items.append(it)
            except Exception as e:
                errors.append(redact_error(e, provider))

    if not all_items and len(errors) >= len(selected_queries):
        next_cursor = cursor

    logger.info("Search index (%s) returned %d matching items", provider, len(all_items))
    return {
        "items": all_items,
        "used": True,
        "provider": provider,
        "next_cursor": next_cursor,
        "errors": errors,
    }
