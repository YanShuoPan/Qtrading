#!/usr/bin/env python3
"""
獨立的 index.html 生成腳本
用於在 gh-pages 分支上重新生成 index.html
"""
import os
from datetime import datetime

# 設定保留天數（與 workflow 使用相同參數）
KEEP_DAYS = 7

def generate_index_html(output_dir='.'):
    """生成 index.html，只顯示最近 KEEP_DAYS 天的資料"""
    os.makedirs(output_dir, exist_ok=True)

    # 掃描根目錄中的日期 HTML 檔案（deploy 後檔案在根目錄）
    scan_dir = output_dir
    print(f"掃描 {scan_dir} 資料夾中的 HTML 檔案...")

    dates = []
    for f in os.listdir(scan_dir):
        if not f.endswith('.html') or f == 'index.html' or f.endswith('_hot.html'):
            continue
        date_str = f.replace('.html', '')
        try:
            datetime.strptime(date_str, '%Y-%m-%d')
            dates.append(date_str)
        except ValueError:
            pass
    dates = sorted(dates, reverse=True)

    print(f"找到 {len(dates)} 個日期: {dates}")

    # 生成日期項目（包含星期幾）
    date_items_html = []
    for date in dates:
        weekday = datetime.strptime(date, '%Y-%m-%d').strftime('%A')
        weekday_zh = {
            'Monday': '週一', 'Tuesday': '週二', 'Wednesday': '週三',
            'Thursday': '週四', 'Friday': '週五', 'Saturday': '週六', 'Sunday': '週日'
        }[weekday]

        date_items_html.append(f'''
                <a href="{date}.html" class="date-item">
                    <div class="date-item-date">📅 {date} ({weekday_zh})</div>
                    <div class="date-item-arrow">→</div>
                </a>
        ''')

    date_items_html = '\n'.join(date_items_html)

    html_content = f'''<!DOCTYPE html>
<html lang="zh-TW">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>台股推薦機器人</title>
    <style>
        * {{
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }}

        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft JhengHei", Arial, sans-serif;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            min-height: 100vh;
            padding: 20px;
        }}

        .container {{
            max-width: 900px;
            margin: 0 auto;
            background: white;
            border-radius: 20px;
            box-shadow: 0 20px 60px rgba(0,0,0,0.3);
            overflow: hidden;
        }}

        .header {{
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            padding: 60px 30px;
            text-align: center;
        }}

        .header h1 {{
            font-size: 3em;
            margin-bottom: 15px;
            text-shadow: 2px 2px 4px rgba(0,0,0,0.2);
        }}

        .header p {{
            font-size: 1.2em;
            opacity: 0.95;
        }}

        .report-link {{
            display: inline-block;
            margin-top: 22px;
            padding: 11px 24px;
            border: 1px solid rgba(255,255,255,0.7);
            border-radius: 25px;
            background: rgba(255,255,255,0.18);
            color: white;
            font-weight: bold;
            text-decoration: none;
        }}

        .content {{
            padding: 40px 30px;
        }}

        .intro {{
            text-align: center;
            margin-bottom: 40px;
            color: #666;
        }}

        .intro h2 {{
            color: #667eea;
            margin-bottom: 15px;
        }}

        .date-list {{
            display: grid;
            gap: 15px;
        }}

        .date-item {{
            display: block;
            padding: 25px 30px;
            background: linear-gradient(135deg, #f5f7fa 0%, #c3cfe2 100%);
            border-radius: 12px;
            text-decoration: none;
            color: #333;
            transition: transform 0.2s, box-shadow 0.2s;
            box-shadow: 0 4px 6px rgba(0,0,0,0.1);
        }}

        .date-item:hover {{
            transform: translateX(10px);
            box-shadow: 0 8px 15px rgba(0,0,0,0.2);
        }}

        .date-item-date {{
            font-size: 1.5em;
            font-weight: bold;
            color: #667eea;
            margin-bottom: 5px;
        }}

        .date-item-arrow {{
            float: right;
            font-size: 1.5em;
            color: #667eea;
        }}

        .footer {{
            text-align: center;
            padding: 30px;
            background: #f5f7fa;
            color: #666;
            border-top: 1px solid #e0e0e0;
        }}

        @media (max-width: 768px) {{
            .header h1 {{
                font-size: 2em;
            }}

            .content {{
                padding: 20px 15px;
            }}
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>📊 台股推薦機器人</h1>
            <p>每日自動篩選台股推薦</p>
            <a class="report-link" href="premarket/">📰 台股盤前日報 →</a>
        </div>

        <div class="content">
            <!-- 潮汐策略區塊：tide/panel.js 讀 tide/status.json 畫在這裡（由 tide_alert 工作流程更新） -->
            <div id="tide-panel"></div>
            <div class="intro">
                <h2>選股策略</h2>
                <p>基於 MA20 斜率與動能分析，每日篩選台股市場中的強勢股與潛力股</p>
            </div>

            <div class="date-list">
{date_items_html}
            </div>
        </div>

        <div class="footer">
            <p>⚠️ 本資訊僅供學習研究使用，不構成任何投資建議</p>
            <p>投資有風險，請謹慎評估</p>
            <p style="margin-top: 15px; font-size: 0.9em;">
                <a href="archive/" style="color: #667eea; text-decoration: none; border: 1px solid #667eea; padding: 8px 16px; border-radius: 5px; display: inline-block; margin-bottom: 10px;">
                    📁 查看歷史歸檔資料
                </a>
            </p>
            <p style="margin-top: 10px; font-size: 0.9em;">
                Powered by <a href="https://github.com/YanShuoPan/Qtrading" style="color: #667eea;">GitHub Actions</a>
            </p>
        </div>
    </div>
    <script src="tide/panel.js" defer></script>
</body>
</html>
'''

    index_file = os.path.join(output_dir, 'index.html')
    with open(index_file, 'w', encoding='utf-8') as f:
        f.write(html_content)

    print(f"✅ index.html 已生成，包含 {len(dates)} 個日期")

if __name__ == '__main__':
    generate_index_html()
