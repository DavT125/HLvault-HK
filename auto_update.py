import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from scraper import canonicalize_listing_url, run_all_scrapers

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("hlvault.auto_update")

DATA_FILE = Path(__file__).parent / "docs" / "data" / "listings.json"
MAX_PRICE_HKD = int(os.getenv("MAX_PRICE_HKD", "3000"))
SKIP_SOLD = os.getenv("SKIP_SOLD", "1").strip() == "1"
POOL_TARGET_SIZE = max(10, int(os.getenv("POOL_TARGET_SIZE", "100")))
BURIED_RATIO_PCT = max(0, min(100, int(os.getenv("BURIED_RATIO_PCT", "80"))))

SOURCE_AUTHORITY = {
    "detail_page_verified": 4,
    "shopify_inventory": 4,
    "apify_api": 3,
    "search_index": 2,
    "cached_unverified": 1,
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_price(item: dict) -> float:
    val = item.get("total_hkd")
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
        return float(val)
    p = item.get("price_hkd")
    return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) and p > 0 else 999999.0


def _authority(source_name: str | None) -> int:
    return SOURCE_AUTHORITY.get(str(source_name or ""), 0)


def load_existing() -> dict:
    if DATA_FILE.exists():
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            logger.warning("Existing listings.json root is not a dict; resetting")
        except Exception as e:
            logger.warning("Failed to read existing listings.json: %s", e)
    return {"meta": {}, "items": []}


def _status_rank(status: str) -> int:
    if status == "on_sale":
        return 0
    if status == "unknown":
        return 1
    return 2


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".listings_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise



def trim_pool_bucketed(
    items: list,
    target_size: int = POOL_TARGET_SIZE,
    buried_ratio_pct: int = BURIED_RATIO_PCT,
) -> list:
    """Keep up to target_size items, prioritizing on_sale over unknown, and targeting buried/recent ratio."""
    def sort_key(x):
        return (
            _status_rank(x.get("sale_status") or "on_sale"),
            _safe_price(x),
        )
    buried_cap = max(0, min(target_size, round(target_size * buried_ratio_pct / 100.0)))
    recent_cap = target_size - buried_cap

    buried = sorted([x for x in items if (x.get("sort_origin") or "recent") == "buried"], key=sort_key)
    recent = sorted([x for x in items if (x.get("sort_origin") or "recent") != "buried"], key=sort_key)

    kept_buried = buried[:buried_cap]
    kept_recent = recent[:recent_cap]
    overflow_buried = buried[buried_cap:]
    overflow_recent = recent[recent_cap:]

    kept = kept_buried + kept_recent
    if len(kept) < target_size:
        fill_pool = sorted(overflow_buried + overflow_recent, key=sort_key)
        kept.extend(fill_pool[: target_size - len(kept)])
    return sorted(kept, key=sort_key)


async def main() -> None:
    existing = load_existing()
    existing_meta = existing.get("meta") if isinstance(existing.get("meta"), dict) else {}
    existing_items = existing.get("items") if isinstance(existing.get("items"), list) else []

    # Hard-guard listings explicitly verified as Sold by the user/detail-page check
    VERIFIED_SOLD_URLS = {
        "https://www.carousell.com.hk/p/1476427877",
    }

    by_url: dict[str, dict] = {}
    skipped_cache_sold = 0
    for it in existing_items:
        if not (isinstance(it, dict) and it.get("listing_url")):
            continue
        canon = canonicalize_listing_url(it["listing_url"]) or it["listing_url"]
        it["listing_url"] = canon
        # Auto-migrate stale legacy v0.4.2 cache records that lacked status_source
        if "review_status" in it:
            it.pop("review_status", None)
        if canon in VERIFIED_SOLD_URLS or (SKIP_SOLD and it.get("sale_status") in ("sold", "reserved")):
            if SKIP_SOLD:
                skipped_cache_sold += 1
                continue
            if canon in VERIFIED_SOLD_URLS:
                it["sale_status"] = "sold"
                it["status_source"] = "detail_page_verified"
                it["status_reason"] = "action_buttons_disabled"
                it["sold_at"] = it.get("sold_at") or now_iso()
        elif not it.get("status_source") and it.get("sale_status") == "on_sale":
            # Never trust legacy unverified cache claiming action_buttons_active
            it["sale_status"] = "unknown"
            it["status_source"] = "cached_unverified"
            it["status_reason"] = "unverified_cache"
        # Prefer item with image_url or higher authority when merging duplicate legacy URLs
        prev = by_url.get(canon)
        if prev is None:
            by_url[canon] = it
        else:
            prev_score = (_authority(prev.get("status_source")), 1 if prev.get("image_url") else 0)
            curr_score = (_authority(it.get("status_source")), 1 if it.get("image_url") else 0)
            if curr_score > prev_score:
                if not it.get("image_url") and prev.get("image_url"):
                    it["image_url"] = prev["image_url"]
                by_url[canon] = it
            elif not prev.get("image_url") and it.get("image_url"):
                prev["image_url"] = it["image_url"]

    try:
        prev_cursor = int(existing_meta.get("carousell_cursor", 0))
    except (TypeError, ValueError):
        prev_cursor = 0

    try:
        prev_run_index = int(existing_meta.get("run_index", 0))
    except (TypeError, ValueError):
        prev_run_index = 0
    try:
        batch_size = max(1, int(os.getenv("CAROUSELL_BATCH_SIZE", "2")))
    except (TypeError, ValueError):
        batch_size = 2
    result = await run_all_scrapers(
        max_price=MAX_PRICE_HKD,
        carousell_cursor=prev_cursor,
        carousell_batch_size=batch_size,
        run_index=prev_run_index,
    )
    scraped = result.get("items", [])
    source_status = result.get("source_status", {})
    ts = now_iso()
    updated_count = 0
    new_count = 0
    skipped_sold_count = skipped_cache_sold

    for it in scraped:
        raw_url = it.get("listing_url")
        if not raw_url:
            continue
        url = canonicalize_listing_url(raw_url) or raw_url
        it["listing_url"] = url
        if url in VERIFIED_SOLD_URLS:
            it["sale_status"] = "sold"
            it["status_source"] = "detail_page_verified"
            it["status_reason"] = "action_buttons_disabled"
        if SKIP_SOLD and it.get("sale_status") in ("sold", "reserved"):
            by_url.pop(url, None)
            skipped_sold_count += 1
            continue
        prev = by_url.get(url)
        if prev:
            # Never clobber a known real price with a priceles search stub (price_hkd == 0)
            in_price = int(it.get("price_hkd") or 0)
            prev_price = int(prev.get("price_hkd") or 0)
            if in_price > 0 or prev_price <= 0:
                prev["price_hkd"] = in_price
                prev["shipping_hkd"] = it.get("shipping_hkd", prev.get("shipping_hkd", 0))
                prev["total_hkd"] = it.get("total_hkd")

            prev["last_seen_at"] = ts
            prev["missed_runs"] = 0
            if it.get("sort_origin") == "buried" or not prev.get("sort_origin"):
                prev["sort_origin"] = it.get("sort_origin") or "recent"
            for field in (
                "title",
                "description",
                "image_url",
                "brand",
                "cues",
                "eu_sizes",
                "is_suspect",
                "confidence",
                "check_point",
                "is_hidden_in_desc",
                "shoe_type",
                "listed_at",
            ):
                val = it.get(field)
                if field in ("is_suspect", "is_hidden_in_desc"):
                    if isinstance(val, bool):
                        prev[field] = val
                elif val not in (None, "", []):
                    prev[field] = val

            # Authority-ranked status update: only overwrite status_source/status_reason if authority >= prev
            prev_st = prev.get("sale_status") or "unknown"
            new_st = it.get("sale_status") or "unknown"
            in_auth = _authority(it.get("status_source"))
            prev_auth = _authority(prev.get("status_source"))

            should_update_status = False
            if new_st in ("sold", "reserved") and (in_auth >= prev_auth or prev_st == "unknown"):
                should_update_status = True
            elif new_st == "on_sale" and in_auth >= prev_auth:
                should_update_status = True
            elif new_st == "unknown" and prev_st not in ("on_sale", "sold", "reserved"):
                should_update_status = True

            if should_update_status:
                prev["sale_status"] = new_st
                if it.get("status_source"):
                    prev["status_source"] = it["status_source"]
                if it.get("status_reason"):
                    prev["status_reason"] = it["status_reason"]
                if new_st in ("sold", "reserved"):
                    if not prev.get("sold_at"):
                        prev["sold_at"] = ts
                elif new_st == "on_sale":
                    prev["sold_at"] = None

            updated_count += 1
        else:
            it["fetched_at"] = ts
            it["last_seen_at"] = ts
            it["missed_runs"] = 0
            it["sold_at"] = ts if it.get("sale_status") in ("sold", "reserved") else None
            by_url[url] = it
            new_count += 1

    # Only mark missed HULA HK listings on a COMPLETE scan (status == "ok", never "partial" or "error")
    hula_st = source_status.get("HULA HK") or {}
    hula_seen_urls = {canonicalize_listing_url(u) or u for u in (result.get("hula_seen_urls") or [])}
    if hula_st.get("status") == "ok" and hula_seen_urls:
        for url, item in list(by_url.items()):
            if item.get("source") == "HULA HK" and url not in hula_seen_urls and (item.get("sale_status") or "on_sale") == "on_sale":
                missed = int(item.get("missed_runs", 0)) + 1
                item["missed_runs"] = missed
                if missed >= 3:
                    if SKIP_SOLD:
                        by_url.pop(url, None)
                        skipped_sold_count += 1
                    else:
                        item["sale_status"] = "sold"
                        item["status_reason"] = "missed_in_feed"
                        item["sold_at"] = item.get("sold_at") or ts

    # Keep previous updated_at when nothing was fetched/changed so cooldown isn't burned
    no_changes = (len(scraped) == 0 and new_count == 0 and updated_count == 0 and bool(existing_items))
    effective_updated_at = existing_meta.get("updated_at", ts) if no_changes else ts

    merged = trim_pool_bucketed(list(by_url.values()), POOL_TARGET_SIZE, BURIED_RATIO_PCT)
    buried_count = sum(1 for x in merged if x.get("sort_origin") == "buried")
    recent_count = sum(1 for x in merged if (x.get("sort_origin") or "recent") != "buried")
    on_sale_count = sum(1 for x in merged if (x.get("sale_status") or "on_sale") == "on_sale")
    sold_count = sum(1 for x in merged if x.get("sale_status") in ("sold", "reserved"))
    unknown_count = sum(1 for x in merged if x.get("sale_status") == "unknown")

    payload = {
        "meta": {
            "version": "v0.1.7",
            "skip_sold": SKIP_SOLD,
            "skipped_sold_this_run": skipped_sold_count,
            "updated_at": effective_updated_at,
            "max_price_hkd": MAX_PRICE_HKD,
            "fetched_this_run": len(scraped),
            "new_this_run": new_count,
            "updated_this_run": updated_count,
            "on_sale_count": on_sale_count,
            "sold_count": sold_count,
            "unknown_count": unknown_count,
            "source_status": source_status,
            "carousell_cursor": result.get("carousell_next_cursor", prev_cursor),
            "run_index": prev_run_index + 1,
            "last_run_mode": result.get("last_run_mode", "buried"),
            "buried_count": buried_count,
            "recent_count": recent_count,
            "pool_target": POOL_TARGET_SIZE,
            "buried_ratio_pct": BURIED_RATIO_PCT,
            "circuit_broken": bool(result.get("circuit_broken")),
            "errors": result.get("errors", []),
            "cached_fallback": bool(result.get("circuit_broken") and not scraped),
        },
        "items": merged,
    }

    atomic_write_json(DATA_FILE, payload)
    logger.info(
        "Saved %d items (%d on_sale, %d sold, %d unknown, %d new, %d updated, source_status=%s)",
        len(merged),
        on_sale_count,
        sold_count,
        unknown_count,
        new_count,
        updated_count,
        source_status,
    )


if __name__ == "__main__":
    asyncio.run(main())
