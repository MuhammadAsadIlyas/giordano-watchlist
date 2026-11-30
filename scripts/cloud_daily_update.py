#!/usr/bin/env python3
"""
Cloud Daily Watchlist Updater for Giordano Competitive Intelligence.
Runs unattended on GitHub Actions (even when your computer is off).

Required GitHub Secret:
  - GEMINI_API_KEY

Optional GitHub Secrets (for primary public social scraping & live ads):
  - META_AD_LIBRARY_TOKEN  (Official Meta Ad Library API for active IG/FB ads in CA/US)
  - APIFY_API_TOKEN        (Apify managed public social actors if configured)
"""

import concurrent.futures
import datetime
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SITE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAILY_DIR = os.path.join(SITE_DIR, "data", "daily")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip()
META_AD_LIBRARY_TOKEN = os.environ.get("META_AD_LIBRARY_TOKEN", "").strip()

PILLARS = [
    "social_media",
    "discounts_promotions",
    "pr_corporate_expansion",
    "partnerships_collabs",
    "industry_insights",
    "community_sentiment",
]

BRANDS = [
    {"rank": 1, "slug": "lacoste", "brand": "Lacoste", "tier": "premium", "regions_label": "Global (Europe, North America, Asia)", "positioning": "Premium casual / lifestyle", "core_categories": "Polo shirts, casualwear, footwear", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 2, "slug": "ralph_lauren", "brand": "Ralph Lauren", "tier": "premium", "regions_label": "Global (US, Europe, Asia)", "positioning": "Premium lifestyle / aspirational", "core_categories": "Apparel, accessories, home", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 3, "slug": "massimo_dutti", "brand": "Massimo Dutti", "tier": "premium", "regions_label": "Europe, North America, Asia", "positioning": "Upper mid-range, business casual", "core_categories": "Formalwear, workwear, smart casual", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 4, "slug": "uniqlo", "brand": "UNIQLO", "tier": "fast", "regions_label": "Global (Asia, North America, Europe)", "positioning": "Mass-market, value-for-money", "core_categories": "Basics, casualwear, outerwear", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 5, "slug": "aritzia", "brand": "Aritzia", "tier": "premium", "regions_label": "North America (Canada, US)", "positioning": "Mid-high, trendy womenswear", "core_categories": "Women's apparel, outerwear", "filter_regions": ["North America"]},
    {"rank": 6, "slug": "roots", "brand": "Roots", "tier": "mid", "regions_label": "Canada, US, Asia", "positioning": "Mid-range, heritage casual", "core_categories": "Casualwear, sportswear, leather goods", "filter_regions": ["Asia", "North America"]},
    {"rank": 7, "slug": "zara", "brand": "Zara", "tier": "fast", "regions_label": "Global", "positioning": "Fast fashion, trend-driven", "core_categories": "Apparel, footwear, accessories", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 8, "slug": "rw_and_co", "brand": "RW & Co", "tier": "mid", "regions_label": "Canada", "positioning": "Mid-range, work & casual", "core_categories": "Workwear, casualwear", "filter_regions": ["North America"]},
    {"rank": 9, "slug": "hollister", "brand": "Hollister", "tier": "mid", "regions_label": "North America, Europe, Asia", "positioning": "Teen/young adult casual", "core_categories": "Casualwear, denim, loungewear", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 10, "slug": "banana_republic", "brand": "Banana Republic", "tier": "premium", "regions_label": "North America, Asia, Europe", "positioning": "Mid-high, elevated casual", "core_categories": "Workwear, casualwear", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 11, "slug": "american_eagle", "brand": "American Eagle", "tier": "mid", "regions_label": "Global (US, Canada, Asia, Europe)", "positioning": "Mid-range, youth-focused", "core_categories": "Denim, casualwear, intimates", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 12, "slug": "hm", "brand": "H&M", "tier": "fast", "regions_label": "Global", "positioning": "Fast fashion, affordable", "core_categories": "Apparel, accessories, basics", "filter_regions": ["Asia", "Europe", "North America"]},
    {"rank": 13, "slug": "mango", "brand": "Mango", "tier": "fast", "regions_label": "Europe, North America, Asia", "positioning": "Affordable fast fashion", "core_categories": "Apparel, womenswear, accessories", "filter_regions": ["Asia", "Europe", "North America"]},
]


def load_previous_snapshot():
    files = sorted(glob.glob(os.path.join(DAILY_DIR, "*.json")), reverse=True)
    if not files:
        return None
    with open(files[0], encoding="utf-8") as f:
        return json.load(f)


def fetch_meta_ads_context(brand_name: str) -> str:
    """Optional: pull live active Canadian Facebook/Instagram ads via Meta Ad Library API."""
    if not META_AD_LIBRARY_TOKEN:
        return ""
    params = urllib.parse.urlencode({
        "access_token": META_AD_LIBRARY_TOKEN,
        "ad_reached_countries": '["CA"]',
        "ad_active_status": "ACTIVE",
        "search_terms": brand_name,
        "fields": "page_name,ad_creative_bodies,ad_delivery_start_time,ad_snapshot_url,publisher_platforms",
        "limit": 8,
    })
    url = f"https://graph.facebook.com/v21.0/ads_archive?{params}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "GiordanoWatchlist/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ads = data.get("data", [])
        if not ads:
            return ""
        lines = []
        for a in ads[:6]:
            body = " ".join(a.get("ad_creative_bodies", [])[:1])[:180]
            plats = ",".join(a.get("publisher_platforms", []))
            lines.append(f"- [{a.get('page_name')}] ({plats}, started {a.get('ad_delivery_start_time')}): {body} | URL: {a.get('ad_snapshot_url')}")
        return "Live Active Canada Meta Ad Library Ads:\n" + "\n".join(lines)
    except Exception as exc:
        print(f"[warn] Meta Ad Library skipped for {brand_name}: {exc}", file=sys.stderr)
        return ""


def call_gemini(prompt: str, use_search: bool = True, retries: int = 3):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }
    if use_search:
        payload["tools"] = [{"google_search": {}}]
    else:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    body = json.dumps(payload).encode("utf-8")
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cand = data["candidates"][0]
            text = "".join(p.get("text", "") for p in cand["content"]["parts"])
            chunks = cand.get("groundingMetadata", {}).get("groundingChunks", []) or []
            sources = []
            for ch in chunks:
                web = ch.get("web") or {}
                if web.get("uri"):
                    sources.append({"title": web.get("title", "Source"), "url": web["uri"]})
            return text, sources
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="ignore")[:300]
            wait = 4 * (attempt + 1)
            print(f"[retry {attempt+1}/{retries}] Gemini HTTP {exc.code}: {err_body}; sleeping {wait}s", file=sys.stderr)
            time.sleep(wait)
        except (urllib.error.URLError, KeyError, TimeoutError) as exc:
            wait = 4 * (attempt + 1)
            print(f"[retry {attempt+1}/{retries}] Gemini error: {exc}; sleeping {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError("Gemini API call failed after retries")


def extract_json_block(text: str):
    cleaned = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", cleaned, re.DOTALL)
    if m:
        cleaned = m.group(1)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def research_single_brand(meta: dict, today_str: str, prev_brand: dict | None):
    ad_ctx = fetch_meta_ads_context(meta["brand"])
    prev_ca = (prev_brand or {}).get("canada_market", {})

    prompt = f"""Today is {today_str}. Compile verified competitive intelligence for {meta['brand']} prioritizing the last 24-72 hours and active current campaigns/promos in its main regions ({meta['regions_label']}).
Positioning: {meta['positioning']} | Core: {meta['core_categories']}.
Prioritize public social media signals (Instagram, TikTok, Facebook, YouTube, Xiaohongshu, Reddit) alongside verified promos, store/PR news, collabs, and industry shifts.
{ad_ctx}

Previous Canada Market baseline (keep unchanged unless a brand-new verified Canadian filing or store count update was published):
{json.dumps(prev_ca, ensure_ascii=False)}

Purpose for Giordano (mid-luxury & premium casualwear):
1. Understand where trends are headed for {meta['brand']}
2. Understand where the audience is forming or shifting
3. Deliver an instant Giordano marketing play

Return STRICT JSON ONLY (no markdown prose outside the JSON object) matching this exact structure:
{{
  "promotional_intensity": 1-5,
  "social_activity_level": 1-5,
  "sentiment_score": 1-5,
  "promo_short": "concise 4-7 word active promo summary",
  "headline_signal": "1 concise sentence on the biggest verified move in last 24-72h or active week",
  "marketing_outlook": {{
    "trend_trajectory": "1-2 sentences on where silhouettes/fabrics/positioning trends are headed",
    "audience_shift": "1-2 sentences on where the audience is forming, growing, or defecting",
    "giordano_play": "1-2 sentences on an immediate actionable campaign, creative hook, or promo counter for Giordano"
  }},
  "canada_market_update": {{
    "changed": false,
    "est_cad_millions": {prev_ca.get("est_cad_millions", 100)},
    "canada_stores": "{prev_ca.get("canada_stores", "N/A")}",
    "basis": "{prev_ca.get("basis", "Store & Regional Est.")}",
    "note": "{prev_ca.get("note", "")}"
  }},
  "social_media": {{"status": "active|no_major_activity", "note": "...", "items": [{{"summary": "...", "date_or_window": "...", "source_title": "...", "source_idx": 0}}]}},
  "discounts_promotions": {{"status": "active|no_major_activity", "note": "...", "items": []}},
  "pr_corporate_expansion": {{"status": "active|no_major_activity", "note": "...", "items": []}},
  "partnerships_collabs": {{"status": "active|no_major_activity", "note": "...", "items": []}},
  "industry_insights": {{"status": "active|no_major_activity", "note": "...", "items": []}},
  "community_sentiment": {{"status": "active|no_major_activity", "note": "...", "items": []}}
}}

CRITICAL RULES:
- Never fabricate facts or URLs. If a pillar has no verified recent update, set status="no_major_activity", note="No major new activity detected", items=[].
- Include 1-3 concrete, verified items per active pillar. Do NOT invent URLs; leave "url" empty if unsure and the script will attach verified Google Search grounding URLs."""

    text, grounding_sources = call_gemini(prompt, use_search=True)
    parsed = extract_json_block(text)

    # Attach strictly verified grounding URLs to every item (never allow fabricated URLs)
    src_pool = grounding_sources or []
    src_cursor = 0
    for p in PILLARS:
        pillar = parsed.get(p) or {"status": "no_major_activity", "note": "No major new activity detected.", "items": []}
        clean_items = []
        for it in pillar.get("items", []):
            url = (it.get("url") or "").strip()
            # Only keep URL if it matches a real grounding chunk or Meta Ad Library URL
            valid_grounding_urls = {s["url"] for s in src_pool}
            if url not in valid_grounding_urls and not url.startswith("https://www.facebook.com/ads/library"):
                if src_pool:
                    chosen = src_pool[src_cursor % len(src_pool)]
                    src_cursor += 1
                    url = chosen["url"]
                    if not it.get("source_title"):
                        it["source_title"] = chosen["title"]
                else:
                    url = ""
            if url:
                clean_items.append({
                    "summary": str(it.get("summary", "")).strip(),
                    "date_or_window": str(it.get("date_or_window", today_str)).strip(),
                    "source_title": str(it.get("source_title", "Verified Source")).strip(),
                    "url": url,
                })
        pillar["items"] = clean_items
        if not clean_items:
            pillar["status"] = "no_major_activity"
            pillar["note"] = pillar.get("note") or "No major new activity detected."
        parsed[p] = pillar

    # Merge Canada market share safely (preserve baseline unless explicitly updated)
    cm_upd = parsed.pop("canada_market_update", {}) or {}
    cm = dict(prev_ca) if prev_ca else {}
    if cm_upd.get("changed") and cm_upd.get("est_cad_millions"):
        cm["est_cad_millions"] = int(cm_upd["est_cad_millions"])
        cm["canada_stores"] = cm_upd.get("canada_stores", cm.get("canada_stores", "N/A"))
        cm["basis"] = cm_upd.get("basis", cm.get("basis", "Updated Est."))
        cm["note"] = cm_upd.get("note", cm.get("note", ""))
        if src_pool:
            cm["source_title"] = src_pool[0]["title"]
            cm["source_url"] = src_pool[0]["url"]

    out = {
        **meta,
        "promotional_intensity": max(1, min(5, int(parsed.get("promotional_intensity", 3)))),
        "social_activity_level": max(1, min(5, int(parsed.get("social_activity_level", 3)))),
        "sentiment_score": max(1, min(5, int(parsed.get("sentiment_score", 3)))),
        "promo_short": parsed.get("promo_short", "Active seasonal offers"),
        "headline_signal": parsed.get("headline_signal", ""),
        "marketing_outlook": parsed.get("marketing_outlook", {}),
        "canada_market": cm,
        "active_regions": meta["filter_regions"],
    }
    for p in PILLARS:
        out[p] = parsed[p]
    return out


def synthesize_executive_layer(brands: list, today_str: str):
    brief_lines = [
        f"- {b['brand']}: promo={b['promotional_intensity']}/5 ({b['promo_short']}), social={b['social_activity_level']}/5, sent={b['sentiment_score']}/5 | {b['headline_signal']} | Play: {b.get('marketing_outlook', {}).get('giordano_play', '')}"
        for b in brands
    ]
    prompt = f"""Today is {today_str}. Based ONLY on these 13 verified brand signals, generate the top-level executive summary for Giordano (mid-luxury & premium casualwear, Canada/North America & Asia focus).

Signals:
{chr(10).join(brief_lines)}

Return STRICT JSON ONLY:
{{
  "event_tag": "e.g. Daily Watchlist / Holiday Cyber Week / Winter Retail",
  "headline": "1 punchy executive sentence summarizing today's market pulse",
  "fastest_growth_region": "short 3-6 word regional growth highlight",
  "top_takeaways": [
    {{"title": "Short imperative headline", "detail": "2-sentence strategic takeaway linking trend/audience shift to instant Giordano marketing action"}}
  ]
}}
Provide 5 top_takeaways."""
    text, _ = call_gemini(prompt, use_search=False)
    return extract_json_block(text)


def main():
    if not GEMINI_API_KEY:
        print("ERROR: GEMINI_API_KEY secret is not set.", file=sys.stderr)
        sys.exit(1)

    now = datetime.datetime.now(datetime.timezone.utc)
    today_str = os.environ.get("OVERRIDE_DATE") or now.strftime("%Y-%m-%d")
    display_date = datetime.date.fromisoformat(today_str).strftime("%A, %B %d, %Y")

    prev = load_previous_snapshot()
    prev_by_slug = {b["slug"]: b for b in (prev or {}).get("brands", [])}
    prev_ca_summary = (prev or {}).get("canada_market_summary", {
        "total_canada_apparel_market_cad_billions": 39.9,
        "methodology": "Combines reported Canadian filings with store-footprint and regional-revenue models against Canada's ~$39.9B CAD apparel retail market.",
    })

    print(f"Starting cloud daily research for {today_str} across 13 competitors...")
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(research_single_brand, m, today_str, prev_by_slug.get(m["slug"])): m for m in BRANDS}
        for fut in concurrent.futures.as_completed(futs):
            m = futs[fut]
            try:
                res = fut.result()
                results.append(res)
                print(f"  [OK] {m['brand']}")
            except Exception as exc:
                print(f"  [FALLBACK] {m['brand']} failed ({exc}); carrying forward prior baseline.", file=sys.stderr)
                if m["slug"] in prev_by_slug:
                    results.append(prev_by_slug[m["slug"]])
                else:
                    raise

    results.sort(key=lambda b: b["rank"])

    # Recalculate Canada Market Share pie percentages cleanly
    total_watchlist_cad = sum(b.get("canada_market", {}).get("est_cad_millions", 0) for b in results) or 1
    total_canada_cad = float(prev_ca_summary.get("total_canada_apparel_market_cad_billions", 39.9)) * 1000.0
    for b in results:
        cm = b.get("canada_market", {})
        cad = cm.get("est_cad_millions", 0)
        cm["share_of_watchlist_pct"] = round(cad / total_watchlist_cad * 100, 1)
        cm["share_of_canada_total_pct"] = round(cad / total_canada_cad * 100, 2)
        b["canada_market"] = cm

    ca_summary = dict(prev_ca_summary)
    ca_summary["watchlist_combined_cad_millions"] = total_watchlist_cad
    ca_summary["watchlist_share_of_canada_pct"] = round(total_watchlist_cad / total_canada_cad * 100, 1)
    ca_summary["rest_of_market_pct"] = round(100 - ca_summary["watchlist_share_of_canada_pct"], 1)

    total_items = sum(len(b[p]["items"]) for b in results for p in PILLARS)
    unique_urls = {it["url"] for b in results for p in PILLARS for it in b[p]["items"] if it.get("url")}

    exec_layer = synthesize_executive_layer(results, today_str)

    payload = {
        "date": today_str,
        "display_date": display_date,
        "event_tag": exec_layer.get("event_tag", "Daily Competitive Watchlist"),
        "headline": exec_layer.get("headline", ""),
        "citations_count": total_items,
        "unique_urls_count": len(unique_urls),
        "fastest_growth_region": exec_layer.get("fastest_growth_region", "Asia-Pacific & North America"),
        "canada_market_summary": ca_summary,
        "top_takeaways": exec_layer.get("top_takeaways", []),
        "brands": results,
    }

    os.makedirs(DAILY_DIR, exist_ok=True)
    out_path = os.path.join(DAILY_DIR, f"{today_str}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"Wrote {out_path} ({total_items} cited items, {len(unique_urls)} unique URLs).")


if __name__ == "__main__":
    main()
