#!/usr/bin/env python3
"""Fetch multi-timeframe Meta Ads telemetry, flagged issues, and ad phases into meta-pulse.json."""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

GRAPH_VERSION = os.environ.get("META_GRAPH_API_VERSION", "v27.0")
TIMEFRAME_PRESETS = [
    ("24H", "24 Hours", "today", False),
    ("48H", "48 Hours", "last_2d", True),
    ("1W", "1 Week", "last_7d", True),
    ("1M", "1 Month", "last_30d", True),
    ("6M", "6 Months", "last_180d", True),
    ("1Y", "1 Year", "last_year", True),
    ("ALL", "All Time", "maximum", True),
]


def graph_get(path: str, params: dict, token: str) -> dict:
    # Token travels in a header, never in the URL (URLs end up in proxy and error logs).
    encoded = urllib.parse.urlencode(params)
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{path}?{encoded}"
    req = urllib.request.Request(
        url, headers={"Accept": "application/json", "Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            if "error" in body or not isinstance(body.get("data"), list):
                raise RuntimeError(f"Unexpected Meta API response: {str(body)[:300]}")
            return body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Meta API HTTP {exc.code}: {body}") from exc


def extract_roas(row: dict) -> float:
    for key in ("purchase_roas", "website_purchase_roas"):
        items = row.get(key) or []
        if items and isinstance(items, list):
            # Prefer the de-duplicated omni_purchase value over pixel/app-specific ones.
            chosen = next((i for i in items if i.get("action_type") == "omni_purchase"), items[0])
            try:
                return round(float(chosen.get("value", 0)), 2)
            except (TypeError, ValueError):
                pass
    return 0.0


def extract_purchases(row: dict) -> float:
    for action in row.get("actions") or []:
        if action.get("action_type") in ("purchase", "omni_purchase", "offsite_conversion.fb_pixel_purchase"):
            try:
                return float(action.get("value", 0))
            except (TypeError, ValueError):
                pass
    return 0.0


def map_campaign(row: dict) -> dict:
    spend = round(float(row.get("spend") or 0), 2)
    roas = extract_roas(row)
    ctr = round(float(row.get("ctr") or 0), 2)
    cpc = round(float(row.get("cpc") or 0), 2)
    freq = round(float(row.get("frequency") or 0), 2)
    status = "FATIGUE" if freq > 3.0 else ("SCALING" if roas >= 2.5 else "WATCH")
    return {
        "name": row.get("campaign_name") or "Unnamed Campaign",
        "spend": spend,
        "roas": roas,
        "ctr": ctr,
        "cpc": cpc,
        "frequency": freq,
        "status": status,
    }


def fetch_timeframe(account_id: str, token: str, tf_key: str, tf_label: str, preset: str, include_series: bool) -> dict:
    camp_resp = graph_get(
        f"act_{account_id}/insights",
        {
            "level": "campaign",
            "date_preset": preset,
            "limit": "50",
            "fields": "campaign_name,spend,ctr,cpc,frequency,purchase_roas,website_purchase_roas,actions,account_currency",
        },
        token,
    )
    rows = camp_resp.get("data") or []
    campaigns = sorted((map_campaign(r) for r in rows), key=lambda c: c["spend"], reverse=True)

    total_spend = round(sum(c["spend"] for c in campaigns), 2)
    total_rev = round(sum(c["spend"] * c["roas"] for c in campaigns), 2)
    blended_roas = round(total_rev / total_spend, 2) if total_spend > 0 else 0.0
    blended_ctr = round(sum(c["ctr"] * c["spend"] for c in campaigns) / total_spend, 2) if total_spend > 0 else 0.0
    avg_cpc = round(sum(c["cpc"] * c["spend"] for c in campaigns) / total_spend, 2) if total_spend > 0 else 0.0
    purchases = sum(extract_purchases(r) for r in rows)
    cac = round(total_spend / purchases, 2) if purchases > 0 else 0.0

    series = []
    if include_series:
        series_resp = graph_get(
            f"act_{account_id}/insights",
            {
                "level": "account",
                "date_preset": preset,
                "time_increment": "1",
                "limit": "31",
                "fields": "date_start,spend,ctr,purchase_roas,website_purchase_roas",
            },
            token,
        )
        for pt in series_resp.get("data") or []:
            pt_spend = round(float(pt.get("spend") or 0), 2)
            pt_roas = extract_roas(pt)
            series.append(
                {
                    "label": (pt.get("date_start") or "")[-5:],
                    "spend": pt_spend,
                    "revenue": round(pt_spend * pt_roas, 2),
                    "roas": pt_roas,
                    "ctr": round(float(pt.get("ctr") or 0), 2),
                }
            )
    else:
        for c in campaigns[:8]:
            series.append(
                {
                    "label": c["name"][:10],
                    "spend": c["spend"],
                    "revenue": round(c["spend"] * c["roas"], 2),
                    "roas": c["roas"],
                    "ctr": c["ctr"],
                }
            )

    return {
        "label": tf_label,
        "totalSpend": total_spend,
        "totalRevenue": total_rev,
        "blendedRoas": blended_roas,
        "blendedCtr": blended_ctr,
        "avgCpc": avg_cpc,
        "cac": cac,
        "activeCampaignCount": len(campaigns),
        "currency": next((r.get("account_currency") for r in rows if r.get("account_currency")), None),
        "series": series,
        "campaigns": campaigns,
    }


def fetch_ads_and_issues(account_id: str, token: str) -> tuple[list, list]:
    ads_resp = graph_get(
        f"act_{account_id}/ads",
        {
            "limit": "40",
            "fields": "name,campaign{name},effective_status,configured_status,learning_stage_info,issues_info,ad_review_feedback",
        },
        token,
    )
    launched_ads = []
    flagged_issues = []

    for ad in ads_resp.get("data") or []:
        eff = (ad.get("effective_status") or "UNKNOWN").upper()
        learning = ad.get("learning_stage_info") or {}
        learning_status = (learning.get("status") or "").upper()
        conversions = learning.get("conversions") or 0
        progress = f"{conversions}/50 conv" if learning_status else ""

        if eff in ("DISAPPROVED", "WITH_ISSUES"):
            approval = "REJECTED"
        elif eff == "PENDING_REVIEW":
            approval = "IN_REVIEW"
        else:
            approval = "APPROVED"

        if learning_status == "LEARNING_LIMITED":
            phase = "LEARNING_LIMITED"
        elif learning_status == "LEARNING":
            phase = "LEARNING"
        elif eff == "ACTIVE":
            phase = "DEPLOYED"
        else:
            phase = eff

        ad_name = ad.get("name") or "Unnamed Ad"
        camp_name = (ad.get("campaign") or {}).get("name") or ""
        launched_ads.append(
            {
                "adName": ad_name,
                "campaignName": camp_name,
                "phase": phase,
                "approvalStatus": approval,
                "learningProgress": progress,
                "spend": 0.0,
                "roas": 0.0,
                "ctr": 0.0,
            }
        )

        for issue in ad.get("issues_info") or []:
            flagged_issues.append(
                {
                    "severity": "CRITICAL" if eff in ("DISAPPROVED", "WITH_ISSUES") else "WARNING",
                    "source": "META_POLICY",
                    "title": f"{ad_name}: {issue.get('error_summary') or 'Ad Issue'}",
                    "detail": issue.get("error_message") or eff,
                    "recommendation": "Inspect ad creative & destination URL in Meta Ads Manager.",
                }
            )
        if learning_status == "LEARNING_LIMITED":
            flagged_issues.append(
                {
                    "severity": "WARNING",
                    "source": "DELIVERY",
                    "title": f"{ad_name} is Learning Limited",
                    "detail": f"Only {conversions}/50 optimization events in 7 days.",
                    "recommendation": "Consolidate ad sets or broaden audience to exit Learning Limited.",
                }
            )

    return launched_ads, flagged_issues


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="feed/meta-pulse.json")
    args = parser.parse_args()

    account_id = os.environ.get("META_AD_ACCOUNT_ID", "").strip().removeprefix("act_")
    token = os.environ.get("META_SYSTEM_USER_TOKEN", "").strip()
    if not account_id or not token:
        print("META_AD_ACCOUNT_ID or META_SYSTEM_USER_TOKEN not set; skipping overwrite.", file=sys.stderr)
        return 0

    timeframes = {}
    for key, label, preset, include_series in TIMEFRAME_PRESETS:
        try:
            timeframes[key] = fetch_timeframe(account_id, token, key, label, preset, include_series)
        except Exception as exc:
            print(f"Warning: failed timeframe {key}: {exc}", file=sys.stderr)

    if not timeframes:
        # Never publish an all-failed fetch as "LIVE" zeros; keep the previous feed.
        print("[error] Every Meta timeframe request failed; leaving the existing feed untouched.", file=sys.stderr)
        return 1

    launched_ads, flagged_issues = fetch_ads_and_issues(account_id, token)
    today_tf = timeframes.get("24H") or timeframes.get("1W") or {}
    month_tf = timeframes.get("1M") or today_tf

    payload = {
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "currency": today_tf.get("currency") or month_tf.get("currency") or "CAD",
        "dataSourceStatus": "LIVE_META_API",
        "accountIdMasked": f"act_••••{account_id[-4:]}" if len(account_id) >= 4 else "act_live",
        "activeCampaignsThisMonth": month_tf.get("activeCampaignCount", 0),
        "blendedCac": month_tf.get("cac", 0.0),
        "timeframes": timeframes,
        "campaigns": today_tf.get("campaigns", []),
        "roasImpactTable": [],
        "flaggedIssues": flagged_issues,
        "launchedAds": launched_ads,
    }

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"Wrote live Meta pulse to {args.output} ({len(timeframes)} timeframes, {len(launched_ads)} ads)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
