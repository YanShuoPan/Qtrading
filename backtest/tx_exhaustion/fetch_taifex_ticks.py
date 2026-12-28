"""下載期交所「前 30 個交易日期貨每筆成交資料」(Daily_YYYY_MM_DD.zip, CSV 版) 到指定資料夾。

先讀下載頁抓出檔案連結；讀不到就依日期組出網址逐日嘗試（不存在的日期會 404，直接略過）。
用法：python fetch_taifex_ticks.py <out_dir> [--days 45]
"""
import argparse, datetime as dt, os, re, sys, time
import requests

PAGE = "https://www.taifex.com.tw/cht/3/dlFutPrevious30DataDown"
BASE = "https://www.taifex.com.tw/file/taifex/Dailydownload/DailydownloadCSV/Daily_{d}.zip"
UA = {"User-Agent": "Mozilla/5.0 (qtrading backtest)"}


def links_from_page():
    try:
        html = requests.get(PAGE, headers=UA, timeout=60).text
    except Exception as e:  # noqa: BLE001
        print("讀下載頁失敗:", e)
        return []
    found = re.findall(r'(https?://[^"\']*DailydownloadCSV/Daily_\d{4}_\d{2}_\d{2}\.zip)', html)
    found += ["https://www.taifex.com.tw" + p for p in re.findall(r'["\'](/file/taifex/Dailydownload/DailydownloadCSV/Daily_\d{4}_\d{2}_\d{2}\.zip)', html)]
    return sorted(set(found))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--days", type=int, default=45, help="頁面讀不到時往回試幾個日曆天")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    urls = links_from_page()
    print(f"下載頁找到 {len(urls)} 個檔案連結")
    if not urls:
        today = dt.date.today()
        urls = [BASE.format(d=(today - dt.timedelta(days=k)).strftime("%Y_%m_%d"))
                for k in range(a.days) if (today - dt.timedelta(days=k)).weekday() < 5]
    ok = 0
    for u in urls:
        fn = os.path.join(a.out, u.rsplit("/", 1)[1])
        if os.path.exists(fn):
            ok += 1
            continue
        r = requests.get(u, headers=UA, timeout=120)
        if r.status_code != 200 or not r.content.startswith(b"PK"):
            print("略過", u, r.status_code)
            continue
        open(fn, "wb").write(r.content)
        ok += 1
        print("下載", fn, len(r.content) // 1024, "KB")
        time.sleep(0.5)
    print(f"共 {ok} 個檔案")
    if ok == 0:
        sys.exit("沒有下載到任何檔案")


if __name__ == "__main__":
    main()
