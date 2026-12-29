import asyncio
import hashlib
import logging
import random
import re
from typing import List, Dict, Any, Tuple
from urllib.parse import quote, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

from size_parser import extract_sizes
from vision_tagger import detect_brand_and_suspect

logger = logging.getLogger("heelvault.scraper")

ALLOWED_HOSTS = {"www.carousell.com.hk", "carousell.com.hk"}
USER_AGENT = "HLvaultHK/2.1 (Personal Price-Check Assistant; respectful rate-limited fetcher)"
FX_USD_TO_HKD = 7.78
FX_EUR_TO_HKD = 8.45
DEFAULT_SHIPPING_HKD = 30

_robots_cache: Dict[str, RobotFileParser] = {}

SOLD_MARKERS = re.compile(
    r"(?:(?<!not\s)(?<!never\s)(?<!un)\bsold\b|(?<!not\s)(?<!never\s)\bsold\s*out\b|已售出|已售|已賣出|已賣|賣咗|售罄|delisted|unavailable)",
    re.IGNORECASE,
)
RESERVED_MARKERS = re.compile(
    r"(?:(?<!not\s)(?<!un)\breserved\b|\bon\s*hold\b|\bhold\s+for\b|已保留|已留貨|留貨中|預留中)",
    re.IGNORECASE,
)


def detect_sale_status(text_all: str, title: str = "") -> str:
    """
    Classifies a marketplace listing card as 'sold', 'reserved', or 'on_sale'.
    Keeping sold/reserved statuses lets the app separate them into the
    '已售紀錄' tab for seller follow-up instead of mixing them with active listings.
    """
    combined = f"{title} | {text_all}"
    if SOLD_MARKERS.search(combined):
        return "sold"
    if RESERVED_MARKERS.search(combined):
        return "reserved"
    return "on_sale"


def sanitize_http_url(raw: str, base: str = "", allowed_hosts: set | None = None, strip_query: bool = True) -> str:
    if not raw:
        return ""
    joined = urljoin(base, raw.strip()) if base else raw.strip()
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
    return joined.split("?", 1)[0] if strip_query else joined


def deterministic_id(url: str) -> str:
    return "ch-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def parse_price_hkd(text: str, currency: str = "HKD") -> int:
    nums = re.findall(r"[\d,]+(?:\.\d+)?", text or "")
    if not nums:
        return 0
    val = float(nums[0].replace(",", ""))
    if currency == "USD":
        val *= FX_USD_TO_HKD
    elif currency == "EUR":
        val *= FX_EUR_TO_HKD
    return int(round(val))


async def is_allowed_by_robots(target_url: str) -> bool:
    """Respects target site robots.txt before fetching."""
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
                    logger.warning("robots.txt returned HTTP %s for %s; caching allow-default for this run", res.status_code, origin)
        except Exception as e:
            rp.parse([])
            logger.warning("robots.txt fetch failed for %s: %s; caching for this run", origin, e)
        _robots_cache[origin] = rp
    return rp.can_fetch(USER_AGENT, target_url)


def _looks_like_challenge(html: str) -> bool:
    if not html or len(html.strip()) < 200:
        return True
    # Avoid false positives from login/reCAPTCHA scripts embedded in normal pages.
    if 'data-testid="listing-card-' in html:
        return False
    low = html.lower()
    markers = [
        "cf-browser-verification",
        "just a moment...",
        "attention required! | cloudflare",
        "verify you are human",
        "access denied",
    ]
    return any(m in low for m in markers)


async def fetch_carousell_query(page, query: str, max_items: int = 25) -> Tuple[List[Dict[str, Any]], bool, str]:
    """
    Returns (items, circuit_break_triggered, error_message).
    Reuses a single browser page, applies exponential backoff on 429/5xx,
    and stops immediately on 403/CAPTCHA instead of hammering the host.
    """
    url = f"https://www.carousell.com.hk/%E5%A5%B3%E8%A3%9D/%E9%AB%98%E8%B7%9F%E9%9E%8B/{quote(query)}/q-5514/"
    if not await is_allowed_by_robots(url):
        logger.warning("Blocked by robots.txt policy: %s", url)
        return [], True, "robots.txt disallows automated access to this path; falling back to cached DB."

    response = None
    last_status = 0
    for attempt in range(3):
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=35000)
            status = response.status if response else 0
            last_status = status
            if status == 403:
                return [], True, "HTTP 403 (access restricted) — circuit breaker opened to protect your IP."
            if status == 429 or status >= 500:
                if attempt == 2:
                    return [], True, f"HTTP {status} after 3 retries — circuit breaker opened."
                retry_after = 0.0
                if response:
                    ra = response.headers.get("retry-after", "")
                    if ra.isdigit():
                        retry_after = min(30.0, float(ra))
                wait_s = max(retry_after, (2 ** attempt) + random.uniform(1.0, 2.5))
                logger.warning("HTTP %s on %s; backing off %.1fs (attempt %d)", status, query, wait_s, attempt + 1)
                await asyncio.sleep(wait_s)
                continue
            if status >= 400:
                return [], False, f"HTTP {status} on {query}"
            break
        except Exception as e:
            if attempt == 2:
                return [], False, f"Network timeout on {query}: {e}"
            await asyncio.sleep((2 ** attempt) + random.uniform(0.5, 1.5))

    await page.wait_for_timeout(random.randint(1800, 2800))
    html = await page.content()
    if _looks_like_challenge(html):
        return [], True, "Challenge/verification page detected (0 listings returned) — paused automatically; serving cached listings."

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select('div[data-testid^="listing-card-"]')[:max_items]
    results: List[Dict[str, Any]] = []
    for card in cards:
        link_el = card.select_one('a[href^="/p/"]')
        img_el = card.select_one("img")
        if not link_el or not img_el:
            continue
        href = sanitize_http_url(link_el.get("href", ""), "https://www.carousell.com.hk", ALLOWED_HOSTS)
        img_src = sanitize_http_url(img_el.get("src") or img_el.get("data-src") or "", "https://www.carousell.com.hk", strip_query=False)
        if not href:
            continue

        text_all = card.get_text(" | ", strip=True)
        title = (img_el.get("alt") or text_all.split("|")[0]).strip()
        price_match = re.search(r"(?:HK\$|HKD\s*)\s*[\d,]+(?:\.\d+)?", text_all, re.IGNORECASE)
        price_hkd = parse_price_hkd(price_match.group(0)) if price_match else 0
        if price_hkd <= 0:
            # Avoid broken/price-less cards sneaking beneath max_price budget
            continue

        sale_status = detect_sale_status(text_all, title)
        sz = extract_sizes(None, title, text_all)
        vis = detect_brand_and_suspect(title, text_all, img_src)

        results.append({
            "id": deterministic_id(href),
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
            "image_url": img_src,
            "listing_url": href,
            "description": text_all,
            "eu_sizes": sz["eu_sizes"],
            "is_hidden_in_desc": sz["is_hidden_in_desc"],
            "review_status": "pending",
            "sale_status": sale_status,
        })
    return results, False, ""


async def run_all_scrapers(max_price: int = 700, target_sizes: List[str] = None) -> Dict[str, Any]:
    target_sizes = target_sizes or ["40", "40.5", "41", "42"]
    queries = [
        "christian-louboutin-heels",
        "roger-vivier-heels",
        "valentino-heels",
        "miu-miu-heels",
        "sergio-rossi-heels",
        "rene-caovilla-heels",
        "jimmy-choo-heels",
        "manolo-blahnik-heels",
        "紅底-高跟鞋",
        "方扣-高跟鞋",
        "窩釘-尖頭-高跟鞋",
    ]
    all_items: List[Dict[str, Any]] = []
    errors: List[str] = []
    seen_urls = set()
    circuit_broken = False

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context(locale="zh-HK", user_agent=USER_AGENT)
            page = await context.new_page()
            for q in queries:
                batch, trip, err = await fetch_carousell_query(page, q, max_items=25)
                if err:
                    errors.append(f"{q}: {err}")
                for item in batch:
                    if item["listing_url"] in seen_urls:
                        continue
                    seen_urls.add(item["listing_url"])
                    if max_price and item["total_hkd"] > max_price:
                        continue
                    if item["eu_sizes"] and not any(s in target_sizes for s in item["eu_sizes"]):
                        continue
                    all_items.append(item)
                if trip:
                    circuit_broken = True
                    logger.warning("Circuit breaker triggered; halting remaining queries for this run.")
                    break
                # Polite jittered delay between queries
                await asyncio.sleep(random.uniform(2.5, 5.5))
        finally:
            await browser.close()

    return {
        "items": all_items,
        "errors": errors,
        "circuit_broken": circuit_broken,
    }
