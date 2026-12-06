#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
SMMR 儀表板資料更新：把 Meta Ads 連接器抓到的廣告層級每日數據合併進 data.csv，
驗證後 commit 並 push 到 GitHub（GitHub Pages 會自動重新發布）。

用法（由 Claude 排程任務呼叫）：
  python -X utf8 update.py --since 2026-11-30 --until 2026-12-06 \
      --raw <連接器結果檔> [--raw <另一個檔>] \
      --account incoming/account.json [--push]

  --raw      ads_get_ad_entities（level=ad, time_increment=1）的原始輸出檔，
             內容是 {"ad_entities": "<JSON 字串>", ...}；結果太大被存成檔案時直接給路徑。
  --ads      或者：精簡格式 JSON 陣列，每列
             [date, campaign, adset, ad, spend, impressions, outbound_clicks,
              add_to_cart, registrations, purchases, purchase_value]
  --account  同期間帳戶層級每日合計，每列
             [date, spend, impressions, outbound_clicks, add_to_cart,
              registrations, purchases, purchase_value]，用來核對廣告層級加總。
  --push     驗證通過後 git commit + push；沒加只寫檔不推送。

驗證不過（任一天的花費、曝光、加購、購買與帳戶層級對不上）就不寫檔、不推送，
結束碼為 1。
"""
import argparse
import csv
import json
import os
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data.csv")
HEAD = ["date", "campaign", "adset", "ad", "spend", "impressions", "outbound_clicks",
        "add_to_cart", "registrations", "purchases", "purchase_value"]
# 帳戶層級核對：欄位 → 容許誤差
CHECK = {"spend": 2, "impressions": 0, "outbound_clicks": 0, "add_to_cart": 0,
         "purchases": 0, "purchase_value": 2}


def num(x):
    if x is None or x == "":
        return 0
    if isinstance(x, dict):
        x = x.get("value")
    f = float(x)
    return int(f) if f == int(f) else round(f, 2)


def from_raw(path):
    with open(path, encoding="utf-8-sig") as f:
        doc = json.load(f)
    ents = doc.get("ad_entities", doc) if isinstance(doc, dict) else doc
    if isinstance(ents, str):
        ents = json.loads(ents)
    out = []
    for e in ents:
        out.append([e["date_start"], e.get("campaign_name") or "(未命名)", e.get("adset_name") or "(未命名)",
                    e.get("name") or "(未命名)", num(e.get("amount_spent")), num(e.get("impressions")),
                    num(e.get("outbound_clicks")), num(e.get("omni_add_to_cart")),
                    num(e.get("omni_complete_registration")), num(e.get("omni_purchase")),
                    num(e.get("omni_purchase_values"))])
    return out


def read_csv():
    if not os.path.exists(DATA):
        return []
    with open(DATA, encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        next(r, None)
        return [[row[0], row[1], row[2], row[3]] + [num(v) for v in row[4:]] for row in r if row]


def fail(msg):
    print("✘ " + msg)
    sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--until", required=True)
    ap.add_argument("--raw", action="append", default=[])
    ap.add_argument("--ads")
    ap.add_argument("--account", required=True)
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()

    for d in (a.since, a.until):
        datetime.strptime(d, "%Y-%m-%d")
    new = []
    for p in a.raw:
        new += from_raw(p)
    if a.ads:
        with open(a.ads, encoding="utf-8-sig") as f:
            new += [[r[0], r[1], r[2], r[3]] + [num(v) for v in r[4:]] for r in json.load(f)]
    if not new and not a.raw and not a.ads:
        fail("沒有給 --raw 或 --ads")
    new = [r for r in new if a.since <= r[0] <= a.until and any(r[4:])]

    with open(a.account, encoding="utf-8-sig") as f:
        acct = {r[0]: dict(zip(HEAD[4:], [num(v) for v in r[1:]])) for r in json.load(f)}

    # 逐日核對廣告層級加總 vs 帳戶層級
    bad = []
    days = sorted(set(acct) | {r[0] for r in new})
    for d in days:
        if not (a.since <= d <= a.until):
            continue
        s = {k: 0 for k in HEAD[4:]}
        for r in new:
            if r[0] == d:
                for k, v in zip(HEAD[4:], r[4:]):
                    s[k] += v
        ref = acct.get(d, {k: 0 for k in HEAD[4:]})
        for k, tol in CHECK.items():
            if abs(s[k] - ref.get(k, 0)) > tol:
                bad.append(f"{d} {k}：廣告加總 {s[k]} ≠ 帳戶 {ref.get(k, 0)}")
    if bad:
        fail("核對不符，未寫入：\n  " + "\n  ".join(bad))

    old = [r for r in read_csv() if not (a.since <= r[0] <= a.until)]
    rows = sorted(old + new)
    with open(DATA, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEAD)
        w.writerows(rows)
    spend = sum(r[4] for r in new)
    print(f"✔ 已更新 {a.since}～{a.until}：{len(new)} 列，花費 {spend:,.0f}；data.csv 共 {len(rows)} 列")

    if a.push:
        def git(*args):
            return subprocess.run(["git", "-C", HERE, *args], capture_output=True, text=True, encoding="utf-8")
        git("add", "data.csv")
        if git("diff", "--cached", "--quiet").returncode == 0:
            print("✔ 數據沒有變動，不需推送")
            return
        msg = f"更新數據 {a.since}～{a.until}"
        c = git("commit", "-m", msg)
        if c.returncode:
            fail("commit 失敗：" + (c.stderr or c.stdout))
        p = git("push")
        if p.returncode:
            fail("push 失敗：" + (p.stderr or p.stdout))
        print("✔ 已推送到 GitHub")


if __name__ == "__main__":
    main()
