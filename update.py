#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
SMMR 儀表板資料更新：把 Meta Ads 連接器抓到的四個層級每日數據合併進 data.csv，
逐日核對後 commit 並 push 到 GitHub（GitHub Pages 會自動重新發布）。

data.csv 欄位（與儀表板模板相同）：
  Date,Platform,Level,Campaign_Name,AdGroup_Name,Ad_Name,Spend,Impressions,Reach,Clicks,
  Landing_Page_Views,Add_To_Cart,Initiate_Checkout,Conversions,Conversion_Value,Result_Type,Results

用法（由 Claude 排程任務呼叫）：
  python -X utf8 update.py --since 2026-11-30 --until 2026-12-06 \
      --in account=incoming/account.json --in campaign=incoming/campaign.json \
      --in adset=incoming/adset.json --in ad=<結果檔> [--in ad=<下一頁>] [--push]

  每個 --in 是「層級=檔案」，層級為 account / campaign / adset / ad，同一層級可給多個檔（分頁）。
  檔案內容可以是：
    - ads_get_ad_entities 的原始輸出 {"ad_entities": "<JSON 字串>", ...}（結果太大被存成檔案時直接給路徑）
    - 或 ad_entities 解開後的陣列（每列是工具回傳的物件，欄位名稱照抄）
  需要的欄位：date_start, name, campaign_name, adset_name, amount_spent, impressions, reach,
  link_click, landing_page_view, omni_add_to_cart, omni_initiated_checkout, omni_purchase,
  omni_purchase_values, results（帳戶層級不需要 results 與名稱）。
  另可加 --in demo=<檔>：帳戶層級 breakdowns ["age","gender"] 的每日數據（工具物件，或精簡陣列
  [date, age, gender, 花費, 曝光, 觸及, 點擊, 到達頁面, 加購, 結帳, 購買, 購買價值]），逐日核對後寫入 demo.csv。

四個層級都要給。每個層級逐日加總都要和帳戶層級對得上（花費、曝光、點擊、到達頁面、加購、
結帳、購買、購買價值），否則不寫檔、不推送，結束碼 1。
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
DEMO = os.path.join(HERE, "demo.csv")
HEAD = ["Date", "Platform", "Level", "Campaign_Name", "AdGroup_Name", "Ad_Name", "Spend", "Impressions",
        "Reach", "Clicks", "Landing_Page_Views", "Add_To_Cart", "Initiate_Checkout", "Conversions",
        "Conversion_Value", "Result_Type", "Results"]
DEMO_HEAD = ["Date", "Age", "Gender", "Spend", "Impressions", "Reach", "Clicks", "Landing_Page_Views",
             "Add_To_Cart", "Initiate_Checkout", "Conversions", "Conversion_Value"]
LEVEL_NAME = {"account": "Account", "campaign": "Campaign", "adset": "AdGroup", "ad": "Ad"}
# 欄位 → 連接器欄位
SRC = {"Spend": "amount_spent", "Impressions": "impressions", "Reach": "reach", "Clicks": "link_click",
       "Landing_Page_Views": "landing_page_view", "Add_To_Cart": "omni_add_to_cart",
       "Initiate_Checkout": "omni_initiated_checkout", "Conversions": "omni_purchase",
       "Conversion_Value": "omni_purchase_values"}
# 核對欄位 → (絕對容許, 相對容許)。廣告層級偶有已刪除廣告造成的小差距，所以計數類給一點彈性；購買必須完全一致。
CHECK = {"Spend": (2, 0.005), "Impressions": (5, 0.005), "Clicks": (3, 0.01), "Landing_Page_Views": (3, 0.01),
         "Add_To_Cart": (0, 0), "Initiate_Checkout": (0, 0), "Conversions": (0, 0), "Conversion_Value": (2, 0)}
RESULT_TYPE = {"purchase": "購買", "add_to_cart": "加入購物車", "view_content": "瀏覽內容",
               "initiate_checkout": "開始結帳", "complete_registration": "完成註冊", "lead": "潛在顧客",
               "link_click": "連結點擊", "landing_page_view": "到達頁面瀏覽", "reach": "觸及",
               "impressions": "曝光", "post_engagement": "貼文互動", "thruplay": "ThruPlay"}


def num(x):
    if isinstance(x, dict):
        x = x.get("value")
    if x is None or x == "":
        return 0
    try:
        f = float(x)
    except (TypeError, ValueError):
        return 0  # 例如 "Not available"
    return int(f) if f == int(f) else round(f, 2)


def results(e):
    r = e.get("results")
    if not isinstance(r, dict):
        return "", 0
    ind = str(r.get("indicator") or "")
    key = ind.split(":")[-1].split(".")[-1].replace("fb_pixel_", "").replace("omni_", "")
    label = RESULT_TYPE.get(key, key)
    if "values" in r:
        vals = r["values"] or []
        v = next((x.get("value") for x in vals if "default" in (x.get("attribution_windows") or [])), None)
        if v is None and vals:
            v = vals[0].get("value")
        return label, num(v)
    return label, num(r.get("value"))


def load(path):
    with open(path, encoding="utf-8-sig") as f:
        doc = json.load(f)
    if isinstance(doc, dict):
        doc = doc.get("ad_entities", [])
    if isinstance(doc, str):
        doc = json.loads(doc)
    return doc


def to_row(level, e):
    L = LEVEL_NAME[level]
    nm = lambda v: (str(v).strip() if v else "") or "(未命名)"
    camp = "All" if level == "account" else nm(e.get("name") if level == "campaign" else e.get("campaign_name"))
    adg = nm(e.get("name") if level == "adset" else e.get("adset_name")) if level in ("adset", "ad") else "All"
    ad = nm(e.get("name")) if level == "ad" else "All"
    rt, rv = ("", 0) if level == "account" else results(e)
    row = {"Date": e["date_start"], "Platform": "Meta Ads", "Level": L, "Campaign_Name": camp,
           "AdGroup_Name": adg, "Ad_Name": ad, "Result_Type": rt, "Results": rv}
    for k, s in SRC.items():
        row[k] = num(e.get(s))
    return row


def to_demo(e):
    """年齡性別：工具回傳的物件，或精簡陣列 [date, age, gender, 花費, 曝光, 觸及, 點擊, 到達頁面, 加購, 結帳, 購買, 購買價值]"""
    if isinstance(e, list):
        return dict(zip(DEMO_HEAD, [e[0], str(e[1]), str(e[2]).lower()] + [num(v) for v in e[3:12]]))
    row = {"Date": e["date_start"], "Age": str(e.get("age") or "Unknown"), "Gender": str(e.get("gender") or "unknown").lower()}
    for k, s in SRC.items():
        row[k] = num(e.get(s))
    return row


def read_rows(path, head):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        return list(r) if r.fieldnames == head else []


def read_csv():
    if not os.path.exists(DATA):
        return []
    with open(DATA, encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        if r.fieldnames != HEAD:  # 舊格式直接捨棄，由本次資料重建
            return []
        return list(r)


def fail(msg):
    print("✘ " + msg)
    sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--until", required=True)
    ap.add_argument("--in", dest="inputs", action="append", default=[], metavar="LEVEL=PATH")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="只核對並和現有資料比對，不寫檔")
    a = ap.parse_args()
    for d in (a.since, a.until):
        datetime.strptime(d, "%Y-%m-%d")

    rows = {k: [] for k in LEVEL_NAME}
    demo, has_demo = [], False
    for spec in a.inputs:
        lv, _, path = spec.partition("=")
        if lv == "demo" and path:
            has_demo = True
            demo += [to_demo(e) for e in load(path)]
            continue
        if lv not in LEVEL_NAME or not path:
            fail(f"--in 格式錯誤：{spec}（應為 account|campaign|adset|ad|demo=檔案）")
        rows[lv] += [to_row(lv, e) for e in load(path)]
    missing = [k for k in LEVEL_NAME if not rows[k]]
    if missing:
        fail("缺少層級資料：" + "、".join(missing))
    for lv in rows:
        rows[lv] = [r for r in rows[lv] if a.since <= r["Date"] <= a.until
                    and (lv == "account" or any(r[k] for k in SRC))]

    acct = {r["Date"]: r for r in rows["account"]}
    bad = []
    for lv in ("campaign", "adset", "ad"):
        for d in sorted(acct):
            ref = acct[d]
            for k, (abs_tol, rel_tol) in CHECK.items():
                s = sum(r[k] for r in rows[lv] if r["Date"] == d)
                if abs(s - ref[k]) > max(abs_tol, abs(ref[k]) * rel_tol):
                    bad.append(f"{d} {lv} {k}：加總 {s} ≠ 帳戶 {ref[k]}")
        extra = sorted({r["Date"] for r in rows[lv]} - set(acct))
        if extra:
            bad.append(f"{lv} 有帳戶層級沒有的日期：{', '.join(extra)}")
    demo = [r for r in demo if a.since <= r["Date"] <= a.until and any(r[k] for k in SRC)]
    if has_demo:
        for d in sorted(acct):
            ref = acct[d]
            for k, (abs_tol, rel_tol) in CHECK.items():
                s = sum(r[k] for r in demo if r["Date"] == d)
                if abs(s - ref[k]) > max(abs_tol, abs(ref[k]) * rel_tol):
                    bad.append(f"{d} 年齡性別 {k}：加總 {s} ≠ 帳戶 {ref[k]}")
    if bad:
        fail("核對不符，未寫入：\n  " + "\n  ".join(bad))

    new = [r for lv in LEVEL_NAME for r in rows[lv]]
    if a.dry_run:
        # 只核對：和現有 data.csv / demo.csv 同區間的數字逐列比對，不寫檔
        key = lambda r: (r["Level"], r["Date"], r["Campaign_Name"], r["AdGroup_Name"], r["Ad_Name"])
        cur = {key(r): r for r in read_csv() if a.since <= r["Date"] <= a.until}
        diffs = []
        for r in new:
            o = cur.pop(key(r), None)
            if o is None:
                diffs.append(f"新增 {key(r)}")
                continue
            for k in SRC:
                if abs(float(o[k] or 0) - float(r[k])) > 0.01:
                    diffs.append(f"{key(r)} {k}：現有 {o[k]} → API {r[k]}")
            if (o["Result_Type"], str(o["Results"])) != (r["Result_Type"], str(r["Results"])):
                diffs.append(f"{key(r)} 成果：現有 {o['Result_Type']} {o['Results']} → API {r['Result_Type']} {r['Results']}")
        diffs += [f"API 沒有 {k}" for k in cur if any(float(cur[k][f] or 0) for f in SRC)]
        dkey = lambda r: (r["Date"], r["Age"], r["Gender"])
        dcur = {dkey(r): r for r in read_rows(DEMO, DEMO_HEAD) if a.since <= r["Date"] <= a.until}
        for r in demo:
            o = dcur.pop(dkey(r), None)
            if o is None:
                diffs.append(f"年齡性別 新增 {dkey(r)}")
                continue
            for k in SRC:
                if abs(float(o[k] or 0) - float(r[k])) > 0.01:
                    diffs.append(f"年齡性別 {dkey(r)} {k}：現有 {o[k]} → API {r[k]}")
        diffs += [f"年齡性別 API 沒有 {k}" for k in dcur if any(float(dcur[k][f] or 0) for f in SRC)]
        print(f"✔ 核對通過（dry-run，未寫檔）：{len(new)} 列、年齡性別 {len(demo)} 列；與現有資料差異 {len(diffs)} 處")
        for x in diffs[:80]:
            print("  " + x)
        return
    old = [r for r in read_csv() if not (a.since <= r["Date"] <= a.until)]
    order = {v: i for i, v in enumerate(LEVEL_NAME.values())}
    allrows = sorted(old + new, key=lambda r: (order[r["Level"]], r["Date"], r["Campaign_Name"], r["AdGroup_Name"], r["Ad_Name"]))
    with open(DATA, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEAD, lineterminator="\n")
        w.writeheader()
        w.writerows(allrows)
    if has_demo:
        dold = [r for r in read_rows(DEMO, DEMO_HEAD) if not (a.since <= r["Date"] <= a.until)]
        drows = sorted(dold + demo, key=lambda r: (r["Date"], r["Age"], r["Gender"]))
        with open(DEMO, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=DEMO_HEAD, lineterminator="\n")
            w.writeheader()
            w.writerows(drows)
    t = {k: sum(r[k] for r in rows["account"]) for k in ("Spend", "Conversions", "Add_To_Cart")}
    print(f"✔ 已更新 {a.since}～{a.until}：花費 {t['Spend']:,.0f}、購買 {t['Conversions']}、加購 {t['Add_To_Cart']}；"
          + "、".join(f"{LEVEL_NAME[k]} {len(v)} 列" for k, v in rows.items()) + (f"、年齡性別 {len(demo)} 列" if has_demo else "") + f"；data.csv 共 {len(allrows)} 列")

    if a.push:
        def git(*args):
            return subprocess.run(["git", "-C", HERE, *args], capture_output=True, text=True, encoding="utf-8")
        git("add", "data.csv", *(["demo.csv"] if has_demo else []))
        if git("diff", "--cached", "--quiet").returncode == 0:
            print("✔ 數據沒有變動，不需推送")
            return
        c = git("commit", "-m", f"更新數據 {a.since}～{a.until}")
        if c.returncode:
            fail("commit 失敗：" + (c.stderr or c.stdout))
        # 先合併遠端（使用者可能在 GitHub 網頁改過 insights.md），避免 push 被拒
        u = git("pull", "--rebase", "--quiet")
        if u.returncode:
            git("rebase", "--abort")
            fail("pull 失敗：" + (u.stderr or u.stdout))
        p = git("push")
        if p.returncode:
            fail("push 失敗：" + (p.stderr or p.stdout))
        print("✔ 已推送到 GitHub")


if __name__ == "__main__":
    main()
