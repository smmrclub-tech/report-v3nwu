#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
用 Meta Graph API（系統使用者權杖，只需 ads_read）抓 SMMR 四個層級 + 年齡性別的每日數據，
寫成 update.py 認得的格式（incoming/*.json），再交給 update.py 逐日核對後寫入 data.csv / demo.csv。

權杖來源（擇一，權杖本身永遠不會印出）：
  - 環境變數 META_ACCESS_TOKEN（GitHub Actions 用 Secret 帶入）
  - 環境變數 META_TOKEN_FILE 指向存權杖的檔案（本機測試用）

用法：
  python -X utf8 fetch_meta.py                      # 抓到昨天（台北時間）為止近 7 天，不推送
  python -X utf8 fetch_meta.py --push               # 同上，核對通過後 commit + push
  python -X utf8 fetch_meta.py --since 2026-12-14 --until 2026-12-20
  python -X utf8 fetch_meta.py --dry-run            # 只抓、只核對，不寫 data.csv
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
INCOMING = os.path.join(HERE, "incoming")
ACCOUNT = os.environ.get("META_AD_ACCOUNT_ID", "1576292960694472").replace("act_", "")
API = "https://graph.facebook.com/" + os.environ.get("META_API_VERSION", "v26.0")
START = "2026-11-30"  # 帳戶開始花費的日子
TPE = timezone(timedelta(hours=8))

BASE_FIELDS = ["spend", "impressions", "reach", "actions", "action_values"]
LEVEL_FIELDS = {
    "account": [],
    "campaign": ["campaign_name"],
    "adset": ["campaign_name", "adset_name"],
    "ad": ["campaign_name", "adset_name", "ad_name"],
}
API_LEVEL = {"account": "account", "campaign": "campaign", "adset": "adset", "ad": "ad"}


def token():
    t = os.environ.get("META_ACCESS_TOKEN", "").strip()
    if not t and os.environ.get("META_TOKEN_FILE"):
        with open(os.environ["META_TOKEN_FILE"], encoding="utf-8") as f:
            t = f.read().strip()
    if not t:
        sys.exit("✘ 找不到權杖：請設定 META_ACCESS_TOKEN（GitHub Secret）或 META_TOKEN_FILE")
    return t


def get(url, params=None):
    if params is not None:
        url = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + TOKEN})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                err = json.loads(body).get("error", {})
            except ValueError:
                err = {"message": body[:300]}
            # 1/2/4/17/32/613 是暫時性或限流錯誤，等一下再試
            if err.get("code") in (1, 2, 4, 17, 32, 613) and attempt < 3:
                time.sleep(20 * (attempt + 1))
                continue
            sys.exit(f"✘ Meta API 錯誤 {e.code}：{err.get('message')}（code {err.get('code')}, subcode {err.get('error_subcode')}）")
        except urllib.error.URLError as e:
            if attempt < 3:
                time.sleep(10)
                continue
            sys.exit(f"✘ 連不到 Meta API：{e}")


def insights(level, since, until, breakdowns=None, with_results=True):
    fields = BASE_FIELDS + LEVEL_FIELDS[level] + (["results"] if with_results and level != "account" else [])
    params = {
        "level": API_LEVEL[level],
        "fields": ",".join(fields),
        "time_range": json.dumps({"since": since, "until": until}),
        "time_increment": 1,
        "limit": 500,
        "action_report_time": "impression",
    }
    if breakdowns:
        params["breakdowns"] = ",".join(breakdowns)
    out, doc = [], get(f"{API}/act_{ACCOUNT}/insights", params)
    while True:
        out += doc.get("data", [])
        nxt = (doc.get("paging") or {}).get("next")
        if not nxt:
            return out
        doc = get(nxt)


def act(lst, key):
    for a in lst or []:
        if a.get("action_type") == key:
            return a.get("value")
    return 0


def to_entity(level, r):
    """轉成 Meta Ads 連接器 ads_get_ad_entities 的欄位名稱，update.py 直接沿用。"""
    acts, vals = r.get("actions"), r.get("action_values")
    e = {
        "date_start": r["date_start"],
        "amount_spent": r.get("spend", 0),
        "impressions": r.get("impressions", 0),
        "reach": r.get("reach", 0),
        "link_click": act(acts, "link_click"),
        "landing_page_view": act(acts, "landing_page_view"),
        "omni_add_to_cart": act(acts, "omni_add_to_cart"),
        "omni_initiated_checkout": act(acts, "omni_initiated_checkout"),
        "omni_purchase": act(acts, "omni_purchase"),
        "omni_purchase_values": act(vals, "omni_purchase"),
    }
    if level == "campaign":
        e["name"] = r.get("campaign_name")
    elif level == "adset":
        e.update(name=r.get("adset_name"), campaign_name=r.get("campaign_name"))
    elif level == "ad":
        e.update(name=r.get("ad_name"), campaign_name=r.get("campaign_name"), adset_name=r.get("adset_name"))
    res = r.get("results")
    if isinstance(res, list) and res:
        e["results"] = res[0]
    for k in ("age", "gender"):
        if k in r:
            e[k] = r[k]
    return e


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="只抓、只核對，不寫 data.csv")
    a = ap.parse_args()

    until = a.until or (datetime.now(TPE).date() - timedelta(days=1)).isoformat()
    since = a.since or (datetime.strptime(until, "%Y-%m-%d").date() - timedelta(days=a.days - 1)).isoformat()
    since = max(since, START)
    print(f"抓取 {since}～{until}（act_{ACCOUNT}）")

    os.makedirs(INCOMING, exist_ok=True)
    args = []
    for level in ("account", "campaign", "adset", "ad"):
        rows = insights(level, since, until)
        path = os.path.join(INCOMING, f"api_{level}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump([to_entity(level, r) for r in rows], f, ensure_ascii=False)
        print(f"  {level}：{len(rows)} 列")
        args += ["--in", f"{level}={path}"]
    demo = insights("account", since, until, breakdowns=["age", "gender"], with_results=False)
    path = os.path.join(INCOMING, "api_demo.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([to_entity("account", r) for r in demo], f, ensure_ascii=False)
    print(f"  年齡性別：{len(demo)} 列")
    args += ["--in", f"demo={path}"]

    cmd = [sys.executable, "-X", "utf8", os.path.join(HERE, "update.py"), "--since", since, "--until", until] + args
    if a.dry_run:
        cmd.append("--dry-run")
    elif a.push:
        cmd.append("--push")
    sys.exit(subprocess.run(cmd).returncode)


if __name__ == "__main__":
    TOKEN = token()
    main()
