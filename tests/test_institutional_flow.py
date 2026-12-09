"""Tests for modules/institutional_flow.py — 全市場三大法人買賣超"""
import json
from datetime import date

from modules import institutional_flow as inf
from modules.institutional_flow import export_institutional, parse_tpex_insti, parse_twse_t86

TRADE_DATE = date(2026, 12, 8)

TWSE_FIELDS = [
    "證券代號", "證券名稱",
    "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)", "外陸資買賣超股數(不含外資自營商)",
    "外資自營商買進股數", "外資自營商賣出股數", "外資自營商買賣超股數",
    "投信買進股數", "投信賣出股數", "投信買賣超股數",
    "自營商買賣超股數",
    "自營商買進股數(自行買賣)", "自營商賣出股數(自行買賣)", "自營商買賣超股數(自行買賣)",
    "自營商買進股數(避險)", "自營商賣出股數(避險)", "自營商買賣超股數(避險)",
    "三大法人買賣超股數",
]

TPEX_FIELDS = [
    "代號", "名稱",
    "外資及陸資(不含外資自營商)-買進股數", "外資及陸資(不含外資自營商)-賣出股數", "外資及陸資(不含外資自營商)-買賣超股數",
    "外資自營商-買進股數", "外資自營商-賣出股數", "外資自營商-買賣超股數",
    "外資及陸資-買進股數", "外資及陸資-賣出股數", "外資及陸資-買賣超股數",
    "投信-買進股數", "投信-賣出股數", "投信-買賣超股數",
    "自營商(自行買賣)-買進股數", "自營商(自行買賣)-賣出股數", "自營商(自行買賣)-買賣超股數",
    "自營商(避險)-買進股數", "自營商(避險)-賣出股數", "自營商(避險)-買賣超股數",
    "自營商-買進股數", "自營商-賣出股數", "自營商-買賣超股數",
    "三大法人買賣超股數合計",
]


def _twse_payload(stat="OK", day="20261208"):
    row = ["2330", "台積電",
           "10,000,000", "15,000,000", "-5,000,000",
           "0", "120,000", "-120,000",
           "500,000", "270,000", "230,000",
           "-310,000",
           "100,000", "200,000", "-100,000",
           "50,000", "260,000", "-210,000",
           "-5,200,000"]
    return {"stat": stat, "date": day, "fields": TWSE_FIELDS, "data": [row]}


def _tpex_payload(day="20261208"):
    row = ["8299", "群聯",
           "1,000,000", "400,000", "600,000",
           "10,000", "0", "10,000",
           "1,010,000", "400,000", "610,000",
           "20,000", "60,000", "-40,000",
           "5,000", "0", "5,000",
           "0", "3,000", "-3,000",
           "5,000", "3,000", "2,000",
           "572,000"]
    return {"stat": "ok", "date": day, "tables": [{"fields": TPEX_FIELDS, "data": [row]}]}


def test_parse_twse_adds_foreign_dealer_to_foreign():
    out = parse_twse_t86(_twse_payload(), TRADE_DATE)
    assert out == {"2330": [-5_120_000, 230_000, -310_000, -5_200_000]}


def test_parse_twse_non_trading_day_returns_empty():
    assert parse_twse_t86({"stat": "很抱歉，沒有符合條件的資料!", "total": 0}, TRADE_DATE) == {}


def test_parse_twse_wrong_date_returns_empty():
    assert parse_twse_t86(_twse_payload(day="20261205"), TRADE_DATE) == {}


def test_parse_tpex_uses_combined_columns():
    out = parse_tpex_insti(_tpex_payload(), TRADE_DATE)
    assert out == {"8299": [610_000, -40_000, 2_000, 572_000]}


def test_parse_tpex_wrong_date_returns_empty():
    assert parse_tpex_insti(_tpex_payload(day="20261205"), TRADE_DATE) == {}


def test_unrecognised_fields_return_empty():
    payload = {"stat": "OK", "date": "20261208", "fields": ["a", "b"], "data": [["1", "2"]]}
    assert parse_twse_t86(payload, TRADE_DATE) == {}


def test_export_writes_lots(tmp_path, monkeypatch):
    def fake(url, params):
        return _twse_payload() if url == inf.TWSE_T86_URL else _tpex_payload()
    monkeypatch.setattr(inf, "_get_json", fake)
    assert export_institutional(TRADE_DATE, str(tmp_path)) == 2
    saved = json.loads((tmp_path / "institutional" / "2026-12-08.json").read_text(encoding="utf-8"))
    assert saved["fields"] == ["foreign", "trust", "dealer", "total"]
    assert saved["sources"] == {"twse": 1, "tpex": 1}
    assert saved["data"]["2330"] == [-5120, 230, -310, -5200]
    assert saved["data"]["8299"] == [610, -40, 2, 572]


def test_export_skips_when_no_data(tmp_path, monkeypatch):
    monkeypatch.setattr(inf, "_get_json", lambda url, params: {"stat": "no"})
    assert export_institutional(TRADE_DATE, str(tmp_path)) == 0
    assert not (tmp_path / "institutional").exists()


def _tpex_flat_payload(total="572,000"):
    row = ["8299", "群聯",
           "1,000,000", "400,000", "600,000",
           "10,000", "0", "10,000",
           "1,010,000", "400,000", "610,000",
           "20,000", "60,000", "-40,000",
           "5,000", "0", "5,000",
           "0", "3,000", "-3,000",
           "5,000", "3,000", "2,000",
           total]
    return {"stat": "ok", "date": "20261208", "tables": [{"fields": inf.TPEX_FLAT_FIELDS, "data": [row]}]}


def test_parse_tpex_flat_fields_by_position():
    assert parse_tpex_insti(_tpex_flat_payload(), TRADE_DATE) == {"8299": [610_000, -40_000, 2_000, 572_000]}


def test_parse_tpex_flat_rejects_when_sums_do_not_match():
    assert parse_tpex_insti(_tpex_flat_payload(total="9,999,999"), TRADE_DATE) == {}
