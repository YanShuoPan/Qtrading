# 題材標籤 v2（tags_v2）

取代舊的 `data/tag_master.csv` + `data/stock_tag_map.csv` 的題材標籤。舊系統的題材／事件標籤大多沒有成分股（例如 HBM、GB200、輝達供應鏈都是 0 檔），這一版改成：每個題材都有實際成分股，而且**每一筆都附來源與日期**，可以回查。

目前由「台股盤前日報」的篩選程式（`qt_report.py`）使用，計算題材強弱並列出成分股。舊標籤檔仍被 `modules/hot_stocks_generator.py`（熱門題材推播）讀取，所以這次沒有刪除；要完全汰換時，需另外改那支程式。

## 檔案

### themes.csv

| 欄位 | 說明 |
|---|---|
| theme_id | 題材代號（英文小寫） |
| theme_name | 顯示名稱 |
| group | 大類：半導體、AI硬體、光通訊、通訊、自動化、能源、國防、軟體 |
| description | 一句話說明 |
| status | `active` 才會被使用；停用的題材改成 `inactive`，不要刪 |
| updated_at | 最後修改日期 |

### theme_members.csv

| 欄位 | 說明 |
|---|---|
| theme_id | 對應 themes.csv |
| code / name | 股票代號與名稱（名稱以 Qtrading chart_data 為準） |
| segment | 在題材供應鏈中的位置，例如 設備、材料、封裝 |
| source_url | 這筆成分股的來源文章或報告 |
| source_date | 收錄日期 |
| added_by | `claude`（自動研究）或 `manual`（手動加入） |
| note | 備註 |

一檔股票可以屬於多個題材（例如台積電同時在 CoWoS 與 CPO）。

## 維護方式

- 每週由 Claude 排程研究當週熱門題材與新聞點名的供應鏈，以 PR 提出新增或移除建議，合併後才生效。
- 手動調整：直接改 CSV，`added_by` 填 `manual`，`source_url` 可以留空或填你的依據。
- 新增題材時，成分股至少 3 檔才會出現在題材強弱排名。
