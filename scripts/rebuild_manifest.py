#!/usr/bin/env python3
"""Rebuild data/manifest.json from data/daily/*.json and data/monthly/*.json."""
import datetime
import glob
import json
import os

SITE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAILY_DIR = os.path.join(SITE_DIR, "data", "daily")
MONTHLY_DIR = os.path.join(SITE_DIR, "data", "monthly")
MANIFEST_PATH = os.path.join(SITE_DIR, "data", "manifest.json")


def week_label(date_str: str) -> str:
    dt = datetime.date.fromisoformat(date_str)
    monday = dt - datetime.timedelta(days=dt.weekday())
    sunday = monday + datetime.timedelta(days=6)
    return f"Week of {monday.strftime('%b %d')} – {sunday.strftime('%b %d, %Y')}"


def main() -> None:
    daily_entries = []
    for path in sorted(glob.glob(os.path.join(DAILY_DIR, "*.json")), reverse=True):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        date_str = d["date"]
        brands = d.get("brands", [])
        n = max(len(brands), 1)
        avg_promo = round(sum(b["promotional_intensity"] for b in brands) / n, 2)
        avg_social = round(sum(b["social_activity_level"] for b in brands) / n, 2)
        avg_sent = round(sum(b["sentiment_score"] for b in brands) / n, 2)
        daily_entries.append({
            "date": date_str,
            "month": date_str[:7],
            "week_label": week_label(date_str),
            "file": f"data/daily/{date_str}.json",
            "brands_count": len(brands),
            "citations_count": d.get("citations_count", 0),
            "avg_promo": avg_promo,
            "avg_social": avg_social,
            "avg_sentiment": avg_sent,
            "headline": d.get("headline", ""),
        })

    monthly_entries = []
    for path in sorted(glob.glob(os.path.join(MONTHLY_DIR, "*.json")), reverse=True):
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
        month_id = m["month"]
        monthly_entries.append({
            "month": month_id,
            "label": m.get("label", month_id),
            "status": m.get("status", "final"),
            "file": f"data/monthly/{month_id}.json",
            "days_covered": m.get("days_covered", 0),
            "executive_headline": m.get("executive_headline", ""),
        })

    manifest = {
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "latest_date": daily_entries[0]["date"] if daily_entries else None,
        "latest_month": monthly_entries[0]["month"] if monthly_entries else None,
        "daily": daily_entries,
        "monthly": monthly_entries,
    }

    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    print(f"Rebuilt {MANIFEST_PATH}: {len(daily_entries)} daily, {len(monthly_entries)} monthly.")


if __name__ == "__main__":
    main()
