#!/usr/bin/env python3
"""
Aggregates Canadian Food & Beverage intelligence RSS feeds from:
  - Food in Canada
  - Canadian Grocer
  - Retail Insider
  - Google News Canada (F&B market share, supply chain, tax/policy, expansion)

Classifies each article into MARKET SHARE, TAX / POLICY, SUPPLY CHAIN, or EXPANSION,
uses the first sentence of the publisher's own summary as the takeaway (blank when the
feed has none: no generic advice is invented), and writes feed/fnb-canada.json.
Only https article links are kept; dates are normalised to ISO-8601 UTC.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import html
import json
from pathlib import Path
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

try:
    import feedparser  # type: ignore
except ImportError:
    feedparser = None


GOOGLE_NEWS_QUERY = urllib.parse.quote(
    'Canada ("food and beverage" OR grocery OR CPG OR restaurant) '
    '("market share" OR "supply chain" OR tax OR tariff OR regulation OR expansion)'
)

RSS_SOURCES: list[tuple[str, str]] = [
    ("Food in Canada", "https://www.foodincanada.com/feed/"),
    ("Canadian Grocer", "https://canadiangrocer.com/rss.xml"),
    ("Retail Insider", "https://retail-insider.com/feed/"),
    ("RestoBiz Canada", "https://www.restobiz.ca/feed/"),
    ("Foodservice & Hospitality", "https://www.foodserviceandhospitality.com/feed/"),
    ("Bakery & Snacks", "https://www.bakeryandsnacks.com/arc/outboundfeeds/rss/"),
    ("BeverageDaily", "https://www.beveragedaily.com/arc/outboundfeeds/rss/"),
    ("DairyReporter", "https://www.dairyreporter.com/arc/outboundfeeds/rss/"),
    ("FoodNavigator-USA / NA", "https://www.foodnavigator-usa.com/arc/outboundfeeds/rss/"),
    ("Statistics Canada (The Daily)", "https://www150.statcan.gc.ca/n1/rss/dai-quo/0-eng.xml"),
    ("CFIA Food Recalls & Notices", "https://recalls-rappels.canada.ca/en/feed/food"),
    ("Agriculture & Agri-Food Canada", "https://news.google.com/rss/search?q=site:canada.ca+%22agriculture+and+agri-food%22+OR+%22food+industry%22&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Globe & Mail F&B Business", "https://news.google.com/rss/search?q=site:theglobeandmail.com+Canada+food+beverage+OR+grocery+OR+restaurant&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Financial Post Retail & F&B", "https://news.google.com/rss/search?q=site:financialpost.com+Canada+grocery+OR+food+OR+beverage&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Toronto Star Business F&B", "https://news.google.com/rss/search?q=site:thestar.com+Toronto+restaurant+OR+grocery+OR+food+industry&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Vancouver Sun / BIV F&B", "https://news.google.com/rss/search?q=Vancouver+%22food+and+beverage%22+OR+restaurant+OR+grocery+industry&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Restaurants Canada Insights", "https://news.google.com/rss/search?q=%22Restaurants+Canada%22+report+OR+statistics+OR+outlook&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Dalhousie Agri-Food Lab", "https://news.google.com/rss/search?q=%22Dalhousie%22+%22Food+Price+Report%22+OR+grocery+Canada&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Canada F&B Opinion & Analysis", "https://news.google.com/rss/search?q=Canada+food+beverage+opinion+OR+commentary+OR+analysis&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Canada CPG & Supply Chain", "https://news.google.com/rss/search?q=Canada+CPG+cold+chain+OR+packaging+OR+EPR+food&hl=en-CA&gl=CA&ceid=CA:en"),
    ("Western Producer / Agri-Food", "https://www.producer.com/feed/"),
    (
        "Google News CA",
        f"https://news.google.com/rss/search?q={GOOGLE_NEWS_QUERY}&hl=en-CA&gl=CA&ceid=CA:en",
    ),
]

TAG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "TAX / POLICY": (
        "tax",
        "tariff",
        "policy",
        "cfia",
        "health canada",
        "regulation",
        "regulatory",
        "labeling",
        "labelling",
        "plastic",
        "epr",
        "competition bureau",
        "grocery code",
        "excise",
        "duty",
        "rebate",
        "subsidy",
        "ban",
    ),
    "SUPPLY CHAIN": (
        "supply chain",
        "logistics",
        "freight",
        "port",
        "rail",
        "cold chain",
        "warehouse",
        "3pl",
        "recall",
        "shortage",
        "packaging",
        "ingredient",
        "commodity",
        "harvest",
        "processing",
        "distribution",
        "strike",
    ),
    "EXPANSION": (
        "expansion",
        "expand",
        "opens",
        "opening",
        "flagship",
        "new store",
        "new location",
        "footprint",
        "launch",
        "rollout",
        "entering canada",
        "acquires",
        "acquisition",
        "plant",
        "facility",
        "franchise",
    ),
    "MARKET SHARE": (
        "market share",
        "private label",
        "same-store",
        "earnings",
        "revenue",
        "basket",
        "consumer",
        "shopper",
        "loblaw",
        "sobeys",
        "metro",
        "costco",
        "walmart",
        "dollarama",
        "inflation",
        "pricing",
        "sales",
    ),
}

USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 16; Pixel 10) CommandOS-FeedAggregator/1.0"
)


def strip_html(raw: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", raw or "")
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def classify_tag(headline: str, summary: str) -> str:
    haystack = f"{headline} {summary}".lower()
    scores: dict[str, int] = {tag: 0 for tag in TAG_KEYWORDS}
    for tag, keywords in TAG_KEYWORDS.items():
        for kw in keywords:
            if kw in haystack:
                scores[tag] += 2 if kw in headline.lower() else 1

    best_tag = max(scores, key=lambda k: scores[k])
    return best_tag if scores[best_tag] > 0 else "MARKET SHARE"


def build_takeaway(tag: str, headline: str, summary: str) -> str:
    clean_summary = strip_html(summary)
    # Remove trailing source attributions common in Google News RSS summaries
    clean_summary = re.sub(r"\s+[-–—]\s+[A-Za-z0-9 .&']+$", "", clean_summary).strip()

    if clean_summary and clean_summary.lower() != headline.lower() and len(clean_summary) >= 40:
        first_sentence = re.split(r"(?<=[.!?])\s+", clean_summary)[0].strip()
        if 35 <= len(first_sentence) <= 210:
            if first_sentence[-1] not in ".!?":
                first_sentence += "."
            return first_sentence
        if len(first_sentence) > 210:
            truncated = first_sentence[:204].rsplit(" ", 1)[0].rstrip(",;:") + "."
            return truncated

    # No usable publisher summary: leave blank rather than present generic advice as analysis.
    return ""


def is_https_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url.strip())
    return parsed.scheme == "https" and bool(parsed.netloc) and "@" not in parsed.netloc


def to_iso_utc(raw: str) -> str:
    """RFC-822 (RSS) or ISO-8601 (Atom) -> 'YYYY-MM-DDTHH:MM:SSZ'; '' if unparseable."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_bytes(url: str, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_entries(source_name: str, url: str) -> list[dict[str, str]]:
    raw_bytes = fetch_bytes(url)
    items: list[dict[str, str]] = []

    if feedparser is not None:
        parsed = feedparser.parse(raw_bytes)
        for entry in parsed.entries[:12]:
            title = strip_html(getattr(entry, "title", ""))
            link = getattr(entry, "link", "").strip()
            summary = strip_html(
                getattr(entry, "summary", "") or getattr(entry, "description", "")
            )
            published = getattr(entry, "published", "") or getattr(entry, "updated", "")
            effective_source = source_name
            if source_name == "Google News CA" and " - " in title:
                parts = title.rsplit(" - ", 1)
                if len(parts[1]) <= 40:
                    title, effective_source = parts[0].strip(), parts[1].strip()
            if title and link:
                items.append(
                    {
                        "headline": title,
                        "url": link,
                        "summary": summary,
                        "source": effective_source,
                        "publishedAt": published,
                    }
                )
        return items

    # Stdlib XML fallback for RSS 2.0 & Atom
    root = ET.fromstring(raw_bytes)
    for item_el in root.findall(".//item")[:12]:
        title = strip_html(item_el.findtext("title") or "")
        link = (item_el.findtext("link") or "").strip()
        summary = strip_html(item_el.findtext("description") or "")
        pub_date = (item_el.findtext("pubDate") or "").strip()
        effective_source = source_name
        if source_name == "Google News CA" and " - " in title:
            parts = title.rsplit(" - ", 1)
            if len(parts[1]) <= 40:
                title, effective_source = parts[0].strip(), parts[1].strip()
        if title and link:
            items.append(
                {
                    "headline": title,
                    "url": link,
                    "summary": summary,
                    "source": effective_source,
                    "publishedAt": pub_date,
                }
            )
    return items


def normalize_key(headline: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", headline.lower())[:64]


def classify_content_type(headline: str, summary: str, source: str) -> str:
    text = f"{headline} {summary} {source}".lower()
    if any(k in text for k in ("statcan", "statistics", "survey", "%", "billion", "million", "cpi", "index")):
        return "STATISTICS"
    if any(k in text for k in ("opinion", "commentary", "editorial", "column", "why ", "should ")):
        return "OPINION"
    if any(k in text for k in ("report", "outlook", "whitepaper", "forecast", "study", "dalhousie")):
        return "REPORT"
    return "INSIGHT"


def aggregate_feeds(max_articles: int = 28) -> dict:
    seen: set[str] = set()
    articles: list[dict[str, str]] = []

    for source_name, url in RSS_SOURCES:
        try:
            entries = parse_entries(source_name, url)
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Failed fetching {source_name} ({url}): {exc}", file=sys.stderr)
            continue

        for entry in entries:
            if not is_https_url(entry["url"]):
                continue
            dedup_key = normalize_key(entry["headline"])
            if not dedup_key or dedup_key in seen:
                continue
            seen.add(dedup_key)

            tag = classify_tag(entry["headline"], entry["summary"])
            content_type = classify_content_type(entry["headline"], entry["summary"], entry["source"])
            takeaway = build_takeaway(tag, entry["headline"], entry["summary"])
            articles.append(
                {
                    "tag": tag,
                    "contentType": content_type,
                    "headline": entry["headline"],
                    "source": entry["source"],
                    "takeaway": takeaway,
                    "deepSummary": entry["summary"][:500] if entry["summary"] else takeaway,
                    "url": entry["url"],
                    "publishedAt": to_iso_utc(entry["publishedAt"]),
                }
            )
            if len(articles) >= max_articles:
                break
        if len(articles) >= max_articles:
            break

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "updatedAt": now_iso,
        "dataSourceStatus": "LIVE_RSS",
        "sourceCount": len(RSS_SOURCES),
        "articles": articles,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate Canadian F&B RSS feeds.")
    parser.add_argument(
        "--output",
        default="feed/fnb-canada.json",
        help="Destination JSON path (default: feed/fnb-canada.json)",
    )
    parser.add_argument(
        "--max-articles",
        type=int,
        default=28,
        help="Maximum articles to emit",
    )
    args = parser.parse_args()

    out_path = Path(args.output)
    existing: dict = {}
    if out_path.exists():
        try:
            existing = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    payload = aggregate_feeds(max_articles=args.max_articles)
    # Only hand-maintained, sourced reference links are carried over between runs.
    for preserve_key in ("governmentReports",):
        if preserve_key in existing:
            payload[preserve_key] = existing[preserve_key]

    if not payload["articles"]:
        if out_path.exists():
            print(
                f"[warn] No live RSS items fetched; preserving existing {out_path}",
                file=sys.stderr,
            )
            return 0
        print("[error] No RSS items fetched and no existing seed present.", file=sys.stderr)
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[ok] Wrote {len(payload['articles'])} articles to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
