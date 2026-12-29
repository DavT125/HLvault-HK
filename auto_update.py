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
MAX_PRICE_HKD = int(os.getenv("MAX_PRICE_HKD", "700"))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_price(item: dict) -> float:
    val = item.get("total_hkd")
    if isinstance(val, (int, float)):
        return float(val)
    p = item.get("price_hkd")
    return float(p) if isinstance(p, (int, float)) else 999999.0


def load_existing() -> dict:
    if DATA_FILE.exists():
        try:
            return json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Failed to read existing listings.json: %s", e)
    return {"meta": {}, "items": []}


async def main() -> None:
    existing = load_existing()
    existing_items = existing.get("items", [])
    by_url = {it["listing_url"]: it for it in existing_items if it.get("listing_url")}

    result = await run_all_scrapers(max_price=MAX_PRICE_HKD)
    scraped = result.get("items", [])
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
            for field in ("title", "description", "image_url", "brand", "cues", "eu_sizes", "is_suspect", "confidence", "check_point"):
                if it.get(field) not in (None, "", []):
                    prev[field] = it[field]
            # Allow reserved -> on_sale recovery if re-listed active; keep manually marked sold unless explicitly on_sale
            new_st = it.get("sale_status") or "on_sale"
            if new_st in ("sold", "reserved"):
                prev["sale_status"] = new_st
                if not prev.get("sold_at"):
                    prev["sold_at"] = ts
            elif prev.get("sale_status") == "reserved" and new_st == "on_sale":
                prev["sale_status"] = "on_sale"
                prev["sold_at"] = None
            updated_count += 1
        else:
            it["fetched_at"] = ts
            it["last_seen_at"] = ts
            it["missed_runs"] = 0
            it["sold_at"] = ts if it.get("sale_status") in ("sold", "reserved") else None
            it["follow_up_note"] = ""
            by_url[url] = it
            new_count += 1

    # Track missed runs only on clean, non-circuit-broken runs with real results
    if not result.get("circuit_broken") and scraped:
        seen_urls = {it["listing_url"] for it in scraped if it.get("listing_url")}
        for url, item in by_url.items():
            if url not in seen_urls and (item.get("sale_status") or "on_sale") == "on_sale":
                missed = int(item.get("missed_runs", 0)) + 1
                item["missed_runs"] = missed
                if missed >= 4:
                    item["sale_status"] = "sold"
                    item["sold_at"] = item.get("sold_at") or ts

    merged = sorted(
        by_url.values(),
        key=lambda x: ((x.get("sale_status") or "on_sale") != "on_sale", _safe_price(x)),
    )
    on_sale_count = sum(1 for x in merged if (x.get("sale_status") or "on_sale") == "on_sale")
    archived_count = sum(1 for x in merged if x.get("sale_status") in ("sold", "reserved"))

    payload = {
        "meta": {
            "updated_at": ts,
            "max_price_hkd": MAX_PRICE_HKD,
            "fetched_this_run": len(scraped),
            "new_this_run": new_count,
            "updated_this_run": updated_count,
            "on_sale_count": on_sale_count,
            "archived_count": archived_count,
            "circuit_broken": bool(result.get("circuit_broken")),
            "errors": result.get("errors", []),
            "cached_fallback": bool(result.get("circuit_broken") and not scraped),
        },
        "items": merged,
    }

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "Saved %d items (%d on_sale, %d archived, %d new, circuit_broken=%s)",
        len(merged), on_sale_count, archived_count, new_count, payload["meta"]["circuit_broken"]
    )


if __name__ == "__main__":
    asyncio.run(main())
