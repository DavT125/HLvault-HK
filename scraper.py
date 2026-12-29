import asyncio
import hashlib
import logging
import os
import random
import re
from typing import List, Dict, Any
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from size_parser import extract_sizes
from vision_tagger import detect_brand_and_suspect

logger = logging.getLogger("hlvault.scraper")

ALLOWED_HOSTS = {"www.carousell.com.hk", "carousell.com.hk"}
HULA_HOSTS = {"thehula.com", "www.thehula.com"}
USER_AGENT = "HLvaultHK/4.0 (Personal Price-Check Assistant; respectful API/JSON fetcher)"
FX_USD_TO_HKD = 7.78
FX_EUR_TO_HKD = 8.45
DEFAULT_SHIPPING_HKD = 30

APIFY_CAROUSELL_ACTOR = "nimbryxo-studio~carousell-marketplace-listing-search-across-8"

_robots_cache: Dict[str, RobotFileParser] = {}

SOLD_MARKERS = re.compile(
    r"(?:(?<!not\s)(?<!never\s)(?<!un)\bsold\b|(?<!not\s)(?<!never\s)\bsold\s*out\b|已售出|已售|已賣出|已賣|賣咗(?!未)|售罄|\bdelisted\b)",
    re.IGNORECASE,
)
RESERVED_MARKERS = re.compile(
    r"(?:(?<!not\s)(?<!un)\breserved\b|\bon\s*hold\b|已保留|已留貨|留貨中|預留中)",
    re.IGNORECASE,
)
ACTIVE_MARKERS = re.compile(
    r"(?:\bin\s*stock\b|\bavailable\b|\bfor\s*sale\b|現貨|放售|賣緊|買家保障|make\s*offer)",
    re.IGNORECASE,
)
HKD_PRICE_RE = re.compile(
    r"(?<!US)(?<!NT)(?<!SG)(?<!AU)(?<!CA)(?<!NZ)(?<!TW)(?:HK\$|HKD\s*|\$\s*)([\d,]+(?:\.\d+)?)",
    re.IGNORECASE,
)
SECRET_SCRUB_RE = re.compile(r"([?&](?:token|api_key|key)=)[^&\s'\"]+|(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)


ACTIVE_BTN_RE = re.compile(r"\b(?:make\s*offer|chat|buy\s*now|buy)\b", re.IGNORECASE)
DISABLED_BTN_ATTR_RE = re.compile(r"(?:disabled|aria-disabled\s*=\s*['\"]true['\"])", re.IGNORECASE)


def detect_status_from_action_buttons(html_or_text: str, title: str = "") -> tuple[str, str]:
    """
    Determines listing availability using Carousell HK's action buttons rule:
    - Enabled Make Offer / Chat / Buy button -> ("on_sale", "action_buttons_active")
    - Explicit Sold / 已售 / 已售出 marker, or disabled/dimmed action buttons -> ("sold", ...)
    - Reserved / 已保留 marker -> ("reserved", "reserved_marker")
    - Otherwise -> ("unknown", "buttons_not_found")
    """
    raw = html_or_text or ""
    low_check = f"{title} | {raw[:2000]}"
    if SOLD_MARKERS.search(low_check):
        return "sold", "sold_marker"
    if RESERVED_MARKERS.search(low_check):
        return "reserved", "reserved_marker"

    # If HTML is supplied, inspect <button> / <a> elements for active vs disabled state
    if "<button" in raw.lower() or "<a " in raw.lower():
        soup = BeautifulSoup(raw, "html.parser")
        saw_btn = False
        saw_active = False
        saw_disabled = False
        for el in soup.find_all(["button", "a"]):
            txt = el.get_text(" ", strip=True)
            if not txt or not ACTIVE_BTN_RE.search(txt):
                continue
            saw_btn = True
            attrs_str = " ".join(f"{k}={v}" for k, v in (el.attrs or {}).items())
            classes = " ".join(el.get("class") or []).lower()
            is_dimmed = bool(
                el.has_attr("disabled")
                or str(el.get("aria-disabled", "")).lower() == "true"
                or DISABLED_BTN_ATTR_RE.search(attrs_str)
                or "disabled" in classes
            )
            if is_dimmed:
                saw_disabled = True
            else:
                saw_active = True
        if saw_active:
            return "on_sale", "action_buttons_active"
        if saw_btn and saw_disabled:
            return "sold", "action_buttons_disabled"

    # Plain-text fallback (e.g., extracted page text from a reader/API)
    if ACTIVE_BTN_RE.search(raw):
        return "on_sale", "action_buttons_active"
    return "unknown", "buttons_not_found"


CAROUSELL_ROTATION_QUERIES = [
    "Christian Louboutin heels",
    "Roger Vivier heels",
    "Valentino heels",
    "Jimmy Choo heels",
    "Miu Miu heels",
    "Sergio Rossi heels",
    "Rene Caovilla heels",
    "Salvatore Ferragamo heels",
    "Manolo Blahnik heels",
    "Gianvito Rossi heels",
    "Aquazzura heels",
    "Chanel heels",
    "Dior heels",
    "YSL heels",
    "Prada heels",
    "Gucci heels",
    "Bottega Veneta heels",
]


def redact_error(err: Exception, label: str) -> str:
    """Formats HTTP/network exceptions safely without leaking API tokens or query keys."""
    if isinstance(err, httpx.HTTPStatusError) and err.response is not None:
        return f"{label}: HTTP {err.response.status_code}"
    msg = SECRET_SCRUB_RE.sub(lambda m: (m.group(1) or m.group(2)) + "[REDACTED]", str(err))
    return f"{label}: {msg[:180]}"


def detect_sale_status(text_all: str, title: str = "", allow_unknown: bool = False) -> str:
    combined = f"{title} | {text_all}"
    if SOLD_MARKERS.search(combined):
        return "sold"
    if RESERVED_MARKERS.search(combined):
        return "reserved"
    if allow_unknown:
        if ACTIVE_MARKERS.search(combined):
            return "on_sale"
        return "unknown"
    return "on_sale"


def sanitize_http_url(raw: str, base: str = "", allowed_hosts: set | None = None, strip_query: bool = True) -> str:
    if not raw:
        return ""
    cleaned = raw.strip()
    if cleaned.startswith("//"):
        cleaned = "https:" + cleaned
    joined = urljoin(base, cleaned) if base else cleaned
    parsed = urlparse(joined)
    if parsed.scheme not in ("http", "https"):
        return ""
    if parsed.username or parsed.password:
        return ""
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    if allowed_hosts and host not in allowed_hosts:
        return ""
    if strip_query:
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    return joined


def deterministic_id(prefix: str, url: str) -> str:
    return f"{prefix}-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def parse_price_hkd(text: str, currency: str = "HKD", min_hkd: int = 0) -> int:
    s = (text or "").strip()
    if not s:
        return 0
    val = 0.0
    m = HKD_PRICE_RE.search(s)
    if m:
        try:
            val = float(m.group(1).replace(",", ""))
        except ValueError:
            return 0
    elif re.fullmatch(r"[\d,]+(?:\.\d+)?", s):
        val = float(s.replace(",", ""))
    else:
        return 0

    if currency == "USD":
        val *= FX_USD_TO_HKD
    elif currency == "EUR":
        val *= FX_EUR_TO_HKD
    result = int(round(val))
    return result if result >= min_hkd else 0


async def is_allowed_by_robots(target_url: str) -> bool:
    parsed = urlparse(target_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    rp = _robots_cache.get(origin)
    if rp is None:
        rp = RobotFileParser()
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
                res = await client.get(f"{origin}/robots.txt")
                if res.status_code == 200:
                    rp.parse(res.text.splitlines())
                else:
                    rp.parse([])
        except Exception as e:
            rp.parse([])
            logger.warning("robots.txt fetch failed for %s: %s", origin, e)
        _robots_cache[origin] = rp
    return rp.can_fetch(USER_AGENT, target_url)


def parse_hula_product(prod: Dict[str, Any], target_sizes: List[str]) -> Dict[str, Any] | None:
    """
    Parses a single product dict from HULA HK's public Shopify JSON feed
    (/collections/shoes/products.json).
    Automatically marks sale_status from variants[].available.
    """
    handle = (prod.get("handle") or "").strip()
    title = (prod.get("title") or "").strip()
    if not handle or not title:
        return None
    listing_url = sanitize_http_url(f"https://thehula.com/products/{handle}", allowed_hosts=HULA_HOSTS)
    if not listing_url:
        return None

    variants = prod.get("variants") or []
    first_var = variants[0] if variants else {}
    price_hkd = parse_price_hkd(str(first_var.get("price") or "0"), min_hkd=50)
    if price_hkd <= 0:
        return None

    any_available = any(bool(v.get("available")) for v in variants) if variants else False
    sale_status = "on_sale" if any_available else "sold"

    full_body = BeautifulSoup(prod.get("body_html") or "", "html.parser").get_text(" ", strip=True)
    vendor = (prod.get("vendor") or "").strip()
    tags = prod.get("tags") or []
    tags_text = " ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags)
    full_desc = " | ".join(p for p in [vendor, tags_text, full_body] if p)

    sz = extract_sizes(None, title, full_desc)
    if sz["eu_sizes"] and not any(s in target_sizes for s in sz["eu_sizes"]):
        return None
    if not sz["eu_sizes"]:
        size_hint = re.search(r"EU\s*(40|40\.5|41|41\.5|42)", f"{title} {full_desc}", re.IGNORECASE)
        if size_hint:
            sz["eu_sizes"] = [size_hint.group(1)]
        else:
            return None

    images = prod.get("images") or []
    img_raw = images[0].get("src", "") if images else ""
    img_url = sanitize_http_url(img_raw, strip_query=False)

    vis = detect_brand_and_suspect(f"{vendor} {title}", full_desc[:600], img_url)
    final_brand = vis["brand"] if vis["brand"] != "Unknown" else (vendor or "Designer")

    return {
        "id": deterministic_id("hula", listing_url),
        "source": "HULA HK",
        "title": title,
        "brand": final_brand,
        "is_suspect": vis["is_suspect"],
        "confidence": vis["confidence"] if vis["brand"] != "Unknown" else 90,
        "cues": vis["cues"] or ([vendor] if vendor else []),
        "check_point": vis["check_point"],
        "price_hkd": price_hkd,
        "shipping_hkd": 0,
        "total_hkd": price_hkd,
        "image_url": img_url,
        "listing_url": listing_url,
        "description": full_desc[:280],
        "eu_sizes": sz["eu_sizes"],
        "is_hidden_in_desc": sz["is_hidden_in_desc"],
        "review_status": "pending",
        "sale_status": sale_status,
        "status_source": "shopify_inventory",
        "status_reason": "shopify_inventory",
    }


async def fetch_hula_hk(max_price: int = 3000, target_sizes: List[str] | None = None) -> Dict[str, Any]:
    target_sizes = target_sizes or ["40", "40.5", "41", "41.5", "42"]
    base_url = "https://thehula.com/collections/shoes/products.json"
    if not await is_allowed_by_robots(base_url):
        return {"items": [], "seen_urls": [], "status": "blocked", "error": "robots.txt disallows HULA shoes JSON"}

    items: List[Dict[str, Any]] = []
    seen_all_urls: List[str] = []
    errors: List[str] = []
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
        for page_num in range(1, 5):
            try:
                res = await client.get(base_url, params={"limit": 250, "page": page_num})
                if res.status_code == 403:
                    return {"items": items, "seen_urls": seen_all_urls, "status": "blocked", "error": "HTTP 403"}
                if res.status_code != 200:
                    errors.append(f"page {page_num}: HTTP {res.status_code}")
                    break
                prods = res.json().get("products") or []
                if not prods:
                    break
                for p in prods:
                    parsed = parse_hula_product(p, target_sizes)
                    if not parsed:
                        continue
                    seen_all_urls.append(parsed["listing_url"])
                    if max_price and parsed["total_hkd"] > max_price:
                        continue
                    items.append(parsed)
                if len(prods) < 250:
                    break
                await asyncio.sleep(random.uniform(0.6, 1.2))
            except Exception as e:
                errors.append(redact_error(e, f"page {page_num}"))
                break

    return {
        "items": items,
        "seen_urls": seen_all_urls,
        "status": "ok" if items or not errors else "error",
        "error": "; ".join(errors),
    }


def parse_apify_carousell_item(row: Dict[str, Any], target_sizes: List[str]) -> Dict[str, Any] | None:
    """
    Parses a single listing dict returned by the Apify Carousell HK actor API.
    """
    raw_url = str(row.get("url") or row.get("listingUrl") or row.get("link") or "").strip()
    listing_url = sanitize_http_url(raw_url, allowed_hosts=ALLOWED_HOSTS)
    if not listing_url or "/p/" not in listing_url:
        return None

    title = str(row.get("title") or row.get("name") or "").strip()
    if not title:
        return None

    raw_price = row.get("price") if row.get("price") is not None else (
        row.get("priceNumeric") if row.get("priceNumeric") is not None else row.get("price_hkd")
    )
    if isinstance(raw_price, bool) or raw_price is None:
        return None
    if isinstance(raw_price, (int, float)):
        price_hkd = int(round(float(raw_price)))
    else:
        price_hkd = parse_price_hkd(str(raw_price), min_hkd=50)
    if price_hkd < 50:
        return None

    desc = str(row.get("description") or row.get("condition") or "").strip()
    seller_raw = row.get("sellerUsername") or row.get("seller") or ""
    if isinstance(seller_raw, dict):
        seller = str(seller_raw.get("username") or seller_raw.get("name") or "").strip()
    else:
        seller = str(seller_raw).strip()

    status_raw = str(row.get("status") or "").strip().lower()
    btn_html = str(row.get("detailHtml") or row.get("actionsHtml") or "")
    status_reason = "apify_status"
    if status_raw in ("sold", "delisted", "unavailable", "sold_out"):
        sale_status = "sold"
        status_reason = "sold_marker"
    elif status_raw in ("reserved", "on_hold", "hold"):
        sale_status = "reserved"
        status_reason = "reserved_marker"
    elif status_raw in ("active", "live", "available"):
        sale_status = "on_sale"
        status_reason = "action_buttons_active"
    elif btn_html:
        sale_status, status_reason = detect_status_from_action_buttons(btn_html, title)
    else:
        sale_status = detect_sale_status(desc, title, allow_unknown=True)
        status_reason = "sold_marker" if sale_status == "sold" else ("reserved_marker" if sale_status == "reserved" else "search_snippet_only")

    images = row.get("images") or row.get("photos") or []
    img_raw = ""
    if isinstance(images, list) and images:
        first_img = images[0]
        img_raw = first_img.get("url", "") if isinstance(first_img, dict) else str(first_img)
    elif row.get("thumbnailUrl") or row.get("imageUrl"):
        img_raw = str(row.get("thumbnailUrl") or row.get("imageUrl"))
    img_url = sanitize_http_url(img_raw, strip_query=False)

    sz = extract_sizes(None, title, desc)
    if sz["eu_sizes"] and not any(s in target_sizes for s in sz["eu_sizes"]):
        return None

    vis = detect_brand_and_suspect(title, desc, img_url)
    summary_desc = " | ".join(p for p in [f"@{seller}" if seller else "", desc[:220]] if p)

    return {
        "id": deterministic_id("ap", listing_url),
        "source": "Carousell HK",
        "title": title,
        "brand": vis["brand"],
        "is_suspect": vis["is_suspect"],
        "confidence": vis["confidence"],
        "cues": vis["cues"],
        "check_point": vis["check_point"],
        "price_hkd": price_hkd,
        "shipping_hkd": DEFAULT_SHIPPING_HKD,
        "total_hkd": price_hkd + DEFAULT_SHIPPING_HKD,
        "image_url": img_url,
        "listing_url": listing_url,
        "description": summary_desc,
        "eu_sizes": sz["eu_sizes"],
        "is_hidden_in_desc": sz["is_hidden_in_desc"],
        "review_status": "pending",
        "sale_status": sale_status,
        "status_source": "apify_api",
        "status_reason": status_reason,
    }


async def fetch_carousell_via_apify(
    max_price: int = 3000,
    target_sizes: List[str] | None = None,
    cursor: int = 0,
    batch_size: int = 2,
) -> Dict[str, Any]:
    token = os.getenv("APIFY_TOKEN", "").strip()
    if not token:
        return {"items": [], "used": False, "status": "not_configured", "error": "", "next_cursor": cursor}

    target_sizes = target_sizes or ["40", "40.5", "41", "41.5", "42"]
    n_q = len(CAROUSELL_ROTATION_QUERIES)
    start = int(cursor) % n_q
    step = max(1, min(batch_size, n_q))
    queries = [CAROUSELL_ROTATION_QUERIES[(start + i) % n_q] for i in range(step)]
    next_cursor = (start + step) % n_q

    endpoint = f"https://api.apify.com/v2/actors/{APIFY_CAROUSELL_ACTOR}/run-sync-get-dataset-items"
    payload = {
        "mode": "search",
        "country": "hong_kong",
        "queries": queries,
        "sortBy": "recent",
        "priceMax": max_price,
        "maxItems": 30,
        "includeDetails": True,
        "maxDetailItems": 20,
    }
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            res = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=payload,
            )
            res.raise_for_status()
            rows = res.json()
        if not isinstance(rows, list):
            return {"items": [], "used": True, "status": "error", "error": "Unexpected Apify response format", "next_cursor": next_cursor}

        items: List[Dict[str, Any]] = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            parsed = parse_apify_carousell_item(row, target_sizes)
            if not parsed or parsed["listing_url"] in seen:
                continue
            seen.add(parsed["listing_url"])
            if max_price and parsed["total_hkd"] > max_price:
                continue
            items.append(parsed)
        return {
            "items": items,
            "used": True,
            "status": "ok" if items else "empty",
            "error": "",
            "queried": ", ".join(queries),
            "next_cursor": next_cursor,
        }
    except Exception as e:
        return {"items": [], "used": True, "status": "error", "error": redact_error(e, "Apify API"), "next_cursor": cursor}


async def run_all_scrapers(
    max_price: int = 3000,
    target_sizes: List[str] | None = None,
    carousell_cursor: int = 0,
    carousell_batch_size: int = 2,
) -> Dict[str, Any]:
    from search_fallback import fetch_via_search_index

    target_sizes = target_sizes or ["40", "40.5", "41", "41.5", "42"]
    all_items: List[Dict[str, Any]] = []
    errors: List[str] = []
    source_status: Dict[str, Dict[str, Any]] = {}
    seen_urls = set()

    # 1. HULA HK (free public Shopify JSON feed)
    hula_res = await fetch_hula_hk(max_price=max_price, target_sizes=target_sizes)
    for it in hula_res["items"]:
        if it["listing_url"] not in seen_urls:
            seen_urls.add(it["listing_url"])
            all_items.append(it)
    source_status["HULA HK"] = {
        "status": hula_res["status"],
        "fetched": len(hula_res["items"]),
        "error": hula_res["error"],
    }
    if hula_res["error"]:
        errors.append(f"HULA HK: {hula_res['error']}")

    # 2. Carousell HK via Apify REST API (if APIFY_TOKEN secret is configured)
    next_cursor = carousell_cursor
    apify_res = await fetch_carousell_via_apify(
        max_price=max_price,
        target_sizes=target_sizes,
        cursor=carousell_cursor,
        batch_size=carousell_batch_size,
    )
    if apify_res["used"]:
        next_cursor = apify_res["next_cursor"]
        for it in apify_res["items"]:
            if it["listing_url"] not in seen_urls:
                seen_urls.add(it["listing_url"])
                all_items.append(it)
        source_status["Carousell HK"] = {
            "status": apify_res["status"],
            "fetched": len(apify_res["items"]),
            "provider": "apify",
            "queried": apify_res.get("queried", ""),
            "error": apify_res["error"],
        }
        if apify_res["error"]:
            errors.append(apify_res["error"])
    else:
        # 3. Carousell HK via Search-Index API (Serper / SerpApi / Google CSE)
        search_res = await fetch_via_search_index(
            max_price=max_price,
            target_sizes=target_sizes,
            cursor=carousell_cursor,
            batch_size=max(2, carousell_batch_size),
        )
        if search_res["used"]:
            next_cursor = search_res["next_cursor"]
            for it in search_res["items"]:
                if it["listing_url"] not in seen_urls:
                    seen_urls.add(it["listing_url"])
                    all_items.append(it)
            source_status["Carousell HK"] = {
                "status": "ok" if search_res["items"] else ("error" if search_res["errors"] else "empty"),
                "fetched": len(search_res["items"]),
                "provider": search_res["provider"],
                "error": "; ".join(search_res["errors"]),
            }
            if search_res["errors"]:
                errors.extend(search_res["errors"])
        else:
            source_status["Carousell HK"] = {
                "status": "not_configured",
                "fetched": 0,
                "error": "未設定 APIFY_TOKEN 或搜尋 API Key（保留現有快取盤源）",
            }

    overall_cb = (
        source_status["HULA HK"]["status"] not in ("ok", "empty")
        and source_status["Carousell HK"]["status"] not in ("ok", "empty", "not_configured")
    )
    return {
        "items": all_items,
        "hula_seen_urls": hula_res.get("seen_urls", []),
        "errors": errors,
        "source_status": source_status,
        "carousell_next_cursor": next_cursor,
        "circuit_broken": overall_cb,
    }
