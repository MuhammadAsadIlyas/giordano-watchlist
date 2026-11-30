#!/usr/bin/env python3
"""
Cloud Month-End Executive Highlight Summary Generator.
Reads all archived data/daily/YYYY-MM-*.json files for the target month
and writes a top-level executive summary to data/monthly/YYYY-MM.json.
"""

import datetime
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

SITE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAILY_DIR = os.path.join(SITE_DIR, "data", "daily")
MONTHLY_DIR = os.path.join(SITE_DIR, "data", "monthly")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash").strip()
FALLBACK_MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash"]


def resolve_target_month() -> str:
    override = os.environ.get("TARGET_MONTH", "").strip()
    if override:
        return override
    today = datetime.date.today()
    # Default: previous completed calendar month (when running on the 1st of the new month)
    first_of_this = today.replace(day=1)
    last_of_prev = first_of_this - datetime.timedelta(days=1)
    return last_of_prev.strftime("%Y-%m")


def call_gemini_json(prompt: str) -> dict:
    models = []
    for m in [GEMINI_MODEL, *FALLBACK_MODELS]:
        if m and m not in models:
            models.append(m)
    last_exc = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }
        body = json.dumps(payload).encode("utf-8")
        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip()
                m_obj = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
                if m_obj:
                    text = m_obj.group(1)
                return json.loads(text)
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="ignore")[:800]
                last_exc = exc
                print(f"[{model} attempt {attempt+1}/3] Gemini HTTP {exc.code}: {err_body}", file=sys.stderr)
                if exc.code in (404, 503):
                    if attempt == 0 and exc.code == 503:
                        time.sleep(3)
                        continue
                    break
                time.sleep(10 * (attempt + 1))
            except Exception as exc:
                last_exc = exc
                print(f"[{model} attempt {attempt+1}/3] Gemini error: {exc}", file=sys.stderr)
                time.sleep(4 * (attempt + 1))
    raise RuntimeError(f"Gemini monthly synthesis failed across {models}: {last_exc}")


def main():
    if not GEMINI_API_KEY:
        print("ERROR: GEMINI_API_KEY secret is not set.", file=sys.stderr)
        sys.exit(1)

    month_id = resolve_target_month()
    files = sorted(glob.glob(os.path.join(DAILY_DIR, f"{month_id}-*.json")))
    if not files:
        print(f"No daily snapshots found for {month_id}; skipping.")
        sys.exit(0)

    snapshots = [json.load(open(f, encoding="utf-8")) for f in files]
    dates = [s["date"] for s in snapshots]
    label = datetime.datetime.strptime(month_id, "%Y-%m").strftime("%B %Y")

    # Compute exact monthly averages across archived days
    all_brands = [b for s in snapshots for b in s.get("brands", [])]
    n = max(len(all_brands), 1)
    avg_promo = round(sum(b["promotional_intensity"] for b in all_brands) / n, 2)
    avg_social = round(sum(b["social_activity_level"] for b in all_brands) / n, 2)
    avg_sent = round(sum(b["sentiment_score"] for b in all_brands) / n, 2)

    digest_lines = []
    for s in snapshots:
        digest_lines.append(f"## {s['date']} — {s.get('headline', '')}")
        for b in s.get("brands", []):
            mo = b.get("marketing_outlook", {})
            digest_lines.append(
                f"- {b['brand']} (P:{b['promotional_intensity']} S:{b['social_activity_level']} C:{b['sentiment_score']} | {b.get('promo_short','')}): "
                f"{b.get('headline_signal','')} | Trend: {mo.get('trend_trajectory','')} | Audience: {mo.get('audience_shift','')}"
            )

    prompt = f"""Compile the FULL MONTH-END EXECUTIVE HIGHLIGHT SUMMARY for {label} ({len(snapshots)} archived briefings from {dates[0]} to {dates[-1]}).
Audience: Giordano executive leadership (mid-luxury & premium casualwear).
Focus STRICTLY on top high-level views only: where trends headed, where audiences shifted, biggest competitive movers, and 3-5 strategic priorities for Giordano. Do NOT include granular daily noise.

Monthly Averages Already Computed:
- Avg Promo Intensity: {avg_promo} / 5
- Avg Social Velocity: {avg_social} / 5
- Avg Community Sentiment: {avg_sent} / 5

Daily Archive Digest:
{chr(10).join(digest_lines[:220])}

Return STRICT JSON ONLY matching this exact schema:
{{
  "executive_headline": "1-2 sentence macro executive takeaway for the month",
  "leading_growth_region": "short label (e.g. Asia-Pacific)",
  "leading_growth_sub": "short metric proof from the month",
  "top_themes": [
    {{"category": "Pricing & Margin | Product & Sentiment | Regional Expansion | Marketing & Audience | Operations & Tech", "title": "Short title", "summary": "2-sentence high-level executive synthesis"}}
  ],
  "brand_movers": {{
    "highest_momentum": [{{"brand": "...", "reason": "1-sentence executive summary"}}],
    "heaviest_discounting": [{{"brand": "...", "reason": "1-sentence executive summary"}}],
    "watch_risks": [{{"brand": "...", "reason": "1-sentence executive summary"}}]
  }},
  "giordano_executive_priorities": [
    "3 to 5 crisp, high-level executive action directives for next month"
  ]
}}"""

    synth = call_gemini_json(prompt)

    monthly_payload = {
        "month": month_id,
        "label": label,
        "status": "final",
        "status_note": f"Finalized month-end executive rollup compiled automatically from {len(snapshots)} archived daily briefings.",
        "days_covered": len(snapshots),
        "date_range": f"{dates[0]} to {dates[-1]}",
        "executive_headline": synth.get("executive_headline", ""),
        "kpis": [
            {"label": "Avg. Promo Intensity", "value": f"{avg_promo} / 5", "sub": f"Across {len(snapshots)} daily snapshots"},
            {"label": "Avg. Social Velocity", "value": f"{avg_social} / 5", "sub": "Campaign & creator tempo"},
            {"label": "Avg. Community Sentiment", "value": f"{avg_sent} / 5", "sub": "Shopper & forum pulse"},
            {"label": "Leading Growth Vector", "value": synth.get("leading_growth_region", "Asia-Pacific"), "sub": synth.get("leading_growth_sub", "Tracked across NA, EU & APAC")},
        ],
        "top_themes": synth.get("top_themes", [])[:5],
        "brand_movers": synth.get("brand_movers", {}),
        "giordano_executive_priorities": synth.get("giordano_executive_priorities", [])[:5],
    }

    os.makedirs(MONTHLY_DIR, exist_ok=True)
    out_path = os.path.join(MONTHLY_DIR, f"{month_id}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(monthly_payload, f, indent=2, ensure_ascii=False)
    print(f"Wrote final month-end summary: {out_path}")


if __name__ == "__main__":
    main()
