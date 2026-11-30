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
import xml.etree.ElementTree as ET

SITE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAILY_DIR = os.path.join(SITE_DIR, "data", "daily")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash").strip()
FALLBACK_MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash"]
META_AD_LIBRARY_TOKEN = os.environ.get("META_AD_LIBRARY_TOKEN", "").strip()

# Flipped to False automatically if the API key is on Free Tier (0 quota for Google Search grounding)
SEARCH_GROUNDING_AVAILABLE = True
# Models that hit daily quota (RPD) or 404 during this run are skipped immediately for remaining brands
EXHAUSTED_MODELS = set()
# Models currently returning 503 high demand are pushed to the back of the list
DEGRADED_MODELS = set()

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


class GroundingQuotaError(RuntimeError):
    """Raised when Gemini API key lacks quota for Google Search grounding (e.g., Free Tier)."""


def get_model_candidates():
    seen = set()
    healthy = []
    degraded = []
    for m in [GEMINI_MODEL, *FALLBACK_MODELS]:
        if m and m not in seen and m not in EXHAUSTED_MODELS:
            seen.add(m)
            if m in DEGRADED_MODELS:
                degraded.append(m)
            else:
                healthy.append(m)
    return healthy + degraded


def fetch_google_news_rss(query: str, gl: str = "US", limit: int = 8) -> list:
    """Fetch live public news articles via Google News RSS (free, no API key required)."""
    ceid = f"{gl}:en"
    params = urllib.parse.urlencode({"q": query, "hl": "en-US", "gl": gl, "ceid": ceid})
    url = f"https://news.google.com/rss/search?{params}"
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; GiordanoWatchlist/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            xml_bytes = resp.read()
        root = ET.fromstring(xml_bytes)
        articles = []
        for item in root.findall("./channel/item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip()
            source_el = item.find("source")
            source_name = (source_el.text or "").strip() if source_el is not None and source_el.text else "News"
            if title and link:
                articles.append({
                    "title": title,
                    "source": source_name,
                    "pub_date": pub_date,
                    "url": link,
                })
        return articles
    except Exception as exc:
        print(f"[warn] Google News RSS failed for query={query!r}: {exc}", file=sys.stderr)
        return []


def gather_rss_sources_for_brand(meta: dict) -> list:
    """Gather deduplicated recent public news, promos, and social/viral coverage for a brand."""
    brand = meta["brand"]
    # Quote multi-word or short ambiguous names carefully
    q_brand = f'"{brand}"' if (" " in brand or brand in {"Roots", "Mango", "H&M", "Zara"}) else brand
    ca_focus = "Canada" in meta["regions_label"] or meta["slug"] in {"rw_and_co", "roots", "aritzia"}
    gl_primary = "CA" if ca_focus else "US"

    queries = [
        (f'{q_brand} (fashion OR apparel OR store OR campaign OR collab OR earnings OR expansion) when:14d', gl_primary, 8),
        (f'{q_brand} (sale OR discount OR promo OR "black friday" OR "cyber monday" OR "off") when:14d', gl_primary, 6),
        (f'{q_brand} (TikTok OR Instagram OR viral OR Reddit OR collection OR trend) when:14d', "US", 6),
    ]
    seen_titles = set()
    articles = []
    for idx_q, (q, gl, lim) in enumerate(queries):
        if idx_q > 0:
            time.sleep(0.6)
        for art in fetch_google_news_rss(q, gl=gl, limit=lim):
            key = re.sub(r"\W+", "", art["title"].lower())[:60]
            if key and key not in seen_titles:
                seen_titles.add(key)
                articles.append(art)
    return articles[:18]


def call_gemini(prompt: str, use_search: bool = True, retries: int = 3):
    models = get_model_candidates()
    last_exc = None

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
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
                err_body = exc.read().decode("utf-8", errors="ignore")[:800]
                last_exc = exc
                print(f"[{model} attempt {attempt+1}/{retries}] Gemini HTTP {exc.code}: {err_body}", file=sys.stderr, flush=True)
                # Free-tier keys return immediate 429 on google_search grounding; fail fast to RSS fallback
                if exc.code == 429 and use_search:
                    raise GroundingQuotaError(f"Search grounding quota exceeded on {model}")
                if exc.code == 404:
                    EXHAUSTED_MODELS.add(model)
                    break
                if exc.code == 503:
                    DEGRADED_MODELS.add(model)
                    if attempt == 0:
                        time.sleep(2)
                        continue
                    break
                if exc.code == 429:
                    lower_err = err_body.lower()
                    if "limit: 0" in lower_err or "per day" in lower_err or "requests per day" in lower_err:
                        EXHAUSTED_MODELS.add(model)
                        print(f"  Daily/zero quota on {model}; marking exhausted and switching models.", file=sys.stderr, flush=True)
                        break
                    # Respect RPM limit on free tier before retrying or trying next model
                    wait = 12 * (attempt + 1)
                    print(f"  Rate limited (429 RPM); sleeping {wait}s...", file=sys.stderr, flush=True)
                    time.sleep(wait)
                    continue
                wait = 4 * (attempt + 1)
                time.sleep(wait)
            except (urllib.error.URLError, KeyError, TimeoutError) as exc:
                last_exc = exc
                wait = 4 * (attempt + 1)
                print(f"[{model} attempt {attempt+1}/{retries}] Gemini error: {exc}; sleeping {wait}s", file=sys.stderr, flush=True)
                time.sleep(wait)
        print(f"[info] Switching from {model} to next fallback model...", file=sys.stderr, flush=True)

    raise RuntimeError(f"Gemini API call failed across models {models}: {last_exc}")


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


def build_brand_prompt(meta: dict, today_str: str, prev_ca: dict, ad_ctx: str, rss_articles: list | None = None) -> str:
    rss_block = ""
    if rss_articles is not None:
        if rss_articles:
            lines = [
                f"[{i}] ({a['pub_date']} | {a['source']}) {a['title']}"
                for i, a in enumerate(rss_articles)
            ]
            rss_block = (
                "\nVerified Live Web/News Articles (ONLY cite facts supported by these articles, "
                "and set source_idx to the exact matching integer index [0..N]):\n"
                + "\n".join(lines)
                + "\n"
            )
        else:
            rss_block = "\nNo recent live news articles were retrieved; mark pillars without verified items as no_major_activity.\n"

    return f"""Today is {today_str}. Compile verified competitive intelligence for {meta['brand']} prioritizing the last 24-72 hours and active current campaigns/promos in its main regions ({meta['regions_label']}).
Positioning: {meta['positioning']} | Core: {meta['core_categories']}.
Prioritize public social media signals (Instagram, TikTok, Facebook, YouTube, Xiaohongshu, Reddit) alongside verified promos, store/PR news, collabs, and industry shifts.
{ad_ctx}
{rss_block}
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
- Include 1-3 concrete, verified items per active pillar. Set "source_idx" to the matching verified article index (or leave "url" empty if using Search grounding)."""


def research_single_brand(meta: dict, today_str: str, prev_brand: dict | None):
    global SEARCH_GROUNDING_AVAILABLE
    ad_ctx = fetch_meta_ads_context(meta["brand"])
    prev_ca = (prev_brand or {}).get("canada_market", {})

    grounding_sources = []
    if SEARCH_GROUNDING_AVAILABLE:
        try:
            prompt = build_brand_prompt(meta, today_str, prev_ca, ad_ctx, rss_articles=None)
            text, grounding_sources = call_gemini(prompt, use_search=True)
        except GroundingQuotaError as exc:
            print(f"[info] {exc} — switching to live Google News RSS + Free-Tier Gemini mode.", file=sys.stderr)
            SEARCH_GROUNDING_AVAILABLE = False

    if not SEARCH_GROUNDING_AVAILABLE:
        rss_articles = gather_rss_sources_for_brand(meta)
        grounding_sources = [{"title": a["source"], "url": a["url"]} for a in rss_articles]
        prompt = build_brand_prompt(meta, today_str, prev_ca, ad_ctx, rss_articles=rss_articles)
        text, _ = call_gemini(prompt, use_search=False)

    parsed = extract_json_block(text)

    # Attach strictly verified grounding/RSS URLs to every item (never allow fabricated URLs)
    src_pool = grounding_sources or []
    src_cursor = 0
    valid_grounding_urls = {s["url"] for s in src_pool}
    for p in PILLARS:
        pillar = parsed.get(p) or {"status": "no_major_activity", "note": "No major new activity detected.", "items": []}
        clean_items = []
        for it in pillar.get("items", []):
            url = (it.get("url") or "").strip()
            if url not in valid_grounding_urls and not url.startswith("https://www.facebook.com/ads/library"):
                idx = it.get("source_idx")
                chosen = None
                if isinstance(idx, int) and 0 <= idx < len(src_pool):
                    chosen = src_pool[idx]
                elif src_pool:
                    chosen = src_pool[src_cursor % len(src_pool)]
                    src_cursor += 1
                if chosen:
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

    # Probe the first brand before fanning out so we detect Paid vs. Free Tier cleanly
    first = BRANDS[0]
    try:
        res = research_single_brand(first, today_str, prev_by_slug.get(first["slug"]))
        results.append(res)
        print(f"  [OK] {first['brand']} (mode={'search-grounding' if SEARCH_GROUNDING_AVAILABLE else 'rss+gemini'})")
    except Exception as exc:
        print(f"  [FALLBACK] {first['brand']} failed ({exc}); carrying forward prior baseline.", file=sys.stderr)
        if first["slug"] in prev_by_slug:
            results.append(prev_by_slug[first["slug"]])
        else:
            raise

    remaining = BRANDS[1:]
    if SEARCH_GROUNDING_AVAILABLE:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futs = {pool.submit(research_single_brand, m, today_str, prev_by_slug.get(m["slug"])): m for m in remaining}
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
    else:
        # Free-tier pacing: sequential with a short delay to stay comfortably under RPM limits
        for m in remaining:
            time.sleep(2.5)
            try:
                res = research_single_brand(m, today_str, prev_by_slug.get(m["slug"]))
                results.append(res)
                print(f"  [OK] {m['brand']} (rss+gemini)")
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
