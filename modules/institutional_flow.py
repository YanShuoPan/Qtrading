"""
全市場三大法人買賣超匯出模組

每個交易日用官方 API 各打一次 request，取得全部上市、上櫃股票的三大法人買賣超，
寫成 docs/institutional/<YYYY-MM-DD>.json 部署到 gh-pages，供族群資金流分析使用
（例如盤前日報的族群輪動圖）。與 finmind_data.py 只抓選股結果不同，這裡是全市場。

來源：
- 上市：TWSE T86（三大法人買賣超日報，selectType=ALLBUT0999）
- 上櫃：TPEx 三大法人買賣明細（dailyTrade，sect=EW）

輸出格式（單位：張，股數 ÷ 1000 四捨五入）：
{
  "date": "2026-12-09",
  "unit": "張",
  "fields": ["foreign", "trust", "dealer", "total"],
  "sources": {"twse": 1050, "tpex": 820},
  "data": {"2330": [-5120, 230, -310, -5200], ...}
}
foreign 含外資自營商；dealer 為自營商合計（自行買賣＋避險）；total 為三大法人合計。

回補歷史：python -m modules.institutional_flow --days 30 --output docs
"""
import argparse
import json
import os
import time
from datetime import date, datetime, timedelta, timezone

import requests

from .logger import get_logger
from .twse_daily import latest_closed_trading_day

logger = get_logger(__name__)

TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86"
TPEX_INSTI_URL = "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"
REQUEST_TIMEOUT = 30
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
FIELDS = ["foreign", "trust", "dealer", "total"]
OUT_SUBDIR = "institutional"


def _num(value) -> float:
    """解析千分位數字字串；無值回傳 0"""
    s = str(value if value is not None else "").strip().replace(",", "")
    if not s or s in ("--", "-", "---"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _find_col(fields: list, include: list, exclude: tuple = ()) -> int | None:
    """找出欄名同時含 include 全部字串、且不含 exclude 任一字串的第一欄"""
    for i, name in enumerate(fields):
        n = str(name).replace(" ", "")
        if all(k in n for k in include) and not any(k in n for k in exclude):
            return i
    return None


def _rows_to_flow(fields: list, data: list, code_keys: tuple) -> dict:
    """
    依欄名把官方表格轉成 {代號: [外資, 投信, 自營商, 合計]}（單位：股）

    兩個來源的欄名寫法不同，因此用關鍵字比對而非固定位置：
    - 外資：優先取「外資及陸資」合計欄（含外資自營商）；沒有時以
      「外陸資買賣超(不含外資自營商)」＋「外資自營商買賣超」相加
    - 自營商：取不含「自行買賣」「避險」的合計欄
    """
    code_i = next((i for i, f in enumerate(fields) if str(f).strip() in code_keys), None)
    total_i = _find_col(fields, ["三大法人", "買賣超"])
    trust_i = _find_col(fields, ["投信", "買賣超"])
    dealer_i = _find_col(fields, ["自營商", "買賣超"], exclude=("外資", "自行買賣", "避險"))
    foreign_all_i = _find_col(fields, ["外資", "買賣超"], exclude=("不含", "自營商"))
    foreign_ex_i = _find_col(fields, ["外", "陸資", "買賣超", "不含"])
    foreign_dealer_i = _find_col(fields, ["外資自營商", "買賣超"], exclude=("不含",))
    if code_i is None or total_i is None or trust_i is None:
        logger.warning(f"⚠️ 法人表格欄位無法辨識：{fields}")
        return {}

    out = {}
    for r in data:
        if len(r) < len(fields):
            continue
        code = str(r[code_i]).strip()
        if not code:
            continue
        if foreign_all_i is not None:
            foreign = _num(r[foreign_all_i])
        else:
            foreign = (_num(r[foreign_ex_i]) if foreign_ex_i is not None else 0) + \
                      (_num(r[foreign_dealer_i]) if foreign_dealer_i is not None else 0)
        trust = _num(r[trust_i])
        dealer = _num(r[dealer_i]) if dealer_i is not None else 0.0
        out[code] = [foreign, trust, dealer, _num(r[total_i])]
    return out


def parse_twse_t86(payload: dict, trade_date: date) -> dict:
    """解析 TWSE T86 回應；日期不符或非交易日回傳空"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        return {}
    if str(payload.get("date", "")).strip() not in ("", trade_date.strftime("%Y%m%d")):
        return {}
    fields, data = payload.get("fields"), payload.get("data")
    if not fields or not data:
        for t in payload.get("tables", []):
            if t.get("fields") and t.get("data"):
                fields, data = t["fields"], t["data"]
                break
    if not fields or not data:
        return {}
    return _rows_to_flow(fields, data, ("證券代號",))


def parse_tpex_insti(payload: dict, trade_date: date) -> dict:
    """解析 TPEx 三大法人買賣明細回應；日期不符或非交易日回傳空"""
    if not isinstance(payload, dict) or str(payload.get("stat", "")).lower() != "ok":
        return {}
    got = str(payload.get("date", "")).replace("/", "").strip()
    if got and got != trade_date.strftime("%Y%m%d"):
        return {}
    for t in payload.get("tables", []):
        fields, data = t.get("fields"), t.get("data")
        if not fields or not data:
            continue
        if len(fields) == len(TPEX_FLAT_FIELDS) and [str(f).strip() for f in fields] == TPEX_FLAT_FIELDS:
            return _tpex_flat_to_flow(data)
        return _rows_to_flow(fields, data, ("代號", "證券代號"))
    return {}


# TPEx 新版網站的欄名不帶類別（類別寫在另一列表頭），只能依位置：
# 外資不含自營商(2-4)、外資自營商(5-7)、外資及陸資合計(8-10)、投信(11-13)、
# 自營商自行買賣(14-16)、自營商避險(17-19)、自營商合計(20-22)、三大法人合計(23)
TPEX_FLAT_FIELDS = ["代號", "名稱"] + ["買進股數", "賣出股數", "買賣超股數"] * 7 + ["三大法人買賣超股數合計"]
_TPEX_POS = {"foreign": 10, "trust": 13, "dealer": 22, "total": 23}


def _tpex_flat_to_flow(data: list) -> dict:
    """依位置解析 TPEx 表格，並以「外資＋投信＋自營商＝合計」檢查欄位順序沒有變"""
    out, ok = {}, 0
    for r in data:
        if len(r) < len(TPEX_FLAT_FIELDS) or not str(r[0]).strip():
            continue
        vals = [_num(r[_TPEX_POS[k]]) for k in FIELDS]
        if abs(vals[0] + vals[1] + vals[2] - vals[3]) <= 1000:
            ok += 1
        out[str(r[0]).strip()] = vals
    if out and ok < len(out) * 0.95:
        logger.warning(f"⚠️ TPEx 欄位順序可能改變（{ok}/{len(out)} 檔加總相符），不採用")
        return {}
    return out


def _get_json(url: str, params: dict):
    resp = requests.get(url, params=params, timeout=REQUEST_TIMEOUT, headers=_HEADERS)
    resp.raise_for_status()
    return resp.json()


def fetch_institutional_all(trade_date: date) -> tuple[dict, dict]:
    """
    取得指定交易日全市場三大法人買賣超（單位：股）

    Returns:
        (data, sources)：data 為 {代號: [外資, 投信, 自營商, 合計]}；
        sources 為各來源筆數，任一來源失敗只記警告、不中斷
    """
    data, sources = {}, {"twse": 0, "tpex": 0}
    try:
        twse = parse_twse_t86(_get_json(TWSE_T86_URL, {
            "date": trade_date.strftime("%Y%m%d"), "selectType": "ALLBUT0999", "response": "json"}), trade_date)
        data.update(twse)
        sources["twse"] = len(twse)
    except Exception as e:
        logger.warning(f"⚠️ TWSE T86 取得失敗: {e}")
    try:
        tpex = parse_tpex_insti(_get_json(TPEX_INSTI_URL, {
            "type": "Daily", "sect": "EW", "date": trade_date.strftime("%Y/%m/%d"), "response": "json"}), trade_date)
        data.update(tpex)
        sources["tpex"] = len(tpex)
    except Exception as e:
        logger.warning(f"⚠️ TPEx 法人資料取得失敗: {e}")
    return data, sources


def export_institutional(trade_date: date, output_dir: str = "docs") -> int:
    """
    抓取並寫出 <output_dir>/institutional/<日期>.json

    Returns:
        int: 寫出的股票數；非交易日或兩個來源都失敗時為 0（不產檔）
    """
    data, sources = fetch_institutional_all(trade_date)
    if not data:
        logger.info(f"ℹ️ {trade_date} 沒有法人資料（非交易日或來源失敗），不產檔")
        return 0
    out_dir = os.path.join(output_dir, OUT_SUBDIR)
    os.makedirs(out_dir, exist_ok=True)
    payload = {
        "date": trade_date.isoformat(), "unit": "張", "fields": FIELDS, "sources": sources,
        "data": {code: [round(v / 1000) for v in vals] for code, vals in sorted(data.items())},
    }
    path = os.path.join(out_dir, f"{trade_date.isoformat()}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
    logger.info(f"✅ 法人買賣超已寫出 {path}：上市 {sources['twse']}、上櫃 {sources['tpex']} 檔")
    return len(data)


def backfill(days: int, output_dir: str = "docs", now_tpe: datetime | None = None, pause: float = 3.0) -> list:
    """往回補最近 days 個有資料的交易日（每天 2 個 request，中間暫停避免被官方限流）"""
    now_tpe = now_tpe or datetime.now(timezone(timedelta(hours=8)))
    day = latest_closed_trading_day(now_tpe)
    done, tried = [], 0
    while len(done) < days and tried < days * 2 + 10:
        tried += 1
        if day.weekday() < 5:
            if export_institutional(day, output_dir):
                done.append(day.isoformat())
            time.sleep(pause)
        day -= timedelta(days=1)
    return done


def main():
    parser = argparse.ArgumentParser(description="匯出全市場三大法人買賣超")
    parser.add_argument("--days", type=int, default=1, help="往回補幾個交易日（預設 1，只抓最近一個交易日）")
    parser.add_argument("--output", default="docs", help="輸出目錄（預設 docs）")
    args = parser.parse_args()
    done = backfill(args.days, args.output)
    print(json.dumps({"exported": done}, ensure_ascii=False))


if __name__ == "__main__":
    main()
