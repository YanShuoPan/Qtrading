"""Tests for modules/premarket_report.py、modules/premarket_web.py — 台股盤前日報"""
import csv
import json
import subprocess
from datetime import date, datetime, timedelta

import pytest

import generate_index_standalone
from modules import html_generator
from modules import premarket_report as pr
from modules import premarket_web as pw
from modules.config import TPE_TZ

N_DAYS = 80
DATES = [(date(2026, 9, 1) + timedelta(days=i)).isoformat() for i in range(N_DAYS)]
LATEST = DATES[-1]


def _days(daily_pct, volume=2000, last_volume=None, last_pct=None):
    rows, close = [], 100.0
    for i, d in enumerate(DATES):
        close *= 1 + (last_pct if last_pct is not None and i == N_DAYS - 1 else daily_pct) / 100
        vol = last_volume if last_volume and i == N_DAYS - 1 else volume
        rows.append([d, close, close, close, close, vol, None, None, "gray"])
    return rows


@pytest.fixture
def site(tmp_path):
    """假的 gh-pages（pages）與 repo（root）"""
    pages, root = tmp_path / "pages", tmp_path / "root"
    (pages / "chart_data").mkdir(parents=True)
    (pages / "tide").mkdir()
    (pages / "data" / LATEST).mkdir(parents=True)
    stocks = {
        "1001": _days(0.5, last_volume=6000),             # 帶量突破＋多頭排列
        "1002": _days(0.4, last_volume=6000),             # 同上，但列為處置股
        "1003": _days(0.5, last_volume=6000, last_pct=-6),  # 當日跌逾 5%
        "1004": _days(-0.3),
        "1005": _days(0.1, volume=100),                   # 量太少，不進產業與觀察名單
    }
    for code, days in stocks.items():
        (pages / "chart_data" / f"{code}.json").write_text(
            json.dumps({"code": code, "name": f"股{code}", "days": days}), encoding="utf-8")
    (pages / "data" / LATEST / f"熱門題材_{LATEST}.txt").write_text("1001 股1001\n", encoding="utf-8")
    _write_candles(pages, DATES)

    (root / "backtest").mkdir(parents=True)
    (root / "backtest" / "stock_industry.json").write_text(
        json.dumps({c: {"coarse": "電子", "fine": "細分類A"} for c in stocks}), encoding="utf-8")
    tags = root / "data" / "tags_v2"
    tags.mkdir(parents=True)
    _write_csv(tags / "themes.csv", ["theme_id", "theme_name", "status"],
               [["a", "題材A", "active"], ["old", "舊題材", "inactive"]])
    _write_csv(tags / "theme_members.csv", ["theme_id", "code", "segment"],
               [["a", "1001", "上游"], ["a", "1004", ""], ["a", "1005", "下游"],
                ["old", "1001", ""], ["old", "1002", ""], ["old", "1003", ""]])
    (root / "static").mkdir()
    (root / "static" / "premarket.html").write_text("<html></html>", encoding="utf-8")
    return pages, root


def _write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([header, *rows])


def _write_candles(pages, dates):
    candles = [{"t": d, "c": 20000.0 + 10 * i} for i, d in enumerate(dates)]
    (pages / "tide" / "data.json").write_text(json.dumps({"candles": candles}), encoding="utf-8")


def _web(folder, **datasets):
    folder.mkdir(exist_ok=True)
    for name, rows in datasets.items():
        (folder / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return folder


DISPOSAL = [{"code": "1002", "name": "股1002", "period": "11/18–12/01", "round": "第一次處置", "interval": "每五分鐘"}]
FLOWS = [{"date": LATEST, "investor": "外資及陸資", "net_100m": -12.5}]


# ── 日報計算 ────────────────────────────────────────────────────────────

def test_watch_excludes_disposal_weak_and_illiquid(site):
    pages, root = site
    report = pr.build_report(pages, {"1002"}, root)
    assert [w["code"] for w in report["watch"]] == ["1001"]
    top = report["watch"][0]
    assert top["rank"] == 1
    assert "帶量突破 20 日高（量 3.0 倍）" in top["reason"] and "熱門題材" in top["reason"]
    # 沒列為處置股時 1002 會進名單
    assert {w["code"] for w in pr.build_report(pages, set(), root)["watch"]} == {"1001", "1002"}


def test_sectors_use_median_and_active_themes_only(site):
    pages, root = site
    report = pr.build_report(pages, set(), root)
    themes = [s for s in report["sectors"] if s["kind"] == "題材"]
    assert [t["sector"] for t in themes] == ["題材A"]
    assert themes[0]["n"] == 3                                       # 題材不設均量門檻，1005 也算
    assert themes[0]["ret5"] == round((1.001 ** 5 - 1) * 100, 2)     # 三檔的中位數是 1005
    assert not [s for s in report["sectors"] if s["kind"] == "產業"]  # 夠量的只有 4 檔，未達 5 檔
    segments = {m["code"]: (m["segment"], m["tags"]) for m in report["members"]}
    assert segments["1001"][0] == "上游" and "觀察名單" in segments["1001"][1]
    assert "量少" in segments["1005"][1]


def test_rrg_trail_measures_gap_to_index():
    dates = DATES[:35]
    group = [[r for r in _days(1.0)][:35]]
    trail = pr.rrg_trail(group, {d: 100.0 for d in dates}, dates)
    assert len(trail) == pr.RRG_TRAIL and trail[-1]["d"] == dates[-1]
    assert trail[-1]["x"] == round((1.01 ** 20 - 1) * 100, 2)        # 大盤不動，差距就是族群報酬
    assert trail[-1]["y"] == 0


@pytest.mark.parametrize("x,y,expected", [(1, 1, "領先"), (1, -1, "轉弱"), (-1, -1, "落後"), (-1, 1, "改善")])
def test_quadrant(x, y, expected):
    assert pr.quadrant(x, y) == expected


def test_taiex_comes_from_tide_candles(site):
    pages, root = site
    taiex = pr.build_report(pages, set(), root)["taiex"]
    assert taiex == {"date": LATEST, "close": 20790.0, "change": 10.0, "pct": 0.05}


# ── 輸出 ────────────────────────────────────────────────────────────────

def test_run_writes_page_report_and_backup(site, tmp_path):
    pages, root = site
    web = _web(tmp_path / "web", disposal=DISPOSAL, flows=FLOWS, briefs=[{"order": 1}])  # briefs 格式錯
    assert pr.run(pages, web, tmp_path / "out", root)
    out = tmp_path / "out" / "premarket"
    assert (out / "index.html").exists()
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["data_date"] == LATEST and [w["code"] for w in report["watch"]] == ["1001"]
    assert sorted(p.name for p in (out / "web").iterdir()) == ["disposal.json", "flows.json"]


@pytest.mark.parametrize("dates", [DATES[:-1], [*DATES, "2026-11-20"]])
def test_run_skips_until_daily_and_tide_agree(site, tmp_path, dates):
    pages, root = site
    _write_candles(pages, dates)
    assert not pr.run(pages, "", tmp_path / "out", root)
    assert not (tmp_path / "out").exists()


def test_rerun_with_same_data_keeps_timestamp(site, tmp_path):
    pages, root = site
    pr.run(pages, "", pages, root)                       # 模擬已部署
    deployed = pages / "premarket" / "report.json"
    old = {**json.loads(deployed.read_text(encoding="utf-8")), "generated_at": "2026-11-19T15:03:00+08:00"}
    deployed.write_text(json.dumps(old), encoding="utf-8")
    pr.run(pages, "", tmp_path / "out", root)
    new = json.loads((tmp_path / "out" / "premarket" / "report.json").read_text(encoding="utf-8"))
    assert new["generated_at"] == old["generated_at"]


@pytest.mark.parametrize("generate", [generate_index_standalone.generate_index_html, html_generator.generate_index_html])
def test_home_page_links_to_report_above_content(tmp_path, generate):
    generate(output_dir=str(tmp_path))
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert html.index('href="premarket/"') < html.index('<div class="content">')


# ── 網路整理資料 ────────────────────────────────────────────────────────

def test_validate_reports_bad_fields():
    assert pw.validate("flows", FLOWS) == []
    assert pw.validate("disposal", []) == []
    assert pw.validate("flows", []) and pw.validate("flows", {"rows": FLOWS}) and pw.validate("unknown", [])
    bad = pw.validate("flows", [{"date": "12/29", "investor": "投信", "net_100m": "1.5"}])
    assert len(bad) == 2
    ok = {"date": LATEST, "score": 54.3, "rating": "中性", "prev_close": None, "prev_week": 37.4}
    assert pw.validate("fear_greed", [ok]) == []


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout


@pytest.fixture
def data_repo(tmp_path, monkeypatch):
    """有 premarket-data 分支的本機 bare repo"""
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "test")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "test@example.com")
    seed, bare = tmp_path / "seed", tmp_path / "bare.git"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", pw.BRANCH)
    pw.write_datasets(seed, {"flows": FLOWS}, datetime(2026, 11, 19, 20, 0, tzinfo=TPE_TZ))
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(bare))
    return bare


def test_publish_updates_only_given_datasets(data_repo, tmp_path):
    folder = _web(tmp_path / "web", disposal=DISPOSAL)
    assert pw.main([str(folder), "--repo", data_repo.as_uri()]) == 0
    show = lambda name: json.loads(_git(data_repo, "show", f"{pw.BRANCH}:{name}.json"))
    assert show("disposal") == DISPOSAL and show("flows") == FLOWS
    meta = show("meta")
    assert meta["flows"] == "2026-11-19T20:00:00+08:00" and meta["disposal"] > meta["flows"]


def test_publish_skips_invalid_file_but_reports_it(data_repo, tmp_path):
    folder = _web(tmp_path / "web", disposal=DISPOSAL, flows=[{"date": "昨天"}])
    assert pw.main([str(folder), "--repo", data_repo.as_uri()]) == 1
    assert json.loads(_git(data_repo, "show", f"{pw.BRANCH}:flows.json")) == FLOWS
    assert json.loads(_git(data_repo, "show", f"{pw.BRANCH}:disposal.json")) == DISPOSAL


def test_dry_run_does_not_push(data_repo, tmp_path):
    folder = _web(tmp_path / "web", disposal=DISPOSAL)
    assert pw.main([str(folder), "--dry-run", "--repo", data_repo.as_uri()]) == 0
    assert "disposal.json" not in _git(data_repo, "ls-tree", "--name-only", pw.BRANCH)
