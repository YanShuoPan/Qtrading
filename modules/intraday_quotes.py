"""
盤中行情快照模組（給盤中題材檢驗用）

每個交易日盤中（預設由 Cloud Scheduler 台北 12:50 觸發 intraday.yml）抓一次
題材成分股（data/tags_v2）與大盤的即時行情，寫成 intraday/latest.json 部署到 gh-pages，
讓盤中排程可以比對盤前題材是續強還是轉弱。

來源（依序）：
1. 證交所基本市況報導 MIS（mis.twse.com.tw）：上市 tse_、上櫃 otc_，近即時
2. Yahoo Finance（yfinance 5 分 K）：MIS 抓不到的股票才用，報價可能延遲約 20 分鐘

輸出格式：
{
  "generated_at": "2026-12-11T12:50:31+08:00",
  "trade_date": "2026-12-11",
  "sources": {"mis": 170, "yfinance": 2},
  "index": {"TAIEX": {...}, "TPEX": {...}},
  "themes": [{"theme_id": "cowos", "theme_name": "CoWoS/先進封裝", "members": 12,
              "quoted": 12, "avg_change_pct": 2.31, "median_change_pct": 1.95,
              "up": 10, "down": 2, "flat": 0}, ...],   # 依 avg_change_pct 由高到低
  "stocks": [{"code": "2330", "name": "台積電", "market": "tse", "price": 1085.0,
              "prev_close": 1080.0, "change_pct": 0.46, "open": ..., "high": ..., "low": ...,
              "volume": 25000, "time": "12:49:55", "source": "mis",
              "themes": ["cowos", "cpo"]}, ...],
  "missing": ["9999"]
}
volume 單位：張（MIS 為累積成交張數；yfinance 為當日累計股數 ÷ 1000）。

非交易日（行情日期不是今天）預設不輸出檔案，workflow 就不部署。
手動測試：python -m modules.intraday_quotes --output out [--allow-stale]
"""
import argparse
import csv
import json
import os
import statistics
import time
from datetime import datetime

import requests

from .config import TPE_TZ
from .logger import get_logger

logger = get_logger(__name__)

MIS_INDEX_URL = "https://mis.twse.com.tw/stock/index.jsp"
MIS_QUOTE_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
REQUEST_TIMEOUT = 20
MIS_BATCH = 50
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

TAGS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "tags_v2")

# MIS 指數代碼 → 輸出名稱；yfinance 只有加權指數
MIS_INDEXES = {"tse_t00.tw": "TAIEX", "otc_o00.tw": "TPEX"}
YF_INDEXES = {"^TWII": "TAIEX"}


# ── 題材成分股 ──────────────────────────────────────────────────────────

def load_theme_members(tags_dir: str = TAGS_DIR):
    """
    讀 tags_v2，只取 status=active 的題材。

    Returns:
        themes: {theme_id: theme_name}
        members: {theme_id: [code, ...]}
        names: {code: name}
    """
    themes = {}
    with open(os.path.join(tags_dir, "themes.csv"), encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if (row.get("status") or "").strip() == "active":
                themes[row["theme_id"].strip()] = row["theme_name"].strip()

    members, names = {}, {}
    with open(os.path.join(tags_dir, "theme_members.csv"), encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            tid = (row.get("theme_id") or "").strip()
            code = (row.get("code") or "").strip()
            if tid not in themes or not code:
                continue
            if code not in members.setdefault(tid, []):
                members[tid].append(code)
            names.setdefault(code, (row.get("name") or "").strip())
    return themes, members, names


# ── 共用工具 ────────────────────────────────────────────────────────────

def _num(value):
    """MIS 的數字欄位可能是 "-"、"" 或 "1085.0000"；無效回 None"""
    try:
        v = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _first_level(value):
    """MIS 五檔欄位 "1085.0000_1080.0000_..." 取第一檔"""
    if not value:
        return None
    return _num(str(value).split("_")[0])


def _change_pct(price, prev):
    if price is None or prev is None:
        return None
    return round((price - prev) / prev * 100, 2)


# ── 來源 1：證交所 MIS ──────────────────────────────────────────────────

def parse_mis_item(item: dict) -> dict:
    """
    解析 MIS getStockInfo 的一筆 msgArray。

    z（最近成交價）在該次快照沒有成交時是 "-"，改用最佳買價、再不行用最佳賣價，
    並在 price_from 標註，方便判斷這個價格的可信度。
    """
    price, price_from = _num(item.get("z")), "trade"
    if price is None:
        price, price_from = _first_level(item.get("b")), "bid"
    if price is None:
        price, price_from = _first_level(item.get("a")), "ask"
    if price is None:
        price_from = None

    prev = _num(item.get("y"))
    d = str(item.get("d") or "")
    trade_date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else None
    volume = _num(item.get("v"))

    return {
        "code": str(item.get("c") or "").strip(),
        "name": str(item.get("n") or "").strip(),
        "market": str(item.get("ex") or "").strip(),
        "price": price,
        "prev_close": prev,
        "change_pct": _change_pct(price, prev),
        "open": _num(item.get("o")),
        "high": _num(item.get("h")),
        "low": _num(item.get("l")),
        "volume": int(volume) if volume is not None else 0,
        "trade_date": trade_date,
        "time": str(item.get("t") or "").strip() or None,
        "price_from": price_from,
        "source": "mis",
    }


def _mis_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(_HEADERS)
    try:
        # MIS 要先拿到首頁的 session cookie，否則 API 可能回空的 msgArray
        s.get(MIS_INDEX_URL, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as e:
        logger.warning(f"⚠️ MIS 首頁連線失敗：{e}")
    return s


def _mis_query(session: requests.Session, channels: list) -> list:
    """一次查多個 ex_ch（例如 tse_2330.tw），回傳解析後的清單；失敗回空清單"""
    out = []
    for i in range(0, len(channels), MIS_BATCH):
        batch = channels[i:i + MIS_BATCH]
        params = {"ex_ch": "|".join(batch), "json": "1", "delay": "0",
                  "_": str(int(time.time() * 1000))}
        try:
            r = session.get(MIS_QUOTE_URL, params=params, timeout=REQUEST_TIMEOUT)
            r.raise_for_status()
            payload = r.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning(f"⚠️ MIS 查詢失敗（{len(batch)} 檔）：{e}")
            continue
        for item in payload.get("msgArray") or []:
            out.append(parse_mis_item(item))
        time.sleep(0.5)
    return out


def fetch_mis(codes: list, session: requests.Session = None):
    """
    先全部用上市 tse_ 查，查不到的再用上櫃 otc_ 查。

    Returns:
        stocks: {code: quote}
        indexes: {"TAIEX": quote, "TPEX": quote}
    """
    session = session or _mis_session()
    stocks = {}
    for q in _mis_query(session, [f"tse_{c}.tw" for c in codes]):
        if q["code"] in codes and q["price"] is not None:
            stocks[q["code"]] = q
    rest = [c for c in codes if c not in stocks]
    if rest:
        for q in _mis_query(session, [f"otc_{c}.tw" for c in rest]):
            if q["code"] in rest and q["price"] is not None:
                stocks[q["code"]] = q

    indexes = {}
    for ch, label in MIS_INDEXES.items():
        res = _mis_query(session, [ch])
        if res and res[0]["price"] is not None:
            indexes[label] = res[0]
    return stocks, indexes


# ── 來源 2：Yahoo Finance（備援）────────────────────────────────────────

def quote_from_bars(code: str, bars, market: str) -> dict:
    """
    從 yfinance 的 5 分 K（DatetimeIndex，含前幾天）算出盤中報價：
    今天最後一根的收盤價 = 現價、前一個交易日最後一根收盤價 = 昨收。
    """
    import pandas as pd

    df = bars.dropna(subset=["Close"])
    if df.empty:
        return None
    idx = df.index
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    idx = idx.tz_convert("Asia/Taipei")
    df = df.set_axis(idx)
    dates = sorted(set(idx.date))
    today = dates[-1]
    today_df = df[idx.date == today]
    prev_df = df[idx.date < today]

    price = float(today_df["Close"].iloc[-1])
    prev = float(prev_df["Close"].iloc[-1]) if not prev_df.empty else None
    volume = today_df["Volume"].sum() if "Volume" in today_df else 0
    return {
        "code": code,
        "name": "",
        "market": market,
        "price": round(price, 2),
        "prev_close": round(prev, 2) if prev else None,
        "change_pct": _change_pct(price, prev),
        "open": round(float(today_df["Open"].iloc[0]), 2),
        "high": round(float(today_df["High"].max()), 2),
        "low": round(float(today_df["Low"].min()), 2),
        "volume": int(round(float(volume) / 1000)) if pd.notna(volume) else 0,
        "trade_date": today.isoformat(),
        "time": today_df.index[-1].strftime("%H:%M:%S"),
        "price_from": "trade",
        "source": "yfinance",
    }


def _yf_download(tickers: list):
    import yfinance as yf

    return yf.download(
        tickers=" ".join(tickers), period="5d", interval="5m",
        group_by="ticker", auto_adjust=False, progress=False, threads=True,
    )


def fetch_yf(codes: list, include_index: bool = True):
    """MIS 沒拿到的股票用 yfinance 補：先試 .TW，沒有的再試 .TWO（同 stock_data.py）"""
    stocks, indexes = {}, {}

    def collect(df, ticker_of, wanted, market):
        if df is None or getattr(df, "empty", True):
            return
        for c in wanted:
            t = ticker_of(c)
            if t not in df:
                continue
            try:
                q = quote_from_bars(c, df[t], market)
            except Exception as e:  # 單檔資料異常不影響其他
                logger.debug(f"yfinance {t} 解析失敗：{e}")
                continue
            if q:
                stocks[c] = q

    if codes:
        try:
            collect(_yf_download([f"{c}.TW" for c in codes]), lambda c: f"{c}.TW", codes, "tse")
        except Exception as e:
            logger.warning(f"⚠️ yfinance (.TW) 失敗：{e}")
        rest = [c for c in codes if c not in stocks]
        if rest:
            try:
                collect(_yf_download([f"{c}.TWO" for c in rest]), lambda c: f"{c}.TWO", rest, "otc")
            except Exception as e:
                logger.warning(f"⚠️ yfinance (.TWO) 失敗：{e}")

    if include_index:
        for ticker, label in YF_INDEXES.items():
            try:
                df = _yf_download([ticker])
                bars = df[ticker] if ticker in df else df
                q = quote_from_bars(label, bars, "index")
                if q:
                    indexes[label] = q
            except Exception as e:
                logger.warning(f"⚠️ yfinance {ticker} 失敗：{e}")
    return stocks, indexes


# ── 組合輸出 ────────────────────────────────────────────────────────────

def summarize_themes(themes: dict, members: dict, stocks: dict) -> list:
    """每個題材的等權平均漲跌幅與漲跌家數，依平均漲幅由高到低排序"""
    rows = []
    for tid, tname in themes.items():
        codes = members.get(tid, [])
        chg = [stocks[c]["change_pct"] for c in codes
               if c in stocks and stocks[c]["change_pct"] is not None]
        rows.append({
            "theme_id": tid,
            "theme_name": tname,
            "members": len(codes),
            "quoted": len(chg),
            "avg_change_pct": round(sum(chg) / len(chg), 2) if chg else None,
            "median_change_pct": round(statistics.median(chg), 2) if chg else None,
            "up": sum(1 for x in chg if x > 0),
            "down": sum(1 for x in chg if x < 0),
            "flat": sum(1 for x in chg if x == 0),
        })
    rows.sort(key=lambda r: (r["avg_change_pct"] is None, -(r["avg_change_pct"] or 0)))
    return rows


def build_payload(themes, members, names, stocks, indexes, now_tpe: datetime) -> dict:
    code_themes = {}
    for tid, codes in members.items():
        for c in codes:
            code_themes.setdefault(c, []).append(tid)

    all_codes = sorted(code_themes)
    stock_rows = []
    for c in all_codes:
        if c not in stocks:
            continue
        q = dict(stocks[c])
        q["name"] = q.get("name") or names.get(c, "")
        q["themes"] = code_themes[c]
        stock_rows.append(q)

    dates = [q["trade_date"] for q in list(stocks.values()) + list(indexes.values()) if q.get("trade_date")]
    trade_date = max(dates) if dates else None
    sources = {}
    for q in stocks.values():
        sources[q["source"]] = sources.get(q["source"], 0) + 1

    return {
        "generated_at": now_tpe.isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "sources": sources,
        "index": indexes,
        "themes": summarize_themes(themes, members, stocks),
        "stocks": stock_rows,
        "missing": [c for c in all_codes if c not in stocks],
    }


def run(output_dir: str, allow_stale: bool = False, now_tpe: datetime = None,
        fetch_primary=fetch_mis, fetch_fallback=fetch_yf):
    """
    抓行情並寫 <output_dir>/intraday/latest.json。

    Returns:
        寫出的檔案路徑；非交易日（行情日期不是今天）且未加 allow_stale 時回 None
    """
    now_tpe = now_tpe or datetime.now(TPE_TZ)
    themes, members, names = load_theme_members()
    codes = sorted({c for cs in members.values() for c in cs})
    logger.info(f"題材 {len(themes)} 個、成分股 {len(codes)} 檔")

    stocks, indexes = {}, {}
    try:
        stocks, indexes = fetch_primary(codes)
    except Exception as e:
        logger.warning(f"⚠️ MIS 整體失敗，全部改用 yfinance：{e}")
    logger.info(f"MIS 取得 {len(stocks)} / {len(codes)} 檔")

    missing = [c for c in codes if c not in stocks]
    if missing or "TAIEX" not in indexes:
        fb_stocks, fb_indexes = fetch_fallback(missing, include_index="TAIEX" not in indexes)
        stocks.update(fb_stocks)
        for k, v in fb_indexes.items():
            indexes.setdefault(k, v)
        logger.info(f"yfinance 補回 {len(fb_stocks)} 檔")

    payload = build_payload(themes, members, names, stocks, indexes, now_tpe)
    today = now_tpe.date().isoformat()
    if payload["trade_date"] != today and not allow_stale:
        logger.info(f"行情日期 {payload['trade_date']} 不是今天 {today}（休市或抓不到），不輸出")
        return None

    out_dir = os.path.join(output_dir, "intraday")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "latest.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    logger.info(f"✅ 已寫出 {path}：{len(payload['stocks'])} 檔、缺 {len(payload['missing'])} 檔")
    return path


def main():
    parser = argparse.ArgumentParser(description="抓題材成分股盤中行情快照")
    parser.add_argument("--output", default="out", help="輸出目錄（預設 out，檔案在 out/intraday/latest.json）")
    parser.add_argument("--allow-stale", action="store_true",
                        help="行情日期不是今天也照樣輸出（手動測試用）")
    args = parser.parse_args()
    path = run(args.output, allow_stale=args.allow_stale)
    print(json.dumps({"written": path}, ensure_ascii=False))


if __name__ == "__main__":
    main()
