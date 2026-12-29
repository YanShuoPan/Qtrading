"""
台股盤前日報：從 gh-pages 上現成的資料算出觀察名單、族群強弱、成分股與族群輪動

輸入都是 repo 自己的產物，不連網：
- gh-pages  chart_data/<代號>.json（daily.yml）、data/<日期>/*.txt（選股名單）、tide/data.json（tide_alert.yml）
- main      backtest/stock_industry.json、data/tags_v2/
- premarket-data 分支的網路整理資料（處置股用來排除觀察名單；其餘原樣複製成站上備份）

輸出（部署到 gh-pages 的 premarket/）：
    index.html        static/premarket.html
    report.json       {"data_date", "generated_at", "trade_dates", "taiex", "watch", "sectors", "members", "rrg"}
    web/<資料集>.json  premarket-data 的備份，頁面讀不到分支時才用

daily 與 tide 的資料日期不一致（其中一個還沒跑）時不輸出，workflow 就不部署。
執行：python -m modules.premarket_report --pages pages --web web --output out
"""
import argparse
import csv
import json
import logging
import re
import shutil
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import fmean, median

from .config import TPE_TZ
from .logger import get_logger
from .premarket_web import load_valid

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parent.parent

TOP_THEMES = 10          # 題材取前幾名
TOP_INDUSTRIES = 8       # 產業取前幾名
THEME_MIN_N = 3          # 題材至少要有幾檔有資料
INDUSTRY_MIN_N = 5       # 產業至少檔數
WATCH_VMA20 = 1000       # 觀察名單：20 日均量門檻（張）
GROUP_VMA20 = 500        # 族群計算：20 日均量門檻（張）
MIN_PRICE = 10
TOP_WATCH = 10
MIN_DAYS = 66            # 季線與其 5 日前的值都要算得出來
RRG_LOOKBACK = 20        # 輪動圖：相對強弱回看天數
RRG_MOMENTUM = 5         # 輪動圖：強弱變化天數
RRG_TRAIL = 10           # 輪動圖：尾線天數
RRG_INDUSTRIES = 15      # 輪動圖：產業取成交金額前幾大

# chart_data 的 days 欄位：[日期, 開, 高, 低, 收, 量(張), ...]
DATE, CLOSE, VOLUME = 0, 4, 5


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ── 讀取 ────────────────────────────────────────────────────────────────

def load_stocks(pages: Path) -> dict:
    """{代號: {"name", "days"}}，去掉開高低收量有缺的日子"""
    stocks = {}
    for path in sorted((pages / "chart_data").glob("*.json")):
        d = _read_json(path)
        days = [r for r in d.get("days", []) if None not in r[:6]]
        if days:
            stocks[d["code"]] = {"name": d["name"], "days": days}
    return stocks


def load_picks(pages: Path, date: str) -> tuple[set, set]:
    """當日選股名單：(有機會噴, 熱門題材) 的代號"""
    picks, hot = set(), set()
    folder = pages / "data" / date
    if folder.is_dir():
        for path in folder.glob("*.txt"):
            codes = re.findall(r"^(\d{4,6}[A-Z]?)\s", path.read_text(encoding="utf-8"), re.M)
            (hot if path.name.startswith("熱門題材") else picks).update(codes)
    return picks, hot


def load_themes(tags_dir: Path) -> tuple[dict, list[dict]]:
    """({theme_id: 名稱}（只取 active）, 成分股列)"""
    with open(tags_dir / "themes.csv", encoding="utf-8-sig", newline="") as f:
        names = {t["theme_id"]: t["theme_name"] for t in csv.DictReader(f) if t.get("status", "active") == "active"}
    with open(tags_dir / "theme_members.csv", encoding="utf-8-sig", newline="") as f:
        members = [m for m in csv.DictReader(f) if m["theme_id"] in names]
    return names, members


# ── 計算 ────────────────────────────────────────────────────────────────

def stock_metrics(code: str, stock: dict, industry: dict) -> dict:
    c = [r[CLOSE] for r in stock["days"]]
    v = [r[VOLUME] for r in stock["days"]]
    vma20 = fmean(v[-21:-1])
    ma5, ma20, ma60, ma60_prev = fmean(c[-5:]), fmean(c[-20:]), fmean(c[-60:]), fmean(c[-65:-5])
    pct = (c[-1] / c[-2] - 1) * 100
    info = industry.get(code, {})
    return {
        "code": code, "name": stock["name"], "industry": info.get("fine") or info.get("coarse") or "其他",
        "close": c[-1], "pct": pct, "ret5": (c[-1] / c[-6] - 1) * 100, "ret20": (c[-1] / c[-21] - 1) * 100,
        "vma20": vma20, "vol_ratio": v[-1] / vma20 if vma20 else 0,
        "above20": c[-1] >= ma20, "above60": c[-1] >= ma60,
        "breakout": v[-1] >= 2 * vma20 and c[-1] > max(c[-21:-1]) and c[-1] > c[-2],
        "aligned": ma5 > ma20 > ma60 > ma60_prev,
        "weak": c[-1] < ma20 or pct <= -5,
    }


def build_watch(rows: list[dict], twii_ret20: float, picks: set, hot: set, disposal: set) -> list[dict]:
    """觀察名單：技術面至少中一項，加上 Qtrading 名單交叉比對，總分 2 分以上"""
    liquid = [r for r in rows if r["vma20"] >= WATCH_VMA20]
    ranked = sorted(r["ret20"] for r in liquid)
    strong = ranked[int(len(ranked) * 0.9)] if ranked else float("inf")
    watch = []
    for r in liquid:
        if r["code"] in disposal or r["weak"]:
            continue
        tech = [(2, f"帶量突破 20 日高（量 {r['vol_ratio']:.1f} 倍）", r["breakout"]),
                (1, "均線多頭排列", r["aligned"]),
                (1, "相對強度前 10%", r["ret20"] >= strong)]
        lists = [(1, "Qtrading 有機會噴", r["code"] in picks), (1, "熱門題材", r["code"] in hot)]
        hits = [(pts, why) for pts, why, hit in tech + lists if hit]
        score = sum(pts for pts, _ in hits)
        if score < 2 or not any(hit for *_, hit in tech):
            continue
        watch.append({"code": r["code"], "name": r["name"], "industry": r["industry"],
                      "close": round(r["close"], 2), "pct": round(r["pct"], 2), "vol_ratio": round(r["vol_ratio"], 2),
                      "rs20": round(r["ret20"] - twii_ret20, 2), "score": score,
                      "reason": "、".join(why for _, why in hits)})
    watch.sort(key=lambda w: (-w["score"], -w["rs20"]))
    return [{"rank": i, **w} for i, w in enumerate(watch[:TOP_WATCH], 1)]


def group_stats(kind: str, groups: dict, min_n: int) -> list[dict]:
    """各族群的漲幅中位數（避免被單一飆股拉高），依 5 日漲幅排序"""
    stats = [{"kind": kind, "sector": name, "n": len(g),
              "ret1": round(median(r["pct"] for r in g), 2), "ret5": round(median(r["ret5"] for r in g), 2),
              "up_ratio": round(sum(r["pct"] > 0 for r in g) / len(g) * 100),
              "above20_ratio": round(sum(r["above20"] for r in g) / len(g) * 100)}
             for name, g in groups.items() if len(g) >= min_n]
    return sorted(stats, key=lambda s: -s["ret5"])


def quadrant(x: float, y: float) -> str:
    if x >= 0:
        return "領先" if y >= 0 else "轉弱"
    return "改善" if y >= 0 else "落後"


def rrg_trail(group_days: list[list], twii: dict, dates: list[str]) -> list[dict]:
    """族群輪動軌跡。x = 族群 20 日報酬 − 加權指數 20 日報酬（百分點），y = x 這 5 天的變化，
    amt = 20 日均成交金額（億）。族群報酬用成分股每日漲跌的中位數連乘。"""
    by_date = [{r[DATE]: r for r in days} for days in group_days]
    level, amounts = [1.0], []
    for prev, cur in zip([None] + dates, dates):
        if prev:
            rets = [b[cur][CLOSE] / b[prev][CLOSE] - 1 for b in by_date if cur in b and prev in b]
            level.append(level[-1] * (1 + (median(rets) if rets else 0)))
        amounts.append(sum(b[cur][CLOSE] * b[cur][VOLUME] for b in by_date if cur in b) / 1e5)  # 張×價×1000 → 億
    lb = RRG_LOOKBACK
    x = [None] * lb + [(level[i] / level[i - lb] - twii[dates[i]] / twii[dates[i - lb]]) * 100
                       for i in range(lb, len(dates))]
    return [{"d": dates[i], "x": round(x[i], 2), "y": round(x[i] - x[i - RRG_MOMENTUM], 2),
             "amt": round(fmean(amounts[max(0, i - 19):i + 1]), 1)}
            for i in range(len(dates) - RRG_TRAIL, len(dates))]


def member_row(sector: dict, r: dict, segment: str, twii_ret20: float, tags: list[str]) -> dict:
    trend = "跌破月線" if not r["above20"] else "站上季線" if r["above60"] else "站上月線"
    return {"kind": sector["kind"], "sector": sector["sector"], "segment": segment, "code": r["code"],
            "name": r["name"], "close": round(r["close"], 2), "pct": round(r["pct"], 2), "ret5": round(r["ret5"], 2),
            "rs20": round(r["ret20"] - twii_ret20, 2), "vol_ratio": round(r["vol_ratio"], 2),
            "trend": trend, "tags": "、".join(tags)}


def build_report(pages: Path, disposal: set = frozenset(), root: Path = ROOT) -> dict | None:
    """算出整份 report；daily 與 tide 的資料日期不一致時回傳 None"""
    stocks = load_stocks(pages)
    if not stocks:
        logger.warning("chart_data 沒有任何股票，略過")
        return None
    latest = Counter(s["days"][-1][DATE] for s in stocks.values()).most_common(1)[0][0]
    candles = _read_json(pages / "tide" / "data.json")["candles"]
    if candles[-1]["t"] != latest:
        logger.warning(f"個股資料到 {latest}、加權指數到 {candles[-1]['t']}，等兩邊都更新再產生")
        return None

    twii = {c["t"]: c["c"] for c in candles}
    close, prev = candles[-1]["c"], candles[-2]["c"]
    twii_ret20 = (close / candles[-21]["c"] - 1) * 100
    industry = _read_json(root / "backtest" / "stock_industry.json")
    picks, hot = load_picks(pages, latest)

    metrics = {code: stock_metrics(code, s, industry) for code, s in stocks.items()
               if s["days"][-1][DATE] == latest and len(s["days"]) >= MIN_DAYS}
    rows = [r for r in metrics.values() if r["vma20"] >= GROUP_VMA20 and r["close"] >= MIN_PRICE]
    watch = build_watch(rows, twii_ret20, picks, hot, disposal)

    # 題材（data/tags_v2 自訂標籤，不設均量門檻）與產業（細分類）
    theme_names, theme_members = load_themes(root / "data" / "tags_v2")
    groups = {"題材": defaultdict(list), "產業": defaultdict(list)}
    segments = {}
    for m in theme_members:
        if m["code"] in metrics:
            name = theme_names[m["theme_id"]]
            groups["題材"][name].append(metrics[m["code"]])
            segments[name, m["code"]] = m.get("segment") or ""
    for r in rows:
        if r["industry"] != "其他":
            groups["產業"][r["industry"]].append(r)
    themes = group_stats("題材", groups["題材"], THEME_MIN_N)
    industries = group_stats("產業", groups["產業"], INDUSTRY_MIN_N)

    # 輪動圖：全部題材＋成交金額前幾大產業
    longest = max(metrics, key=lambda c: len(stocks[c]["days"]))
    dates = [r[DATE] for r in stocks[longest]["days"] if r[DATE] in twii]
    dates = dates[-(RRG_LOOKBACK + RRG_MOMENTUM + RRG_TRAIL):]
    turnover = {s["sector"]: sum(r["vma20"] * r["close"] for r in groups["產業"][s["sector"]]) for s in industries}
    biggest = sorted(industries, key=lambda s: -turnover[s["sector"]])[:RRG_INDUSTRIES]
    rrg = []
    for s in themes + biggest:
        trail = rrg_trail([stocks[r["code"]]["days"] for r in groups[s["kind"]][s["sector"]]], twii, dates)
        rrg.append({"kind": s["kind"], "sector": s["sector"], "n": s["n"],
                    "quad": quadrant(trail[-1]["x"], trail[-1]["y"]), "trail": trail})
    quads = {(g["kind"], g["sector"]): g["quad"] for g in rrg}

    sectors = [{"rank": i, **s, "quad": quads.get((s["kind"], s["sector"]), "")}
               for top in (themes[:TOP_THEMES], industries[:TOP_INDUSTRIES]) for i, s in enumerate(top, 1)]
    watch_codes = {w["code"] for w in watch}
    members = []
    for s in sectors:
        for r in sorted(groups[s["kind"]][s["sector"]], key=lambda r: -r["ret5"]):
            code = r["code"]
            tags = [tag for tag, hit in [
                ("帶量突破", r["breakout"]), ("多頭排列", r["aligned"]), ("觀察名單", code in watch_codes),
                ("有機會噴", code in picks), ("處置中", code in disposal), ("量少", r["vma20"] < GROUP_VMA20)] if hit]
            segment = segments.get((s["sector"], code), "") if s["kind"] == "題材" else ""
            members.append(member_row(s, r, segment, twii_ret20, tags))

    return {
        "data_date": latest,
        "generated_at": datetime.now(TPE_TZ).isoformat(timespec="seconds"),
        "trade_dates": [c["t"] for c in candles[-10:]],  # 頁面用來判斷其他資料落後幾個交易日
        "taiex": {"date": latest, "close": close, "change": round(close - prev, 2),
                  "pct": round((close / prev - 1) * 100, 2)},
        "watch": watch, "sectors": sectors, "members": members, "rrg": rrg,
    }


# ── 輸出 ────────────────────────────────────────────────────────────────

def keep_timestamp_if_same(report: dict, deployed: Path) -> dict:
    """內容跟站上的一樣就沿用原本的 generated_at，避免同一天重跑多一次沒意義的部署"""
    if deployed.exists():
        old = _read_json(deployed)
        if {**old, "generated_at": None} == {**report, "generated_at": None}:
            return old
    return report


def run(pages, web, output, root: Path = ROOT) -> bool:
    pages, out = Path(pages), Path(output) / "premarket"
    web_data, errors = load_valid(web) if web and Path(web).is_dir() else ({}, [])
    for e in errors:
        logger.warning(f"網路整理資料略過：{e}")
    report = build_report(pages, {r["code"] for r in web_data.get("disposal", [])}, root)
    if report is None:
        return False
    report = keep_timestamp_if_same(report, pages / "premarket" / "report.json")

    (out / "web").mkdir(parents=True, exist_ok=True)
    shutil.copy(root / "static" / "premarket.html", out / "index.html")
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for dataset, rows in web_data.items():
        (out / "web" / f"{dataset}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    if web_data and (Path(web) / "meta.json").exists():
        shutil.copy(Path(web) / "meta.json", out / "web" / "meta.json")
    logger.info(f"✅ 盤前日報 {report['data_date']}：觀察 {len(report['watch'])} 檔、族群 {len(report['sectors'])} 個、"
                f"成分股 {len(report['members'])} 列、網路整理資料 {len(web_data)} 份")
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")
    ap = argparse.ArgumentParser(description="產生台股盤前日報")
    ap.add_argument("--pages", required=True, help="gh-pages 的 checkout")
    ap.add_argument("--web", default="", help="premarket-data 的 checkout（沒有也能跑）")
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    run(args.pages, args.web, args.output)
