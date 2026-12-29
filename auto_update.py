import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from scraper import run_all_scrapers

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("heelvault.auto_update")

DATA_FILE = Path(__file__).parent / "docs" / "data" / "listings.json"
MAX_PRICE_HKD = 700


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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
            prev["total_hkd"] = it["total_hkd"]
            prev["last_seen_at"] = ts
            if it.get("image_url"):
                prev["image_url"] = it["image_url"]
            if it.get("sale_status") in ("sold", "reserved"):
                prev["sale_status"] = it["sale_status"]
                if not prev.get("sold_at"):
                    prev["sold_at"] = ts
            updated_count += 1
        else:
            it["fetched_at"] = ts
            it["last_seen_at"] = ts
            it["sold_at"] = ts if it.get("sale_status") in ("sold", "reserved") else None
            it["follow_up_note"] = ""
            by_url[url] = it
            new_count += 1

    merged = sorted(by_url.values(), key=lambda x: (x.get("sale_status", "on_sale") != "on_sale", x.get("total_hkd", 999999)))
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
