"""
台股個股篩選器 — 資料抓取程式 v2
=================================
預設從「證交所官方」抓取全部上市股票的資料（與 Goodinfo 收盤資料同源）：
  - 每日收盤行情（開高低收、成交量）    證交所 MI_INDEX
  - 三大法人買賣超（投信、外資）        證交所 T86
  - 融資餘額                            證交所 MI_MARGN
  - 月營收                              公開資訊觀測站 月營收彙總表
證交所一次請求就是「某一天全部上市股票」，所以抓整個市場也很快。
資料會存在 tw_cache 資料夾，之後每天執行只會補抓新的交易日，幾秒就完成。

上櫃股票不在證交所資料內，可用 --extra 代號 透過 FinMind 補抓。

安裝：
    pip install requests pandas lxml

使用：
    python fetch_tw_data.py                       # 全部上市股票，近 150 個交易日
    python fetch_tw_data.py --stocks 2330 2454    # 只輸出指定股票（抓取仍是整個市場）
    python fetch_tw_data.py --extra 6488 5347     # 另外用 FinMind 補上櫃股票
    python fetch_tw_data.py --source finmind --stocks 2330 6488   # 全部改用 FinMind
    python fetch_tw_data.py --check               # 只抓最近一個交易日，檢查連線與欄位

第一次執行要抓約 150 個交易日 × 3 種資料，證交所有頻率限制，
程式每次請求間隔約 4 秒，大約需要 30～40 分鐘。之後每天只要幾秒。

產生的 stock_data.json 到篩選器網頁按「載入資料」讀入。
"""

import argparse
import io
import json
import os
import re
import sys
import time
from datetime import date, timedelta

import requests

TWSE = "https://www.twse.com.tw/rwd/zh/"
# 觀測站改版後舊版移到 mopsov；兩個都試
MOPS_URLS = [
    "https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_{roc}_{m}_0.html",
    "https://mops.twse.com.tw/nas/t21/sii/t21sc03_{roc}_{m}_0.html",
]
REV_OPENAPI = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"  # 上市公司最新月份營收彙總
ISIN = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2"
FINMIND = "https://api.finmindtrade.com/api/v4/data"
UA = {"User-Agent": "Mozilla/5.0 (tw-stock-screener)"}
CODE_RE = re.compile(r"^[1-9]\d{3}$")  # 一般上市普通股（排除 ETF 00xx、權證等）


# ---------------------------------------------------------------- 共用
class Http:
    def __init__(self, gap):
        self.gap = gap
        self.last = 0.0
        self.s = requests.Session()
        self.s.headers.update(UA)

    def get(self, url, params=None, as_json=True):
        wait = self.gap - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(4):
            self.last = time.time()
            try:
                r = self.s.get(url, params=params, timeout=30)
                if r.status_code == 404:
                    return None  # 網址不存在，重試也沒用
                if r.status_code in (403, 429, 503):
                    print(f"    伺服器暫時拒絕（{r.status_code}），休息 60 秒…")
                    time.sleep(60)
                    continue
                r.raise_for_status()
                if as_json:
                    try:
                        return r.json()
                    except ValueError:
                        print("    回應不是 JSON，可能被暫時封鎖，休息 60 秒…")
                        time.sleep(60)
                        continue
                return r
            except requests.RequestException as e:
                print(f"    連線錯誤：{e}，15 秒後重試")
                time.sleep(15)
        return None


def num(s):
    if s is None:
        return None
    s = str(s).replace(",", "").strip()
    if s in ("", "--", "---", "-", "X", "nan", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def tables_of(js):
    if not js:
        return []
    out = []
    for t in js.get("tables") or []:
        if t.get("fields") and t.get("data"):
            out.append(t)
    if js.get("fields") and js.get("data"):
        out.append({"fields": js["fields"], "data": js["data"]})
    return out


def find_table(js, must):
    for t in tables_of(js):
        f = t["fields"]
        if all(any(m in str(x) for x in f) for m in must):
            return t
    return None


def col(fields, key, exact=False):
    for i, f in enumerate(fields):
        f = str(f).strip()
        if (f == key) if exact else (key in f):
            return i
    return None


# ---------------------------------------------------------------- 證交所每日資料
def fetch_day(http, d):
    """回傳 {'px':{}, 'inst':{}, 'mg':{}, 'names':{}}；非交易日回傳 None。"""
    ds = d.strftime("%Y%m%d")
    out = {"px": {}, "inst": {}, "mg": {}, "names": {}, "complete": True}

    js = http.get(TWSE + "afterTrading/MI_INDEX", {"date": ds, "type": "ALLBUT0999", "response": "json"})
    t = find_table(js, ["證券代號", "收盤價"])
    if not t:
        return None  # 休市或尚未公布
    f = t["fields"]
    ic, iname = col(f, "證券代號"), col(f, "證券名稱")
    io_, ih, il, icl, iv = col(f, "開盤價"), col(f, "最高價"), col(f, "最低價"), col(f, "收盤價"), col(f, "成交股數")
    for row in t["data"]:
        code = str(row[ic]).strip()
        if not CODE_RE.match(code):
            continue
        c = num(row[icl])
        if c is None:
            continue
        o, h, l = num(row[io_]) or c, num(row[ih]) or c, num(row[il]) or c
        v = round((num(row[iv]) or 0) / 1000)
        out["px"][code] = [o, h, l, c, v]
        out["names"][code] = str(row[iname]).strip()

    js = http.get(TWSE + "fund/T86", {"date": ds, "selectType": "ALLBUT0999", "response": "json"})
    t = find_table(js, ["證券代號", "投信買賣超"])
    if t:
        f = t["fields"]
        ic, iit = col(f, "證券代號"), col(f, "投信買賣超")
        ifs = [i for i, x in enumerate(f)
               if "買賣超" in str(x) and (str(x).startswith("外陸資") or str(x).startswith("外資"))]
        for row in t["data"]:
            code = str(row[ic]).strip()
            if code in out["px"]:
                it = num(row[iit]) or 0
                fi = sum(num(row[i]) or 0 for i in ifs)
                out["inst"][code] = [round(it / 1000), round(fi / 1000)]
    else:
        out["complete"] = False

    js = http.get(TWSE + "marginTrading/MI_MARGN", {"date": ds, "selectType": "ALL", "response": "json"})
    t = find_table(js, ["代號", "今日餘額"])
    if t:
        f = t["fields"]
        ic, ib = col(f, "代號"), col(f, "今日餘額")  # 第一個「今日餘額」是融資（單位：張）
        for row in t["data"]:
            code = str(row[ic]).strip()
            if code in out["px"]:
                b = num(row[ib])
                if b is not None:
                    out["mg"][code] = round(b)
    else:
        out["complete"] = False  # 融資資料通常晚上才公布
    return out


def collect_days(http, n_days, cache_dir, today):
    os.makedirs(os.path.join(cache_dir, "daily"), exist_ok=True)
    days, d, misses = [], today, 0
    while len(days) < n_days and misses < 25:
        if d.weekday() >= 5:
            d -= timedelta(days=1)
            continue
        path = os.path.join(cache_dir, "daily", d.strftime("%Y%m%d") + ".json")
        data = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("closed"):
                d -= timedelta(days=1)
                continue
        if data is None:
            print(f"  抓取 {d.isoformat()}（已完成 {len(days)}/{n_days} 個交易日）")
            data = fetch_day(http, d)
            if data is None:
                if d != today:
                    with open(path, "w", encoding="utf-8") as fh:
                        json.dump({"closed": True}, fh)
                misses += 1
                d -= timedelta(days=1)
                continue
            # 今天的融資資料晚上才公布：不完整就先不存，下次再抓
            if data["complete"] or (today - d).days > 3:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False)
        misses = 0
        days.append((d.isoformat(), data))
        d -= timedelta(days=1)
    days.reverse()
    return days


# ---------------------------------------------------------------- 月營收
def fetch_revenue_month(http, y, m):
    import pandas as pd

    for url in MOPS_URLS:
        r = http.get(url.format(roc=y - 1911, m=m), as_json=False)
        if r is not None and r.status_code == 200:
            out = parse_revenue_html(r.content.decode("cp950", errors="ignore"))
            if out:
                return out
    return None


def parse_revenue_html(html):
    import pandas as pd

    try:
        dfs = pd.read_html(io.StringIO(html))
    except ValueError:
        return None
    out = {}
    for df in dfs:
        cols = [" ".join(map(str, c)) if isinstance(c, tuple) else str(c) for c in df.columns]
        ic = next((i for i, c in enumerate(cols) if "公司代號" in c), None)
        ir = next((i for i, c in enumerate(cols) if "當月營收" in c and "去年" not in c and "累計" not in c), None)
        if ic is None or ir is None:
            continue
        for row in df.itertuples(index=False):
            code = str(row[ic]).strip()
            val = num(row[ir])
            if CODE_RE.match(code) and val is not None:
                out[code] = val
    return out or None


def collect_revenue(http, months, cache_dir, today):
    os.makedirs(os.path.join(cache_dir, "rev"), exist_ok=True)
    rev = {}
    fails = 0
    y, m = today.year, today.month
    for _ in range(months):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        ym = f"{y:04d}-{m:02d}"
        path = os.path.join(cache_dir, "rev", ym + ".json")
        # 當月營收在次月 10 日前陸續公布，次月 15 日後的資料才視為定稿
        final = date(y + (m == 12), m % 12 + 1, 15) <= today
        if os.path.exists(path) and final:
            with open(path, encoding="utf-8") as fh:
                rev[ym] = json.load(fh)
            continue
        if os.path.exists(path):  # 之前由 OpenAPI 補進的部分資料
            with open(path, encoding="utf-8") as fh:
                rev[ym] = json.load(fh)
        if fails >= 3:
            continue
        print(f"  抓取 {ym} 月營收")
        data = fetch_revenue_month(http, y, m)
        if data is None:
            fails += 1
            print(f"    {ym} 月營收沒有取得" + ("；觀測站連續取不到，改用證交所 OpenAPI" if fails >= 3 else ""))
            continue
        fails = 0
        rev[ym] = data
        if final:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)

    # 證交所 OpenAPI：最新月份的當月、上月、去年當月營收，可算年增率；每月累積成歷史
    js = http.get(REV_OPENAPI)
    if isinstance(js, list) and js:
        keys = list(js[0].keys())
        k = lambda *words: next((x for x in keys if all(w in x for w in words)), None)
        kym, kc = k("資料年月"), k("公司代號")
        kcur = next((x for x in keys if "當月營收" in x and "去年" not in x and "累計" not in x), None)
        kprev = next((x for x in keys if "上月營收" in x and "比較" not in x), None)
        kly = next((x for x in keys if "去年當月營收" in x), None)
        added = 0
        for row in js:
            code = str(row.get(kc, "")).strip()
            s = str(row.get(kym, "")).strip()
            if not CODE_RE.match(code) or not s.isdigit() or len(s) < 4:
                continue
            ry, rm = int(s[:-2]) + 1911, int(s[-2:])
            cur = f"{ry:04d}-{rm:02d}"
            pm = f"{ry - (rm == 1):04d}-{(rm - 2) % 12 + 1:02d}"
            ly = f"{ry - 1:04d}-{rm:02d}"
            for ym, key in ((cur, kcur), (pm, kprev), (ly, kly)):
                v = num(row.get(key)) if key else None
                if v is not None:
                    rev.setdefault(ym, {}).setdefault(code, v)
                    added += 1
        if added:
            print(f"  OpenAPI 補入 {added} 筆月營收")
            for ym, data in rev.items():
                with open(os.path.join(cache_dir, "rev", ym + ".json"), "w", encoding="utf-8") as fh:
                    json.dump(data, fh)
    else:
        print("  證交所 OpenAPI 月營收也沒有取得")
    return rev


def collect_industry(http, cache_dir):
    path = os.path.join(cache_dir, "industry.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 30 * 86400:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    try:
        import pandas as pd

        r = http.get(ISIN, as_json=False)
        html = r.content.decode("cp950", errors="ignore")
        out = {}
        for df in pd.read_html(io.StringIO(html)):
            for row in df.itertuples(index=False):
                first = str(row[0]).replace("　", " ").split()
                if first and CODE_RE.match(first[0]) and len(row) > 4:
                    ind = str(row[4]).strip()
                    if ind and ind != "nan":
                        out[first[0]] = ind
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False)
        return out
    except Exception as e:  # 產業別只是輔助資訊
        print(f"  產業別沒有取得：{e}")
        return {}


# ---------------------------------------------------------------- FinMind（上櫃或指定股票）
def finmind_stock(http, token, sid, start_px, start_rev, end):
    def q(dataset, start):
        p = {"dataset": dataset, "data_id": sid, "start_date": start, "end_date": end}
        if token:
            p["token"] = token
        js = http.get(FINMIND, p)
        if not js or js.get("status") != 200:
            print(f"    FinMind {dataset} {sid} 失敗：{(js or {}).get('msg', '')}")
            return []
        return js.get("data", [])

    px = [[d["date"], d["open"], d["max"], d["min"], d["close"], round(d["Trading_Volume"] / 1000)]
          for d in q("TaiwanStockPrice", start_px) if d.get("close")]
    rev = {}
    for d in q("TaiwanStockMonthRevenue", start_rev):
        rev[f"{int(d['revenue_year']):04d}-{int(d['revenue_month']):02d}"] = d["revenue"] / 1000
    inst = {}
    for d in q("TaiwanStockInstitutionalInvestorsBuySell", start_px):
        row = inst.setdefault(d["date"], [0, 0])
        net = (d.get("buy") or 0) - (d.get("sell") or 0)
        if d.get("name") == "Investment_Trust":
            row[0] += net
        elif d.get("name") in ("Foreign_Investor", "Foreign_Dealer_Self"):
            row[1] += net
    margin = [[d["date"], d.get("MarginPurchaseTodayBalance", 0)]
              for d in q("TaiwanStockMarginPurchaseShortSale", start_px)]
    return {
        "id": sid, "name": sid, "industry": "",
        "px": px,
        "rev": [[k, v] for k, v in sorted(rev.items())],
        "inst": [[k, round(v[0] / 1000), round(v[1] / 1000)] for k, v in sorted(inst.items())],
        "margin": margin,
    }


# ---------------------------------------------------------------- 主程式
def main():
    ap = argparse.ArgumentParser(description="抓取台股篩選器所需資料")
    ap.add_argument("--source", choices=["twse", "finmind"], default="twse")
    ap.add_argument("--stocks", nargs="*", help="只輸出這些代號")
    ap.add_argument("--extra", nargs="*", default=[], help="另外用 FinMind 補抓的代號（上櫃）")
    ap.add_argument("--days", type=int, default=150, help="交易日數（預設 150，至少 80）")
    ap.add_argument("--token", default=os.environ.get("FINMIND_TOKEN", ""))
    ap.add_argument("--cache", default="tw_cache")
    ap.add_argument("--out", default="stock_data.json")
    ap.add_argument("--check", action="store_true", help="只檢查最近一個交易日的連線與欄位")
    args = ap.parse_args()

    today = date.today()
    twse_http = Http(gap=4.0)
    fm_http = Http(gap=3600 / (590 if args.token else 295) + 0.2)

    if args.check:
        d = today
        for _ in range(10):
            if d.weekday() < 5:
                data = fetch_day(twse_http, d)
                if data:
                    sample = sorted(data["px"])[:3]
                    print(f"{d} 收盤 {len(data['px'])} 檔、法人 {len(data['inst'])} 檔、融資 {len(data['mg'])} 檔")
                    for c in sample:
                        print(" ", c, data["names"].get(c), data["px"][c], data["inst"].get(c), data["mg"].get(c))
                    y, m = today.year, today.month - 2
                    if m <= 0:
                        y, m = y - 1, m + 12
                    rev = fetch_revenue_month(twse_http, y, m)
                    print(f"{y}-{m:02d} 月營收：", f"{len(rev)} 家" if rev else "沒有取得")
                    return
            d -= timedelta(days=1)
        print("最近 10 天都沒有取得資料，請確認網路或證交所網站是否正常。")
        return

    stocks = []
    if args.source == "twse":
        print("1/3 每日行情、法人、融資")
        days = collect_days(twse_http, max(80, args.days), args.cache, today)
        if not days:
            sys.exit("沒有取得任何交易日資料。可以先執行 --check 檢查。")
        print("2/3 月營收")
        rev = collect_revenue(twse_http, 26, args.cache, today)
        print("3/3 產業別")
        industry = collect_industry(twse_http, args.cache)

        codes = sorted({c for _, d in days for c in d["px"]})
        if args.stocks:
            codes = [c for c in codes if c in set(args.stocks)]
        names = {}
        for _, d in days:
            names.update(d["names"])
        for c in codes:
            px = [[dt] + d["px"][c] for dt, d in days if c in d["px"]]
            if len(px) < 60:
                continue
            stocks.append({
                "id": c, "name": names.get(c, c), "industry": industry.get(c, ""),
                "px": px,
                "rev": [[ym, rev[ym][c]] for ym in sorted(rev) if c in rev[ym]],
                "inst": [[dt] + d["inst"][c] for dt, d in days if c in d["inst"]],
                "margin": [[dt, d["mg"][c]] for dt, d in days if c in d["mg"]],
            })
        extra = args.extra
    else:
        extra = (args.stocks or []) + args.extra

    if extra:
        print(f"FinMind 補抓 {len(extra)} 檔")
        end = today.isoformat()
        start_px = (today - timedelta(days=int(max(80, args.days) * 1.5))).isoformat()
        start_rev = (today - timedelta(days=800)).isoformat()
        info = {}
        js = fm_http.get(FINMIND, {"dataset": "TaiwanStockInfo", **({"token": args.token} if args.token else {})})
        for d in (js or {}).get("data", []):
            info[d["stock_id"]] = d
        for sid in extra:
            print(f"  {sid}")
            s = finmind_stock(fm_http, args.token, sid, start_px, start_rev, end)
            s["name"] = info.get(sid, {}).get("stock_name", sid)
            s["industry"] = info.get(sid, {}).get("industry_category", "")
            if s["px"]:
                stocks.append(s)

    out = {
        "source": "證交所" if args.source == "twse" else "FinMind",
        "generated": today.isoformat(),
        "stocks": stocks,
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    size = os.path.getsize(args.out) / 1e6
    print(f"完成：{args.out}（{len(stocks)} 檔，{size:.1f} MB）。到篩選器網頁按「載入資料」選這個檔案。")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已中斷。已抓好的交易日存在快取裡，下次執行會接續。")
        sys.exit(1)
