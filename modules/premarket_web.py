"""盤前日報的「網路整理資料」：格式檢查＋推到 premarket-data 分支。

證交所、期交所、CNN、財經新聞等資料由 Claude 排程整理，不經過本 repo 的 workflow。
這些小 JSON 放在獨立的 premarket-data 分支，不進 gh-pages，所以不會跟 daily / tide 的部署
互相覆蓋，也不會觸發 Pages 重新部署；盤前日報頁面直接從該分支讀，讀不到才用站上的備份。

用法（只用標準函式庫，clone 下來就能跑）:
    python3 modules/premarket_web.py <放 JSON 的資料夾> [--dry-run]

資料夾裡放這次「有抓到」的檔案即可，沒放的資料集保留分支上的舊資料。
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

BRANCH = "premarket-data"
REPO_URL = "https://github.com/YanShuoPan/Qtrading.git"
TPE = timezone(timedelta(hours=8))

# 每個檔案都是「物件的陣列」，欄位型別：d=日期 YYYY-MM-DD、n=數字、n?=數字或 null、s=非空字串
SCHEMAS = {
    "market": {"item": "s", "close": "n", "change": "n", "pct": "n", "date": "d", "area": "s"},
    "fear_greed": {"date": "d", "score": "n", "rating": "s", "prev_close": "n?", "prev_week": "n?"},
    "flows": {"date": "d", "investor": "s", "net_100m": "n"},
    "foreign_hist": {"date": "d", "net_100m": "n"},
    "futures": {"date": "d", "net_oi": "n", "net_trade": "n"},
    "briefs": {"order": "n", "section": "s", "text": "s", "source": "s"},
    "disposal": {"code": "s", "name": "s", "period": "s", "round": "s", "interval": "s"},
}
MAY_BE_EMPTY = {"disposal"}  # 沒有處置股是正常情況


def _is_date(v) -> bool:
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


CHECKS = {
    "s": lambda v: isinstance(v, str) and v.strip() != "",
    "n": _is_number,
    "n?": lambda v: v is None or _is_number(v),
    "d": _is_date,
}


def validate(dataset: str, rows) -> list[str]:
    """回傳錯誤訊息清單，空清單代表格式正確"""
    if dataset not in SCHEMAS:
        return [f"不認得的資料集 {dataset}"]
    if not isinstance(rows, list):
        return [f"{dataset}: 最外層必須是陣列"]
    if not rows and dataset not in MAY_BE_EMPTY:
        return [f"{dataset}: 沒有任何資料"]
    errors = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append(f"{dataset}[{i}]: 必須是物件")
            continue
        for field, kind in SCHEMAS[dataset].items():
            if field not in row or not CHECKS[kind](row[field]):
                errors.append(f"{dataset}[{i}].{field}: {row.get(field)!r} 不符合格式")
    return errors


def load_valid(folder) -> tuple[dict, list[str]]:
    """讀資料夾裡認得的 JSON，回傳 ({資料集: rows}, 錯誤清單)"""
    data, errors = {}, []
    for dataset in SCHEMAS:
        path = Path(folder) / f"{dataset}.json"
        if not path.exists():
            continue
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            errors.append(f"{dataset}: 不是合法的 JSON（{e}）")
            continue
        found = validate(dataset, rows)
        errors.extend(found)
        if not found:
            data[dataset] = rows
    return data, errors


def write_datasets(folder, data: dict, now: datetime) -> None:
    """寫入資料集，並在 meta.json 記下各資料集最後一次確認的時間"""
    folder = Path(folder)
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    for dataset, rows in data.items():
        (folder / f"{dataset}.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        meta[dataset] = now.astimezone(TPE).isoformat(timespec="seconds")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _git(*args, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def publish(data: dict, repo_url: str = REPO_URL, attempts: int = 3) -> None:
    """clone premarket-data → 覆蓋有給的資料集 → commit → push；被別人搶先推時重新來過，不強推"""
    error = ""
    for _ in range(attempts):
        tmp = tempfile.mkdtemp(prefix="premarket-")
        try:
            r = _git("clone", "-q", "--depth", "1", "--single-branch", "-b", BRANCH, repo_url, tmp)
            if r.returncode:
                raise RuntimeError(f"clone {BRANCH} 失敗：{r.stderr.strip()}")
            now = datetime.now(TPE)
            write_datasets(tmp, data, now)
            _git("add", "-A", cwd=tmp)
            r = _git("commit", "-q", "-m", f"data: {now:%Y-%m-%d %H:%M} {', '.join(data)}", cwd=tmp)
            if r.returncode:
                raise RuntimeError(f"commit 失敗：{(r.stderr or r.stdout).strip()}")
            r = _git("push", "-q", "origin", f"HEAD:{BRANCH}", cwd=tmp)
            if r.returncode == 0:
                return
            error = r.stderr.strip()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    raise RuntimeError(f"push {BRANCH} 失敗：{error}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="檢查並發布盤前日報的網路整理資料")
    ap.add_argument("folder", help="放 market.json、briefs.json 等檔案的資料夾")
    ap.add_argument("--dry-run", action="store_true", help="只檢查格式，不推送")
    ap.add_argument("--repo", default=REPO_URL)
    args = ap.parse_args(argv)

    data, errors = load_valid(args.folder)
    for e in errors:
        print(f"❌ {e}", file=sys.stderr)
    if not data:
        print("沒有可以發布的資料", file=sys.stderr)
        return 1
    if not args.dry_run:
        try:
            publish(data, args.repo)
        except RuntimeError as e:
            print(f"❌ {e}", file=sys.stderr)
            return 1
    print(f"✅ {'格式正確' if args.dry_run else '已發布'}：{', '.join(data)}")
    return 1 if errors else 0  # 格式有錯的檔案不發布，其他照發，但要讓呼叫端知道


if __name__ == "__main__":
    sys.exit(main())
