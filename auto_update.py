import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from scraper import run_all_scrapers

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("hlvault.auto_update")

DATA_FILE = Path(__file__).parent / "docs" / "data" / "listings.json"
MAX_PRICE_HKD = int(os.getenv("MAX_PRICE_HKD", "3000"))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_price(item: dict) -> float:
    val = item.get("total_hkd")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    p = item.get("price_hkd")
    return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) else 999999.0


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


async def main() -> None:
    existing = load_existing()
    existing_meta = existing.get("meta") if isinstance(existing.get("meta"), dict) else {}
    existing_items = existing.get("items") if isinstance(existing.get("items"), list) else []
    by_url = {it["listing_url"]: it for it in existing_items if isinstance(it, dict) and it.get("listing_url")}

    try:
        prev_cursor = int(existing_meta.get("carousell_cursor", 0))
    except (TypeError, ValueError):
        prev_cursor = 0

    batch_size = int(os.getenv("CAROUSELL_BATCH_SIZE", "2"))
    result = await run_all_scrapers(
        max_price=MAX_PRICE_HKD,
        carousell_cursor=prev_cursor,
        carousell_batch_size=batch_size,
    )
    scraped = result.get("items", [])
    source_status = result.get("source_status", {})
    ts = now_iso()
    updated_count = 0
    new_count = 0

    for it in scraped:
        url = it.get("listing_url")
        if not url:
            continue
        prev = by_url.get(url)
        if prev:
            prev["price_hkd"] = it["price_hkd"]
            prev["shipping_hkd"] = it.get("shipping_hkd", prev.get("shipping_hkd", 0))
            prev["total_hkd"] = it["total_hkd"]
            prev["last_seen_at"] = ts
            prev["missed_runs"] = 0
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
                "status_source",
            ):
                if it.get(field) not in (None, "", []):
                    prev[field] = it[field]
            new_st = it.get("sale_status") or "unknown"
            if new_st in ("sold", "reserved"):
                prev["sale_status"] = new_st
                if not prev.get("sold_at"):
                    prev["sold_at"] = ts
            elif new_st == "on_sale":
                prev["sale_status"] = "on_sale"
                prev["sold_at"] = None
            elif prev.get("sale_status") not in ("on_sale", "sold", "reserved"):
                prev["sale_status"] = "unknown"
            updated_count += 1
        else:
            it["fetched_at"] = ts
            it["last_seen_at"] = ts
            it["missed_runs"] = 0
            it["sold_at"] = ts if it.get("sale_status") in ("sold", "reserved") else None
            by_url[url] = it
            new_count += 1

    # Only mark missed HULA HK listings using ALL parsed EU40-42 URLs (ignoring max_price filter)
    hula_st = source_status.get("HULA HK") or {}
    hula_seen_urls = set(result.get("hula_seen_urls") or [])
    if hula_st.get("status") == "ok" and hula_seen_urls:
        for url, item in by_url.items():
            if item.get("source") == "HULA HK" and url not in hula_seen_urls and (item.get("sale_status") or "on_sale") == "on_sale":
                missed = int(item.get("missed_runs", 0)) + 1
                item["missed_runs"] = missed
                if missed >= 3:
                    item["sale_status"] = "sold"
                    item["sold_at"] = item.get("sold_at") or ts

    # Keep previous updated_at on failed runs with zero scraped items so cooldown isn't burned
    is_failed_empty = bool(result.get("circuit_broken")) and not scraped and bool(existing_items)
    effective_updated_at = existing_meta.get("updated_at", ts) if is_failed_empty else ts

    merged = sorted(
        by_url.values(),
        key=lambda x: (_status_rank(x.get("sale_status") or "on_sale"), _safe_price(x)),
    )
    on_sale_count = sum(1 for x in merged if (x.get("sale_status") or "on_sale") == "on_sale")
    sold_count = sum(1 for x in merged if x.get("sale_status") in ("sold", "reserved"))
    unknown_count = sum(1 for x in merged if x.get("sale_status") == "unknown")

    payload = {
        "meta": {
            "version": "v0.4",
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
            "circuit_broken": bool(result.get("circuit_broken")),
            "errors": result.get("errors", []),
            "cached_fallback": bool(result.get("circuit_broken") and not scraped),
        },
        "items": merged,
    }

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "Saved %d items (%d on_sale, %d sold, %d unknown, %d new, source_status=%s)",
        len(merged),
        on_sale_count,
        sold_count,
        unknown_count,
        new_count,
        source_status,
    )


if __name__ == "__main__":
    asyncio.run(main())
