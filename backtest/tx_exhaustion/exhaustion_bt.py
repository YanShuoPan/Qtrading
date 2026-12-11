"""台指期 5 分 K 竭盡（力竭反轉）策略回測。

資料來源：期交所「前 30 個交易日期貨每筆成交資料」Daily_YYYY_MM_DD.zip/.csv（big5）。
用法：python3 -I exhaustion_bt.py <放 Daily_*.zip 或 .csv 的資料夾> [--product TX] [--session day|night]
      python3 -I exhaustion_bt.py --synthetic   # 用模擬資料檢查程式能跑
只做研究，不連任何下單或券商帳戶。
"""
import argparse, glob, io, os, sys, zipfile
import numpy as np
import pandas as pd

# ---------- 參數（預設值是協調者提的版本，不是原作者的） ----------
P = dict(
    adx_max=20, rsi_hi=75, rsi_lo=25, band_k=2.0, bb_n=20, bb_k=2.0,
    vol_spike=1.5, confirm_window=3, atr_n=14, stop_atr=0.5, time_stop=6,
    max_trades=3, max_consec_loss=2,
    point_value=200, tick=1,              # 大台 1 點 200 元
    commission=50,                        # 每邊手續費 NT$（假設，散戶常見 40~60）
    tax_rate=2e-5,                        # 期交稅 十萬分之二，每邊
    slip_ticks=1,                         # 每邊 1 跳滑價
    trend_range_atr=3.0, trend_close_pct=0.2,
)

# ---------- 讀期交所每筆成交 ----------
def _read_one(fp):
    if fp.endswith('.zip'):
        with zipfile.ZipFile(fp) as z:
            name = [n for n in z.namelist() if n.lower().endswith('.csv')][0]
            raw = z.read(name)
    else:
        raw = open(fp, 'rb').read()
    df = pd.read_csv(io.BytesIO(raw), encoding='big5', encoding_errors='replace', dtype=str, on_bad_lines='skip')
    df.columns = [c.strip() for c in df.columns]
    return df

def load_ticks(folder, product='TX'):
    files = sorted(glob.glob(os.path.join(folder, 'Daily_*.zip')) + glob.glob(os.path.join(folder, 'Daily_*.csv')))
    out = []
    for fp in files:
        d = _read_one(fp)
        c = d.columns  # 成交日期,商品代號,到期月份(週別),成交時間,成交價格,成交數量(B+S),...
        d = d.rename(columns={c[0]: 'date', c[1]: 'prod', c[2]: 'month', c[3]: 'time', c[4]: 'price', c[5]: 'qty'})
        d = d[['date', 'prod', 'month', 'time', 'price', 'qty']].apply(lambda s: s.str.strip())
        d = d[(d['prod'] == product) & (~d['month'].str.contains('/', na=True))]  # 去掉價差單
        d['ts'] = pd.to_datetime(d['date'] + d['time'].str.zfill(6), format='%Y%m%d%H%M%S', errors='coerce')
        d['price'] = pd.to_numeric(d['price'], errors='coerce')
        d['qty'] = pd.to_numeric(d['qty'], errors='coerce')
        out.append(d.dropna(subset=['ts', 'price']))
    t = pd.concat(out, ignore_index=True)
    # 交易時段：日盤 08:45~13:45；夜盤 15:00~隔日 05:00（夜盤歸到下一個交易日）
    hm = t['ts'].dt.hour * 100 + t['ts'].dt.minute
    t['session'] = np.where((hm >= 845) & (hm <= 1345), 'day', 'night')
    return t

def continuous_5m(t, session='day'):
    """近月連續：每個時段選當段成交量最大的月份（等於在量能換月時轉倉），不做價格調整。"""
    t = t[t['session'] == session].copy()
    sess_start = t['ts'].dt.floor('D')
    if session == 'night':
        sess_start = (t['ts'] - pd.Timedelta(hours=15)).dt.floor('D')
    t['sid'] = sess_start
    vol = t.groupby(['sid', 'month'])['qty'].sum().reset_index()
    pick = vol.loc[vol.groupby('sid')['qty'].idxmax(), ['sid', 'month']]
    t = t.merge(pick, on=['sid', 'month'])
    t = t.set_index('ts').sort_index()
    bars = []
    for sid, g in t.groupby('sid'):
        origin = g.index[0].floor('D') + (pd.Timedelta(hours=8, minutes=45) if session == 'day' else pd.Timedelta(hours=15))
        r = g['price'].resample('5min', origin=origin, label='left', closed='left').ohlc()
        r['volume'] = g['qty'].resample('5min', origin=origin, label='left', closed='left').sum()
        r = r.dropna()
        r['sid'] = sid
        r['month'] = g['month'].iloc[0]
        bars.append(r)
    return pd.concat(bars)

# ---------- 指標 ----------
def rsi(c, n=14):
    d = c.diff(); up = d.clip(lower=0); dn = -d.clip(upper=0)
    ru = up.ewm(alpha=1/n, adjust=False).mean(); rd = dn.ewm(alpha=1/n, adjust=False).mean()
    return 100 - 100 / (1 + ru / rd.replace(0, np.nan))

def atr_adx(h, l, c, n=14):
    pc = c.shift()
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/n, adjust=False).mean()
    upm = h.diff(); dnm = -l.diff()
    pdm = np.where((upm > dnm) & (upm > 0), upm, 0.0); ndm = np.where((dnm > upm) & (dnm > 0), dnm, 0.0)
    pdi = 100 * pd.Series(pdm, index=h.index).ewm(alpha=1/n, adjust=False).mean() / atr
    ndi = 100 * pd.Series(ndm, index=h.index).ewm(alpha=1/n, adjust=False).mean() / atr
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    return atr, dx.ewm(alpha=1/n, adjust=False).mean()

def add_indicators(b):
    b = b.copy()
    # RSI / ATR / ADX / 布林用連續序列（跨日延續，避免每天開盤前 14 根沒值）
    b['rsi'] = rsi(b['close'])
    b['atr'], b['adx'] = atr_adx(b['high'], b['low'], b['close'], P['atr_n'])
    m = b['close'].rolling(P['bb_n']).mean(); s = b['close'].rolling(P['bb_n']).std()
    b['bb_mid'], b['bb_up'], b['bb_dn'] = m, m + P['bb_k'] * s, m - P['bb_k'] * s
    b['vol_ma'] = b['volume'].rolling(20).mean()
    # VWAP 與標準差帶：每個時段重設
    tp = (b['high'] + b['low'] + b['close']) / 3
    g = b.groupby('sid')
    cv = (tp * b['volume']).groupby(b['sid']).cumsum(); cvol = g['volume'].cumsum()
    b['vwap'] = cv / cvol
    var = ((tp ** 2) * b['volume']).groupby(b['sid']).cumsum() / cvol - b['vwap'] ** 2
    b['vw_sd'] = np.sqrt(var.clip(lower=0))
    # 昨日高低
    dh = g['high'].max(); dl = g['low'].min()
    b['prev_hi'] = b['sid'].map(dh.shift()); b['prev_lo'] = b['sid'].map(dl.shift())
    return b

# ---------- 回測 ----------
def cost_points(price):
    """一邊成本換算成點數：手續費 + 期交稅 + 滑價。"""
    return P['commission'] / P['point_value'] + P['tax_rate'] * price + P['slip_ticks'] * P['tick']

def backtest(b, use_bb=False):
    trades = []
    for sid, d in b.groupby('sid'):
        d = d.reset_index()
        n_tr = 0; consec = 0; pos = None; setup = None
        for i in range(1, len(d)):
            r = d.iloc[i]; pr = d.iloc[i - 1]
            last_bar = i == len(d) - 1
            # --- 持倉管理 ---
            if pos is not None:
                side, entry, stop, j0 = pos['side'], pos['entry'], pos['stop'], pos['i']
                exit_px = reason = None
                tgt = pr['bb_mid'] if use_bb else pr['vwap']
                if side == -1:
                    if r['high'] >= stop: exit_px, reason = max(stop, r['open']), 'stop'
                    elif r['low'] <= tgt: exit_px, reason = min(tgt, r['open']), 'target'
                else:
                    if r['low'] <= stop: exit_px, reason = min(stop, r['open']), 'stop'
                    elif r['high'] >= tgt: exit_px, reason = max(tgt, r['open']), 'target'
                if exit_px is None and i - j0 >= P['time_stop']: exit_px, reason = r['close'], 'time'
                if exit_px is None and last_bar: exit_px, reason = r['close'], 'eod'
                if exit_px is not None:
                    gross = side * (exit_px - entry)
                    cost = cost_points(entry) + cost_points(exit_px)
                    net = gross - cost
                    trades.append(dict(sid=sid, side='short' if side == -1 else 'long', entry_time=pos['t'],
                                       exit_time=r['ts'], entry=entry, exit=exit_px, reason=reason,
                                       gross_pts=gross, cost_pts=cost, net_pts=net))
                    consec = consec + 1 if net < 0 else 0
                    pos = None
                continue
            if n_tr >= P['max_trades'] or consec >= P['max_consec_loss'] or last_bar:
                continue
            # --- 今天能不能做：ADX<20 或還在昨日高低區間內 ---
            in_range = pd.notna(r['prev_hi']) and r['prev_lo'] <= r['close'] <= r['prev_hi']
            regime_ok = (r['adx'] < P['adx_max']) or in_range
            # --- 找力竭：超出 VWAP±2σ（或布林）、RSI 極端、量放大 ---
            up_band = r['bb_up'] if use_bb else r['vwap'] + P['band_k'] * r['vw_sd']
            dn_band = r['bb_dn'] if use_bb else r['vwap'] - P['band_k'] * r['vw_sd']
            spike = r['volume'] > P['vol_spike'] * r['vol_ma']
            if regime_ok and r['high'] > up_band and r['rsi'] > P['rsi_hi'] and spike:
                setup = dict(side=-1, i=i, ext=r['high'], vol=r['volume'])
            elif regime_ok and r['low'] < dn_band and r['rsi'] < P['rsi_lo'] and spike:
                setup = dict(side=1, i=i, ext=r['low'], vol=r['volume'])
            elif setup is not None:
                if i - setup['i'] > P['confirm_window']:
                    setup = None; continue
                # 力竭期間持續更新極端點（還在創新高就不進場）
                if setup['side'] == -1 and r['high'] > setup['ext']: setup['ext'] = r['high']; continue
                if setup['side'] == 1 and r['low'] < setup['ext']: setup['ext'] = r['low']; continue
                vol_fade = r['volume'] < setup['vol']
                # 確認：收在前一根低點下（放空）/ 高點上（做多），而且量縮；下一根開盤進場
                if setup['side'] == -1 and r['close'] < pr['low'] and vol_fade and i + 1 < len(d):
                    nx = d.iloc[i + 1]
                    if nx['open'] <= (r['bb_mid'] if use_bb else r['vwap']):
                        setup = None; continue  # 已經回到目標，沒有空間
                    pos = dict(side=-1, entry=nx['open'], stop=setup['ext'] + P['stop_atr'] * r['atr'], i=i + 1, t=nx['ts'])
                    n_tr += 1; setup = None
                elif setup['side'] == 1 and r['close'] > pr['high'] and vol_fade and i + 1 < len(d):
                    nx = d.iloc[i + 1]
                    if nx['open'] >= (r['bb_mid'] if use_bb else r['vwap']):
                        setup = None; continue
                    pos = dict(side=1, entry=nx['open'], stop=setup['ext'] - P['stop_atr'] * r['atr'], i=i + 1, t=nx['ts'])
                    n_tr += 1; setup = None
            # 進場那根就開始管理；同一根同時碰停損和目標時先算停損（保守）
    return pd.DataFrame(trades)

def day_types(b):
    g = b.groupby('sid')
    o, h, l, c = g['open'].first(), g['high'].max(), g['low'].min(), g['close'].last()
    rng = h - l
    near_ext = ((c - l) / rng <= P['trend_close_pct']) | ((h - c) / rng <= P['trend_close_pct'])
    big = rng > P['trend_range_atr'] * g['atr'].mean() * 3  # 範圍 > 9 根 5 分 ATR
    return pd.Series(np.where(near_ext & big, 'trend', 'range'), index=rng.index)

def summarize(tr, label=''):
    if tr.empty:
        return f'{label}: 0 筆'
    w = tr[tr.net_pts > 0]; L = tr[tr.net_pts <= 0]
    eq = tr.net_pts.cumsum().values; dd = (eq - np.maximum.accumulate(np.r_[0.0, eq])[1:]).min()
    pf = w.net_pts.sum() / -L.net_pts.sum() if len(L) and L.net_pts.sum() < 0 else np.inf
    return (f'{label}: {len(tr)} 筆 勝率 {len(w)/len(tr):.0%} 平均賺 {w.net_pts.mean() if len(w) else 0:.1f} 點 '
            f'平均賠 {L.net_pts.mean() if len(L) else 0:.1f} 點 淨 {tr.net_pts.sum():.1f} 點 '
            f'(NT${tr.net_pts.sum()*P["point_value"]:,.0f}/口) 毛 {tr.gross_pts.sum():.1f} 點 '
            f'最大回落 {dd:.1f} 點 PF {pf:.2f}')

def synthetic(days=30, seed=0):
    rng = np.random.default_rng(seed); rows = []
    px = 23000.0
    for k in range(days):
        day = pd.Timestamp('2026-10-01') + pd.Timedelta(days=k)
        drift = rng.choice([0, 0, 0, 3, -3])
        for m in range(60):  # 08:45~13:40
            o = px; px += drift + rng.normal(0, 15)
            rows.append(dict(ts=day + pd.Timedelta(hours=8, minutes=45 + 5 * m), open=o, high=max(o, px) + abs(rng.normal(0, 6)),
                             low=min(o, px) - abs(rng.normal(0, 6)), close=px, volume=rng.integers(500, 3000), sid=day, month='X'))
    return pd.DataFrame(rows).set_index('ts')

def diagnostics(b):
    band_up = b['high'] > b['vwap'] + P['band_k'] * b['vw_sd']; band_dn = b['low'] < b['vwap'] - P['band_k'] * b['vw_sd']
    rsi_x = (b['rsi'] > P['rsi_hi']) | (b['rsi'] < P['rsi_lo'])
    spike = b['volume'] > P['vol_spike'] * b['vol_ma']
    in_rng = (b['close'] >= b['prev_lo']) & (b['close'] <= b['prev_hi'])
    regime = (b['adx'] < P['adx_max']) | in_rng
    ext = (band_up & (b['rsi'] > P['rsi_hi'])) | (band_dn & (b['rsi'] < P['rsi_lo']))
    return (f'各條件成立的 5 分 K 根數（共 {len(b)}）: 超出 VWAP±2σ {int((band_up|band_dn).sum())}、RSI 極端 {int(rsi_x.sum())}、'
            f'量放大 {int(spike.sum())}、盤整濾網通過 {int(regime.sum())}、帶外且 RSI 極端 {int(ext.sum())}、'
            f'再加量放大 {int((ext & spike).sum())}、再加盤整濾網 {int((ext & spike & regime).sum())}')

SENS = [
    ('基準 VWAP±2σ', {}, False),
    ('基準 布林20/2', {}, True),
    ('RSI 70/30', dict(rsi_hi=70, rsi_lo=30), False),
    ('不看量', dict(vol_spike=0.0), False),
    ('不看盤整濾網', dict(adx_max=999), False),
    ('停損 1 ATR', dict(stop_atr=1.0), False),
    ('只扣稅費不算滑價', dict(slip_ticks=0), False),
    ('寬鬆版 RSI70/30+不看量+不看濾網', dict(rsi_hi=70, rsi_lo=30, vol_spike=0.0, adx_max=999), False),
]

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('folder', nargs='?'); ap.add_argument('--product', default='TX')
    ap.add_argument('--session', default='day'); ap.add_argument('--synthetic', action='store_true')
    ap.add_argument('--out', default='out')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    if a.synthetic:
        bars = synthetic()
    else:
        ticks = load_ticks(a.folder, a.product)
        print('tick 筆數', len(ticks), '月份', sorted(ticks['month'].unique())[:6], '時間範圍', ticks['ts'].min(), ticks['ts'].max())
        bars = continuous_5m(ticks, a.session)
        bars.to_csv(os.path.join(a.out, f'bars_5m_{a.session}.csv'))
    b = add_indicators(bars)
    b.index.name = 'ts'
    dt = day_types(b)
    lines = [f'# 台指期竭盡策略回測（{a.product} {a.session}）', '',
             f'資料: {b.sid.nunique()} 個時段, {b.index.min()} ~ {b.index.max()}, {len(b)} 根 5 分 K; '
             f'趨勢日 {int((dt=="trend").sum())} / 盤整日 {int((dt=="range").sum())}',
             f'近月月份: {", ".join(sorted(b["month"].astype(str).unique()))}',
             diagnostics(b),
             f'成本假設: 每邊手續費 NT${P["commission"]}、期交稅 {P["tax_rate"]:.5%}、滑價 {P["slip_ticks"]} 跳；1 點 NT${P["point_value"]}', '']
    base = dict(P)
    for name, over, use_bb in SENS:
        P.clear(); P.update(base); P.update(over)
        tr = backtest(b, use_bb)
        if not tr.empty:
            tr['day_type'] = tr['sid'].map(dt)
        lines.append('- ' + summarize(tr, name))
        if not tr.empty:
            for t, g in tr.groupby('day_type'):
                lines.append('  - ' + summarize(g, t))
            lines.append('  - 出場原因: ' + ', '.join(f'{k} {v}' for k, v in tr['reason'].value_counts().items()))
            print(f'--- {name} 交易明細 ---')
            print(tr[['entry_time','exit_time','side','entry','exit','reason','gross_pts','net_pts','day_type']].round(1).to_string(index=False))
            if name.startswith('基準'):
                tr.to_csv(os.path.join(a.out, f'trades_{a.session}_{"bb" if use_bb else "vwap"}.csv'), index=False)
    P.clear(); P.update(base)
    text = '\n'.join(lines)
    print(text)
    open(os.path.join(a.out, f'summary_{a.session}.md'), 'w').write(text + '\n')
