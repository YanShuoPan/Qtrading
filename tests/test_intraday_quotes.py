"""Tests for modules/intraday_quotes.py — 盤中行情快照（題材檢驗用）"""
import json
from datetime import datetime

import pandas as pd

from modules.config import TPE_TZ
from modules import intraday_quotes as iq

NOW = datetime(2026, 12, 11, 12, 50, 30, tzinfo=TPE_TZ)


def _mis_item(**kw) -> dict:
    item = {
        "c": "2330", "n": "台積電", "ex": "tse", "z": "1090.0000", "y": "1080.0000",
        "o": "1082.0000", "h": "1095.0000", "l": "1078.0000", "v": "25000",
        "d": "20261211", "t": "12:50:25",
        "b": "1085.0000_1080.0000_", "a": "1090.0000_1095.0000_",
    }
    item.update(kw)
    return item


def test_parse_mis_item_trade_price():
    q = iq.parse_mis_item(_mis_item())
    assert q["code"] == "2330"
    assert q["market"] == "tse"
    assert q["price"] == 1090.0
    assert q["prev_close"] == 1080.0
    assert q["change_pct"] == 0.93
    assert q["volume"] == 25000
    assert q["trade_date"] == "2026-12-11"
    assert q["time"] == "12:50:25"
    assert q["price_from"] == "trade"


def test_parse_mis_item_no_trade_falls_back_to_bid_then_ask():
    q = iq.parse_mis_item(_mis_item(z="-"))
    assert q["price"] == 1085.0 and q["price_from"] == "bid"

    q = iq.parse_mis_item(_mis_item(z="-", b="-"))
    assert q["price"] == 1090.0 and q["price_from"] == "ask"

    q = iq.parse_mis_item(_mis_item(z="-", b="", a=""))
    assert q["price"] is None and q["change_pct"] is None


def _bars() -> pd.DataFrame:
    """兩天的 5 分 K（UTC 時間，台北 = +8）"""
    idx = pd.to_datetime([
        "2026-12-10 05:20", "2026-12-10 05:25",   # 前一日 13:20、13:25 台北
        "2026-12-11 01:00", "2026-12-11 04:45",   # 今日 09:00、12:45 台北
    ]).tz_localize("UTC")
    return pd.DataFrame({
        "Open": [99.0, 100.0, 101.0, 102.0],
        "High": [100.0, 100.5, 103.0, 104.0],
        "Low": [98.5, 99.5, 100.5, 101.5],
        "Close": [99.5, 100.0, 102.0, 103.0],
        "Volume": [1000, 2000, 300000, 200000],
    }, index=idx)


def test_quote_from_bars_uses_last_bar_today_and_prev_day_close():
    q = iq.quote_from_bars("6488", _bars(), "otc")
    assert q["trade_date"] == "2026-12-11"
    assert q["price"] == 103.0
    assert q["prev_close"] == 100.0
    assert q["change_pct"] == 3.0
    assert q["open"] == 101.0 and q["high"] == 104.0 and q["low"] == 100.5
    assert q["volume"] == 500          # 500,000 股 → 500 張
    assert q["time"] == "12:45:00"
    assert q["source"] == "yfinance"


def test_summarize_themes_sorted_by_avg_change():
    themes = {"a": "題材A", "b": "題材B", "c": "沒報價"}
    members = {"a": ["1", "2"], "b": ["2", "3"], "c": ["9"]}
    stocks = {
        "1": {"change_pct": 2.0},
        "2": {"change_pct": -1.0},
        "3": {"change_pct": 5.0},
    }
    rows = iq.summarize_themes(themes, members, stocks)
    assert [r["theme_id"] for r in rows] == ["b", "a", "c"]
    b = rows[0]
    assert b["avg_change_pct"] == 2.0 and b["up"] == 1 and b["down"] == 1 and b["quoted"] == 2
    assert rows[-1]["avg_change_pct"] is None and rows[-1]["quoted"] == 0


def _fake_members(monkeypatch):
    monkeypatch.setattr(iq, "load_theme_members", lambda: (
        {"cowos": "CoWoS/先進封裝"},
        {"cowos": ["2330", "3131"]},
        {"2330": "台積電", "3131": "弘塑"},
    ))


def test_run_writes_latest_json_with_fallback(tmp_path, monkeypatch):
    _fake_members(monkeypatch)
    mis_stock = iq.parse_mis_item(_mis_item())
    mis_index = iq.parse_mis_item(_mis_item(c="t00", n="發行量加權股價指數", z="23500.00", y="23400.00"))
    yf_calls = []

    def primary(codes):
        assert codes == ["2330", "3131"]
        return {"2330": mis_stock}, {"TAIEX": mis_index}

    def fallback(codes, include_index):
        yf_calls.append((codes, include_index))
        return {"3131": iq.quote_from_bars("3131", _bars(), "otc")}, {}

    path = iq.run(str(tmp_path), now_tpe=NOW, fetch_primary=primary, fetch_fallback=fallback)
    assert yf_calls == [(["3131"], False)]   # 只補 MIS 缺的，大盤已有不重抓

    data = json.loads(open(path, encoding="utf-8").read())
    assert path.endswith("intraday/latest.json")
    assert data["trade_date"] == "2026-12-11"
    assert data["generated_at"] == "2026-12-11T12:50:30+08:00"
    assert data["sources"] == {"mis": 1, "yfinance": 1}
    assert data["index"]["TAIEX"]["price"] == 23500.0
    assert data["missing"] == []
    by_code = {s["code"]: s for s in data["stocks"]}
    assert by_code["3131"]["name"] == "弘塑"          # yfinance 沒名稱時用 tags_v2 的
    assert by_code["2330"]["themes"] == ["cowos"]
    assert data["themes"][0]["quoted"] == 2


def test_run_skips_when_quotes_are_not_today(tmp_path, monkeypatch):
    _fake_members(monkeypatch)
    stale = iq.parse_mis_item(_mis_item(d="20261210"))

    def primary(codes):
        return {"2330": stale, "3131": dict(stale, code="3131")}, {"TAIEX": stale}

    def fallback(codes, include_index):
        raise AssertionError("不應呼叫 yfinance")

    assert iq.run(str(tmp_path), now_tpe=NOW, fetch_primary=primary, fetch_fallback=fallback) is None
    assert not (tmp_path / "intraday").exists()

    path = iq.run(str(tmp_path), now_tpe=NOW, allow_stale=True,
                  fetch_primary=primary, fetch_fallback=fallback)
    assert json.loads(open(path, encoding="utf-8").read())["trade_date"] == "2026-12-10"


def test_run_survives_mis_total_failure(tmp_path, monkeypatch):
    _fake_members(monkeypatch)

    def primary(codes):
        raise ConnectionError("blocked")

    def fallback(codes, include_index):
        assert include_index is True
        return ({c: iq.quote_from_bars(c, _bars(), "tse") for c in codes},
                {"TAIEX": iq.quote_from_bars("TAIEX", _bars(), "index")})

    path = iq.run(str(tmp_path), now_tpe=NOW, fetch_primary=primary, fetch_fallback=fallback)
    data = json.loads(open(path, encoding="utf-8").read())
    assert data["sources"] == {"yfinance": 2}
    assert "TAIEX" in data["index"]


def test_load_theme_members_reads_repo_tags():
    themes, members, names = iq.load_theme_members()
    assert themes and members
    assert set(members) <= set(themes)
    assert all(names.get(c) for cs in members.values() for c in cs)
