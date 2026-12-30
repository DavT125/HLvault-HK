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
USER_AGENT = "HLvaultHK/0.1.7 (Personal Price-Check Assistant; respectful API/JSON fetcher)"
SKIP_SOLD = os.getenv("SKIP_SOLD", "1").strip() == "1"
POOL_TARGET_SIZE = max(10, int(os.getenv("POOL_TARGET_SIZE", "100")))
BURIED_RATIO_PCT = max(0, min(100, int(os.getenv("BURIED_RATIO_PCT", "80"))))
BURIED_SORT_MODES = [
    m.strip() for m in os.getenv("BURIED_SORT_MODES", "price_low,popular,best_match").split(",") if m.strip()
] or ["best_match"]


def pick_run_mode(run_index: int, buried_ratio_pct: int = BURIED_RATIO_PCT, buried_sort_modes: List[str] | None = None) -> Dict[str, str]:
    """Deterministic 5-run cycle (default 80% buried / 20% recent) to preserve free-tier Apify quota."""
    modes = buried_sort_modes or BURIED_SORT_MODES
    recent_every = 5
    pct = max(0, min(100, int(buried_ratio_pct)))
    if pct >= 100:
        is_recent = False
    elif pct <= 0:
        is_recent = True
    else:
        buried_slots = max(1, min(recent_every - 1, round(recent_every * pct / 100.0)))
        is_recent = (int(run_index) % recent_every) >= buried_slots
    if is_recent:
        return {"mode": "recent", "sort_by": "recent"}
    sort_by = modes[int(run_index) % len(modes)]
    return {"mode": "buried", "sort_by": sort_by}


def _extract_listed_at(row: Dict[str, Any]) -> str | None:
    for key in ("createdAt", "created_at", "postedAt", "posted_at", "timeCreated", "publishedAt"):
        val = row.get(key)
        if val and isinstance(val, str) and len(val.strip()) >= 8:
            return val.strip()[:32]
    return None
FX_USD_TO_HKD = 7.78
FX_EUR_TO_HKD = 8.45
DEFAULT_SHIPPING_HKD = 30

APIFY_CAROUSELL_ACTOR = "nimbryxo-studio~carousell-marketplace-listing-search-across-8"

_robots_cache: Dict[str, RobotFileParser] = {}

SOLD_MARKERS = re.compile(
    r"(?:(?<!not\s)(?<!never\s)(?<!not\syet\s)(?<!never\sbeen\s)(?<!un)\bsold\b|"
    r"(?<!not\s)(?<!never\s)(?<!not\syet\s)\bsold\s*out\b|"
    r"(?<!未)已售出|(?<!未)已售|(?<!未)已賣出|(?<!未)已賣|(?<!未)賣咗(?!未)|(?<!未)售罄|\bdelisted\b)",
    re.IGNORECASE,
)
RESERVED_MARKERS = re.compile(
    r"(?:(?<!not\s)(?<!no\s)(?<!un)\breserved\b|\bon\s*hold\b|(?<!無)(?<!未)已保留|(?<!無)(?<!未)已留貨|留貨中|預留中)",
    re.IGNORECASE,
)
ACTIVE_MARKERS = re.compile(
    r"(?:\bin\s*stock\b|\bavailable\b|\bfor\s*sale\b|現貨|放售|賣緊|買家保障|make\s*offer)",
    re.IGNORECASE,
)
# Shared HKD price regex excluding US$, US $, S$, SG$, NT$, AU$, A$, CA$, C$, NZ$, TW$, RM
HKD_PRICE_RE = re.compile(
    r"(?:HK\$\s*|HKD\s+|(?<!\bUS)(?<!\bNT)(?<!\bSG)(?<!\bAU)(?<!\bCA)(?<!\bNZ)(?<!\bTW)(?<!\bRM)(?<!\bS)(?<!\bA)(?<!\bC)(?<!\bUS\s)(?<!\bNT\s)(?<!\bSG\s)(?<!\bAU\s)(?<!\bCA\s)(?<!\bNZ\s)(?<!\bTW\s)(?<!\bRM\s)(?<!\bS\s)(?<!\bA\s)(?<!\bC\s)\$\s*)([\d,]+(?:\.\d+)?)",
    re.IGNORECASE,
)
NOISE_BRAND_RE = re.compile(
    r"(?:\bcl\s+style\b|\bcharles\s*&?\s*keith\b|\bzara\b|\boriental\s+traffic\b|\bstaccato\b)",
    re.IGNORECASE,
)

_SHOE_FLAT_RE = re.compile(r"(?:\bflats?\b|\bballet\b|\bespadrilles?\b|\bballerinas?\b|平底鞋|芭蕾舞鞋|平底)", re.IGNORECASE)
_SHOE_SANDAL_RE = re.compile(r"(?:\bsandals?\b|\bslippers?\b|\bslides?\b|涼鞋|拖鞋)", re.IGNORECASE)
_SHOE_BOOT_RE = re.compile(r"(?:\bboots?\b|\bbooties?\b|短靴|長靴|靴)", re.IGNORECASE)
_SHOE_LOAFER_RE = re.compile(r"(?:\bloafers?\b|\bmoccasins?\b|樂福鞋)", re.IGNORECASE)
_SHOE_SNEAKER_RE = re.compile(r"(?:\bsneakers?\b|\btrainers?\b|波鞋|運動鞋)", re.IGNORECASE)
_SHOE_HEEL_RE = re.compile(r"(?:\bheels?\b|\bpumps?\b|\bstilettos?\b|\bslingbacks?\b|\bkitten\s*heels?\b|\bwedge(?:s)?\b|\bplatforms?\b|\bmules?\b|高跟鞋|高踭鞋|貓跟|粗跟|細跟|婚鞋)", re.IGNORECASE)


def classify_shoe_type(title: str, tags_text: str = "", description: str = "") -> str:
    """Classifies footwear from title first, then tags/description."""
    t = title or ""
    if _SHOE_HEEL_RE.search(t) and not _SHOE_FLAT_RE.search(t):
        return "heel"
    if _SHOE_FLAT_RE.search(t):
        return "flat"
    if _SHOE_SANDAL_RE.search(t):
        return "sandal"
    if _SHOE_BOOT_RE.search(t):
        return "boot"
    if _SHOE_LOAFER_RE.search(t):
        return "loafer"
    if _SHOE_SNEAKER_RE.search(t):
        return "sneaker"
    rest = f"{tags_text or ''} {description or ''}"
    if _SHOE_HEEL_RE.search(rest) and not _SHOE_FLAT_RE.search(rest):
        return "heel"
    if _SHOE_FLAT_RE.search(rest):
        return "flat"
    if _SHOE_SANDAL_RE.search(rest):
        return "sandal"
    if _SHOE_BOOT_RE.search(rest):
        return "boot"
    if _SHOE_LOAFER_RE.search(rest):
        return "loafer"
    if _SHOE_SNEAKER_RE.search(rest):
        return "sneaker"
    return "unknown"
SECRET_SCRUB_RE = re.compile(r"([?&](?:token|api_key|key)=)[^&\s'\"]+|(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)

ACTIVE_BTN_RE = re.compile(r"\b(?:make\s*offer|buy\s*now|chat\s*to\s*buy)\b|立即購買|私訊賣家|出價", re.IGNORECASE)
EXACT_BTN_LABEL_RE = re.compile(r"^(?:make\s*offer|chat|buy|buy\s*now|立即購買|出價)$", re.IGNORECASE)


def _strip_non_visible_html(raw: str) -> BeautifulSoup:
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup.find_all(["script", "style", "noscript", "template", "nav", "header", "footer"]):
        tag.decompose()
    return soup


def _element_is_disabled(el) -> bool:
    if el.has_attr("disabled"):
        return True
    aria = str(el.get("aria-disabled", "")).strip().lower()
    if aria == "true":
        return True
    data_dis = str(el.get("data-disabled", "")).strip().lower()
    if data_dis == "true":
        return True
    classes = {c.strip().lower() for c in (el.get("class") or [])}
    return bool(classes & {"disabled", "is-disabled", "btn-disabled"})


def detect_status_from_action_buttons(html_or_text: str, title: str = "") -> tuple[str, str]:
    """
    Determines listing availability using Carousell HK's action buttons rule:
    - Strips <script>/<style>/<noscript>/<template> before checking markers
    - Enabled Make Offer / Chat / Buy button -> ("on_sale", "action_buttons_active")
    - Explicit Sold / 已售 / 已售出 marker, or disabled/dimmed action buttons -> ("sold", ...)
    - Reserved / 已保留 marker -> ("reserved", "reserved_marker")
    - Otherwise -> ("unknown", "buttons_not_found")
    """
    raw = html_or_text or ""
    is_html = "<" in raw and ">" in raw
    soup = _strip_non_visible_html(raw) if is_html else None
    visible_text = soup.get_text(" ", strip=True) if soup else raw

    check_text = f"{title} | {visible_text[:2000]}"
    if SOLD_MARKERS.search(check_text):
        return "sold", "sold_marker"
    if RESERVED_MARKERS.search(check_text):
        return "reserved", "reserved_marker"

    if soup:
        saw_btn = False
        saw_active = False
        saw_disabled = False
        for el in soup.find_all(["button", "a"]):
            txt = el.get_text(" ", strip=True)
            if not txt:
                continue
            if not (EXACT_BTN_LABEL_RE.match(txt) or ACTIVE_BTN_RE.search(txt)):
                continue
            saw_btn = True
            if _element_is_disabled(el):
                saw_disabled = True
            else:
                saw_active = True
        if saw_active:
            return "on_sale", "action_buttons_active"
        if saw_btn and saw_disabled:
            return "sold", "action_buttons_disabled"

    # Plain-text fallback requires explicit button-like phrases (never bare 'chat' or 'buy' prose)
    if ACTIVE_BTN_RE.search(visible_text):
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
    raw_msg = str(err).strip()
    if not raw_msg:
        return f"{label}: {type(err).__name__}"
    msg = SECRET_SCRUB_RE.sub(lambda m: (m.group(1) or m.group(2)) + "[REDACTED]", raw_msg)
    return f"{label}: {type(err).__name__} ({msg[:160]})"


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


CAROUSELL_ID_RE = re.compile(r"^/p/(?:.*-)?(\d{6,})/?$")


def _normalize_image_url(raw: str) -> str:
    """Rewrites Google Translate image proxy URLs back to direct media.karousell.com CDN."""
    clean = sanitize_http_url(raw, strip_query=False)
    if not clean:
        return ""
    p = urlparse(clean)
    host = (p.hostname or "").lower()
    if host == "media-karousell-com.translate.goog":
        return urlunparse(("https", "media.karousell.com", p.path, "", "", ""))
    return clean


def canonicalize_listing_url(raw: str) -> str:
    """Normalizes URL for deduplication/merging (https, www host, and /p/<id> for Carousell HK)."""
    clean = sanitize_http_url(raw, strip_query=True)
    if not clean:
        return ""
    p = urlparse(clean)
    host = (p.hostname or "").lower()
    if host == "carousell.com.hk":
        host = "www.carousell.com.hk"
    path = p.path.rstrip("/") if p.path != "/" else "/"
    if host == "www.carousell.com.hk":
        m = CAROUSELL_ID_RE.match(path)
        if m:
            path = f"/p/{m.group(1)}"
    return urlunparse(("https", host, path, "", "", ""))


def deterministic_id(prefix: str, url: str) -> str:
    canon = canonicalize_listing_url(url) or url
    return f"{prefix}-" + hashlib.sha256(canon.encode("utf-8")).hexdigest()[:12]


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


def _variant_size_text(v: Dict[str, Any]) -> str:
    parts = [v.get("title"), v.get("option1"), v.get("option2"), v.get("option3")]
    return " ".join(str(p).strip() for p in parts if p and str(p).strip().lower() != "default title")


def parse_hula_product(prod: Dict[str, Any], target_sizes: List[str]) -> Dict[str, Any] | None:
    """
    Parses a single product dict from HULA HK's public Shopify JSON feed
    (/collections/shoes/products.json).
    Matches target EU sizes at the variant level first so price and availability
    reflect EU 40–42 variants rather than unrelated sizes.
    """
    handle = (prod.get("handle") or "").strip()
    title = (prod.get("title") or "").strip()
    if not handle or not title:
        return None
    listing_url = sanitize_http_url(f"https://thehula.com/products/{handle}", allowed_hosts=HULA_HOSTS)
    if not listing_url:
        return None

    full_body = BeautifulSoup(prod.get("body_html") or "", "html.parser").get_text(" ", strip=True)
    vendor = (prod.get("vendor") or "").strip()
    tags = prod.get("tags") or []
    tags_text = " ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags)
    full_desc = " | ".join(p for p in [vendor, tags_text, full_body] if p)

    variants = [v for v in (prod.get("variants") or []) if isinstance(v, dict)]
    matched_variants: List[Dict[str, Any]] = []
    matched_eu_sizes: List[str] = []
    any_variant_has_size = False

    for v in variants:
        vt = _variant_size_text(v)
        if not vt:
            continue
        vsz = extract_sizes(vt, "", "")
        if vsz["eu_sizes"] or vsz.get("is_small_only"):
            any_variant_has_size = True
            hits = [s for s in vsz["eu_sizes"] if s in target_sizes]
            if hits:
                matched_variants.append(v)
                for h in hits:
                    if h not in matched_eu_sizes:
                        matched_eu_sizes.append(h)

    if any_variant_has_size and not matched_variants:
        return None

    is_hidden_in_desc = False
    if matched_variants:
        eval_vars = matched_variants
        final_sizes = sorted(matched_eu_sizes, key=lambda s: float(s))
    else:
        sz = extract_sizes(None, title, full_desc)
        if sz["eu_sizes"] and not any(s in target_sizes for s in sz["eu_sizes"]):
            return None
        if not sz["eu_sizes"]:
            size_hint = re.search(r"EU\s*(40\.5|41\.5|40|41|42)(?!\d|\.\d)", f"{title} {full_desc}", re.IGNORECASE)
            if size_hint:
                sz["eu_sizes"] = [size_hint.group(1)]
                sz["is_hidden_in_desc"] = True
            else:
                return None
        eval_vars = variants
        final_sizes = sz["eu_sizes"]
        is_hidden_in_desc = sz["is_hidden_in_desc"]

    prices = [parse_price_hkd(str(v.get("price") or "0"), min_hkd=50) for v in eval_vars]
    valid_prices = [p for p in prices if p > 0]
    if not valid_prices:
        return None
    price_hkd = min(valid_prices)
    sale_status = "on_sale" if any(bool(v.get("available")) for v in eval_vars) else "sold"
    if SKIP_SOLD and sale_status != "on_sale":
        return None

    images = prod.get("images") or []
    img_raw = images[0].get("src", "") if images else ""
    img_url = _normalize_image_url(img_raw)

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
        "eu_sizes": final_sizes,
        "is_hidden_in_desc": is_hidden_in_desc,
        "shoe_type": classify_shoe_type(title, tags_text, full_body),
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
    hit_page_cap = False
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
                if page_num == 4:
                    hit_page_cap = True
                await asyncio.sleep(random.uniform(0.6, 1.2))
            except Exception as e:
                errors.append(redact_error(e, f"page {page_num}"))
                break

    if errors and items:
        status = "partial"
    elif errors:
        status = "error"
    elif hit_page_cap:
        status = "partial"
    else:
        status = "ok"

    return {
        "items": items,
        "seen_urls": seen_all_urls,
        "status": status,
        "error": "; ".join(errors),
    }


def parse_apify_carousell_item(row: Dict[str, Any], target_sizes: List[str], sort_origin: str = "buried") -> Dict[str, Any] | None:
    """
    Parses a single listing dict returned by the Apify Carousell HK actor API.
    Supports both search-list and includeDetails=True field variations.
    """
    raw_url = str(row.get("url") or row.get("listingUrl") or row.get("link") or "").strip()
    listing_url = sanitize_http_url(raw_url, allowed_hosts=ALLOWED_HOSTS)
    if not listing_url or "/p/" not in listing_url:
        return None

    title = str(row.get("title") or row.get("name") or "").strip()
    if not title:
        return None
    desc_raw = str(row.get("description") or "").strip()
    cond_raw = str(row.get("condition") or "").strip()
    desc_combined = " · ".join(p for p in [desc_raw, cond_raw] if p and p not in desc_raw) if desc_raw else cond_raw
    if NOISE_BRAND_RE.search(f"{title} | {desc_combined}"):
        return None

    raw_price = None
    for pk in ("price", "priceNumeric", "price_hkd", "price_formatted", "priceFormatted", "priceText"):
        val = row.get(pk)
        if val is not None and str(val).strip() != "":
            raw_price = val
            break
    if isinstance(raw_price, bool) or raw_price is None:
        return None
    if isinstance(raw_price, (int, float)):
        price_hkd = int(round(float(raw_price)))
    else:
        price_hkd = parse_price_hkd(str(raw_price), min_hkd=50)
    if price_hkd < 50:
        return None

    # Optional shipping / total price fields
    raw_ship = row.get("shippingFee") if row.get("shippingFee") is not None else row.get("shipping_fee")
    if isinstance(raw_ship, (int, float)) and not isinstance(raw_ship, bool):
        shipping_hkd = max(0, int(round(float(raw_ship))))
    elif isinstance(raw_ship, str) and raw_ship.strip():
        shipping_hkd = parse_price_hkd(raw_ship, min_hkd=0)
    else:
        shipping_hkd = DEFAULT_SHIPPING_HKD

    raw_total = row.get("totalPrice") if row.get("totalPrice") is not None else row.get("total_price")
    if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool) and raw_total >= price_hkd:
        total_hkd = int(round(float(raw_total)))
    elif isinstance(raw_total, str) and raw_total.strip():
        parsed_tot = parse_price_hkd(raw_total, min_hkd=price_hkd)
        total_hkd = parsed_tot if parsed_tot >= price_hkd else (price_hkd + shipping_hkd)
    else:
        total_hkd = price_hkd + shipping_hkd

    seller_raw = row.get("sellerUsername") or row.get("seller") or ""
    if isinstance(seller_raw, dict):
        seller = str(seller_raw.get("username") or seller_raw.get("name") or "").strip()
    else:
        seller = str(seller_raw).strip()

    status_raw = str(
        row.get("status") or row.get("status_text") or row.get("statusText") or row.get("availability") or ""
    ).strip().lower()
    btn_text = str(row.get("buttonText") or row.get("button_text") or "").strip()
    offer_btn = row.get("offerButton") if isinstance(row.get("offerButton"), dict) else (
        row.get("offer_button") if isinstance(row.get("offer_button"), dict) else None
    )
    btn_html = str(row.get("detailHtml") or row.get("actionsHtml") or "")
    text_for_markers = f"{title} | {desc_combined}"

    is_sold_bool = bool(
        row.get("isSold") is True
        or row.get("is_sold") is True
        or row.get("sold") is True
        or row.get("isAvailable") is False
        or (offer_btn is not None and (offer_btn.get("disabled") is True or offer_btn.get("enabled") is False))
    )
    is_reserved_bool = bool(row.get("isReserved") is True or row.get("is_reserved") is True or row.get("reserved") is True)

    # Check explicit sold/reserved booleans AND text markers BEFORE trusting isAvailable: true
    if is_sold_bool or status_raw in ("sold", "delisted", "unavailable", "sold_out", "out_of_stock") or SOLD_MARKERS.search(f"{text_for_markers} | {btn_text}"):
        sale_status = "sold"
        if SOLD_MARKERS.search(text_for_markers):
            status_reason = "sold_marker"
        elif offer_btn is not None and (offer_btn.get("disabled") is True or offer_btn.get("enabled") is False):
            status_reason = "action_buttons_disabled"
        else:
            status_reason = "apify_status"
    elif is_reserved_bool or status_raw in ("reserved", "on_hold", "hold") or RESERVED_MARKERS.search(f"{text_for_markers} | {btn_text}"):
        sale_status = "reserved"
        status_reason = "reserved_marker" if RESERVED_MARKERS.search(text_for_markers) else "apify_status"
    elif btn_html:
        sale_status, status_reason = detect_status_from_action_buttons(btn_html, title)
    elif btn_text and (EXACT_BTN_LABEL_RE.match(btn_text) or ACTIVE_BTN_RE.search(btn_text)):
        sale_status = "on_sale"
        status_reason = "action_buttons_active"
    elif offer_btn is not None and (offer_btn.get("enabled") is True or offer_btn.get("disabled") is False):
        sale_status = "on_sale"
        status_reason = "action_buttons_active"
    elif row.get("isAvailable") is True or status_raw in ("active", "live", "available", "in_stock"):
        sale_status = "on_sale"
        status_reason = "apify_status"
    else:
        sale_status = detect_sale_status(desc_combined, title, allow_unknown=True)
        status_reason = "active_marker" if sale_status == "on_sale" else "search_snippet_only"

    if SKIP_SOLD and sale_status in ("sold", "reserved"):
        return None

    images = row.get("images") or row.get("photos") or []
    img_raw = ""
    if isinstance(images, list) and images:
        first_img = images[0]
        img_raw = first_img.get("url", "") if isinstance(first_img, dict) else str(first_img)
    elif row.get("thumbnailUrl") or row.get("imageUrl"):
        img_raw = str(row.get("thumbnailUrl") or row.get("imageUrl"))
    img_url = _normalize_image_url(img_raw)

    structured_size = row.get("size") or row.get("sizeText") or row.get("size_label") or None
    sz = extract_sizes(structured_size, title, desc_combined)
    if sz.get("is_small_only"):
        return None
    if sz["eu_sizes"] and not any(s in target_sizes for s in sz["eu_sizes"]):
        return None

    vis = detect_brand_and_suspect(title, desc_combined, img_url)
    summary_desc = " | ".join(p for p in [f"@{seller}" if seller else "", desc_combined[:220]] if p)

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
        "shipping_hkd": shipping_hkd,
        "total_hkd": total_hkd,
        "image_url": img_url,
        "listing_url": listing_url,
        "description": summary_desc,
        "eu_sizes": sz["eu_sizes"],
        "is_hidden_in_desc": sz["is_hidden_in_desc"],
        "shoe_type": classify_shoe_type(title, cond_raw, desc_raw),
        "sale_status": sale_status,
        "status_source": "apify_api",
        "status_reason": status_reason,
        "sort_origin": sort_origin,
        "listed_at": _extract_listed_at(row),
    }

async def fetch_carousell_via_apify(
    max_price: int = 3000,
    target_sizes: List[str] | None = None,
    cursor: int = 0,
    batch_size: int = 1,
    run_index: int = 0,
) -> Dict[str, Any]:
    plan = pick_run_mode(run_index)
    run_mode = plan["mode"]
    sort_by = plan["sort_by"]
    token = os.getenv("APIFY_TOKEN", "").strip()
    if not token:
        return {
            "items": [],
            "used": False,
            "status": "not_configured",
            "error": "",
            "next_cursor": cursor,
            "run_mode": run_mode,
            "sort_by": sort_by,
        }

    target_sizes = target_sizes or ["40", "40.5", "41", "41.5", "42"]
    n_q = len(CAROUSELL_ROTATION_QUERIES)
    start = int(cursor) % n_q
    step = max(1, min(batch_size, n_q))
    queries = [CAROUSELL_ROTATION_QUERIES[(start + i) % n_q] for i in range(step)]
    next_cursor = (start + step) % n_q

    endpoint = f"https://api.apify.com/v2/actors/{APIFY_CAROUSELL_ACTOR}/run-sync-get-dataset-items"
    include_details = os.getenv("APIFY_INCLUDE_DETAILS", "0").strip() == "1"
    try:
        max_items = max(1, min(50, int(os.getenv("APIFY_MAX_ITEMS", "20"))))
    except (TypeError, ValueError):
        max_items = 20
    try:
        max_detail_items = max(0, min(15, int(os.getenv("APIFY_MAX_DETAIL_ITEMS", "0"))))
    except (TypeError, ValueError):
        max_detail_items = 0
    payload = {
        "mode": "search",
        "country": "hong_kong",
        "queries": queries,
        "sortBy": sort_by,
        "priceMax": max_price,
        "maxItems": max_items,
        "includeDetails": include_details,
    }
    if include_details and max_detail_items > 0:
        payload["maxDetailItems"] = min(max_detail_items, max_items)
    try:
        fallback_note = ""
        async with httpx.AsyncClient(timeout=240.0) as client:
            res = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=payload,
            )
            if res.status_code in (400, 422) and "sortBy" in payload:
                safe_payload = dict(payload)
                safe_payload.pop("sortBy", None)
                fallback_note = f"Apify rejected sortBy={sort_by} (HTTP {res.status_code}); retried once without sortBy"
                logger.warning(fallback_note)
                res = await client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json=safe_payload,
                )
            res.raise_for_status()
            rows = res.json()
        if not isinstance(rows, list):
            return {"items": [], "used": True, "status": "error", "error": "Unexpected Apify response format", "next_cursor": next_cursor}

        items: List[Dict[str, Any]] = []
        seen = set()
        raw_count = len(rows)
        for row in rows:
            if not isinstance(row, dict):
                continue
            parsed = parse_apify_carousell_item(row, target_sizes, sort_origin=run_mode)
            if not parsed:
                continue
            canon = canonicalize_listing_url(parsed["listing_url"])
            if canon in seen:
                continue
            seen.add(canon)
            if max_price and parsed["total_hkd"] > max_price:
                continue
            items.append(parsed)
        diag_parts = []
        if fallback_note:
            diag_parts.append(fallback_note)
        if raw_count > 0 and not items:
            diag_parts.append(f"Apify returned {raw_count} rows, 0 matched size/price/schema filters")
        diag_err = "; ".join(diag_parts)
        return {
            "items": items,
            "used": True,
            "status": "ok" if items else "empty",
            "error": diag_err,
            "queried": ", ".join(queries),
            "raw_count": raw_count,
            "next_cursor": next_cursor,
            "run_mode": run_mode,
            "sort_by": sort_by,
        }
    except Exception as e:
        return {"items": [], "used": True, "status": "error", "error": redact_error(e, "Apify API"), "next_cursor": cursor}


async def run_all_scrapers(
    max_price: int = 3000,
    target_sizes: List[str] | None = None,
    carousell_cursor: int = 0,
    carousell_batch_size: int = 1,
    run_index: int = 0,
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
        canon = canonicalize_listing_url(it["listing_url"])
        if canon and canon not in seen_urls:
            seen_urls.add(canon)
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
        run_index=run_index,
    )
    if apify_res["used"]:
        next_cursor = apify_res["next_cursor"]
        for it in apify_res["items"]:
            canon = canonicalize_listing_url(it["listing_url"])
            if canon and canon not in seen_urls:
                seen_urls.add(canon)
                all_items.append(it)
        source_status["Carousell HK"] = {
            "status": apify_res["status"],
            "fetched": len(apify_res["items"]),
            "provider": "apify",
            "queried": apify_res.get("queried", ""),
            "raw_count": apify_res.get("raw_count", 0),
            "run_mode": apify_res.get("run_mode", "buried"),
            "sort_by": apify_res.get("sort_by", ""),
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
                canon = canonicalize_listing_url(it["listing_url"])
                if canon and canon not in seen_urls:
                    seen_urls.add(canon)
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
        source_status["HULA HK"]["status"] not in ("ok", "empty", "partial")
        and source_status["Carousell HK"]["status"] not in ("ok", "empty", "not_configured")
    )
    return {
        "items": all_items,
        "hula_seen_urls": [canonicalize_listing_url(u) for u in hula_res.get("seen_urls", [])],
        "errors": errors,
        "source_status": source_status,
        "carousell_next_cursor": next_cursor,
        "last_run_mode": apify_res.get("run_mode", pick_run_mode(run_index)["mode"]),
        "circuit_broken": overall_cb,
    }
