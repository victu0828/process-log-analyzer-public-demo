#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Process Log Analyzer  v0.3.0
機台 process log 的解析、統計與比對工具 (CLI + GUI)。

使用前請確認輸入是正確格式的 process log，每行為 Tab 分隔:
    時間戳            Background(流程名稱)   步驟編號   "步驟名稱":   結果訊息   [額外 key/value 欄位...]
    例: 3/14/2031 08:00:00.027  Background(Main)  5  "Check Timer":  Check Timer ... successfull.
時間戳為 月/日/年 或 日/月/年 時:分:秒.毫秒 (會自動判斷)。格式不符的行會略過並計數。

用語:
  * 流程 (process)   log 裡的一個 Background(...)，多個流程會同時執行
  * mainprocess      用 "Run X" 啟動另一個流程、再用 "Check Process State: X" 等它結束的流程
  * subprocess       被 mainprocess 啟動的流程 X。同一個流程可以同時是某個流程的 subprocess，
                     又是另一個流程的 mainprocess

重要觀念:
  * 每一行是在「步驟完成時」寫入，所以一個步驟的耗時
    = 這一行的時間 - 同一個流程上一行的時間 (Adv Delay: 1000ms 實測 1.00 s)。
  * 多個流程同時跑、交錯寫入，耗時一定要按流程分開算。
  * mainprocess 等待 subprocess 的時間已包含 subprocess 本身的時間，跨流程加總時不能重複計算。
  * 很多 "FAILED" 其實是輪詢條件不成立，不是真正的錯誤。

用法:
    python process_log_analyzer.py                         開 GUI
    python process_log_analyzer.py analyze A.log -o 輸出     單一分析
    python process_log_analyzer.py compare A.log B.log -o 輸出   比對兩份
    python process_log_analyzer.py trend logs/ -o 輸出       多份 log 排成趨勢
    python process_log_analyzer.py A.log                   (舊寫法, 等同 analyze)
    python process_log_analyzer.py analyze -h              看所有選項

大檔保護:
  * 一行一行串流讀取，不會整個檔案讀進記憶體；支援 .gz
  * 同一流程連續重複的同一步驟 (輪詢) 在讀取時就壓成一筆，記錄重複次數與首尾時間
  * 可用時間範圍 / 流程名稱 / 最多讀取行數 先篩選；超過時間範圍結束時間就提早停止讀檔
  * 事件數超過上限 (預設 200 萬，有裝 psutil 會依可用記憶體自動下修) 時停止並在報告標註「資料被截斷」
  * 整台機台超過 30 分鐘沒寫任何紀錄 (重開/中斷) 會分段計算，耗時不會跨段
  * 單行超長自動截斷；訊息只保留前 300 字
  * Excel 每個工作表最多寫 20 萬列；事件數超過 100 萬時自動不輸出 events.csv；
    流程執行段超過 2 萬段時時間軸圖簡化
  * 記憶體不足 (MemoryError) 時給出建議而不是直接當掉

需求: Python 3.8+, pandas, matplotlib, openpyxl (GUI 另需 tkinter，Windows 版 Python 內建；psutil 可選)

授權: MIT License (見 LICENSE)
本專案有使用 AI 輔助開發。

版本紀錄 (詳細見 CHANGELOG.md):
  0.3.0  多份 log 趨勢 (trend)、自訂規則檔 (--rules)、晶圓座標圖；修正中斷誤算、報告被開啟時失敗等問題
  0.2.4  第一個公開版本；時間組成分類只用通用關鍵字
  0.2.3  Die 流程與握手 listener 自動偵測；比對輸出欄位改為英文；說明與範例改用虛構資料；
         附合成範例 log 與自動化測試；命令列說明補齊
  0.2.2  用語統一為 mainprocess / subprocess；說明改為通用描述；摘要加入等待最久的 subprocess
  0.2.1  輸出格式可選、GUI 說明頁、深淺色主題、字體縮放與自動換行版面、多項計算修正
  0.2.0  GUI、比對兩份 log、串流解析與重複輪詢壓縮、時間/流程篩選、大檔保護
  0.1.0  單一 log 分析: 步驟耗時、輪詢、subprocess 等待、Prober 握手、Die 週期、異常、警示
"""
from __future__ import annotations

__version__ = '0.3.0'

import argparse
import base64
import calendar
import gzip
import io
import os
import re
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import pandas as pd

# ============================================================================
# 設定
# ============================================================================
MAX_LINE_LEN = 4000          # 單行超過就截斷
MSG_MAX = 300                # 訊息只保留前 N 字
LARGE_FILE_MB = 200          # 超過就提醒
BIG_EVENTS = 1_000_000       # 事件數超過就自動精簡輸出
SESSION_GAP_S = 1800         # 全部流程都沒寫 log 超過 30 分鐘 = 機台/軟體中斷，前後分成不同 session


@dataclass
class Rules:
    """使用者自訂規則 (--rules)。沒給規則檔時就是這裡的預設值，等於內建行為。"""
    path: str = ''
    categories: List[tuple] = field(default_factory=list)      # (類別名, 步驟名 regex 或 None, 訊息 regex 或 None)
    alerts: List[tuple] = field(default_factory=list)          # (警示名, 訊息 regex)
    normal_failed: List[str] = field(default_factory=list)     # 視為正常的 FAILED 關鍵字 (小寫)
    slow_die_ratio: float = 1.3           # 週期超過中位數幾倍算慢的 die
    outlier_factor: float = 5.0           # 單一步驟比其他次中位數慢幾倍算異常
    outlier_min_s: float = 10.0           # 單一步驟至少幾秒才檢查


@dataclass
class Options:
    collapse: bool = True                 # 壓縮連續重複的輪詢行
    since: Optional[str] = None           # 'HH:MM[:SS]' 或 'YYYY-MM-DD HH:MM[:SS]' 或 'M/D/YYYY HH:MM[:SS]'
    until: Optional[str] = None
    include: List[str] = field(default_factory=list)   # 只看這些流程 (名稱包含即可，不分大小寫)
    exclude: List[str] = field(default_factory=list)   # 排除這些流程
    max_lines: int = 0                    # 最多讀幾行原始 log，0 = 不限
    max_events: int = 2_000_000           # 壓縮後事件數上限 (保護記憶體，約 1 KB/事件)
    die_process: str = 'auto'             # 'auto' = 送出 BIN 回覆最多的流程
    listener: str = 'auto'                # 握手 listener subprocess；'auto' = 最常緊接在 Send Answer 後啟動的 subprocess
    write_events_csv: bool = True
    charts: bool = True
    top: int = 30
    excel_max_rows: int = 200_000
    formats: List[str] = field(default_factory=lambda: ['html', 'xlsx'])   # html,pdf,xlsx,md,json,png
    rules: Rules = field(default_factory=Rules)


class Cancelled(Exception):
    pass


ProgressFn = Callable[[float, str], None]   # (0~1, 訊息)


def _noop(_p, _m):
    pass


RESERVED_CATEGORIES = ('die_no', 'run', 'first_in_run', 'xy', 'start', 'end', 'cycle_s', 'bin', 'note')


def load_rules(path: Optional[str]) -> Rules:
    """讀 JSON 規則檔。內容有錯就丟 ValueError，並指出是哪一條，不會默默忽略。"""
    if not path or not path.strip():
        return Rules()
    import json
    path = path.strip()
    where = f'規則檔 {os.path.basename(path)}'
    try:
        with open(path, encoding='utf-8-sig') as f:
            d = json.load(f)
    except FileNotFoundError:
        raise ValueError(f'找不到規則檔: {path}')
    except UnicodeDecodeError:
        raise ValueError(f'{where} 不是 UTF-8 編碼')
    except json.JSONDecodeError as e:
        raise ValueError(f'{where} 不是正確的 JSON (第 {e.lineno} 行: {e.msg})')

    def check_keys(obj, allowed, name):
        if not isinstance(obj, dict):
            raise ValueError(f'{where}: {name} 應該是 {{...}} 物件')
        bad = [k for k in obj if k not in allowed and not k.startswith('_')]     # _ 開頭當註解
        if bad:
            raise ValueError(f'{where}: {name} 有不認得的欄位 {", ".join(bad)} (可用: {", ".join(allowed)})')

    def items(key):
        v = d.get(key, [])
        if not isinstance(v, list):
            raise ValueError(f'{where}: {key} 應該是 [...] 清單')
        return [(f'{key} 第 {i} 條', x) for i, x in enumerate(v, 1)]

    def text(obj, key, name):
        v = obj.get(key)
        if not isinstance(v, str) or not v.strip():
            raise ValueError(f'{where}: {name} 缺少 {key} (要填文字)')
        return v

    def regex(obj, key, name):
        try:
            return re.compile(text(obj, key, name), re.IGNORECASE)
        except re.error as e:
            raise ValueError(f'{where}: {name} 的 {key} 不是正確的正規表示式 ({e})')

    check_keys(d, ('categories', 'alerts', 'normal_failed', 'thresholds'), '最外層')
    R = Rules(path=path)
    for name, x in items('categories'):
        check_keys(x, ('name', 'step', 'msg'), name)
        cat = text(x, 'name', name).strip()
        if cat in RESERVED_CATEGORIES:
            raise ValueError(f'{where}: {name} 的名稱「{cat}」是保留字，請換一個')
        if 'step' not in x and 'msg' not in x:
            raise ValueError(f'{where}: {name} 至少要有 step 或 msg')
        R.categories.append((cat, regex(x, 'step', name) if 'step' in x else None,
                             regex(x, 'msg', name) if 'msg' in x else None))
    for name, x in items('alerts'):
        check_keys(x, ('name', 'pattern'), name)
        R.alerts.append((text(x, 'name', name).strip(), regex(x, 'pattern', name)))
    for name, x in items('normal_failed'):
        if not isinstance(x, str) or not x.strip():
            raise ValueError(f'{where}: {name} 要填文字')
        R.normal_failed.append(x.lower())
    th = d.get('thresholds', {})
    lowest = {'slow_die_ratio': 1.0, 'outlier_factor': 1.0, 'outlier_min_s': 0.0}
    check_keys(th, tuple(lowest), 'thresholds')
    for k, lo in lowest.items():
        if k in th:
            v = th[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo < v < float('inf'):
                raise ValueError(f'{where}: thresholds 的 {k} 要填大於 {lo:g} 的數字')
            setattr(R, k, float(v))
    return R


# ============================================================================
# 1. 串流解析
# ============================================================================
_DATE_CACHE: Dict[tuple, float] = {}


def ts_to_sec(ts: str, dmy: bool = False) -> float:
    """'3/14/2031 08:00:00.027' -> 秒 (以 1970 為基準的 wall-clock，不做時區轉換)。
    dmy=True 表示機台用 日/月/年。日期不合理會丟 ValueError (該行算格式不符)。"""
    d, t = ts.split(' ', 1)
    key = (d, dmy)
    base = _DATE_CACHE.get(key)
    if base is None:
        a, b, y = d.split('/')
        m, dd = (int(b), int(a)) if dmy else (int(a), int(b))
        y = int(y)
        if not (1 <= m <= 12 and 1 <= dd <= 31 and 1990 <= y <= 2200):
            raise ValueError(f'日期不合理: {d}')
        base = float(calendar.timegm((y, m, dd, 0, 0, 0)))
        _DATE_CACHE[key] = base
    h, mi, s = t.split(':')
    return base + int(h) * 3600 + int(mi) * 60 + float(s)


def parse_user_time(s: Optional[str], is_end: bool = False):
    """回傳 ('abs', 秒) 或 ('tod', 當日秒數) 或 None。
    只寫日期 (2031-03-15) 時: 開始 = 當天 00:00，結束 = 當天 23:59:59.999。"""
    if not s or not s.strip():
        return None
    s = s.strip()
    for fmt in ('%Y-%m-%d', '%Y/%m/%d', '%m/%d/%Y'):
        try:
            t = pd.Timestamp(pd.to_datetime(s, format=fmt))
            base = float(calendar.timegm(t.timetuple()))
            return ('abs', base + (86399.999 if is_end else 0))
        except (ValueError, TypeError):
            continue
    if re.fullmatch(r'\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?', s):
        p = [float(x) for x in s.split(':')] + [0, 0]
        return ('tod', p[0] * 3600 + p[1] * 60 + p[2])
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%m/%d/%Y %H:%M:%S', '%m/%d/%Y %H:%M',
                '%Y/%m/%d %H:%M:%S', '%Y/%m/%d %H:%M'):
        try:
            t = pd.Timestamp(pd.to_datetime(s, format=fmt))
            return ('abs', float(calendar.timegm(t.timetuple())))
        except (ValueError, TypeError):
            continue
    raise ValueError(f'看不懂的時間格式: {s} (請用 HH:MM、YYYY-MM-DD 或 YYYY-MM-DD HH:MM)')


def open_log(path: str):
    if path.lower().endswith('.gz'):
        return gzip.open(path, 'rb')
    return open(path, 'rb')


def detect_encoding(path: str) -> str:
    with open_log(path) as f:
        sample = f.read(2 * 1024 * 1024)
    try:
        sample.decode('utf-8')
        return 'utf-8'
    except UnicodeDecodeError as e:
        # 取樣剛好切在多位元組字元中間時也會失敗，只看前面
        if e.start > len(sample) - 4:
            return 'utf-8'
        return 'cp1252'


class _DateOrderRestart(Exception):
    pass


def detect_date_order(path: str, enc: str, n=5000) -> Optional[bool]:
    """看前 n 行的日期: 第一段 > 12 就是 日/月/年，第二段 > 12 就是 月/日/年。
    回傳 True = 日/月/年，False = 月/日/年，None = 分不出來 (解析時再看日期怎麼變化)。"""
    dmy = mdy = 0
    with open_log(path) as f:
        for i, raw in enumerate(f):
            if i >= n:
                break
            m = re.match(r'^(\d{1,2})/(\d{1,2})/\d{4} ', raw.decode(enc, 'replace'))
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                dmy += a > 12
                mdy += b > 12
    if dmy == mdy:
        return None
    return dmy > mdy


def classify_result(msg: str) -> str:
    # 用 'successful' 子字串判斷: log 原文寫的是 "successfull" (多一個 l)，子字串兩種拼法都能對到
    m = msg.lower()
    ok = 'successful' in m
    # "Save Data successfull. Status = FAILED" 是成功存了一個值，不是步驟失敗
    if ok and 'failed.' not in m and 'state failed' not in m:
        return 'OK'
    if 'failed' in m and 'failed bin' not in m:
        return 'FAILED'
    if ok:
        return 'OK'
    if 'no result' in m:
        return 'NO_RESULT'
    return 'OTHER'


def clean_step(s: str) -> str:
    s = s.strip()
    if s.endswith(':'):
        s = s[:-1]
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    return s


@dataclass
class ParseInfo:
    path: str
    size_mb: float
    encoding: str
    raw_lines: int = 0
    kept_lines: int = 0
    events: int = 0
    bad_lines: int = 0
    bad_examples: List[str] = field(default_factory=list)
    long_lines: int = 0
    filtered_out: int = 0
    truncated: str = ''          # 被截斷的原因
    seconds: float = 0.0
    date_order: str = '月/日/年'
    breaks: List[float] = field(default_factory=list)   # 全機台 (篩選前) 靜默超過 SESSION_GAP_S 後恢復的時間
    stopped_early: str = ''
    max_events_used: int = 0


BYTES_PER_EVENT = 1000       # 實測尖峰記憶體約 1 KB / 事件 (含 pandas 運算)


def safe_event_cap(requested: int) -> int:
    """依可用記憶體自動下修事件上限 (有裝 psutil 才會檢查)。"""
    try:
        import psutil
        avail = psutil.virtual_memory().available
        cap = int(avail * 0.5 / BYTES_PER_EVENT)
        return min(requested, max(100_000, cap))     # 只會下修，不會比使用者設的還大
    except Exception:
        return requested


def parse_log(path: str, opt: Options, progress: ProgressFn = _noop,
              cancel: Optional[threading.Event] = None):
    enc = detect_encoding(path)
    order = detect_date_order(path, enc)
    try:
        return _parse_log(path, opt, progress, cancel, enc, bool(order), ambiguous=order is None)
    except _DateOrderRestart:
        progress(0.0, '日期格式判斷為 日/月/年，重新讀取…')
        return _parse_log(path, opt, progress, cancel, enc, True, ambiguous=False)


def _parse_log(path, opt, progress, cancel, enc, dmy, ambiguous):
    t_start = time.time()
    max_events = safe_event_cap(opt.max_events)       # 不改動傳進來的 opt
    if max_events < opt.max_events:
        progress(0.0, f'可用記憶體有限，事件上限自動調為 {max_events:,}')
    size = os.path.getsize(path)
    info = ParseInfo(path=path, size_mb=size / 1e6, encoding=enc, max_events_used=max_events)
    info.date_order = '日/月/年' if dmy else ('月/日/年 (無法完全確定)' if ambiguous else '月/日/年')
    prev_date = None
    since, until = parse_user_time(opt.since), parse_user_time(opt.until, is_end=True)
    max_t = None
    t_lo = t_hi = None
    inc = [x.lower() for x in opt.include if x.strip()]
    exc = [x.lower() for x in opt.exclude if x.strip()]
    proc_ok: Dict[str, bool] = {}

    C_line, C_t, C_t0, C_proc, C_sid, C_step, C_msg, C_res, C_extra, C_rep = ([] for _ in range(10))
    last_idx: Dict[str, int] = {}
    intern = sys.intern
    is_gz = path.lower().endswith('.gz')

    with open_log(path) as f:
        n = 0
        for raw in f:
            n += 1
            if n % 50000 == 0:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                pos = f.fileobj.tell() if is_gz else f.tell()   # gz: 壓縮後位置，進度大概即可
                progress(min(pos / max(size, 1), 1.0) * 0.6,
                         f'讀取中 {n:,} 行，事件 {len(C_t):,} 筆')
            if opt.max_lines and n > opt.max_lines:
                info.truncated = f'只讀了前 {opt.max_lines:,} 行 (最多讀取行數設定)'
                n -= 1
                break
            line = raw.decode(enc, 'replace').rstrip('\r\n')
            if n == 1:
                line = line.lstrip('\ufeff')      # UTF-8 BOM，不去掉的話第一行會被當成格式不符
            if not line:
                continue
            if len(line) > MAX_LINE_LEN:
                line = line[:MAX_LINE_LEN]
                info.long_lines += 1
            parts = line.split('\t')
            if len(parts) < 5:
                info.bad_lines += 1
                if len(info.bad_examples) < 20:
                    info.bad_examples.append(f'{n}: {line[:150]}')
                continue
            if ambiguous:
                # 前段分不出日期順序: 若「第一段」跨日在變、「第二段」不變，代表是 日/月/年
                dpart = parts[0].split(' ', 1)[0]
                if dpart != prev_date:
                    if prev_date is not None:
                        a0, b0 = prev_date.split('/')[:2]
                        a1, b1 = dpart.split('/')[:2]
                        if a0 != a1 and b0 == b1:
                            raise _DateOrderRestart()
                        if b0 != b1 and a0 == a1:
                            ambiguous = False
                            info.date_order = '月/日/年'
                    prev_date = dpart
            try:
                t = ts_to_sec(parts[0], dmy)
                sid = int(parts[2])
            except (ValueError, IndexError):
                info.bad_lines += 1
                if len(info.bad_examples) < 20:
                    info.bad_examples.append(f'{n}: {line[:150]}')
                continue

            # ---- 全機台靜默偵測 (篩選前，所以只看部分流程也不影響切段) ----
            if max_t is None:
                max_t = t
            elif t > max_t:
                if t - max_t > SESSION_GAP_S:
                    info.breaks.append(t)
                max_t = t

            # ---- 時間篩選 ----
            if since or until:
                if t_lo is None and t_hi is None:
                    day0 = t - (t % 86400)
                    t_lo = (since[1] if since[0] == 'abs' else day0 + since[1]) if since else -1e18
                    t_hi = (until[1] if until[0] == 'abs' else day0 + until[1]) if until else 1e18
                    if until and since and until[0] == 'tod' and since[0] == 'tod' and t_hi < t_lo:
                        t_hi += 86400
                if t < t_lo or t > t_hi:
                    info.filtered_out += 1
                    if t > t_hi + 600:    # 已超過結束時間 10 分鐘: 後面不用再讀
                        info.stopped_early = '已超過時間範圍結束時間，提早停止讀檔'
                        break
                    continue

            proc = parts[1]
            if proc.startswith('Background(') and proc.endswith(')'):
                proc = proc[11:-1]
            # ---- 流程篩選 ----
            if inc or exc:
                ok = proc_ok.get(proc)
                if ok is None:
                    pl = proc.lower()
                    ok = (not inc or any(x in pl for x in inc)) and not any(x in pl for x in exc)
                    proc_ok[proc] = ok
                if not ok:
                    info.filtered_out += 1
                    continue

            info.kept_lines += 1
            step = clean_step(parts[3])
            msg = parts[4].strip()
            res = classify_result(msg)

            # ---- 連續重複輪詢 -> 壓成一筆 ----
            li = last_idx.get(proc)
            if (opt.collapse and li is not None and C_sid[li] == sid and C_res[li] == res
                    and C_step[li] == step and step != 'Start' and step != 'End'
                    and (not info.breaks or C_t[li] >= info.breaks[-1])):   # 不跨機台中斷合併
                C_t[li] = t
                C_rep[li] += 1
                C_msg[li] = msg[:MSG_MAX]
                continue

            if len(C_t) >= max_events:
                info.truncated = (f'事件數達上限 {max_events:,} 筆，在第 {n:,} 行停止。'
                                  f'請用時間範圍或流程篩選縮小範圍')
                break
            C_line.append(n)
            C_t.append(t)
            C_t0.append(t)
            C_proc.append(intern(proc))
            C_sid.append(sid)
            C_step.append(intern(step))
            C_msg.append(msg[:MSG_MAX])
            C_res.append(res)
            C_extra.append('\t'.join(parts[5:]) if len(parts) > 5 else '')
            C_rep.append(1)
            last_idx[proc] = len(C_t) - 1
        info.raw_lines = n

    if not C_t:
        raise ValueError('沒有解析到任何資料行。請確認是正確格式的 process log，或放寬篩選條件。')

    progress(0.62, '整理資料表…')

    def to_dt(lst):
        s = pd.Series(lst, dtype='float64')
        return pd.to_datetime((s * 1000).round().astype('int64'), unit='ms')

    df = pd.DataFrame({
        'line': pd.Series(C_line, dtype='int64'),
        'ts': to_dt(C_t),
        'ts_first': to_dt(C_t0),
        'process': pd.Categorical(C_proc),
        'step_id': pd.Series(C_sid, dtype='int32'),
        'step': pd.Categorical(C_step),
        'msg': C_msg,
        'result': pd.Categorical(C_res),
        'extra': C_extra,
        'repeats': pd.Series(C_rep, dtype='int32'),
    })
    del C_line, C_t, C_t0, C_proc, C_sid, C_step, C_msg, C_res, C_extra, C_rep
    df = df.sort_values(['ts', 'line'], kind='stable').reset_index(drop=True)
    info.events = len(df)
    info.seconds = time.time() - t_start
    return df, info


def parse_extra(extra: str) -> dict:
    """把後面的 Tab 欄位轉成 {key: value}，例如 Profile Scan 的 Maximum Measurement Value。"""
    if not extra:
        return {}
    parts = [p.strip() for p in extra.split('\t')]
    out, i = {}, 0
    while i < len(parts) - 1:
        k, v = parts[i].rstrip(':').strip(), parts[i + 1]
        try:
            out[k] = float(v)
            i += 2
        except ValueError:
            i += 1
    return out


# ============================================================================
# 2. 分析
# ============================================================================
def s_str(df, col):
    """把 categorical 欄位轉成一般字串 Series (做字串運算用)。"""
    return df[col].astype(str)


def add_durations(df: pd.DataFrame, breaks: Optional[List[float]] = None) -> pd.DataFrame:
    # 整台機台 (篩選前的全部紀錄) 安靜超過 SESSION_GAP_S 秒，視為軟體重開 / log 中斷，
    # 前後分 session，耗時不跨 session 計算
    import numpy as np
    if breaks:
        b = pd.to_datetime((pd.Series(breaks) * 1000).round().astype('int64'), unit='ms').to_numpy()
        df['session'] = np.searchsorted(b, df['ts_first'].to_numpy(), side='right').astype('int32')
    else:
        df['session'] = 0
    df = df.sort_values(['process', 'ts', 'line'], kind='stable')
    df['dt'] = df.groupby(['process', 'session'], observed=True)['ts'].diff().dt.total_seconds()
    # 一個流程在 session 裡的第一筆若是壓縮的輪詢，至少用首尾時間差
    first = df['dt'].isna() & (df['repeats'] > 1)
    df.loc[first, 'dt'] = (df.loc[first, 'ts'] - df.loc[first, 'ts_first']).dt.total_seconds()
    df.loc[df['step'] == 'Start', 'dt'] = float('nan')     # Start 之前是流程閒置
    new_run = ((df['step'] == 'Start') |
               (df['session'] != df.groupby('process', observed=True)['session'].shift())).astype('int32')
    df['run_no'] = new_run.groupby(df['process'], observed=True).cumsum()
    return df.sort_values(['ts', 'line'], kind='stable').reset_index(drop=True)


def process_runs(df):
    g = df.groupby(['process', 'run_no'], observed=True)
    r = g.agg(start=('ts_first', 'first'), end=('ts', 'last'), lines=('repeats', 'sum'),
              has_start=('step', lambda s: (s == 'Start').any()),
              has_end=('step', lambda s: (s == 'End').any())).reset_index()
    r['duration_s'] = (r['end'] - r['start']).dt.total_seconds()
    r['complete'] = r['has_start'] & r['has_end']
    r['note'] = ''
    r.loc[~r['has_start'], 'note'] = 'log 開始前就在跑'
    r.loc[~r['has_start'] & (r['run_no'] > 1), 'note'] = '機台中斷 (session 切段) 後延續'
    r.loc[r['has_start'] & ~r['has_end'], 'note'] = '到 log 結尾仍未結束'
    r['process'] = r['process'].astype(str)
    return r.drop(columns=['has_start', 'has_end']).sort_values('start').reset_index(drop=True)


def process_summary(df, runs, total_lines):
    g = df.groupby('process', observed=True)
    s = pd.DataFrame({
        'lines': g['repeats'].sum(),
        'events': g.size(),
        'first': g['ts_first'].min(),
        'last': g['ts'].max(),
        'failed_lines': df[df['result'] == 'FAILED'].groupby('process', observed=True)['repeats'].sum(),
    }).fillna({'failed_lines': 0})
    s.index = s.index.astype(str)
    r = runs.groupby('process').agg(runs=('run_no', 'count'), total_run_s=('duration_s', 'sum'),
                                    mean_run_s=('duration_s', 'mean'), max_run_s=('duration_s', 'max'))
    s = s.join(r)
    s['share_of_log_%'] = (s['lines'] / max(total_lines, 1) * 100).round(1)
    s.index.name = 'process'
    return s.sort_values('lines', ascending=False).reset_index()


def step_stats(df):
    d = df.dropna(subset=['dt'])
    s = d.groupby(['process', 'step'], observed=True).agg(
        count=('dt', 'count'), executions=('repeats', 'sum'), total_s=('dt', 'sum'),
        mean_s=('dt', 'mean'), median_s=('dt', 'median'),
        p95_s=('dt', lambda x: x.quantile(0.95)), max_s=('dt', 'max')).reset_index()
    s['process'] = s['process'].astype(str)
    s['step'] = s['step'].astype(str)
    return s.sort_values('total_s', ascending=False).reset_index(drop=True).round(3)


def slowest_events(df, n=50):
    d = df.dropna(subset=['dt']).nlargest(n, 'dt')
    d = d[['ts', 'process', 'step_id', 'step', 'dt', 'repeats', 'result', 'msg', 'line']].copy()
    d['dt'] = d['dt'].round(3)
    return d


def polling_blocks(df, min_repeat=3):
    b = df[df['repeats'] >= min_repeat].copy()
    if b.empty:
        return pd.DataFrame()
    b['wait_s'] = b['dt'].fillna((b['ts'] - b['ts_first']).dt.total_seconds()).round(3)
    b['poll_interval_s'] = ((b['ts'] - b['ts_first']).dt.total_seconds() / (b['repeats'] - 1)).round(3)
    b = b.rename(columns={'ts_first': 'first_line_ts', 'ts': 'end'})
    b['last_msg'] = b['msg'].str[:150]
    return b[['process', 'step_id', 'step', 'first_line_ts', 'end', 'repeats', 'wait_s',
              'poll_interval_s', 'last_msg', 'line']].sort_values('wait_s', ascending=False).reset_index(drop=True)


RUN_RE = re.compile(r'Starting Process: (.+?) \(')
STATE_RE = re.compile(r'Check Process State: (.+)$')


BIN_RE = re.compile(r'Send Answer successfull\. "BIN')


def detect_die_process(df) -> Optional[str]:
    """Die 流程 = 送出 "BIN ..." 回覆次數最多的流程。都沒有就回傳 None。"""
    hit = df[df['msg'].str.contains(BIN_RE, regex=True)]
    if hit.empty:
        return None
    return str(hit['process'].astype(str).value_counts().idxmax())


def detect_listener(df) -> Optional[str]:
    """握手 listener = 同一流程中「緊接在 Send Answer 之後」被 Run 起來最多次的 subprocess (至少 3 次)。"""
    d = df[['process', 'msg']].copy()
    d['prev'] = d.groupby('process', observed=True)['msg'].shift()
    runs = d[d['msg'].str.contains('Starting Process', regex=False)
             & d['prev'].fillna('').str.contains('Send Answer successfull', regex=False)]
    if runs.empty:
        return None
    names = runs['msg'].str.extract(RUN_RE)[0].dropna()
    if names.empty:
        return None
    vc = names.value_counts()
    return str(vc.index[0]) if vc.iloc[0] >= 3 else None


def subprocess_calls(df):
    out, pending = [], {}
    m_run = df['msg'].str.contains('Starting Process', regex=False)
    steps = s_str(df, 'step')
    m_state = steps.str.startswith('Check Process State: ') & (df['result'] == 'OK')
    sub = df[m_run | m_state]
    for row, step in zip(sub.itertuples(), steps[m_run | m_state]):
        if 'Starting Process' in row.msg and step.startswith('Run '):
            m = RUN_RE.search(row.msg)
            sub = m.group(1) if m else step[4:]
            pending[(row.process, sub)] = (row.ts, row.line)
        else:
            m = STATE_RE.match(step)
            if m:
                key = (row.process, m.group(1))
                if key in pending:
                    t0, ln = pending.pop(key)
                    out.append({'mainprocess': str(row.process), 'subprocess': m.group(1), 'start': t0, 'end': row.ts,
                                'wait_s': (row.ts - t0).total_seconds(),
                                'exec_result': 'OK' if 'ExecResult: OK' in row.msg else 'Not OK',
                                'line': ln})
    return pd.DataFrame(out, columns=['mainprocess', 'subprocess', 'start', 'end', 'wait_s', 'exec_result', 'line'])


def subprocess_stats(cc):
    if cc.empty:
        return pd.DataFrame(columns=['mainprocess', 'subprocess', 'count', 'total_s', 'mean_s', 'median_s', 'max_s'])
    return (cc.groupby(['mainprocess', 'subprocess'])['wait_s']
              .agg(count='count', total_s='sum', mean_s='mean', median_s='median', max_s='max')
              .sort_values('total_s', ascending=False).round(2).reset_index())


ANSWER_RE = re.compile(r'Send Answer successfull\. "(.*)"')
CMD_RE = re.compile(r'Get Command successfull\. "(.*)"')


def normalise_cmd(s: str) -> str:
    """'XY 4 27' -> 'XY', 'OPM_POS READY 12' -> 'OPM_POS READY'，只留指令關鍵字。"""
    toks = [t for t in str(s).split() if not re.fullmatch(r'-?[\d.,]+', t)]
    return ' '.join(toks[:2]) if toks else str(s)


def prober_handshakes(df, cc, listener: Optional[str]):
    cols = ['mainprocess', 'start', 'end', 'wait_s', 'answer', 'answer_key']
    if cc.empty or not listener:
        return pd.DataFrame(columns=cols)
    lst = cc[cc['subprocess'] == listener]
    if lst.empty:
        return pd.DataFrame(columns=cols)
    ans = df[df['msg'].str.contains('Send Answer successfull', regex=False)][['ts', 'process', 'msg']].copy()
    ans['answer'] = ans['msg'].str.extract(ANSWER_RE)[0]
    ans['process'] = ans['process'].astype(str)
    rows = []
    for p, g in lst.groupby('mainprocess'):
        a = ans[ans['process'] == p].sort_values('ts')
        if a.empty:
            continue
        rows.append(pd.merge_asof(g.sort_values('start'), a[['ts', 'answer']],
                                  left_on='start', right_on='ts', direction='backward'))
    if not rows:
        return pd.DataFrame(columns=cols)
    hs = pd.concat(rows, ignore_index=True)
    hs['answer_key'] = hs['answer'].fillna('(無)').map(normalise_cmd)
    return hs[cols]


def handshake_stats(hs):
    if hs.empty:
        return pd.DataFrame(columns=['answer_key', 'count', 'total_s', 'median_s', 'max_s'])
    return (hs.groupby('answer_key')['wait_s']
              .agg(count='count', total_s='sum', median_s='median', max_s='max')
              .sort_values('total_s', ascending=False).round(2).reset_index())


def received_commands(df):
    c = df[df['msg'].str.contains('Get Command successfull', regex=False)][['ts', 'process', 'msg']].copy()
    c['command'] = c['msg'].str.extract(CMD_RE)[0]
    c['command_key'] = c['command'].map(normalise_cmd)
    return c.drop(columns=['msg'])


SAVE_RE = re.compile(r'Save Data successfull\. (.+?) = (.*)$')


def saved_values(df):
    s = df[df['step'] == 'Save Data'][['ts', 'process', 'msg', 'line']].copy()
    kv = s['msg'].str.extract(SAVE_RE)
    s['var'], s['value'] = kv[0], kv[1]
    s['value_num'] = pd.to_numeric(s['value'], errors='coerce')
    return s.drop(columns=['msg']).dropna(subset=['var'])


def categorize(step: str, msg: str, listener: Optional[str] = None, custom=()) -> str:
    for name, step_rx, msg_rx in custom:       # 自訂規則優先；step 與 msg 都有寫時兩個都要符合
        if (step_rx is None or step_rx.search(step)) and (msg_rx is None or msg_rx.search(msg)):
            return name
    s = step.lower()
    if listener and s == f'check process state: {listener.lower()}':
        return 'Prober/Tester 回覆等待'
    if s.startswith('check process state'):
        return '等待 subprocess'
    if 'profile scan' in s or 'area scan' in s or 'spiral' in s or 'gradient' in s:
        return '光學對位掃描'
    if 'delay' in s:
        return '固定延遲 (Delay)'
    if 'move' in s or s.startswith('[') or 'move' in msg.lower():
        return '軸移動'
    if s.startswith('daq') or 'opm' in s:
        return 'DAQ/光功率讀值'
    if 'save data' in s or 'create new part' in s:
        return '資料存檔'
    if 'secs gem' in s:
        return 'SECS/GEM'
    if 'vision' in s or 'acquire' in s or 'shape' in s or 'autofocus' in s:
        return 'Vision'
    return '其他 (邏輯/字串/計時)'


DIE_META = RESERVED_CATEGORIES


def die_cycles(df, proc: Optional[str], listener: Optional[str] = None, custom=()):
    """以 die 流程送出 "BIN ..." 當作一顆 die 結束；每次 die 流程重新開始 (換片/重開) 就重新起算。"""
    if not proc:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    d = df[df['process'] == proc].reset_index(drop=True)
    if d.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    answer = d['msg'].str.extract(ANSWER_RE)[0].fillna('')
    is_bin = answer.str.startswith('BIN').to_numpy()
    if not is_bin.any():
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    cat = pd.Series([categorize(a, b, listener, custom) for a, b in zip(d['step'].astype(str), d['msg'])])
    ts, dt, run = d['ts'], d['dt'], d['run_no'].to_numpy()
    steps = d['step'].astype(str)
    cycles, phases, contrib = [], [], []
    die_no, seg_start, cur_run, wafer = 0, 0, None, 0
    for i in range(len(d)):
        if run[i] != cur_run:          # 新的一段 die 流程
            cur_run, seg_start = run[i], i
            seg_t0 = ts.iloc[i]
            wafer += 1
            first_in_run = True
        if not is_bin[i]:
            continue
        die_no += 1
        sl = slice(seg_start, i + 1)
        seg_dt, seg_cat = dt.iloc[sl], cat.iloc[sl]
        xy = answer.iloc[sl]
        xy = xy[xy.str.startswith('XY ')]
        rec = {'die_no': die_no, 'run': wafer, 'first_in_run': first_in_run,
               'xy': xy.iloc[0][3:] if len(xy) else '', 'start': seg_t0, 'end': ts.iloc[i],
               'cycle_s': round((ts.iloc[i] - seg_t0).total_seconds(), 3), 'bin': answer.iloc[i]}
        rec.update({k: round(v, 2) for k, v in seg_dt.groupby(seg_cat).sum().items()})
        long_ = seg_dt > 60
        rec['note'] = '; '.join(f'{st} {v:.0f}s' for st, v in zip(steps.iloc[sl][long_], seg_dt[long_])
                                if not (listener and st.endswith(listener)))
        cycles.append(rec)
        if not first_in_run:     # 只用穩定狀態的 die 算每顆 die 的步驟貢獻
            contrib.append(seg_dt.groupby(steps.iloc[sl]).sum())
        big = seg_dt > 2
        for sid, st, c, v in zip(d['step_id'].iloc[sl][big], steps.iloc[sl][big], seg_cat[big], seg_dt[big]):
            phases.append({'die_no': die_no, 'step_id': sid, 'step': st, 'cat': c, 'dt': round(v, 2)})
        # 下一顆從這顆 BIN 的時間點起算 (BIN 之後第一步的耗時本來就是從 BIN 算起)
        seg_start, seg_t0, first_in_run = i + 1, ts.iloc[i], False
    if contrib:
        cs = pd.concat(contrib, axis=1).fillna(0)
        per_die = pd.DataFrame({'step': cs.index, 'per_die_mean_s': cs.mean(axis=1).values,
                                'per_die_median_s': cs.median(axis=1).values, 'dies': cs.shape[1]})
        per_die = per_die.sort_values('per_die_mean_s', ascending=False).round(3).reset_index(drop=True)
    else:
        per_die = pd.DataFrame(columns=['step', 'per_die_mean_s', 'per_die_median_s', 'dies'])
    return pd.DataFrame(cycles), pd.DataFrame(phases), per_die


def die_map(cyc) -> pd.DataFrame:
    """每個 XY 座標的週期 (穩定狀態的 die)。同一座標量多次或多片 wafer 時取中位數。"""
    cols = ['x', 'y', 'dies', 'cycle_median_s', 'cycle_max_s', 'vs_median_pct']
    if cyc.empty:
        return pd.DataFrame(columns=cols)
    f = _steady(cyc)
    xy = f['xy'].astype(str).str.extract(r'^\s*(-?\d+)[\s,]+(-?\d+)')
    d = pd.DataFrame({'x': pd.to_numeric(xy[0]), 'y': pd.to_numeric(xy[1]), 'cycle_s': f['cycle_s']}).dropna()
    if d.empty:
        return pd.DataFrame(columns=cols)
    g = d.astype({'x': 'int64', 'y': 'int64'}).groupby(['x', 'y'])['cycle_s']
    m = g.agg(dies='count', cycle_median_s='median', cycle_max_s='max').reset_index()
    m['vs_median_pct'] = (m['cycle_median_s'] / f['cycle_s'].median() - 1) * 100
    return m[cols].round(2)


def die_phase_stats(ph):
    if ph.empty:
        return ph
    return (ph.groupby(['step_id', 'step', 'cat'])['dt'].agg(count='count', mean_s='mean', max_s='max')
              .round(2).sort_values('mean_s', ascending=False).reset_index())


def profile_scans(df, proc: Optional[str]):
    d = df[(df['process'] == proc) & s_str(df, 'step').str.startswith('Profile Scan')]
    if d.empty:
        return pd.DataFrame()
    ex = d['extra'].map(parse_extra)
    return pd.DataFrame({'ts': d['ts'], 'step_id': d['step_id'], 'step': d['step'].astype(str),
                         'max_val': ex.map(lambda e: e.get('Maximum Measurement Value')),
                         'final_val': ex.map(lambda e: e.get('Final Measurement Value')),
                         'dt': d['dt'].round(3)})


def _median_without(sorted_vals, k: int) -> float:
    """已排序的數列拿掉第 k 個之後的中位數 (leave-one-out)，不用重新排序。"""
    m = len(sorted_vals) - 1
    hi = m // 2
    pick = [hi] if m % 2 else [hi - 1, hi]
    return float(sum(sorted_vals[j if j < k else j + 1] for j in pick) / len(pick))


def outlier_steps(df, factor=5.0, min_s=10.0):
    """同 (流程, 步驟) 這次比「其他次」中位數慢 factor 倍以上。輪詢區塊不算。"""
    import numpy as np
    d = df[df['dt'].notna() & (df['repeats'] < 3)]
    d = d[~s_str(d, 'step').str.startswith('Check Process State')]
    rows = []
    for (p, st), g in d.groupby(['process', 'step'], observed=True):
        if len(g) < 2 or g['dt'].max() < min_s:
            continue
        vals = np.sort(g['dt'].to_numpy())
        for r in g[g['dt'] >= min_s].itertuples():
            med = _median_without(vals, int(np.searchsorted(vals, r.dt)))
            if r.dt >= factor * max(med, 0.5):
                rows.append({'ts': r.ts, 'process': str(p), 'step_id': r.step_id, 'step': str(st),
                             'dt': round(r.dt, 3), 'others_median_s': round(med, 3), 'n': len(g),
                             'times_median': round(r.dt / max(med, 0.5), 1), 'msg': r.msg[:150], 'line': r.line})
    cols = ['ts', 'process', 'step_id', 'step', 'dt', 'others_median_s', 'n', 'times_median', 'msg', 'line']
    return pd.DataFrame(rows, columns=cols).sort_values('dt', ascending=False).reset_index(drop=True)


ALERT_PATTERNS = [
    ('subprocess 結束但 ExecResult 不是 OK', r'Not Running Finished ExecResult: Not OK'),
    ('存檔狀態為 FAIL', r'Save Data successfull\. (?:Status|BIN) = FAIL'),
    ('外部程式 (例如壓縮/複製資料)', r'Run External Application'),
    ('跳出訊息視窗', r'Configure Message'),
    ('SECS/GEM 失敗', r'SECS GEM.*FAILED'),
    ('刪檔失敗', r'Delete Old Files FAILED'),
]


def alerts(df, custom=()):
    out = []
    for name, pat in [(n, re.compile(p)) for n, p in ALERT_PATTERNS] + list(custom):
        h = df[[bool(pat.search(m)) for m in df['msg']]]
        for r in h.itertuples():
            out.append({'alert': name, 'ts': r.ts, 'process': str(r.process), 'step': str(r.step),
                        'repeats': r.repeats, 'msg': r.msg[:200], 'line': r.line})
    cols = ['alert', 'ts', 'process', 'step', 'repeats', 'msg', 'line']
    return pd.DataFrame(out, columns=cols).sort_values('ts').reset_index(drop=True)


POLL_HINTS = ('Running Not Finished', 'No unprocessed Commands', 'Compare', 'Logical Operation',
              'Search for Value', 'Numeric Comparison', 'Create and Set Global Boolean',
              'Create Global Boolean', 'Create Timer', 'Init Timer', 'Stop Timer', 'Create Counter',
              'Init Counter', 'Increment Counter', 'For-Counter', 'Get Position of next Part',
              'Manipulate Strings', 'Command = ', 'Check Timer')


def failure_table(df, normal=()):
    f = df[df['result'] == 'FAILED'][['process', 'step', 'msg', 'repeats']].copy()
    if f.empty:
        return pd.DataFrame(columns=['type', 'process', 'step', 'msg_pattern', 'count'])
    f['process'] = f['process'].astype(str)
    f['step'] = f['step'].astype(str)
    f['type'] = ['輪詢/條件判斷 (通常正常)' if (any(h in s or h in m for h in POLL_HINTS)
                                      or any(h in s.lower() or h in m.lower() for h in normal)) else '需檢查'
                 for s, m in zip(f['step'], f['msg'])]
    f['msg_pattern'] = f['msg'].str.replace(r'-?\d+(\.\d+)?', 'N', regex=True).str[:120]
    return (f.groupby(['type', 'process', 'step', 'msg_pattern'])['repeats'].sum().rename('count')
             .reset_index().sort_values(['type', 'count'], ascending=[True, False]).reset_index(drop=True))


def global_gaps(df, min_gap=30):
    """整份 (篩選後) log 沒有任何一行的空檔。壓縮過的輪詢用第一行時間，避免把輪詢誤判成空檔。"""
    prev_end = df['ts'].cummax().shift()
    g = (df['ts_first'] - prev_end).dt.total_seconds()
    idx = g[g >= min_gap].index
    return pd.DataFrame({'from': prev_end.loc[idx].values, 'to': df.loc[idx, 'ts_first'].values,
                         'gap_s': g.loc[idx].values,
                         'next_process': df.loc[idx, 'process'].astype(str).values,
                         'next_step': df.loc[idx, 'step'].astype(str).values})


# ============================================================================
# 3. 整體流程
# ============================================================================
@dataclass
class Result:
    label: str
    info: ParseInfo
    opt: Options
    df: pd.DataFrame
    tables: Dict[str, pd.DataFrame]
    summary: List[str]
    metrics: Dict[str, float]
    die_process: Optional[str] = None     # 實際使用的 Die 流程 (自動偵測或使用者指定)
    listener: Optional[str] = None        # 實際使用的握手 listener


def analyze(path: str, opt: Options, label: str = '', progress: ProgressFn = _noop,
            cancel: Optional[threading.Event] = None) -> Result:
    label = label or os.path.basename(path)
    df, info = parse_log(path, opt, progress, cancel)

    def step(p, m):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        progress(p, m)

    step(0.65, '計算步驟耗時…')
    df = add_durations(df, info.breaks)
    runs = process_runs(df)
    psum = process_summary(df, runs, info.kept_lines)
    sstat = step_stats(df)
    step(0.72, '輪詢 / subprocess / Prober 握手…')
    polls = polling_blocks(df)
    cc = subprocess_calls(df)
    cstat = subprocess_stats(cc)
    die_p = detect_die_process(df) if opt.die_process in ('', 'auto') else opt.die_process
    lis = detect_listener(df) if opt.listener in ('', 'auto') else opt.listener
    hs = prober_handshakes(df, cc, lis)
    hs_stat = handshake_stats(hs)
    cmds = received_commands(df)
    saved = saved_values(df)
    kpi = saved[saved['var'].str.contains('Seconds', na=False)]
    step(0.80, 'Die 週期…')
    rules = opt.rules
    cyc, ph, per_die = die_cycles(df, die_p, lis, rules.categories)
    ph_stat = die_phase_stats(ph)
    scans = profile_scans(df, die_p)
    step(0.86, '異常 / 警示 / FAILED 分類…')
    outl = outlier_steps(df, rules.outlier_factor, rules.outlier_min_s)
    alrt = alerts(df, rules.alerts)
    fails = failure_table(df, rules.normal_failed)
    gaps = global_gaps(df)

    tables = {
        '流程摘要': psum, '流程執行段': runs, '步驟耗時統計': sstat, '最慢單一步驟': slowest_events(df),
        '輪詢等待區塊': polls, 'subprocess等待': cstat, 'subprocess明細': cc,
        'Prober握手統計': hs_stat, 'Prober握手明細': hs, '收到的指令': cmds,
        'Die週期': cyc, 'Die長步驟統計': ph_stat, 'Die內步驟平均': per_die,
        'Die座標週期': die_map(cyc), 'ProfileScan結果': scans,
        '異常慢步驟': outl, '警示': alrt, '機台計時KPI': kpi, 'SaveData全部': saved,
        'FAILED分類': fails, '全域空檔': gaps,
    }
    summary, metrics = build_summary(df, info, opt, tables, die_p, lis)
    return Result(label, info, opt, df, tables, summary, metrics, die_p, lis)


def _steady(cyc):
    """去掉每段 die 流程的第一顆 (含暖機/初始化)，剩下的是穩定狀態。"""
    if 'first_in_run' in cyc and (~cyc['first_in_run']).sum() >= 2:
        return cyc[~cyc['first_in_run']]
    return cyc


def build_summary(df, info, opt, T, die_p=None, lis=None):
    S, M = [], {}
    span = (df['ts'].max() - df['ts_first'].min()).total_seconds()
    g = df.groupby('session')
    active = float((g['ts'].max() - g['ts_first'].min()).dt.total_seconds().sum())
    M['時間長度_min'] = span / 60
    M['有效時間_min'] = active / 60     # 扣掉 session 之間的中斷
    M['原始行數'] = info.raw_lines
    M['事件數 (壓縮後)'] = info.events
    t_a, t_b = df.ts_first.min(), df.ts.max()
    end_fmt = '%H:%M:%S' if t_a.date() == t_b.date() else '%Y-%m-%d %H:%M:%S'
    S.append(f'時間範圍 {t_a:%Y-%m-%d %H:%M:%S} ~ {t_b.strftime(end_fmt)}，共 {span / 60:,.1f} 分鐘；'
             f'讀了 {info.raw_lines:,} 行 ({info.size_mb:.1f} MB，{info.seconds:.1f} 秒)，'
             f'壓縮後 {info.events:,} 筆事件，{df.process.nunique()} 個流程')
    if info.truncated:
        S.append(f'⚠ 資料被截斷: {info.truncated}')
    n_sess = int(df['session'].nunique())
    if n_sess > 1:
        S.append(f'log 中有 {n_sess - 1} 次整台機台超過 {SESSION_GAP_S // 60} 分鐘完全沒有紀錄，'
                 f'分成 {n_sess} 段計算 (耗時不跨段；有效時間 {active / 60:,.1f} 分鐘)')
    M['session 數'] = n_sess
    if info.filtered_out:
        S.append(f'篩選條件排除了 {info.filtered_out:,} 行'
                 + (f'；{info.stopped_early}' if info.stopped_early else ''))
    if info.date_order.startswith('日'):
        S.append('時間戳判斷為 日/月/年 格式')
    elif info.date_order != '月/日/年':
        S.append('時間戳的月、日都不超過 12 且沒有跨日，無法分辨順序，依機台預設以 月/日/年 解讀')
    if info.bad_lines:
        S.append(f'{info.bad_lines:,} 行格式不符，已略過 (例: {info.bad_examples[0][:80]})')

    top = df.groupby(['process', 'step'], observed=True)['repeats'].sum().sort_values(ascending=False).head(1)
    if len(top):
        (tp, ts_), tn = top.index[0], int(top.iloc[0])
        S.append(f'最吵的步驟: {tp} 的 "{ts_}" 佔 {tn:,} 行 ({tn / max(info.kept_lines, 1) * 100:.0f}% 的 log)')
    polls = T['輪詢等待區塊']
    if not polls.empty:
        p0 = polls.iloc[0]
        S.append(f'最長的單次等待: {p0.process} 的 "{p0.step}" 重複 {p0.repeats:,} 次，等了 {p0.wait_s / 60:.1f} 分鐘')

    auto_d = opt.die_process in ('', 'auto')
    auto_l = opt.listener in ('', 'auto')
    S.append('Die 流程: ' + (f'{die_p}' if die_p else '找不到 (沒有流程送出 BIN 回覆)')
             + (' (自動偵測)' if auto_d and die_p else '')
             + '；握手 listener: ' + (f'{lis}' if lis else '找不到')
             + (' (自動偵測)' if auto_l and lis else ''))
    if opt.rules.path:
        S.append(f'使用自訂規則檔: {os.path.basename(opt.rules.path)} (分類 {len(opt.rules.categories)} 條、'
                 f'警示 {len(opt.rules.alerts)} 條、正常 FAILED {len(opt.rules.normal_failed)} 條)')
    cyc = T['Die週期']
    if not cyc.empty:
        full = _steady(cyc)
        M['Die 數'] = len(cyc)
        M['Die 週期 中位數_s'] = full.cycle_s.median()
        M['Die 週期 平均_s'] = full.cycle_s.mean()
        M['Die 週期 P90_s'] = full.cycle_s.quantile(0.9)
        M['Die 週期 最長_s'] = full.cycle_s.max()
        n_runs = int(cyc['run'].max())
        S.append(f'Die 週期 ({die_p}): {len(cyc)} 顆' + (f' (分 {n_runs} 段)' if n_runs > 1 else '')
                 + f'，穩定狀態中位數 {full.cycle_s.median():.0f} s，'
                 f'最短 {full.cycle_s.min():.0f} s，最長 {full.cycle_s.max():.0f} s')
        if cyc['first_in_run'].all() and len(cyc) > 2:
            S.append(f'⚠ {die_p} 似乎每顆 die 都重新啟動一次，無法排除暖機的第一顆；'
                     f'週期統計包含全部 die，比對時也無法用「每顆die」基準')
        cats = [c for c in cyc.columns if c not in DIE_META]
        med = full[cats].fillna(0).median()
        for k, v in med.items():
            M[f'每顆 die: {k}_s'] = v
        share = (full[cats].sum() / full['cycle_s'].sum() * 100).sort_values(ascending=False)
        S.append('每顆 die 時間組成: ' + '、'.join(f'{k} {v:.0f}%' for k, v in share.head(5).items()))
        slow = full[full['cycle_s'] > full['cycle_s'].median() * opt.rules.slow_die_ratio]
        if len(slow) > 5:
            S.append(f'異常慢的 die 共 {len(slow)} 顆 (> 中位數 {opt.rules.slow_die_ratio:g} 倍)，最慢 5 顆如下，完整見 Die週期 表')
        for r in slow.nlargest(5, 'cycle_s').itertuples():
            S.append(f'異常慢的 die #{r.die_no} (XY {r.xy}): {r.cycle_s:.0f} s，原因: {r.note or "見 Die週期 表"}')
    hs = T['Prober握手統計']
    if not hs.empty:
        h0 = hs.iloc[0]
        M[f'握手等待中位: {h0.answer_key}_s'] = h0.median_s
        S.append(f'等 Prober/Tester 最久的指令: "{h0.answer_key}"，{int(h0["count"])} 次，'
                 f'中位 {h0.median_s:.1f} s，合計 {h0.total_s / 60:.1f} 分鐘')
    kpi = T['機台計時KPI']
    for r in kpi.groupby('var')['value_num'].agg(['count', 'median', 'max']).itertuples():
        M[f'機台記錄 {r.Index} 中位_s'] = r.median
        S.append(f'機台記錄 {r.Index}: n={r.count}, 中位 {r.median:.1f} s, 最大 {r.max:.1f} s')
    cs = T['subprocess等待']
    cs_ = cs[cs['subprocess'] != (lis or '\x00')]
    for r in cs_.head(8).itertuples():
        M[f'subprocess {r.subprocess} 總等待_s'] = r.total_s
    if len(cs_):
        S.append('等待最久的 subprocess: ' + '、'.join(
            f'{r.mainprocess} → {r.subprocess} {r.total_s / 60:.1f} 分鐘 ({int(r.count)} 次)'
            for r in cs_.head(3).itertuples()))
    outl = T['異常慢步驟']
    M['異常慢步驟數'] = len(outl)
    for r in outl.head(5).itertuples():
        S.append(f'異常慢的單一步驟: {r.ts:%H:%M:%S} {r.process} "{r.step}" {r.dt:.0f} s'
                 f' (同步驟其他次中位 {r.others_median_s:.1f} s，第 {r.line} 行)')
    alrt = T['警示']
    M['警示數'] = int(alrt['repeats'].sum()) if len(alrt) else 0
    for k, g in alrt.groupby('alert'):
        S.append(f'警示「{k}」{int(g["repeats"].sum())} 次，例如 {g.ts.iloc[0]:%H:%M:%S} {g.process.iloc[0]}: {g.msg.iloc[0][:90]}')
    fails = T['FAILED分類']
    real = int(fails.loc[fails['type'] == '需檢查', 'count'].sum()) if not fails.empty else 0
    total_f = int(fails['count'].sum()) if not fails.empty else 0
    M['FAILED 行數'] = total_f
    M['FAILED 需檢查'] = real
    S.append(f'FAILED 共 {total_f:,} 行，其中可能需檢查的 {real} 行，其餘是輪詢/條件判斷')
    return S, M


# ============================================================================
# 4. 比對兩份
# ============================================================================
def compare(A: Result, B: Result) -> Dict[str, pd.DataFrame]:
    la, lb = 'A', 'B'
    out = {}

    # --- 指標總表 ---
    keys = list(dict.fromkeys(list(A.metrics) + list(B.metrics)))
    rows = []
    for k in keys:
        a, b = A.metrics.get(k), B.metrics.get(k)
        d = (b - a) if (a is not None and b is not None) else None
        pct = (d / a * 100) if (d is not None and a not in (0, None)) else None
        rows.append({'metric': k, la: a, lb: b, 'diff': d, 'change_pct': pct})
    out['指標比對'] = pd.DataFrame(rows).round(3)

    # --- 步驟比對 ---
    # 排序依據: die 流程的步驟用「穩定狀態每顆 die 的平均貢獻」(只算完整的 die，不受時間窗切到半顆影響)；
    #           其他流程的步驟用「每小時累計秒數」
    sa, sb = A.tables['步驟耗時統計'], B.tables['步驟耗時統計']
    cols = ['process', 'step', 'count', 'total_s', 'median_s', 'mean_s', 'max_s']
    m = sa[cols].merge(sb[cols], on=['process', 'step'], how='outer', suffixes=('_A', '_B'))
    pa_set = set(A.tables['流程摘要']['process'])
    pb_set = set(B.tables['流程摘要']['process'])
    m['status'] = '兩份都有'
    oa, ob = m['count_B'].isna(), m['count_A'].isna()
    m.loc[oa, 'status'] = '只有 A'
    m.loc[ob, 'status'] = '只有 B'
    m.loc[oa & ~m['process'].isin(pb_set), 'status'] = '只有 A (整個流程 B 沒跑)'
    m.loc[ob & ~m['process'].isin(pa_set), 'status'] = '只有 B (整個流程 A 沒跑)'
    m['type'] = ''
    lis_names = {x for x in (A.listener, B.listener) if x}
    nest = m['step'].str.startswith('Check Process State:') & ~m['step'].isin(
        {f'Check Process State: {x}' for x in lis_names})
    m.loc[nest, 'type'] = '等待 subprocess (已含 subprocess 時間，勿重複加總)'
    ha = max(A.metrics.get('有效時間_min', A.metrics['時間長度_min']) / 60, 1e-9)
    hb = max(B.metrics.get('有效時間_min', B.metrics['時間長度_min']) / 60, 1e-9)
    m['basis'] = '每小時'
    m['A_s'] = m['total_s_A'].fillna(0) / ha
    m['B_s'] = m['total_s_B'].fillna(0) / hb
    pda, pdb = A.tables.get('Die內步驟平均'), B.tables.get('Die內步驟平均')
    if pda is not None and pdb is not None and len(pda) and len(pdb):
        die_p = A.die_process
        va = pda.set_index('step')['per_die_mean_s']
        vb = pdb.set_index('step')['per_die_mean_s']
        isd = m['process'] == die_p
        m.loc[isd, 'basis'] = '每顆die'
        m.loc[isd, 'A_s'] = m.loc[isd, 'step'].map(va).fillna(0)
        m.loc[isd, 'B_s'] = m.loc[isd, 'step'].map(vb).fillna(0)
    m['delta_s'] = m['B_s'] - m['A_s']
    m['delta_median_s'] = m['median_s_B'] - m['median_s_A']
    m['median_ratio'] = m['median_s_B'] / m['median_s_A'].where(m['median_s_A'] > 0)
    # 兩種基準單位不同，分開排序: 先列「每顆die」，再列「每小時」
    m['_k1'] = (m['basis'] != '每顆die').astype(int)
    m['_k2'] = -m['delta_s'].abs()
    m = m.sort_values(['_k1', '_k2']).drop(columns=['_k1', '_k2']).reset_index(drop=True)
    front = ['process', 'step', 'status', 'type', 'basis', 'A_s', 'B_s', 'delta_s', 'median_s_A', 'median_s_B',
             'delta_median_s', 'median_ratio', 'count_A', 'count_B', 'total_s_A', 'total_s_B']
    m = m[front + [c for c in m.columns if c not in front]]
    out['步驟比對'] = m.round(3)

    # --- 流程執行時間 ---
    pa, pb = A.tables['流程摘要'], B.tables['流程摘要']
    pc = ['process', 'lines', 'runs', 'total_run_s', 'mean_run_s', 'max_run_s']
    p = pa[pc].merge(pb[pc], on='process', how='outer', suffixes=('_A', '_B'))
    p['delta_mean_run_s'] = p['mean_run_s_B'] - p['mean_run_s_A']
    out['流程比對'] = p.sort_values('delta_mean_run_s', key=lambda s: s.abs(), ascending=False).round(2)

    # --- subprocess 等待 ---
    ca, cb = A.tables['subprocess等待'], B.tables['subprocess等待']
    c = ca.merge(cb, on=['mainprocess', 'subprocess'], how='outer', suffixes=('_A', '_B'))
    if not c.empty:
        c['delta_median_s'] = c['median_s_B'] - c['median_s_A']
        c = c.sort_values('delta_median_s', key=lambda s: s.abs(), ascending=False)
    out['subprocess比對'] = c.round(2)

    # --- Prober 握手 ---
    ha_, hb_ = A.tables['Prober握手統計'], B.tables['Prober握手統計']
    h = ha_.merge(hb_, on='answer_key', how='outer', suffixes=('_A', '_B'))
    if not h.empty:
        h['delta_median_s'] = h['median_s_B'] - h['median_s_A']
        h = h.sort_values('delta_median_s', key=lambda s: s.abs(), ascending=False)
    out['握手比對'] = h.round(2)

    # --- Die 時間組成 ---
    da, db = A.tables['Die週期'], B.tables['Die週期']
    if not da.empty or not db.empty:
        def comp(d):
            if d.empty:
                return pd.Series(dtype=float)
            f = _steady(d)
            cats = [x for x in f.columns if x not in DIE_META]
            s = f[cats].fillna(0).median()
            s['整顆 die 週期'] = f['cycle_s'].median()
            return s
        dc = pd.DataFrame({'A_median_s': comp(da), 'B_median_s': comp(db)})
        dc['diff_s'] = dc['B_median_s'] - dc['A_median_s']
        dc.index.name = 'category'
        out['Die組成比對'] = dc.reset_index().round(2)
        out['_dieA'] = da  # type: ignore
        out['_dieB'] = db  # type: ignore

    # --- 警示 / 異常 ---
    al = pd.concat([A.tables['警示'].assign(source='A'), B.tables['警示'].assign(source='B')], ignore_index=True)
    out['警示比對'] = al.groupby(['alert', 'source']).size().unstack(fill_value=0).reset_index() if not al.empty \
        else pd.DataFrame(columns=['alert', 'A', 'B'])
    ol = pd.concat([A.tables['異常慢步驟'].assign(source='A'), B.tables['異常慢步驟'].assign(source='B')],
                   ignore_index=True)
    out['異常慢步驟'] = ol
    return out


def compare_summary(A: Result, B: Result, C) -> List[str]:
    S = [f'A = {A.label}  ({A.metrics["時間長度_min"]:.0f} 分鐘，{A.info.raw_lines:,} 行)',
         f'B = {B.label}  ({B.metrics["時間長度_min"]:.0f} 分鐘，{B.info.raw_lines:,} 行)']
    for R, n in ((A, 'A'), (B, 'B')):
        if R.info.truncated:
            S.append(f'⚠ {n} 的資料被截斷: {R.info.truncated}')
    a, b = A.metrics.get('Die 週期 中位數_s'), B.metrics.get('Die 週期 中位數_s')
    if a and b:
        S.append(f'Die 週期中位數: A {a:.1f} s → B {b:.1f} s ({b - a:+.1f} s, {(b - a) / a * 100:+.1f}%)；'
                 f'Die 數 A {A.metrics.get("Die 數", 0):.0f} / B {B.metrics.get("Die 數", 0):.0f}')
    dc = C.get('Die組成比對')
    if dc is not None and not dc.empty:
        d2 = dc[dc['category'] != '整顆 die 週期'].copy()
        d2 = d2.reindex(d2['diff_s'].abs().sort_values(ascending=False).index).head(3)
        S.append('每顆 die 變化最大的類別: ' + '、'.join(f'{r["category"]} {r["diff_s"]:+.1f} s' for _, r in d2.iterrows()))
    sm = C['步驟比對']
    both = sm[(sm['status'] == '兩份都有') & (sm['type'] == '')].head(6)
    for _, r in both.iterrows():
        S.append(f'{r.process} "{r.step}": 中位 {r.median_s_A:.2f} → {r.median_s_B:.2f} s，'
                 f'{r.basis}貢獻 {r.A_s:.1f} → {r.B_s:.1f} s ({r.delta_s:+.1f} s)')
    oa = sm[sm['status'] == '只有 A']
    ob = sm[sm['status'] == '只有 B']
    if len(oa) or len(ob):
        S.append(f'同一個流程裡，步驟只出現在 A: {len(oa)} 個，只出現在 B: {len(ob)} 個 '
                 f'(recipe 或流程分支不同，見「步驟比對」表的 status 欄)')
    pa = sm.loc[sm['status'].str.contains('B 沒跑'), 'process'].unique()
    pb = sm.loc[sm['status'].str.contains('A 沒跑'), 'process'].unique()
    if len(pa):
        S.append(f'只在 A 跑過的流程: {", ".join(pa[:8])}' + (' …' if len(pa) > 8 else ''))
    if len(pb):
        S.append(f'只在 B 跑過的流程: {", ".join(pb[:8])}' + (' …' if len(pb) > 8 else ''))
    for k in ('警示數', '異常慢步驟數', 'FAILED 需檢查'):
        if k in A.metrics or k in B.metrics:
            S.append(f'{k}: A {A.metrics.get(k, 0):.0f} / B {B.metrics.get(k, 0):.0f}')
    return S


# ============================================================================
# 4b. 趨勢: 多份 log 依時間排列
# ============================================================================
CAT_PREFIX = '每顆 die: '
LOG_EXTS = ('.log', '.txt', '.gz')


@dataclass
class TrendItem:
    """趨勢裡的一份 log。只留指標，不留事件，所以一次看很多份也不會吃光記憶體。"""
    label: str
    path: str
    start: Optional[pd.Timestamp]
    end: Optional[pd.Timestamp]
    metrics: Dict[str, float]
    die_steps: Dict[str, float]           # 步驟 -> 每顆 die 平均秒數
    truncated: str = ''


def expand_logs(paths) -> List[str]:
    """展開資料夾 (只看第一層的 .log/.txt/.gz) 與萬用字元 (Windows 命令列不會自己展開)，並去掉重複。"""
    import glob
    out = []
    for p in paths:
        if os.path.isdir(p):
            found = [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.lower().endswith(LOG_EXTS)]
        elif os.path.isfile(p):
            found = [p]
        else:
            found = sorted(x for x in glob.glob(p, recursive=True) if os.path.isfile(x))
        if not found:
            raise FileNotFoundError(f'找不到 log: {p}')
        out += found
    seen, uniq = set(), []
    for p in out:
        k = os.path.normcase(os.path.abspath(p))
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def _trend_from_json(path: str) -> TrendItem:
    """讀以前 analyze 輸出的 report_summary.json，不用重新解析原始 log。"""
    import json
    with open(path, encoding='utf-8-sig') as f:
        try:
            d = json.load(f)
        except json.JSONDecodeError:
            raise ValueError('不是正確的 JSON')
    if not isinstance(d, dict) or d.get('type') != 'single' or not isinstance(d.get('metrics'), dict):
        raise ValueError('不是 analyze 產生的 report_summary.json')
    tr = d.get('time_range') or {}
    return TrendItem(d.get('label') or os.path.basename(path), path,
                     pd.Timestamp(tr['start']) if tr.get('start') else None,
                     pd.Timestamp(tr['end']) if tr.get('end') else None,
                     {k: v for k, v in d['metrics'].items() if isinstance(v, (int, float))},
                     {x['step']: x['per_die_mean_s'] for x in d.get('die_steps') or []},
                     (d.get('file') or {}).get('truncated') or '')


def _trend_from_result(R: Result) -> TrendItem:
    pdm = R.tables['Die內步驟平均']
    return TrendItem(R.label, R.info.path, R.df['ts_first'].min(), R.df['ts'].max(), R.metrics,
                     dict(zip(pdm['step'], pdm['per_die_mean_s'])), R.info.truncated)


def _unique_labels(items: List[TrendItem]):
    """檔名相同時加上資料夾名稱，還是相同就加編號，圖表與表格才分得出來。"""
    def dups():
        names = [x.label for x in items]
        return [x for x in items if names.count(x.label) > 1]
    for x in dups():
        x.label = f'{os.path.basename(os.path.dirname(os.path.abspath(x.path)))}/{x.label}'
    count: Dict[str, int] = {}
    for x in dups():
        count[x.label] = count.get(x.label, 0) + 1
        x.label += f' #{count[x.label]}'


def _others_median(vals: List[Optional[float]], i: int) -> Optional[float]:
    s = pd.Series([v for j, v in enumerate(vals) if j != i and v is not None], dtype=float).dropna()
    return float(s.median()) if len(s) else None


def _steady_drift(vals: List[float]):
    """持續變慢或變快: 回傳 (從第一份到最後一份的變化量, 一致程度 -1~1)。
    用兩兩斜率的中位數 (Theil-Sen)，單一份特別慢不會影響結果。"""
    n = len(vals)
    sl = [float(vals[j] - vals[i]) / (j - i) for i in range(n) for j in range(i + 1, n)]
    tau = sum((x > 0) - (x < 0) for x in sl) / len(sl)
    return float(pd.Series(sl).median()) * (n - 1), tau


def build_trend(items: List[TrendItem], threshold: float = 10.0):
    """回傳 (表格 dict, 摘要)。threshold = 週期和其他份的中位數差幾 % 要標記。"""
    items.sort(key=lambda x: (x.start is None, x.start or pd.Timestamp(0), x.label))
    _unique_labels(items)
    labels = [x.label for x in items]
    med = [x.metrics.get('Die 週期 中位數_s') for x in items]
    n_die = sum(v is not None for v in med)
    rows, notes = [], []
    for i, x in enumerate(items):
        M, m = x.metrics, med[i]
        base = _others_median(med, i) if m is not None else None
        pct = (m / base - 1) * 100 if base else None
        flag = cause = ''
        if pct is not None and n_die >= 3 and abs(pct) >= threshold:      # 只有兩份時分不出是誰不正常
            flag = '偏慢' if pct > 0 else '偏快'
            # 原因: 每顆 die 的步驟 (舊版 JSON 沒有步驟時改看類別) 和其他份中位數差最多的
            get = [y.die_steps or {k[len(CAT_PREFIX):-2]: v for k, v in y.metrics.items()
                                   if k.startswith(CAT_PREFIX)} for y in items]
            if x.die_steps:
                get = [y.die_steps if y.die_steps else None for y in items]
            diffs = {}
            for k in {k for g in get if g for k in g}:
                b = _others_median([None if g is None else g.get(k, 0.0) for g in get], i)
                if b is not None:
                    diffs[k] = get[i].get(k, 0.0) - b
            if diffs:
                k = (max if pct > 0 else min)(sorted(diffs), key=lambda z: diffs[z])
                cause = f'{k} {diffs[k]:+.1f} s/die'
            notes.append(f'{flag}: {x.label}，Die 週期中位數 {m:.1f} s，比其他份的中位數 {base:.1f} s '
                         f'{"多" if pct > 0 else "少"} {abs(pct):.1f}%' + (f'，差最多的是 {cause}' if cause else ''))
        rows.append({'order': i + 1, 'label': x.label, 'start': x.start, 'dies': M.get('Die 數'),
                     'cycle_median_s': m, 'cycle_p90_s': M.get('Die 週期 P90_s'), 'others_median_s': base,
                     'diff_pct': pct, 'flag': flag, 'main_cause': cause, 'active_min': M.get('有效時間_min'),
                     'alerts': M.get('警示數'), 'slow_steps': M.get('異常慢步驟數'),
                     'failed_to_check': M.get('FAILED 需檢查'), 'path': x.path})
    t = pd.DataFrame(rows)
    num = list(t.select_dtypes('number').columns)
    t[num] = t[num].round(2)
    T = {'趨勢總表': t}

    cats = list(dict.fromkeys(k for x in items for k in x.metrics if k.startswith(CAT_PREFIX)))
    T['Die組成趨勢'] = pd.DataFrame(
        [{'label': x.label, **{k[len(CAT_PREFIX):-2]: x.metrics.get(k, 0.0) for k in cats}}
         for x, m in zip(items, med) if m is not None]).round(2) if cats else pd.DataFrame()

    have = [x for x in items if x.die_steps]
    st = pd.DataFrame({x.label: pd.Series(x.die_steps, dtype=float) for x in have}).fillna(0.0)
    if len(have) >= 2:
        st.insert(0, 'range_s', st.max(axis=1) - st.min(axis=1))      # 各份之間差最多幾秒
        st = st.sort_values('range_s', ascending=False).rename_axis('step').reset_index().round(3)
        T['Die步驟趨勢'] = st
    else:
        T['Die步驟趨勢'] = pd.DataFrame()

    keys = list(dict.fromkeys(k for x in items for k in x.metrics))
    T['指標趨勢'] = pd.DataFrame([{'metric': k, **{x.label: x.metrics.get(k) for x in items}} for k in keys]).round(3)

    S = [f'共 {len(items)} 份 log，依開始時間排列: {labels[0]} ~ {labels[-1]}']
    good = [v for v in med if v is not None]
    if good:
        S.append(f'Die 週期中位數: 最短 {min(good):.1f} s ({labels[med.index(min(good))]})，'
                 f'最長 {max(good):.1f} s ({labels[med.index(max(good))]})，整體中位 {pd.Series(good).median():.1f} s')
    if n_die < len(items):
        S.append(f'{len(items) - n_die} 份沒有 Die 週期 (找不到 BIN 回覆)，不列入週期比較')
    if len(good) >= 5:
        d, tau = _steady_drift(good)
        p = d / pd.Series(good).median() * 100
        if abs(tau) >= 0.6 and abs(p) >= threshold / 2:
            S.append(f'⚠ Die 週期持續{"變慢" if d > 0 else "變快"}: 從第一份到最後一份約 {d:+.1f} s ({p:+.1f}%)')
    if n_die >= 3:
        S += [f'⚠ {x}' for x in notes] or [f'沒有任何一份的 Die 週期和其他份差超過 {threshold:g}%']
    elif good:
        S.append('有 Die 週期的 log 不到 3 份，無法判斷哪一份不正常，只列數字')
    S += [f'⚠ {x.label} 的資料被截斷: {x.truncated}' for x in items if x.truncated]
    return T, S


# ============================================================================
# 5. 圖表與報告
# ============================================================================
PALETTE = ['#2a6f97', '#e07a5f', '#81b29a', '#f2cc8f', '#6d597a', '#3d405b', '#b56576', '#9c9c9c',
           '#52796f', '#e9c46a']
# 時間組成各類別固定用同一個顏色與堆疊順序，不同報告才能對著看。順序經過色盲可辨識度檢查，不要任意調換
CAT_COLORS = {
    'Prober/Tester 回覆等待': '#257de0', '光學對位掃描': '#f47230', '軸移動': '#00b894',
    '固定延遲 (Delay)': '#f2a600', '等待 subprocess': '#ee7fac', 'Vision': '#008a17',
    'DAQ/光功率讀值': '#6a4ce2', '資料存檔': '#ec4647'}
CAT_OTHER = '其他'
CAT_OTHER_COLOR = '#a8adb3'
WARN_COLOR = '#b00020'
ALL_FORMATS = ('html', 'pdf', 'xlsx', 'md', 'json', 'png')
FORMAT_LABELS = {'html': 'HTML', 'pdf': 'PDF', 'xlsx': 'Excel', 'md': 'Markdown', 'json': 'JSON',
                 'png': 'PNG 圖檔'}


def parse_formats(s) -> List[str]:
    if isinstance(s, (list, tuple)):
        items = list(s)
    else:
        items = [x.strip().lower() for x in str(s).split(',')]
    alias = {'excel': 'xlsx', 'markdown': 'md', 'htm': 'html', 'images': 'png', 'all': 'all'}
    out = []
    for x in items:
        x = alias.get(x, x)
        if x == 'all':
            return list(ALL_FORMATS)
        if x and x not in ALL_FORMATS:
            raise ValueError(f'不支援的輸出格式: {x} (可用: {",".join(ALL_FORMATS)})')
        if x and x not in out:
            out.append(x)
    return out or ['html', 'xlsx']


_PLT = None


def _plt():
    """載入 matplotlib (Agg)，並挑一個系統上有的中文字型。"""
    global _PLT
    if _PLT is not None:
        return _PLT
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    wanted = ['Microsoft JhengHei', 'Microsoft YaHei', 'Noto Sans CJK TC', 'Noto Sans CJK JP',
              'Noto Sans TC', 'PingFang TC', 'Heiti TC', 'SimHei', 'WenQuanYi Zen Hei']
    have = {f.name for f in font_manager.fontManager.ttflist}
    for w in wanted:
        if w in have:
            matplotlib.rcParams['font.sans-serif'] = [w] + list(matplotlib.rcParams['font.sans-serif'])
            break
    matplotlib.rcParams['axes.unicode_minus'] = False
    matplotlib.rcParams['pdf.fonttype'] = 3      # Type 3: 可用 .ttc 中文字型，PDF 只嵌入用到的字
    _PLT = plt
    return plt


def fig_png(fig, dpi=130) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format='png', dpi=dpi, bbox_inches='tight', facecolor='white')
    return buf.getvalue()


def _category_stack(d: pd.DataFrame):
    """把類別欄整理成 [(名稱, 數值, 顏色)]。自訂類別用沒出現的內建類別的顏色；佔比很小或沒有顏色可用的併入「其他」。"""
    d = d.fillna(0)
    total = d.sum()
    big = [c for c in d.columns if total[c] >= 0.005 * max(total.sum(), 1e-9)]
    color = {c: CAT_COLORS[c] for c in big if c in CAT_COLORS}
    free = [v for k, v in CAT_COLORS.items() if k not in color]
    custom = sorted(c for c in big if c not in CAT_COLORS and not c.startswith(CAT_OTHER) and c != 'SECS/GEM')
    color.update(zip(custom, free))
    rank = list(CAT_COLORS.values())
    out = [(c, d[c], color[c]) for c in sorted(color, key=lambda c: rank.index(color[c]))]
    rest = d[[c for c in d.columns if c not in color]].sum(axis=1)
    if rest.sum() > 0:
        out.append((CAT_OTHER, rest, CAT_OTHER_COLOR))
    return out


def _stacked_bars(ax, x, d: pd.DataFrame, width: float, gap: bool):
    bottom = None
    for name, v, color in _category_stack(d):
        v = v.to_numpy()
        ax.bar(x, v, bottom=bottom, label=name, color=color, width=width,
               edgecolor='white', linewidth=0.8 if gap else 0)
        bottom = v if bottom is None else bottom + v


def chart_die_map(m: pd.DataFrame, slow_ratio: float):
    """晶圓座標圖: 每個 XY 位置的 Die 週期。只有一排、或座標太少時看不出分布，不畫。"""
    if len(m) < 6 or m['x'].nunique() < 2 or m['y'].nunique() < 2:
        return None
    plt = _plt()
    from matplotlib.colors import LinearSegmentedColormap
    g = m.pivot(index='y', columns='x', values='cycle_median_s')
    ny, nx = g.shape
    med = float(m['cycle_median_s'].median())
    lo, top = float(m['cycle_median_s'].min()), float(m['cycle_median_s'].max())
    hi = max(min(top, med * slow_ratio), lo + 1)        # 少數特別慢的 die 不要把其他位置的差異壓平
    cmap = LinearSegmentedColormap.from_list('pla_seq', ['#cce3fd', '#6aabf1', '#257de0', '#0e3d7e'])
    fig, ax = plt.subplots(figsize=(min(13, max(6, 0.62 * nx + 2.5)), min(11, max(3.2, 0.42 * ny + 1.8))))
    pc = ax.pcolormesh(range(nx + 1), range(ny + 1), g.to_numpy(), cmap=cmap, vmin=lo, vmax=hi,
                       edgecolors='white', linewidth=2 if len(m) < 400 else 0.5)
    if nx <= 20 and ny <= 25:
        for i in range(ny):
            for j in range(nx):
                v = g.iat[i, j]
                if v == v:
                    ax.text(j + .5, i + .5, f'{v:.0f}', ha='center', va='center', fontsize=8,
                            color='white' if (v - lo) / (hi - lo) > 0.5 else '#191919')
    ex, ey = max(1, nx // 25 + 1), max(1, ny // 25 + 1)
    ax.set_xticks([j + .5 for j in range(0, nx, ex)])
    ax.set_xticklabels([str(c) for c in g.columns[::ex]])
    ax.set_yticks([i + .5 for i in range(0, ny, ey)])
    ax.set_yticklabels([str(c) for c in g.index[::ey]])
    ax.invert_yaxis()
    ax.tick_params(length=0)
    for sp in ax.spines.values():
        sp.set_visible(False)
    ax.set_xlabel('X (XY 回覆的第一個數字)')
    ax.set_ylabel('Y (第二個數字)')
    ax.set_title('各座標的 Die 週期 (秒，穩定狀態)')
    fig.colorbar(pc, ax=ax, label='秒', extend='max' if top > hi else 'neither')
    return fig


def charts_trend(items: List[TrendItem], T: Dict[str, pd.DataFrame]):
    """趨勢圖: 週期折線 (中位與 P90) 與時間組成堆疊圖。"""
    d = T['趨勢總表'].dropna(subset=['cycle_median_s']).reset_index(drop=True)
    if len(d) < 2:
        return {}
    plt = _plt()
    ch, x = {}, list(range(len(d)))
    every = max(1, len(d) // 30 + (len(d) % 30 > 0)) if len(d) > 30 else 1
    names = [s if len(s) <= 28 else s[:12] + '…' + s[-15:] for s in d['label']]

    def xaxis(ax):
        ax.set_xticks(x[::every])
        ax.set_xticklabels(names[::every], rotation=35, ha='right', fontsize=8)
        ax.set_xlim(-0.6, len(d) - 0.4)
        ax.set_axisbelow(True)
        for k in ('top', 'right'):
            ax.spines[k].set_visible(False)

    fig, ax = plt.subplots(figsize=(13, 5))
    ax.plot(x, d['cycle_p90_s'], color='#f47230', lw=2, marker='o', ms=5, label='P90')
    ax.plot(x, d['cycle_median_s'], color='#257de0', lw=2, marker='o', ms=6, label='中位數')
    f = d[d['flag'] != '']
    if len(f):
        ax.scatter(f.index, f['cycle_median_s'], s=150, facecolors='none', edgecolors=WARN_COLOR, linewidths=2,
                   zorder=5, label='和其他份差很多')
        for r in f.itertuples():
            ax.annotate(f'{r.flag} {r.diff_pct:+.0f}%', (r.Index, r.cycle_median_s), xytext=(13, 0),
                        textcoords='offset points', ha='left', va='center', fontsize=9, color='#191919',
                        bbox=dict(boxstyle='round,pad=0.15', fc='white', ec='none', alpha=.85), zorder=6)
    xaxis(ax)
    ax.margins(y=0.15)
    ax.set_ylabel('Die 週期 (秒)')
    ax.set_title('Die 週期趨勢 (依 log 開始時間排列)')
    ax.legend(frameon=False, fontsize=9)
    ax.grid(axis='y', alpha=.3)
    ch['Die 週期趨勢'] = fig

    c = T['Die組成趨勢']
    if not c.empty:
        fig, ax = plt.subplots(figsize=(13, 5))
        _stacked_bars(ax, x, c.drop(columns=['label']), 0.7, gap=len(d) < 100)
        xaxis(ax)
        ax.set_ylabel('每顆 die 中位秒數')
        ax.set_title('每顆 Die 時間組成趨勢')
        hd, lb = ax.get_legend_handles_labels()       # 圖例上下順序和堆疊一致
        ax.legend(hd[::-1], lb[::-1], fontsize=9, loc='center left', bbox_to_anchor=(1.0, 0.5), frameon=False)
        ax.grid(axis='y', alpha=.3)
        ch['Die 時間組成趨勢'] = fig
    return ch


def charts_single(R: Result):
    """回傳 {圖名: matplotlib Figure}。"""
    plt = _plt()
    import matplotlib.dates as mdates
    T, ch = R.tables, {}
    runs = T['流程執行段']
    if len(runs) > 20000:      # 大檔: 每流程最多畫 2000 段
        runs = runs.groupby('process').head(2000)
    procs = list(runs.groupby('process')['start'].min().sort_values().index)[:40]
    if procs:
        fig, ax = plt.subplots(figsize=(13, 0.32 * len(procs) + 1.5))
        for i, p in enumerate(procs):
            rr = runs[runs['process'] == p]
            s = mdates.date2num(rr['start'].dt.to_pydatetime())
            e = mdates.date2num(rr['end'].dt.to_pydatetime())
            ax.broken_barh(list(zip(s, [max(x, 1e-5) for x in e - s])), (i - 0.35, 0.7),
                           color=PALETTE[i % len(PALETTE)])
        ax.set_yticks(range(len(procs)))
        ax.set_yticklabels(procs, fontsize=8)
        ax.invert_yaxis()
        ax.xaxis_date()
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%m/%d %H:%M'))
        ax.set_title('各 Background 流程執行時間軸')
        ax.grid(axis='x', alpha=.3)
        ch['流程時間軸'] = fig

    cyc = T['Die週期']
    if not cyc.empty:
        cats = [c for c in cyc.columns if c not in DIE_META]
        fig, ax = plt.subplots(figsize=(13, 5))
        _stacked_bars(ax, cyc['die_no'].to_numpy(), cyc[cats], .8 if len(cyc) < 300 else 1.0, gap=len(cyc) < 100)
        ax.set_axisbelow(True)
        ax.set_xlabel('Die 序號')
        ax.set_ylabel('秒')
        ax.set_title(f'每顆 Die 的週期時間分解 ({R.die_process})')
        ax.legend(fontsize=8, ncol=5, loc='upper center', bbox_to_anchor=(0.5, -0.12), frameon=False)
        ax.grid(axis='y', alpha=.3)
        ch['Die 週期分解'] = fig
        fig = chart_die_map(T['Die座標週期'], R.opt.rules.slow_die_ratio)
        if fig is not None:
            ch['晶圓座標圖'] = fig

    hs = T['Prober握手統計']
    if not hs.empty:
        k = hs.head(12).iloc[::-1]
        fig, ax = plt.subplots(figsize=(10, 0.4 * len(k) + 1.2))
        ax.barh([f'{i}  (n={int(c)}, 中位 {m:.1f}s)' for i, c, m in zip(k['answer_key'], k['count'], k['median_s'])],
                k['total_s'], color=PALETTE[0])
        ax.set_xlabel('總等待秒數')
        ax.set_title('送出指令後等 Prober/Tester 回覆的時間')
        ax.grid(axis='x', alpha=.3)
        ch['Prober Tester 握手等待'] = fig

    cs = T['subprocess等待']
    k = cs[cs['subprocess'] != (R.listener or '\x00')].head(12).iloc[::-1]
    if not k.empty:
        fig, ax = plt.subplots(figsize=(10, 0.4 * len(k) + 1.2))
        ax.barh(k['mainprocess'] + ' → ' + k['subprocess'], k['total_s'], color=PALETTE[1])
        ax.set_xlabel('總等待秒數')
        ax.set_title('mainprocess 等待 subprocess 完成的時間')
        ax.grid(axis='x', alpha=.3)
        ch['subprocess 等待'] = fig
    return ch


def charts_compare(A: Result, B: Result, C):
    plt = _plt()
    ch = {}
    ca, cb = C.get('_dieA'), C.get('_dieB')
    if ca is not None and (not ca.empty or not cb.empty):
        fig, ax = plt.subplots(figsize=(13, 4.5))
        for d, lab, col in ((ca, 'A', PALETTE[0]), (cb, 'B', PALETTE[1])):
            if not d.empty:
                ax.plot(d['die_no'], d['cycle_s'], marker='o', ms=3, lw=1.2, color=col,
                        label=f'{lab} (中位 {_steady(d).cycle_s.median():.0f} s)')
        ax.set_xlabel('Die 序號')
        ax.set_ylabel('週期 (秒)')
        ax.set_title('每顆 Die 週期: A vs B')
        ax.legend()
        ax.grid(alpha=.3)
        ch['Die 週期 A vs B'] = fig

    dc = C.get('Die組成比對')
    if dc is not None and not dc.empty:
        import numpy as np
        d2 = dc[dc['category'] != '整顆 die 週期'].sort_values('A_median_s')
        y = np.arange(len(d2))
        fig, ax = plt.subplots(figsize=(10, 0.45 * len(d2) + 1.4))
        ax.barh(y - 0.2, d2['A_median_s'].fillna(0), 0.4, label='A', color=PALETTE[0])
        ax.barh(y + 0.2, d2['B_median_s'].fillna(0), 0.4, label='B', color=PALETTE[1])
        ax.set_yticks(y)
        ax.set_yticklabels(d2['category'])
        ax.set_xlabel('每顆 die 中位秒數')
        ax.set_title('每顆 Die 時間組成: A vs B')
        ax.legend()
        ax.grid(axis='x', alpha=.3)
        ch['Die 時間組成 A vs B'] = fig

    sm = C['步驟比對']
    sm = sm[sm['type'] == '']
    basis = '每顆die' if (sm['basis'] == '每顆die').any() else '每小時'
    sm = sm[sm['basis'] == basis].head(15).iloc[::-1]
    if not sm.empty:
        fig, ax = plt.subplots(figsize=(11, 0.4 * len(sm) + 1.4))
        colors = [PALETTE[1] if v > 0 else PALETTE[2] for v in sm['delta_s']]
        lab = [f'{p} | {s}'[:64] + ('' if st == '兩份都有' else f' [{st[:4]}]')
               for p, s, st in zip(sm['process'], sm['step'], sm['status'])]
        ax.barh(lab, sm['delta_s'], color=colors)
        ax.axvline(0, color='#555', lw=.8)
        ax.tick_params(axis='y', labelsize=8)
        ax.set_xlabel(f'B - A ({basis}貢獻秒數，正值 = B 花比較多時間)')
        ax.set_title(f'變化最大的步驟 ({basis}基準)')
        ax.grid(axis='x', alpha=.3)
        ch['變化最大的步驟'] = fig
    return ch


# ---------------------------------------------------------------------------
# 報告內容 (各格式共用): 標題、摘要、圖、表
# ---------------------------------------------------------------------------
@dataclass
class Report:
    title: str
    subtitle: str
    summary: List[str]
    figures: Dict[str, object]                 # 名稱 -> matplotlib Figure
    tables: List[tuple]                        # (標題, DataFrame, 最多列數)
    json_data: dict
    more_note: str = '完整內容見 Excel'


def _fmt_cell(v):
    if v is None or (isinstance(v, float) and v != v):
        return ''
    if isinstance(v, pd.Timestamp):
        return v.strftime('%m/%d %H:%M:%S')
    if isinstance(v, float):
        return f'{v:,.2f}'
    return str(v)


def _prep_table(d: Optional[pd.DataFrame], n: int) -> Optional[pd.DataFrame]:
    if d is None or not isinstance(d, pd.DataFrame) or len(d) == 0:
        return None
    d = d.head(n).copy()
    for c in d.columns:
        if pd.api.types.is_datetime64_any_dtype(d[c]):
            d[c] = d[c].dt.strftime('%m/%d %H:%M:%S')
        elif isinstance(d[c].dtype, pd.CategoricalDtype):
            d[c] = d[c].astype(str)
    return d


# ---------------------------- HTML ----------------------------
CSS = """
:root{--bg:#ffffff;--fg:#1f2328;--muted:#6b7280;--line:#e5e7eb;--head:#eef3f7;--accent:#2a6f97;
--warn:#b00020;--card:#ffffff}
@media (prefers-color-scheme: dark){:root{--bg:#16181c;--fg:#e6e6e6;--muted:#9aa0a6;--line:#30343a;
--head:#23272e;--accent:#5aa9e6;--warn:#ff7b7b;--card:#ffffff}}
html.light{--bg:#ffffff;--fg:#1f2328;--muted:#6b7280;--line:#e5e7eb;--head:#eef3f7;--accent:#2a6f97;--warn:#b00020}
html.dark{--bg:#16181c;--fg:#e6e6e6;--muted:#9aa0a6;--line:#30343a;--head:#23272e;--accent:#5aa9e6;--warn:#ff7b7b}
body{font-family:'Microsoft JhengHei UI','Microsoft JhengHei','PingFang TC','Noto Sans CJK TC','Noto Sans TC',
sans-serif;max-width:1200px;margin:0 auto;padding:20px 16px 60px;color:var(--fg);background:var(--bg);
line-height:1.55;font-size:15px}
h1{font-size:22px;margin:8px 0 4px}h2{font-size:18px;border-bottom:2px solid var(--accent);padding-bottom:4px;
margin-top:34px}
.meta{color:var(--muted);font-size:12.5px}.warn{color:var(--warn)}
ul{line-height:1.75;padding-left:22px}
.tw{overflow-x:auto}
.t{border-collapse:collapse;font-size:12.5px;width:100%}
.t th{background:var(--head);text-align:left;position:sticky;top:0;white-space:nowrap}
.t td,.t th{padding:4px 7px;border-bottom:1px solid var(--line);vertical-align:top}
.fig{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px;margin:8px 0}
.fig img{max-width:100%;height:auto;display:block;margin:auto}
.toolbar{position:sticky;top:0;background:var(--bg);padding:6px 0;border-bottom:1px solid var(--line);
display:flex;gap:8px;align-items:center;z-index:5}
.toolbar button{font:inherit;font-size:12.5px;padding:3px 10px;border:1px solid var(--line);border-radius:6px;
background:var(--head);color:var(--fg);cursor:pointer}
.toc a{color:var(--accent);text-decoration:none;margin-right:12px;font-size:13px;white-space:nowrap}
@media print{.toolbar{display:none}body{max-width:none;padding:0;font-size:11px;color:#000;background:#fff}
h2{page-break-after:avoid;border-color:#2a6f97}.fig{page-break-inside:avoid;border:none}
.t{font-size:9.5px}.t th{position:static;background:#eef3f7}.tw{overflow:visible}}
"""

THEME_JS = """<script>
(function(){var k='pla_report_theme',r=document.documentElement;
function set(m){r.classList.remove('light','dark');if(m!=='auto')r.classList.add(m);
try{localStorage.setItem(k,m)}catch(e){};var b=document.getElementById('tbtn');if(b)b.textContent=
{auto:'外觀: 跟隨系統',light:'外觀: 淺色',dark:'外觀: 深色'}[m]}
var m='auto';try{m=localStorage.getItem(k)||'auto'}catch(e){}
window.addEventListener('DOMContentLoaded',function(){set(m);document.getElementById('tbtn').onclick=
function(){m={auto:'light',light:'dark',dark:'auto'}[m];set(m)}})})();
</script>"""


def _html_table(d, n, note='完整內容見 Excel'):
    t = _prep_table(d, n)
    if t is None:
        return '<p class="meta">(無資料)</p>'
    more = '' if len(d) <= n else f'<p class="meta">只顯示前 {n} 列 (共 {len(d):,} 列)，{note}</p>'
    return ('<div class="tw">' + t.to_html(index=False, border=0, classes='t', na_rep='',
                                          float_format=lambda x: f'{x:,.2f}') + '</div>' + more)


def _esc(s):
    return str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def write_report_html(rep: Report, path: str, pngs: Dict[str, bytes]):
    ids = {}
    toc = ['<a href="#summary">摘要</a>']
    for k in list(pngs) + [t[0] for t in rep.tables]:
        ids[k] = f's{len(ids)}'
        toc.append(f'<a href="#{ids[k]}">{_esc(k)}</a>')
    h = ['<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
         '<meta name="viewport" content="width=device-width, initial-scale=1">',
         f'<title>{_esc(rep.title)}</title><style>{CSS}</style>{THEME_JS}</head><body>',
         '<div class="toolbar"><button id="tbtn">外觀</button>'
         '<button onclick="window.print()">列印 / 存 PDF</button></div>',
         f'<h1>{_esc(rep.title)}</h1><p class="meta">{_esc(rep.subtitle)}</p>',
         f'<p class="toc">{"".join(toc)}</p>', '<h2 id="summary">摘要</h2><ul>']
    h += [f'<li class="warn">{_esc(s)}</li>' if s.startswith('⚠') else f'<li>{_esc(s)}</li>' for s in rep.summary]
    h.append('</ul>')
    for k, b in pngs.items():
        h.append(f'<h2 id="{ids[k]}">{_esc(k)}</h2><div class="fig">'
                 f'<img alt="{_esc(k)}" src="data:image/png;base64,{base64.b64encode(b).decode()}"></div>')
    for title, d, n in rep.tables:
        h.append(f'<h2 id="{ids[title]}">{_esc(title)}</h2>{_html_table(d, n, rep.more_note)}')
    h.append('</body></html>')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(h))


# ---------------------------- Markdown ----------------------------
def _md_table(d, n, note='完整內容見 Excel'):
    t = _prep_table(d, n)
    if t is None:
        return '_(無資料)_\n'
    cols = [str(c) for c in t.columns]
    lines = ['| ' + ' | '.join(c.replace('|', '\\|') for c in cols) + ' |',
             '|' + '|'.join('---' for _ in cols) + '|']
    for row in t.itertuples(index=False):
        lines.append('| ' + ' | '.join(_fmt_cell(v).replace('|', '\\|').replace('\n', ' ') for v in row) + ' |')
    if len(d) > n:
        lines.append(f'\n_只顯示前 {n} 列 (共 {len(d):,} 列)，{note}_')
    return '\n'.join(lines) + '\n'


def write_report_md(rep: Report, path: str, png_files: Dict[str, str]):
    out = [f'# {rep.title}', '', f'_{rep.subtitle}_', '', '## 摘要', '']
    out += [f'- {"**" + s + "**" if s.startswith("⚠") else s}' for s in rep.summary]
    base = os.path.dirname(os.path.abspath(path))
    for k, p in png_files.items():
        rel = os.path.relpath(p, base).replace('\\', '/')
        out += ['', f'## {k}', '', f'![{k}]({rel})']
    for title, d, n in rep.tables:
        out += ['', f'## {title}', '', _md_table(d, min(n, 30), rep.more_note)]
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(out) + '\n')


# ---------------------------- JSON ----------------------------
def _jsonable(o):
    import math
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, pd.DataFrame):
        return [_jsonable(r) for r in o.to_dict(orient='records')]
    if isinstance(o, pd.Timestamp):
        return o.isoformat()
    if hasattr(o, 'item') and not isinstance(o, (str, bytes)):   # numpy 純量
        try:
            o = o.item()
        except Exception:
            pass
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, (str, int, float, bool)) or o is None:
        return o
    return str(o)


def write_report_json(rep: Report, path: str):
    import json
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(_jsonable(rep.json_data), f, ensure_ascii=False, indent=2)


# ---------------------------- PDF ----------------------------
def _disp_width(s: str) -> int:
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in s)


def _wrap(s: str, width: int) -> List[str]:
    """依顯示寬度換行 (中文字算 2 格)。"""
    out, cur, w = [], '', 0
    for ch in s:
        cw = _disp_width(ch)
        if w + cw > width:
            out.append(cur)
            cur, w = ch, cw
        else:
            cur += ch
            w += cw
    if cur:
        out.append(cur)
    return out or ['']


def write_report_pdf(rep: Report, path: str):
    plt = _plt()
    from matplotlib.backends.backend_pdf import PdfPages
    A4L = (11.69, 8.27)
    with PdfPages(path) as pdf:
        # 摘要頁 (可能多頁)
        lines = []
        for s in rep.summary:
            for i, ln in enumerate(_wrap(s, 116)):
                lines.append(('• ' if i == 0 else '   ') + ln)
        per_page, first = 34, True
        while lines or first:
            fig = plt.figure(figsize=A4L)
            y = 0.95
            if first:
                fig.text(0.05, y, rep.title, fontsize=17, weight='bold', va='top')
                fig.text(0.05, y - 0.045, rep.subtitle, fontsize=9, color='#666', va='top')
                fig.text(0.05, y - 0.09, '摘要', fontsize=13, weight='bold', va='top', color='#2a6f97')
                y -= 0.13
            chunk, lines = lines[:per_page - (4 if first else 0)], lines[per_page - (4 if first else 0):]
            for ln in chunk:
                warn = '⚠' in ln
                fig.text(0.05, y, ln, fontsize=9.5, va='top', color='#b00020' if warn else '#222')
                y -= 0.026
            fig.text(0.95, 0.02, f'process_log_analyzer v{__version__}', fontsize=7, color='#999', ha='right')
            pdf.savefig(fig)
            plt.close(fig)
            first = False
        # 圖
        for k, fig in rep.figures.items():
            pdf.savefig(fig, bbox_inches='tight')
        # 表 (每表最多 25 列，欄位太多時只取前 9 欄)
        for title, d, n in rep.tables:
            t = _prep_table(d, min(n, 25))
            if t is None:
                continue
            t = t.iloc[:, :9]
            cells = [[(_fmt_cell(v)[:38] + '…') if len(_fmt_cell(v)) > 39 else _fmt_cell(v)
                      for v in row] for row in t.itertuples(index=False)]
            fig = plt.figure(figsize=A4L)
            fig.text(0.04, 0.96, title, fontsize=13, weight='bold', va='top', color='#2a6f97')
            if len(d) > len(t) or d.shape[1] > 9:
                fig.text(0.04, 0.925, f'顯示 {len(t)} / {len(d):,} 列、{t.shape[1]} / {d.shape[1]} 欄，{rep.more_note}',
                         fontsize=8, color='#777', va='top')
            ax = fig.add_axes([0.03, 0.03, 0.94, 0.86])
            ax.axis('off')
            tb = ax.table(cellText=cells, colLabels=[str(c)[:24] for c in t.columns], loc='upper center',
                          cellLoc='left', colLoc='left')
            tb.auto_set_font_size(False)
            tb.set_fontsize(7)
            tb.scale(1, 1.25)
            try:
                tb.auto_set_column_width(list(range(t.shape[1])))
            except Exception:
                pass
            for (r, c), cell in tb.get_celld().items():
                cell.set_edgecolor('#dddddd')
                if r == 0:
                    cell.set_facecolor('#eef3f7')
                    cell.set_text_props(weight='bold')
            pdf.savefig(fig)
            plt.close(fig)
        info = pdf.infodict()
        info['Title'] = rep.title
        info['Creator'] = f'process_log_analyzer v{__version__}'


# ---------------------------- 共同輸出流程 ----------------------------
def _safe_name(s: str) -> str:
    return re.sub(r'[^\w\-. ]+', '_', s, flags=re.UNICODE).strip() or 'chart'


def _can_write(path: str) -> bool:
    if not os.path.exists(path):
        return True
    try:
        with open(path, 'ab'):
            return True
    except PermissionError:
        return False


def _free_path(path: str, notes: List[str]) -> str:
    """舊報告正被別的程式開著 (Windows 上用 Excel 或 PDF 閱讀器開啟時很常見) 就換檔名，不要讓整次分析白跑。"""
    if _can_write(path):
        return path
    base, ext = os.path.splitext(path)
    new = f'{base}_{time.strftime("%Y%m%d_%H%M%S")}{ext}'
    notes.append(f'{os.path.basename(path)} 正被其他程式開啟，改存成 {os.path.basename(new)}')
    return new


def write_report(rep: Report, out_dir: str, stem: str, formats: List[str], charts_on: bool,
                 progress: ProgressFn = _noop, p0=0.93) -> Dict[str, str]:
    files, notes = {}, []
    need_png = charts_on and any(f in formats for f in ('html', 'md', 'png'))
    pngs: Dict[str, bytes] = {}
    if need_png:
        for k, fig in rep.figures.items():
            pngs[k] = fig_png(fig)
    png_files: Dict[str, str] = {}
    if 'png' in formats and pngs:
        cdir = os.path.join(out_dir, f'{stem}_charts')
        os.makedirs(cdir, exist_ok=True)
        for i, (k, b) in enumerate(pngs.items(), 1):
            p = os.path.join(cdir, f'{i:02d}_{_safe_name(k)}.png')
            with open(p, 'wb') as f:
                f.write(b)
            png_files[k] = p
        files['png'] = cdir
    if 'html' in formats:
        progress(p0, '寫 HTML…')
        p = _free_path(os.path.join(out_dir, f'{stem}.html'), notes)
        write_report_html(rep, p, pngs)
        files['html'] = p
    if 'md' in formats:
        p = _free_path(os.path.join(out_dir, f'{stem}.md'), notes)
        write_report_md(rep, p, png_files)
        files['md'] = p
        if pngs and not png_files:
            notes.append('Markdown 裡的圖需要同時勾選 PNG 才會附上')
    if 'json' in formats:
        p = _free_path(os.path.join(out_dir, f'{stem}_summary.json'), notes)
        write_report_json(rep, p)
        files['json'] = p
    if 'pdf' in formats:
        progress(p0 + 0.03, '寫 PDF…')
        p = _free_path(os.path.join(out_dir, f'{stem}.pdf'), notes)
        try:
            write_report_pdf(rep, p)
            files['pdf'] = p
        except Exception as e:
            notes.append(f'PDF 產生失敗: {e} (可改用 HTML 報告的「列印 / 存 PDF」)')
    try:
        plt = _plt()
        for fig in rep.figures.values():
            plt.close(fig)
    except Exception:
        pass
    files['_notes'] = notes      # type: ignore
    return files


_XL_BAD = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')      # Excel 不接受的控制字元


def _xl_text(v):
    return _XL_BAD.sub('?', v) if isinstance(v, str) else v


def write_excel(path, sheets: Dict[str, pd.DataFrame], max_rows: int, info_rows=None):
    """回傳 (提示訊息, 實際寫出的路徑)。沒有 openpyxl 時改寫 CSV，路徑回傳 CSV 所在資料夾。"""
    notes = []
    try:
        import openpyxl  # noqa: F401  (只檢查有沒有裝)
        del openpyxl
    except ImportError:
        base = os.path.splitext(path)[0]
        for name, t in sheets.items():
            if t is not None and len(t):
                t.to_csv(f'{base}_{name}.csv', index=False, encoding='utf-8-sig')
        return ['沒有安裝 openpyxl，Excel 改成多個 CSV (檔名開頭 ' + os.path.basename(base) + '_)'], \
            os.path.dirname(os.path.abspath(path))
    path = _free_path(path, notes)
    with pd.ExcelWriter(path, engine='openpyxl') as w:
        if info_rows:
            pd.DataFrame(info_rows, columns=['item', 'value']).to_excel(w, sheet_name='說明', index=False)
        for name, t in sheets.items():
            if t is None or not isinstance(t, pd.DataFrame) or len(t) == 0:
                continue
            if len(t) > max_rows:
                notes.append(f'工作表「{name}」有 {len(t):,} 列，只寫前 {max_rows:,} 列')
                t = t.head(max_rows)
            t = t.copy()
            for c in t.columns:
                if pd.api.types.is_datetime64_any_dtype(t[c]):
                    t[c] = t[c].dt.strftime('%Y-%m-%d %H:%M:%S.%f').str[:-3]
                elif isinstance(t[c].dtype, pd.CategoricalDtype):
                    t[c] = t[c].astype(str).map(_xl_text)
                elif not pd.api.types.is_numeric_dtype(t[c]):
                    t[c] = t[c].map(_xl_text)
            t.to_excel(w, sheet_name=name[:31], index=False)
    return notes, path


def info_rows(R: Result):
    i, o = R.info, R.opt
    return [('版本', __version__), ('檔案', i.path), ('大小 MB', f'{i.size_mb:.1f}'), ('編碼', i.encoding),
            ('原始行數', i.raw_lines), ('事件數 (壓縮後)', i.events), ('格式不符行數', i.bad_lines),
            ('篩選排除行數', i.filtered_out), ('截斷', i.truncated or '無'),
            ('壓縮重複輪詢', o.collapse), ('時間範圍', f'{o.since or ""} ~ {o.until or ""}'),
            ('只看流程', ','.join(o.include)), ('排除流程', ','.join(o.exclude)),
            ('Die 流程設定', o.die_process), ('Die 流程 (實際)', R.die_process or '無'),
            ('自訂規則檔', o.rules.path or '無'), ('握手 listener 設定', o.listener), ('握手 listener (實際)', R.listener or '無'),
            ('解析秒數', f'{i.seconds:.1f}')]


def _json_single(R: Result) -> dict:
    T = R.tables
    cyc = T['Die週期']
    return {
        'tool': 'process_log_analyzer', 'version': __version__, 'type': 'single',
        'generated_at': pd.Timestamp.now().isoformat(timespec='seconds'),
        'label': R.label,
        'file': {'path': R.info.path, 'size_mb': round(R.info.size_mb, 2), 'raw_lines': R.info.raw_lines,
                 'events': R.info.events, 'bad_lines': R.info.bad_lines, 'truncated': R.info.truncated or None},
        'time_range': {'start': R.df['ts_first'].min(), 'end': R.df['ts'].max()},
        'options': {'collapse': R.opt.collapse, 'since': R.opt.since, 'until': R.opt.until,
                    'include': R.opt.include, 'exclude': R.opt.exclude, 'die_process': R.opt.die_process,
                    'listener': R.opt.listener, 'rules': R.opt.rules.path or None},
        'resolved': {'die_process': R.die_process, 'listener': R.listener},
        'metrics': R.metrics,
        'summary': R.summary,
        'die_cycles': cyc[[c for c in ('die_no', 'run', 'xy', 'start', 'cycle_s', 'bin', 'note')
                           if c in cyc.columns]] if not cyc.empty else [],
        'die_steps': T['Die內步驟平均'],
        'top_steps': T['步驟耗時統計'].head(50),
        'handshakes': T['Prober握手統計'],
        'subprocess_waits': T['subprocess等待'],
        'outliers': T['異常慢步驟'].drop(columns=['msg'], errors='ignore'),
        'alerts': T['警示'],
    }


def write_single(R: Result, out_dir: str, progress: ProgressFn = _noop) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    T, o = R.tables, R.opt
    fmts = parse_formats(o.formats)
    big = R.info.events > BIG_EVENTS
    files, notes = {}, []
    if 'xlsx' in fmts:
        progress(0.88, '寫 Excel…')
        n_, p_ = write_excel(os.path.join(out_dir, 'analysis.xlsx'), T, o.excel_max_rows, info_rows(R))
        notes += n_
        files['xlsx'] = p_
    if o.write_events_csv and not big:
        progress(0.91, '寫 events.csv…')
        p = _free_path(os.path.join(out_dir, 'events.csv'), notes)
        R.df.drop(columns=['extra']).to_csv(p, index=False, encoding='utf-8-sig', chunksize=100_000)
        files['events'] = p
    elif o.write_events_csv and big:
        notes.append(f'事件數 {R.info.events:,} 超過 {BIG_EVENTS:,}，自動略過 events.csv (大檔保護)')
    figures = {}
    if o.charts and any(f in fmts for f in ('html', 'pdf', 'md', 'png')):
        progress(0.92, '畫圖…')
        try:
            figures = charts_single(R)
        except Exception as e:  # 沒有 matplotlib 也能出報告
            notes.append(f'畫圖失敗: {e}')
    summary = R.summary + [f'⚠ {n}' for n in notes]
    tables = [('耗時最多的步驟', T['步驟耗時統計'], o.top),
              ('最長的輪詢 / 等待區塊', T['輪詢等待區塊'].drop(columns=['last_msg'], errors='ignore'), 20),
              ('subprocess 等待統計', T['subprocess等待'], 20),
              ('Prober/Tester 握手等待統計', T['Prober握手統計'], 20),
              ('每顆 Die 內 > 2 秒的步驟', T['Die長步驟統計'], 25),
              (f'異常慢的單一步驟 (比同步驟其他次慢 {o.rules.outlier_factor:g} 倍以上)',
               T['異常慢步驟'].drop(columns=['msg'], errors='ignore'), 20),
              ('警示事件', T['警示'], 30),
              ('流程摘要', T['流程摘要'], 40),
              ('可能需檢查的 FAILED', T['FAILED分類'][T['FAILED分類']['type'] == '需檢查'], 30)]
    rep = Report(f'Process Log 分析: {R.label}',
                 f'process_log_analyzer v{__version__} ｜ {R.info.path} ｜ 產生於 {pd.Timestamp.now():%Y-%m-%d %H:%M}',
                 summary, figures, tables, {})
    rep.json_data = _json_single(R)
    if 'xlsx' not in fmts:
        rep.more_note = '勾選 Excel 輸出可看完整內容'
    rep.json_data['summary'] = summary
    out = write_report(rep, out_dir, 'report', fmts, o.charts, progress)
    extra_notes = out.pop('_notes', [])
    files.update(out)
    R.summary = summary + [f'⚠ {n}' for n in extra_notes]
    return files


def write_compare(A: Result, B: Result, C, out_dir: str, progress: ProgressFn = _noop) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    o = A.opt
    fmts = parse_formats(o.formats)
    S = compare_summary(A, B, C)
    sheets = {k: v for k, v in C.items() if not k.startswith('_')}
    files, notes = {}, []
    if 'xlsx' in fmts:
        progress(0.9, '寫比對 Excel…')
        n_, p_ = write_excel(os.path.join(out_dir, 'compare.xlsx'), sheets, o.excel_max_rows,
                             [('版本', __version__), ('A', A.info.path), ('B', B.info.path)])
        notes += n_
        files['xlsx'] = p_
    figures = {}
    if o.charts and any(f in fmts for f in ('html', 'pdf', 'md', 'png')):
        progress(0.92, '畫比對圖…')
        try:
            figures = charts_compare(A, B, C)
        except Exception as e:
            notes.append(f'畫圖失敗: {e}')
    S += [f'⚠ {n}' for n in notes]
    sm = C['步驟比對']
    tables = [('指標比對', C['指標比對'], 80),
              ('Die 時間組成比對', C.get('Die組成比對'), 20),
              ('變化最大的步驟', sm[sm['status'] == '兩份都有'].iloc[:, :13], 30),
              ('只出現在其中一份的步驟 (recipe 差異?)', sm[sm['status'] != '兩份都有'].iloc[:, :13], 40),
              ('subprocess 等待比對', C['subprocess比對'], 20),
              ('Prober/Tester 握手比對', C['握手比對'], 20),
              ('流程執行時間比對', C['流程比對'], 30),
              ('警示次數比對', C['警示比對'], 20),
              ('異常慢的單一步驟 (A 與 B)', C['異常慢步驟'].drop(columns=['msg'], errors='ignore'), 30)]
    js = {'tool': 'process_log_analyzer', 'version': __version__, 'type': 'compare',
          'generated_at': pd.Timestamp.now().isoformat(timespec='seconds'),
          'A': {'label': A.label, 'path': A.info.path, 'metrics': A.metrics},
          'B': {'label': B.label, 'path': B.info.path, 'metrics': B.metrics},
          'summary': S, 'metric_diff': C['指標比對'], 'die_composition': C.get('Die組成比對', []),
          'top_step_changes': sm.head(50)}
    rep = Report('Process Log 比對', f'A = {A.label} ｜ B = {B.label} ｜ process_log_analyzer v{__version__}',
                 S, figures, tables, js)
    if 'xlsx' not in fmts:
        rep.more_note = '勾選 Excel 輸出可看完整內容'
    out = write_report(rep, out_dir, 'compare_report', fmts, o.charts, progress)
    extra = out.pop('_notes', [])
    files.update(out)
    files['summary'] = S + [f'⚠ {n}' for n in extra]       # type: ignore
    return files


def write_trend(items: List[TrendItem], T, S: List[str], out_dir: str, o: Options,
                progress: ProgressFn = _noop) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    fmts = parse_formats(o.formats)
    files, notes = {}, []
    if 'xlsx' in fmts:
        progress(0.9, '寫趨勢 Excel…')
        n_, p_ = write_excel(os.path.join(out_dir, 'trend.xlsx'), T, o.excel_max_rows,
                             [('版本', __version__), ('log 份數', len(items)), ('自訂規則檔', o.rules.path or '無')])
        notes += n_
        files['xlsx'] = p_
    figures = {}
    if o.charts and any(f in fmts for f in ('html', 'pdf', 'md', 'png')):
        progress(0.92, '畫趨勢圖…')
        try:
            figures = charts_trend(items, T)
        except Exception as e:
            notes.append(f'畫圖失敗: {e}')
    S = S + [f'⚠ {n}' for n in notes]
    tables = [('趨勢總表', T['趨勢總表'].drop(columns=['path']), 200),
              ('每顆 Die 時間組成 (中位秒數)', T['Die組成趨勢'], 200),
              ('各份之間差最多的步驟 (每顆 die 平均秒數)', T['Die步驟趨勢'], 25),
              ('全部指標', T['指標趨勢'], 80)]
    js = {'tool': 'process_log_analyzer', 'version': __version__, 'type': 'trend',
          'generated_at': pd.Timestamp.now().isoformat(timespec='seconds'), 'summary': S,
          'logs': T['趨勢總表'], 'metrics': {x.label: x.metrics for x in items}}
    rep = Report('Process Log 趨勢', f'{len(items)} 份 log ｜ process_log_analyzer v{__version__} ｜ '
                                     f'產生於 {pd.Timestamp.now():%Y-%m-%d %H:%M}', S, figures, tables, js)
    if 'xlsx' not in fmts:
        rep.more_note = '勾選 Excel 輸出可看完整內容'
    out = write_report(rep, out_dir, 'trend_report', fmts, o.charts, progress)
    extra = out.pop('_notes', [])
    files.update(out)
    files['summary'] = S + [f'⚠ {n}' for n in extra]       # type: ignore
    return files


def main_report_file(files: Dict[str, str]) -> Optional[str]:
    for k in ('html', 'pdf', 'md', 'xlsx', 'json'):
        if files.get(k):
            return files[k]
    return None


def run_single(path, out_dir, opt, progress=_noop, cancel=None):
    try:
        R = analyze(path, opt, progress=progress, cancel=cancel)
    except MemoryError:
        raise MemoryError('記憶體不足。請設定時間範圍、只看部分流程、或「最多讀取行數」再試一次。')
    files = write_single(R, out_dir, progress)
    progress(1.0, '完成')
    return R, files


def run_compare(path_a, path_b, out_dir, opt_a, opt_b=None, label_a='', label_b='',
                progress=_noop, cancel=None):
    opt_b = opt_b or opt_a
    try:
        A = analyze(path_a, opt_a, label_a, lambda p, m: progress(p * 0.45, f'[A] {m}'), cancel)
        B = analyze(path_b, opt_b, label_b, lambda p, m: progress(0.45 + p * 0.45, f'[B] {m}'), cancel)
    except MemoryError:
        raise MemoryError('記憶體不足。請設定時間範圍、只看部分流程、或「最多讀取行數」再試一次。')
    C = compare(A, B)
    files = write_compare(A, B, C, out_dir, progress)
    progress(1.0, '完成')
    return A, B, C, files


def run_trend(paths, out_dir, opt, threshold=10.0, progress=_noop, cancel=None):
    """分析多份 log (或以前輸出的 report_summary.json) 並排成趨勢。壞掉的檔案會跳過並寫在摘要。"""
    if not threshold > 0:
        raise ValueError('標記門檻要大於 0')
    files_in = expand_logs(paths)
    if len(files_in) < 2:
        raise ValueError(f'趨勢至少要 2 份 log，目前只有 {len(files_in)} 份')
    items, skipped, n = [], [], len(files_in)
    for i, p in enumerate(files_in):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        name = os.path.basename(p)

        def prog(q, m, i=i, name=name):
            progress((i + q) / n * 0.88, f'[{i + 1}/{n}] {name}: {m}')
        try:
            items.append(_trend_from_json(p) if p.lower().endswith('.json')
                         else _trend_from_result(analyze(p, opt, progress=prog, cancel=cancel)))
        except MemoryError:
            raise MemoryError(f'分析 {name} 時記憶體不足。請用「排除流程」或「最多讀取行數」縮小範圍再試一次。')
        except (ValueError, OSError, EOFError, KeyError, TypeError) as e:       # 後兩個: JSON 內容缺欄位
            skipped.append(f'{name}: {e}')
    if len(items) < 2:
        raise ValueError('能分析的 log 不到 2 份。跳過的檔案: ' + '；'.join(skipped))
    T, S = build_trend(items, threshold)
    S += [f'⚠ 跳過無法分析的檔案 {x}' for x in skipped]
    files = write_trend(items, T, S, out_dir, opt, progress)
    progress(1.0, '完成')
    return items, T, files


def size_warning(path) -> str:
    mb = os.path.getsize(path) / 1e6
    if mb > LARGE_FILE_MB:
        return (f'{os.path.basename(path)} 有 {mb:,.0f} MB，屬於大檔。程式會串流讀取並壓縮輪詢行，'
                f'但仍建議設定時間範圍或只看需要的流程以加快速度。')
    return ''


# ============================================================================
# 6. GUI (tkinter)
# ============================================================================
# GUI「說明」分頁的內容 (Markdown 子集: # ## ### - 1. ``` `code` **粗體**)
HELP_MD = r'''
# Process Log Analyzer 使用說明

## 1. 這個工具做什麼

這支工具讀機台的 process log（Tab 分隔的純文字 log，格式見 4.1），算出每個步驟花了多少時間，整理成報告。使用前請先確認檔案是正確格式的 process log；格式不符的行會被略過並計數，摘要裡會寫出略過幾行。

適合回答這些問題：
- 一顆 die 的週期是幾秒？時間花在掃描、軸移動、還是等 Prober/Tester？
- 哪個步驟、哪個 subprocess 最耗時？哪一次特別慢？
- 換針、改 recipe、改參數之後，是變快還是變慢？差在哪個步驟？
- log 裡一堆 FAILED，哪些是正常輪詢，哪些要看？
- 這幾週跑了很多片 wafer，哪一片特別慢？機台是不是越跑越慢？

它只讀 log，不連機台，也不會改動原始檔。

## 2. 快速開始

### 2.1 GUI：單一分析

不帶參數執行就會開 GUI：

```
python process_log_analyzer.py
```

1. 切到「單一分析」分頁。
2. 按「瀏覽…」選 log 檔（`.log`、`.txt`，也可以直接讀 `.gz`）。
3. 需要的話填時間範圍。空白代表整份都看。
4. 在「設定」區確認輸出資料夾，勾選要的輸出格式。
5. 按「開始分析」。進度列會顯示讀到第幾行。
6. 完成後下方文字區會列出摘要與輸出檔路徑。按「開啟報告」看 HTML，或按「開啟輸出資料夾」。

執行中可以按「取消」。取消是在讀檔每 5 萬行與各分析階段之間檢查，所以不會馬上停。

### 2.2 GUI：比對兩份 Log

1. 切到「比對兩份 Log」分頁。
2. 選 Log A（基準）與 Log B（比較）。
3. 「名稱」可以改成好認的字，例如 `換針前`、`換針後`。報告會用這個名稱。
4. A、B 各有自己的時間範圍，可空白。
5. 按「開始分析」。程式會先分析 A，再分析 B，最後產生比對報告。

「設定」區的流程篩選、Die 流程名稱等，會同時套用到 A 和 B。

「單一分析」的 log 路徑和時間範圍，與「比對兩份 Log」的 Log A 和 A 時間範圍是同一組欄位，切換分頁時會帶過去，不用重填。

### 2.3 同一份 log 用兩個時間範圍比對

想比較同一片 wafer 的前後兩段（例如清針前後、改參數前後）：
1. Log A 和 Log B 選同一個檔。
2. A 時間範圍填前段，例如 `12:15` ~ `13:00`。
3. B 時間範圍填後段，例如 `13:30` ~ `14:30`。
4. 名稱各取一個好認的字，再按「開始分析」。

時間窗切到半顆 die 沒有關係，見 4.6 與 4.9 的說明。

### 2.4 GUI：多份趨勢

1. 切到「多份趨勢」分頁。
2. 按「加入檔案…」或「加入資料夾…」，加入兩份以上的 log。加入的順序沒有關係，程式會依 log 的開始時間排列。
3. 需要的話調整「週期差幾 % 以上要標記」，預設 10。
4. 按「開始分析」。

以前用 JSON 格式輸出的 `report_summary.json` 也可以加進來，不用重新解析原始 log。算法見 4.10。

### 2.5 命令列

單一分析、比對兩份、同一份 log 比對兩段時間：

```
python process_log_analyzer.py analyze examples/sample_process.log -o out
python process_log_analyzer.py analyze tool.log -o out --since 08:30 --until 09:30
python process_log_analyzer.py analyze tool.log -o out --formats html,pdf,xlsx,json

python process_log_analyzer.py compare before.log after.log -o cmp --label-a 換針前 --label-b 換針後

python process_log_analyzer.py compare tool.log tool.log -o cmp --since-a 08:00 --until-a 09:00 --label-a 前段 --since-b 09:00 --until-b 10:00 --label-b 後段
```

`examples/sample_process.log` 是 repo 附的虛構範例 log，可以直接拿來試。

多份 log 排成趨勢（可以給檔案、資料夾、萬用字元，或以前輸出的 JSON）：

```
python process_log_analyzer.py trend logs/ -o trend
python process_log_analyzer.py trend history/*/report_summary.json -o trend --threshold 5
```

常用選項：
- `--rules 規則檔.json`：自訂分類、警示與門檻，見 3 的「自訂規則檔」。
- `--threshold N`（只有 `trend` 有）：Die 週期和其他份差幾 % 以上要標記，預設 10。
- `-o 資料夾`：輸出資料夾，預設 `log_analysis`。
- `--formats html,pdf,xlsx,md,json,png`：輸出格式，逗號分隔，預設 `html,xlsx`。
- `--since`、`--until`：時間範圍（`analyze` 用）。`compare` 用 `--since-a`、`--until-a`、`--since-b`、`--until-b`。
- `--include`、`--exclude`：只看或排除流程，逗號分隔。
- `--die-process 名稱`：Die 流程名稱，預設 `auto`（自動偵測，見 3 的「Die 流程名稱」）。
- `--listener 名稱`：Prober/Tester 握手用的 listener subprocess，預設 `auto`（自動偵測，見 4.5）。
- `--max-lines N`：最多讀幾行，0 為不限。
- `--max-events N`：事件數上限，預設 2,000,000。
- `--no-collapse`、`--no-charts`：不壓縮重複輪詢、不畫圖。`--no-events-csv`（只有 `analyze` 有）：不輸出 `events.csv`。
- `--top N`：「耗時最多的步驟」列幾筆，預設 30。
- `--formats` 也接受別名：`excel` = `xlsx`、`markdown` = `md`、`htm` = `html`、`images` = `png`。
- `analyze -h`、`compare -h` 或 `trend -h`：看全部選項與說明。
- `gui` 或 `--gui`：開圖形介面，和不帶參數一樣。

舊寫法 `python process_log_analyzer.py tool.log` 仍可用，等同 `analyze`。檔名打錯時會直接提示找不到檔案。

## 3. 設定欄位

### 時間範圍

- 兩格都可空白。只填一格也可以（只設開始或只設結束）。
- 可用的寫法：
  - `11:30` 或 `11:30:15`：只寫時刻。日期用 **log 第一行的那一天**。
  - `2031-03-14 11:30` 或 `2031/03/14 11:30`：完整日期時間。
  - `3/14/2031 11:30`：和 log 本身一樣的 月/日/年 寫法。
  - `2031-03-15`：只寫日期。開始欄代表當天 00:00，結束欄代表當天 23:59:59，適合「只看某一天」。
- 兩格都只寫時刻，而且結束比開始早（例如 `23:00` ~ `01:00`），程式會把結束算成隔天。
- 頭尾都包含在內。
- 讀到超過結束時間 10 分鐘以上的紀錄，程式就提早停止讀檔，大檔只看前段時不用等整份讀完。
- 何時要改：只想看某一片 wafer、某一段異常、或檔案太大要縮小範圍時。

### 只看流程、排除流程

- 填流程名稱，用逗號分隔。名稱「包含」就算符合，不分大小寫。例如 `die` 會符合 `Die_Test`。
- 兩格可以同時用，先看「只看」，再扣掉「排除」。
- 何時要改：檔案很大時先排除吵雜的流程，或只想研究一兩個流程。
- 注意：篩掉 mainprocess 後，subprocess 等待、握手、Die 週期這些表可能變空，因為它們要靠 mainprocess 的紀錄來配對。

### Die 流程名稱

- 跑每顆 die 量測的那個流程。預設 `auto`：自動選「送出 `BIN` 回覆次數最多」的流程，摘要第一段會寫出選到哪一個。
- 自動偵測選錯，或想指定別的流程時，填**完整名稱**，大小寫要一樣。填錯的話報告不會有 Die 週期的部分，其他部分照常。
- 沒有任何流程送出 BIN 時，摘要會寫「找不到」，Die 相關的表就不會出現。

### 握手 listener

- 流程送出回覆給 Prober/Tester 之後，用來等對方下一個指令的 subprocess。預設 `auto`：自動選「最常緊接在 Send Answer 之後被啟動」的 subprocess（至少 3 次），摘要第一段會寫出選到哪一個。
- 自動偵測選錯時，填完整名稱。找不到時，握手相關的表會是空的，其他部分照常。

### 自訂規則檔

你的 recipe 命名和內建關鍵字不同，太多步驟落在「其他」，或太多正常的 FAILED 被列為「需檢查」時，用規則檔補充，不用改程式。檔案是 JSON，四個部分都可以省略：

```
{
  "categories": [
    {"name": "接觸 (Z 軸)", "step": "^\\(Z_TABLE"}
  ],
  "alerts": [
    {"name": "清針", "pattern": "Starting Process: Clean Needles"}
  ],
  "normal_failed": ["Message Open Time"],
  "thresholds": {"slow_die_ratio": 1.2, "outlier_factor": 5, "outlier_min_s": 10}
}
```

- `categories`：時間組成的分類。`step` 比對步驟名，`msg` 比對訊息，兩個都寫就要同時符合。由上往下判斷，都不符合才用內建規則。
- `alerts`：額外的警示，`pattern` 比對訊息。內建警示照常運作。
- `normal_failed`：步驟名或訊息含這些字的 FAILED 視為正常。
- `thresholds`：`slow_die_ratio` 是慢的 die 的倍數（預設 1.3），`outlier_factor`、`outlier_min_s` 是異常慢步驟的倍數與最少秒數（預設 5 與 10）。
- `step`、`msg`、`pattern` 是正規表示式，不分大小寫。括號等特殊字元前面要加反斜線，在 JSON 裡要寫成兩個。
- `_` 開頭的欄位當成註解。寫錯時會指出是哪一條，不會默默忽略。
- 用了規則檔，摘要會寫出檔名。比對與趨勢時，每一份都套用同一個規則檔。

### 最多讀取行數

- 只讀檔案最前面的 N 行，0 為不限。
- 行數是從檔案第一行算起，不是從時間範圍開始算。
- 何時要改：想先快速試跑，或記憶體不夠時。用了之後報告會標「資料被截斷」。

### 事件數上限

- 壓縮後最多保留幾筆事件，預設 200 萬。每筆事件尖峰大約佔 1 KB 記憶體。
- 有安裝 `psutil` 時，程式會依可用記憶體自動調低（用可用記憶體的一半估算，最低 10 萬筆）。
- 到達上限就停止讀取，報告標「資料被截斷」，並寫出停在第幾行。
- 一般不用改。記憶體很大、檔案也很大時才調高。

### 壓縮連續重複的輪詢行

- 預設開，建議維持開。規則與影響見 4.2。
- 何時要關：想看每一次輪詢的間隔分布時。關掉後事件數會大增，大檔容易碰到上限。

### 輸出格式

可以複選，預設 HTML 加 Excel。
- **HTML**：主要報告。摘要、圖、重點表格都在一頁，上方有目錄。會跟著瀏覽器或系統的深淺色切換，也可以按左上「外觀」按鈕手動切換。按「列印 / 存 PDF」可以用瀏覽器印出或存成 PDF，排版已經針對列印調整過。
- **PDF**：用 matplotlib 產生，適合寄信或歸檔。內容是摘要、每張圖一頁、重點表格（每張表最多 25 列、9 欄）。
- **Excel**：完整表格，每個主題一張工作表。要排序、篩選、追到行號時用它。
- **Markdown (.md)**：文字版摘要，可貼進筆記或 wiki。
- **JSON**：指標摘要。適合每片 wafer 存一份，之後放進「多份趨勢」。
- **PNG 圖檔**：每張圖一個檔，貼簡報用。

另外有兩個勾選：
- **輸出 events.csv**：逐筆事件明細（含算好的耗時）。要自己做進一步分析才需要。
- **畫圖**：關掉可以省一點時間，報告就只有文字和表格。

### 外觀

- 主題：跟隨系統、淺色、深色。選「跟隨系統」時會偵測 Windows、macOS、Linux 的深淺色設定並自動切換。
- 字體大小：`Ctrl` 加 `+` 放大，`Ctrl` 加 `-` 縮小，`Ctrl` 加滾輪也可以，`Ctrl+0` 還原。
- 上下區塊之間的分隔線可以拖動，調整設定區與訊息區的高度。
- 視窗變窄時，一排放不下的勾選框和按鈕會自動換到下一行，不會擠在一起或被切掉。
- 主題、字體大小、輸出資料夾、輸出格式、視窗大小會記在使用者資料夾的 `.process_log_analyzer.json`，下次開啟沿用。

## 4. 分析的基礎

### 4.1 步驟耗時怎麼算

log 每一行是 Tab 分隔：時間戳、`Background(流程名)`、步驟編號、`"步驟名":`、結果訊息、額外欄位。

關鍵是：**每一行是在步驟「完成」時寫入的**。所以：
- 步驟耗時 = 同一個流程這一行的時間，減掉同一個流程上一行的時間。

例如（節錄）：

```
08:03:36.972  Die_Test  33  "Check Process State: Tester Link"  ... successfull. ...
08:03:37.790  Monitor    4  "Compare Global Boolean Value"       Failed
08:03:37.973  Die_Test  35  "Adv Delay: 1000ms"                  Advanced Delay successfull. Wait for 1000 ms
```

`Adv Delay: 1000ms` 的耗時是 37.973 減 36.972，等於 1.001 秒。中間那行是別的流程（Monitor）寫的，要跳過。

這就是驗證方法：延遲步驟的長度是已知的。用 repo 附的範例 log（`examples/sample_process.log`）跑，80 次 `Adv Delay: 1000ms` 的中位數是 1.001 秒，3000 ms 的是 3.002 秒，60000 ms 的是 60.000 秒。算法如果錯（例如把時間戳當成步驟開始），這些數字不會對得上。`tests/` 裡的自動化測試也會檢查這一點。

為什麼要**按流程分開算**：
- 機台同時跑好幾個 Background 流程，各自寫 log，行與行交錯。
- 上面例子的前一行如果是別的流程寫的，直接相減會得到別人的時間差，沒有意義。
- 所以程式先按流程分組，在各自的時間序裡相減。

兩個細節：
- `Start` 這一行不算耗時。它之前是流程閒置，不是在執行步驟。
- 每個流程（或每一段）的第一行沒有上一行可以減，所以沒有耗時。

### 4.2 重複輪詢的壓縮

機台等待時會一直輪詢同一步驟，每幾毫秒寫一行。在真實的 log 裡，這類輪詢常常佔掉一半以上的行數。範例 log 的 `Check Timer` 在 20 秒內寫了 2,505 行，壓縮後只剩 1 筆事件。

壓縮規則：**同一個流程**裡，下一行和上一筆的**步驟編號、步驟名、結果分類**（OK / FAILED 等）都相同，就併進上一筆。
- 併起來的那筆事件記錄：重複次數（`repeats`）、第一行時間、最後一行時間、最後一次的訊息。
- `Start` 和 `End` 永遠不併。
- 只要中間插了同流程的別的步驟，或結果從 FAILED 變 OK，就會斷開成新的一筆。別的流程的行不影響。

壓縮後這筆事件的耗時 = 最後一行時間減上一筆事件時間，也就是**整段等待的長度**。

對統計欄位的影響：
- `count`：事件筆數。一整段輪詢算 1 筆。
- `executions`：原始行數。一整段輪詢重複幾次就算幾次。
- `total_s`：總耗時。開或關壓縮幾乎一樣。
- `mean_s`、`median_s`、`max_s`：以「事件」為單位。開壓縮時，一次輪詢等待是一筆樣本（例如等了 60 秒）；關壓縮時，每次輪詢各是一筆樣本（每筆幾毫秒）。兩者的中位數意義完全不同。

所以看到 `count` 遠小於 `executions`，就知道那是輪詢步驟，`median_s` 代表「每次等待多久」。

### 4.3 session 與流程執行段

**session**：整台機台（所有流程）超過 30 分鐘沒有寫任何一行，程式就視為軟體重開或 log 中斷，前後切成不同 session。
- 判斷用的是**篩選前**的全部紀錄。所以就算只看一個流程，也只有整台機台真的停下來才會切段。
- 耗時不跨 session 計算。否則重開後的第一個步驟會被算成花了好幾個小時。
- 有切段時，摘要會寫出切成幾段，以及扣掉中斷後的「有效時間」。

**流程執行段 (run)**：一個流程每次出現 `Start` 就開始新的一段，換 session 也算新的一段。
- 「流程執行段」表列出每一段的開始、結束、長度。
- `complete` 為真代表這段有 `Start` 也有 `End`。
- 備註「log 開始前就在跑」：這段沒有 `Start`。「機台中斷 (session 切段) 後延續」：因為切段才變成新的一段。「到 log 結尾仍未結束」：有 `Start` 沒有 `End`。

### 4.4 subprocess 等待

用語定義：
- **mainprocess**：用 `Run X` 啟動另一個流程，再用 `Check Process State: X` 等它結束的流程。
- **subprocess**：被 mainprocess 啟動的那個流程 X。
- 這是相對關係。同一個流程可以是某個流程的 subprocess，同時又是另一個流程的 mainprocess。以範例 log 為例，`Die_Test` 是 `Main` 的 subprocess，又是 `Tester Link` 和 `Clean Needles` 的 mainprocess。
- 報告與 Excel 的欄位名稱也用 `mainprocess`、`subprocess`。

mainprocess 用 `Run X` 啟動 subprocess，之後用 `Check Process State: X` 輪詢，直到 X 結束。
- 起點：mainprocess 的 `Run X` 那一行（訊息含 `Starting Process: X`）。
- 終點：同一個 mainprocess 第一次出現 `Check Process State: X` 且結果成功的那一行。
- 等待時間 = 終點減起點。
- `exec_result` 欄記錄 subprocess 結束時是不是 `ExecResult: OK`。

**重要：等待 subprocess 的時間已經包含 subprocess 自己的時間。**
- 例如範例 log 裡 `Main` 等 `Die_Test` 等了約 123 分鐘，這段時間就是 `Die_Test` 在跑每顆 die。
- 把 mainprocess 的「等待」和 subprocess 裡各步驟的耗時加在一起，同一段時間會被算兩次。
- 「步驟耗時統計」是每個流程各自的帳。跨流程加總之前，先扣掉 `Check Process State` 類的步驟。
- 比對報告的 `type` 欄會標出這類步驟提醒你。

### 4.5 Prober/Tester 握手等待

機台和 Prober/Tester 用 Ethernet 指令溝通。流程送出回覆（`Ethernet Server Send Answer`）後，會啟動一個 listener subprocess 等對方的下一個指令。

listener 是哪一個流程：預設自動偵測，選「最常緊接在 Send Answer 之後被啟動」的 subprocess（至少 3 次）；也可以在設定裡指定。範例 log 裡是 `Tester Link`。

算法：
1. 取出所有 subprocess 是 listener 的呼叫。它的等待時間算法同 4.4。
2. 每一次呼叫，往回找**同一個 mainprocess** 在它之前最近一次送出的 Send Answer。
3. 這次等待就記在那個回覆的名下。

意思是：「我們送出這個回覆之後，對方過了多久才送下一個指令」。
- 分組時只留指令關鍵字（最多前兩個字，數字拿掉）。例如 `XY 4 27` 歸在 `XY`，`BIN OK` 歸在 `BIN OK`。
- 範例 log 裡 `MEASURE YES` 之後的等待中位數約 95 秒，一顆 die 有一半以上的時間在這裡。這段是 Tester 在量測，不是機台自己慢。
- 找不到前一個回覆的，歸在 `(無)`。

### 4.6 Die 週期

**切法**：
- 在 Die 流程裡，送出以 `BIN` 開頭的回覆（例如 `BIN OK`），視為一顆 die 結束。
- 下一顆從上一顆 BIN 的時間點開始算，所以一顆 die 的週期等於兩次 BIN 之間的時間，各類別秒數加起來也剛好等於週期。
- Die 流程每開始新的一段（換片、重開，見 4.3），就重新起算。

**第一顆與「穩定狀態」**：
- 每段的第一顆是從流程 `Start` 算到第一個 BIN。它包含初始化、暖機延遲、第一次對位，通常長很多（範例 log 第一顆約 243 秒，其他約 177 秒）。
- 所以算中位數、平均、時間組成時，會排除每段的第一顆，稱為「穩定狀態」。
- 如果排除後剩不到 2 顆，就不排除，全部一起算。
- 如果 Die 流程是每顆 die 都重新啟動一次，每顆都會是「第一顆」，摘要會出現紅字提醒，這時週期統計包含全部 die。
- 「Die週期」表與週期分解圖還是會列出每一顆，包含第一顆（`first_in_run` 欄為真）。

**沒有完成的 die 不算**：時間窗或 log 結尾切到半顆（還沒送 BIN），那半顆不會出現在表裡。

**時間組成的分類**：每顆 die 裡的每個步驟，依**步驟名的關鍵字**歸到一類，依序判斷，先符合的先算：
1. `Check Process State: (握手 listener)`：Prober/Tester 回覆等待。其他 `Check Process State`：等待 subprocess。
2. 含 `Profile Scan`、`Area Scan`、`Spiral`、`Gradient`：光學對位掃描。
3. 含 `Delay`：固定延遲 (Delay)。
4. 步驟名含 `Move` 或以 `[` 開頭（軸名），或訊息含 `move`：軸移動。
5. 以 `DAQ` 開頭或含 `OPM`：DAQ/光功率讀值。`Save Data`、`Create New Part`：資料存檔。含 `SECS GEM`：SECS/GEM。
6. 含 `Vision`、`Acquire`、`Shape`、`Autofocus`：Vision。都不符合：其他 (邏輯/字串/計時)。

自訂規則檔的 `categories` 會在這些規則之前先判斷。圖表裡每個類別固定用同一個顏色，佔比不到 0.5% 的類別併入「其他」；表格不合併。

**慢的 die**：週期超過穩定狀態中位數 1.3 倍的 die，摘要會列出最慢 5 顆，並附上該顆裡超過 60 秒的步驟當作原因（握手等待不列）。

**每顆 die 的步驟貢獻（「Die內步驟平均」表）**：
- 意思是「這個步驟在一顆 die 裡平均總共佔幾秒」。一顆 die 裡同一步驟跑好幾次會加起來。
- 只用**完整而且是穩定狀態**的 die 計算。
- 原因一：第一顆含暖機，會把平均拉高。
- 原因二：半顆 die 只有一部分步驟，放進來會把平均拉低。
- 這樣算出來的數字不受時間窗長短、die 數多寡影響，所以兩份 log 可以直接相減比較。

**晶圓座標圖**：Die 流程送出的 `XY a b` 回覆就是座標，a 當成 X、b 當成 Y。每一格是那個座標的週期（穩定狀態的 die；同一座標量多次時取中位數）。
- 用途是看慢的 die 是不是集中在某個區域。
- 座標軸只列出 log 裡出現過的值，不代表實際間距，Y 往下增加，方向可能和機台畫面不同。
- 顏色上限是中位數的 1.3 倍（規則檔有改 `slow_die_ratio` 就用那個值），超過的都是最深色，實際秒數看格子裡的數字。
- 座標少於 6 個，或只有一排時不畫。

### 4.7 異常慢的步驟

目的：找出「同一個步驟平常很快，這一次特別慢」。
- 比較對象是同流程、同步驟名的**其他次**。算中位數時把自己拿掉（leave-one-out），這樣只有兩三筆樣本時，離群值不會污染基準。
- 條件要同時成立：這次耗時 10 秒以上，而且是其他次中位數的 5 倍以上。
- 其他次中位數低於 0.5 秒時，用 0.5 秒當基準。
- 這個步驟至少要出現 2 次才能比。
- 不列入的：重複 3 次以上的輪詢區塊，以及所有 `Check Process State` 步驟。它們本來就是等待，長短由別人決定。

表裡的 `times_median` 是慢了幾倍，`line` 是原始 log 行號，可以直接回去看前後文。

### 4.8 FAILED 分類與警示

**結果分類**：每行依訊息分成 OK、FAILED、NO_RESULT、OTHER。
- 訊息含 `successful` 算 OK。
- `Save Data successfull. Status = FAILED` 是「成功存了一個值，值剛好是 FAILED」，算 OK，但會另外進警示。

**為什麼大部分 FAILED 是正常的**：
- 這套軟體用 FAILED 表示「條件不成立」。
- 輪詢時每問一次「好了沒」，沒好就寫一行 FAILED。
- 判斷式（比較字串、比較數值、邏輯運算）結果為 FALSE 也寫 FAILED，流程只是走另一個分支。
- 範例 log 有 3,756 行 FAILED，被歸為「需檢查」的只有 2 行（一次跳出訊息視窗、一次外部程式執行失敗）。

**分類方式**：步驟名或訊息含下列關鍵字的 FAILED，歸為「輪詢/條件判斷 (通常正常)」，其餘歸為「需檢查」：
- `Running Not Finished`、`No unprocessed Commands`、`Check Timer`
- `Compare`、`Logical Operation`、`Numeric Comparison`、`Search for Value`、`Command = `
- Timer、Counter、Global Boolean 的建立與初始化、`For-Counter`
- `Get Position of next Part`、`Manipulate Strings`

「需檢查」是「不在已知正常清單裡」的意思，不保證是真的錯誤，要回 log 看前後文。

**警示規則**（看訊息內容，和 FAILED 分類獨立）：
- subprocess 結束但 `ExecResult` 不是 OK
- 存檔狀態為 FAIL（`Save Data` 存的 `Status` 或 `BIN` 值是 FAIL 開頭）
- 執行外部程式（`Run External Application`，例如壓縮、複製資料）
- 跳出訊息視窗（`Configure Message`）
- SECS/GEM 失敗
- 刪檔失敗（`Delete Old Files FAILED`）

其中「外部程式」和「訊息視窗」不一定是錯誤，列出來是因為它們常常是時間變長的原因。

### 4.9 比對報告的指標

比對報告與 Excel 的欄位名稱都是英文，方便用程式讀取；欄位裡的值（例如「兩份都有」「每顆die」）是中文。

**指標比對**：`metric` 欄是指標名稱，A、B 並排，`diff` 是 B 減 A，`change_pct` 是變化百分比。Die 週期的指標都是穩定狀態的數字。

**步驟比對**：每個（流程、步驟）一列。先列「每顆die」基準的步驟，再列「每小時」基準的步驟，各自依 `delta_s` 的絕對值由大到小排。

`basis` 欄說明 `A_s`、`B_s`、`delta_s` 的單位：
- **每顆die**：Die 流程裡的步驟。數字是 4.6 的「每顆 die 步驟貢獻」。只看完整的穩定 die，所以時間窗切到半顆、兩邊 die 數不同都不影響。A、B 都要有可用的數字才會用這個基準。
- **每小時**：其他流程的步驟。數字是「總耗時除以這份 log 的有效時間（小時）」。有效時間是各 session 的長度加總，已扣掉機台中斷。兩份 log 長度不同時，這樣才能比。

兩種基準單位不同，`delta_s` 不要跨基準比大小。「變化最大的步驟」圖只畫「每顆die」基準的步驟；兩份都沒有可用的 die 時才畫「每小時」的。

`status` 欄：
- **兩份都有**：可以直接看差異。
- **只有 A** / **只有 B**：這個流程兩邊都有跑，但這個步驟只出現在一邊。通常是 recipe 改了，或走了不同分支。
- **只有 A (整個流程 B 沒跑)** / **只有 B (整個流程 A 沒跑)**：整個流程只在一邊出現。常見原因是時間窗沒有涵蓋到，例如一邊包含開機校正，另一邊沒有。這種差異通常不是你要找的。

`type` 欄：
- 標「等待 subprocess (已含 subprocess 時間，勿重複加總)」的是 `Check Process State` 步驟（握手等待除外）。它的變化只是反映 subprocess 裡面的變化，真正的原因要往 subprocess 的步驟找。
- 摘要與「變化最大的步驟」圖會自動略過這類步驟。

其他欄位：`median_s_A`、`median_s_B` 是單次耗時的中位數，`delta_median_s` 與 `median_ratio` 是它們的差與比。`delta_s` 大但中位數沒變，代表是次數變多，不是單次變慢。`Die組成比對` 工作表的欄位是 `category`、`A_median_s`、`B_median_s`、`diff_s`。

### 4.10 趨勢報告的算法

- 每份 log 先各自做一次單一分析，再依開始時間排列。只保留指標，所以一次放很多份也不會佔太多記憶體。
- **標記偏慢 / 偏快**：每份的 Die 週期中位數，和**其他份**的中位數比（把自己拿掉），差 10% 以上就標記。門檻可以調。有 Die 週期的 log 至少要 3 份，只有 2 份時分不出是誰不正常，只列數字。
- **`main_cause`**：被標記的那份，每顆 die 平均秒數和其他份差最多的步驟。JSON 是舊版輸出、裡面沒有步驟資料時，改列類別。
- **持續變慢 / 變快**：每份只差一點，但一直往同一個方向走，單看每一份不會被標記。5 份以上時會另外檢查：兩兩之間至少八成方向一致（tau 0.6 以上），而且從第一份到最後一份的變化達到門檻的一半，摘要就會提醒。
- 分析不了的檔案會跳過並寫在摘要，不會讓整批停下來。
- recipe 不同的 log 放在一起比沒有意義，請先分開。

## 5. 怎麼讀報告

### 輸出檔

單一分析（有勾選的格式才會產生）：
- `report.html`：先看這個。
- `report.pdf`：PDF 版報告。
- `analysis.xlsx`：完整表格。沒裝 `openpyxl` 時會改成多個 `analysis_工作表名.csv`。
- `report.md`：Markdown 版。要同時勾 PNG，Markdown 裡才會有圖。
- `report_summary.json`：指標摘要。
- `report_charts/`：PNG 圖檔資料夾，檔名依圖的順序編號。
- `events.csv`：逐筆事件（有勾才有，大檔自動略過）。

比對：檔名開頭換成 `compare_report`（例如 `compare_report.html`、`compare_report.pdf`、`compare_report_summary.json`、`compare_report_charts/`），Excel 是 `compare.xlsx`。

趨勢：檔名開頭是 `trend_report`，Excel 是 `trend.xlsx`（工作表 `趨勢總表`、`Die組成趨勢`、`Die步驟趨勢`、`指標趨勢`）。

舊報告正被其他程式開著（例如 Excel）而無法覆寫時，會改存成加上日期時間的新檔名，並在摘要註明。

GUI 的「開啟報告」依序開 HTML、PDF、Markdown、Excel、JSON 裡第一個有產生的。

### 建議閱讀順序（單一分析）

1. **摘要**：時間範圍、Die 週期中位數、時間組成、慢的 die、等待最久的 subprocess、警示。紅字是資料被截斷之類的提醒，先看。
2. **Die 週期分解圖**：每顆 die 一根長條，顏色是時間組成。一眼看出哪幾顆特別高、多出來的是哪一類。
3. **握手等待圖與 subprocess 等待圖**：時間是花在等對方，還是花在自己的 subprocess。
4. **耗時最多的步驟**：依總耗時排序。記得 4.4 的提醒，`Check Process State` 不要和 subprocess 重複算。
5. **異常慢的單一步驟**、**警示事件**、**可能需檢查的 FAILED**：逐筆看，用行號回原始 log。

### Excel 主要工作表（analysis.xlsx）

- `說明`：這次分析的設定、檔案、行數、是否截斷，以及實際使用的 Die 流程與握手 listener（`item`、`value` 兩欄）。
- `流程摘要`、`流程執行段`：每個流程的行數、執行段數、總執行時間、佔 log 比例；每一次執行的起訖。
- `步驟耗時統計`：每個（流程、步驟）的 count、executions、total、mean、median、p95、max。
- `最慢單一步驟`、`輪詢等待區塊`：單筆耗時最長的 50 筆；重複 3 次以上的輪詢各等了多久、輪詢間隔。
- `subprocess等待`、`subprocess明細`：統計與逐次明細。
- `Prober握手統計`、`Prober握手明細`、`收到的指令`：握手相關。
- `Die週期`：每顆 die 的座標、起訖、週期、BIN、各類別秒數、備註。
- `Die座標週期`：每個 XY 座標的 die 數、週期中位數、最大值、和整體中位數差幾 %。
- `Die長步驟統計`、`Die內步驟平均`：die 內單次超過 2 秒的步驟；每顆 die 的步驟貢獻（4.6）。
- `ProfileScan結果`：Die 流程每次 Profile Scan 的最大值、最終值、耗時。
- `異常慢步驟`、`警示`、`FAILED分類`：對應 4.7、4.8。
- `機台計時KPI`、`SaveData全部`：機台自己用 `Save Data` 存的值。名稱含 `Seconds` 的計時值放在前一張，可以和本工具算的互相對照。
- `全域空檔`：整份 log（篩選後）連續 30 秒以上沒有任何一行的地方。輪詢中的時間不算空檔。

沒有資料的表不會出現。

### 比對報告

1. 摘要前幾行：Die 週期中位數差多少、變化最大的類別。
2. **Die 時間組成 A vs B** 圖：差在哪一類。
3. **變化最大的步驟** 圖與表：差在哪個步驟。標籤括號裡是基準。
4. 「只出現在其中一份的步驟」：確認是不是 recipe 或時間窗造成的。
5. `compare.xlsx` 的工作表：`指標比對`、`步驟比對`、`流程比對`、`subprocess比對`、`握手比對`、`Die組成比對`、`警示比對`、`異常慢步驟`。

## 6. 大檔與效能

- **串流讀取**：一行一行讀，不會把整個檔案載入記憶體。`.gz` 可以直接讀。
- **輪詢壓縮**：讀取時就合併，範例 log 從 7,247 行壓到 1,119 筆事件；輪詢越多的 log 壓得越多。
- **事件上限**：預設 200 萬筆。有裝 `psutil` 會依可用記憶體自動調低。到上限就停，報告標示截斷。
- **events.csv**：事件數超過 100 萬筆時自動略過，報告會註明。
- **Excel**：每張工作表最多寫 20 萬列，超過的會在報告註明只寫了前幾列。
- **其他保護**：單行超過 4,000 字會截斷；訊息只保留前 300 字；格式不符的行會略過並計數；流程執行段超過 2 萬段時時間軸圖會簡化。
- 檔案超過 200 MB 時，選檔後會先提醒。

實測參考：在 2 核心的機器上，100 萬行、約 130 MB 的合成測試檔，完整分析約 25 到 32 秒，記憶體尖峰約 600 MB。

**遇到記憶體不足**，依序試：
1. 設時間範圍，一次只看一片 wafer 或一個班次。
2. 用「排除流程」拿掉不關心的流程，或用「只看流程」留下要的。
3. 取消勾選 `events.csv`。
4. 把「事件數上限」調低，或設「最多讀取行數」。
5. 確認「壓縮連續重複的輪詢行」是開的。

## 7. 限制與注意事項

- **依賴步驟命名**：時間組成分類、握手、subprocess、警示、FAILED 分類都靠步驟名與訊息裡的英文關鍵字。這些是照這台機台的 recipe 寫的。別的 recipe 命名不同時，分類可能落到「其他」或「需檢查」，數字本身仍然正確，只是歸類不準。分類、警示、正常的 FAILED 可以用自訂規則檔補充；握手與 subprocess 的關鍵字目前不能改。
- **Die 的判斷**：靠 Die 流程送出 `BIN` 回覆。recipe 不送 BIN，或 Die 流程名稱填錯，就沒有 Die 週期。如果 Die 流程是「每顆 die 啟動一次」的寫法，每顆都會被當成第一顆，穩定狀態的排除與每顆 die 基準會失效。
- **步驟名只是標籤**：統計以步驟名分組。範例 log 有步驟名叫 `Adv Delay: 500ms`、實際等 1000 ms 的情況，會和真正 500 ms 的混在同一組。
- **時間解析度**：時間戳只到毫秒。耗時幾毫秒的步驟誤差比例大，適合看總量，不適合看單次。
- **耗時包含排程空檔**：算出來的是「上一行到這一行」的時間，包含軟體在兩個步驟之間的任何停頓。
- **時間戳格式**：認 `月/日/年 時:分:秒.毫秒` 與 `日/月/年 時:分:秒.毫秒`（24 小時制）。程式先看檔案前 5000 行，日期第一段大於 12 就判斷為日/月/年，第二段大於 12 就是月/日/年。都不超過 12 時，讀檔中遇到跨日會再看是哪一段在變，第一段在變就改用日/月/年重新讀一次。整份 log 只有一天又無法分辨時，以月/日/年解讀，並在摘要註明。日期不合理的行算格式不符並略過。
- **跨日 log**：只寫時刻（`HH:MM`）時，日期固定用 log 第一行那天。要選第二天以後的範圍，請寫完整日期，例如 `2031-03-15 08:00`。
- **長時間的 log**：「每小時」基準的分母已扣掉機台中斷（session 之間），但沒有扣掉機台開著卻在閒置的時間。兩份 log 閒置比例差很多時，先用時間範圍切齊再比。
- **警示與 FAILED 的計數口徑**：兩者都以原始行數計算，被壓縮的重複行會照重複次數算。
- **編碼**：自動判斷 UTF-8，不是的話當成 cp1252。訊息裡的中文可能變亂碼，但不影響計算。
- **握手配對**：是「往回找最近的回覆」，沒有時間上限。流程裡如果有不經過 Send Answer 就啟動 listener 的寫法，會歸到較早的回覆名下。
- **比對時的設定**：流程篩選、Die 流程名稱、上限等設定 A、B 共用，只有時間範圍可以分開設。

## 8. 常見問題

### 報告說 FAILED 有好幾千行，機台是不是有問題？

通常沒有。絕大多數是輪詢和條件判斷（見 4.8）。只要看摘要最後一行「可能需檢查的」數字，以及 HTML 的「可能需檢查的 FAILED」表。

### 步驟耗時統計的 total_s 加起來比 log 的時間長度還長，為什麼？

兩個原因。第一，多個流程同時在跑，各自的時間本來就重疊。第二，mainprocess 等待 subprocess 的時間已包含 subprocess 本身（見 4.4）。要算一顆 die 的組成，請看「Die週期」與「Die內步驟平均」，它們只算 Die 流程自己。

### 報告裡沒有 Die 週期？

先看摘要第一段寫的 Die 流程是哪一個。再檢查三件事：如果有手動指定「Die 流程名稱」，是否和 log 裡的流程名完全一樣；時間範圍裡是否至少有一顆 die 跑完並送出 BIN；是否用「只看流程」把 Die 流程篩掉了。

### 我填了時間範圍，結果說沒有解析到任何資料？

多半是日期對不上。只寫 `HH:MM` 會用 log 第一行的日期；跨日的 log 請寫完整日期，或只寫日期（例如 `2031-03-15`）看一整天。另外「最多讀取行數」是從檔案開頭算，設太小會還沒讀到你要的時間就停了。

### 比對報告有很多「只有 A (整個流程 B 沒跑)」，要緊嗎？

通常不要緊。這表示兩個時間窗涵蓋的階段不同，例如 A 包含開機校正、換片，B 只有量測。把兩邊的時間範圍都切在純量測的區段，這些列就會消失。真正要注意的是狀態為「只有 A」或「只有 B」的列，那代表同一個流程裡步驟不一樣。

### 想長期追蹤每片 wafer 的 Die 週期，怎麼做？

用「多份趨勢」分頁或 `trend` 子命令，一次放入所有 log（見 2.4 與 4.10）。log 很大或不想長期保存時，每片 wafer 分析時勾選 JSON、各存到不同資料夾，之後把這些 `report_summary.json` 加進趨勢就好，不用再讀原始 log。
'''

SETTINGS_FILE = os.path.join(os.path.expanduser('~'), '.process_log_analyzer.json')

THEMES = {
    'light': dict(bg='#f4f5f7', fg='#1f2328', muted='#6b7280', field='#ffffff', field_fg='#1f2328',
                  border='#c9ced6', accent='#2a6f97', accent_fg='#ffffff', accent_hover='#225a7b',
                  btn='#e7eaee', btn_hover='#dbe0e6', btn_press='#cfd5dc', disabled='#a0a6ae',
                  tab='#e4e7eb', tab_sel='#ffffff', sel_bg='#cfe3f3', sel_fg='#1f2328',
                  text_bg='#ffffff', text_fg='#1f2328', code_bg='#eef1f4', warn='#b00020', ok='#1b7f3b',
                  trough='#e3e6ea', sash='#d5d9df', h='#2a6f97'),
    'dark': dict(bg='#1e1f22', fg='#e3e5e8', muted='#9aa0a6', field='#2b2d31', field_fg='#e3e5e8',
                 border='#3d4046', accent='#3d8fd1', accent_fg='#ffffff', accent_hover='#4ea0e2',
                 btn='#2f3237', btn_hover='#3a3e44', btn_press='#45494f', disabled='#6b7076',
                 tab='#26282c', tab_sel='#2f3237', sel_bg='#2f4f6b', sel_fg='#ffffff',
                 text_bg='#17181b', text_fg='#dfe2e6', code_bg='#26292e', warn='#ff7b7b', ok='#5cd68a',
                 trough='#2a2c30', sash='#33363b', h='#6cb4ee'),
}


def detect_os_dark() -> Optional[bool]:
    """偵測作業系統是否為深色模式。偵測不到回傳 None。"""
    try:
        if sys.platform.startswith('win'):
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                               r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize')
            v, _ = winreg.QueryValueEx(k, 'AppsUseLightTheme')
            winreg.CloseKey(k)
            return v == 0
        import subprocess
        if sys.platform == 'darwin':
            r = subprocess.run(['defaults', 'read', '-g', 'AppleInterfaceStyle'],
                               capture_output=True, text=True, timeout=2)
            return 'dark' in r.stdout.lower()
        # Linux: GNOME 42+ color-scheme，再看 GTK 主題名稱與環境變數
        gt = os.environ.get('GTK_THEME', '')
        if gt:
            return 'dark' in gt.lower()
        for args in (['gsettings', 'get', 'org.gnome.desktop.interface', 'color-scheme'],
                     ['gsettings', 'get', 'org.gnome.desktop.interface', 'gtk-theme']):
            try:
                r = subprocess.run(args, capture_output=True, text=True, timeout=2)
                if r.returncode == 0 and r.stdout.strip():
                    out = r.stdout.lower()
                    if 'dark' in out:
                        return True
                    if 'color-scheme' in args[-1] and ('default' in out or 'light' in out):
                        return False
            except (OSError, subprocess.SubprocessError):
                pass
        return None
    except Exception:
        return None


def load_settings() -> dict:
    try:
        import json
        with open(SETTINGS_FILE, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_settings(d: dict):
    try:
        import json
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def launch_gui():
    try:
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
        import tkinter.font as tkfont
    except ImportError:
        print('這個 Python 沒有 tkinter，無法開 GUI。請改用命令列: python process_log_analyzer.py -h')
        return 1
    import queue
    import webbrowser

    # ---------- 高 DPI ----------
    if sys.platform.startswith('win'):
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)      # per-monitor
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    root = tk.Tk()
    root.title(f'Process Log Analyzer v{__version__}')
    cfg = load_settings()
    try:   # 依實際 DPI 設定 tk 縮放 (1 pt = 1/72 inch)
        root.tk.call('tk', 'scaling', root.winfo_fpixels('1i') / 72.0)
    except Exception:
        pass
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(cfg.get('geometry') or f'{min(1000, int(sw * .8))}x{min(860, int(sh * .85))}')
    root.minsize(600, 520)

    # ---------- 字型與縮放 ----------
    fams = set(tkfont.families(root))

    def pick(*names, default='TkDefaultFont'):
        for n in names:
            if n in fams:
                return n
        return tkfont.nametofont(default).actual('family')
    ui_family = pick('Microsoft JhengHei UI', 'Microsoft JhengHei', 'PingFang TC', 'Noto Sans CJK TC',
                     'Noto Sans TC', 'Heiti TC', 'Segoe UI')
    mono_family = pick('Cascadia Mono', 'Consolas', 'Menlo', 'DejaVu Sans Mono', 'Noto Sans Mono CJK TC',
                       default='TkFixedFont')
    BASE = 10
    zoom = {'v': float(cfg.get('zoom', 1.0))}
    F = {
        'ui': tkfont.nametofont('TkDefaultFont'), 'text': tkfont.nametofont('TkTextFont'),
        'fixed': tkfont.nametofont('TkFixedFont'), 'menu': tkfont.nametofont('TkMenuFont'),
        'heading': tkfont.nametofont('TkHeadingFont'),
        'title': tkfont.Font(root, name='pla_title'), 'small': tkfont.Font(root, name='pla_small'),
        'h1': tkfont.Font(root, name='pla_h1'), 'h2': tkfont.Font(root, name='pla_h2'),
        'h3': tkfont.Font(root, name='pla_h3'), 'bold': tkfont.Font(root, name='pla_bold'),
        'code': tkfont.Font(root, name='pla_code'), 'body': tkfont.Font(root, name='pla_body'),
    }

    def apply_fonts():
        z = zoom['v']
        s = lambda k: max(6, int(round(k * z)))   # noqa: E731
        for k in ('ui', 'text', 'menu', 'heading'):
            F[k].configure(family=ui_family, size=s(BASE))
        F['fixed'].configure(family=mono_family, size=s(BASE))
        F['title'].configure(family=ui_family, size=s(BASE + 3), weight='bold')
        F['small'].configure(family=ui_family, size=s(BASE - 1))
        F['h1'].configure(family=ui_family, size=s(BASE + 8), weight='bold')
        F['h2'].configure(family=ui_family, size=s(BASE + 4), weight='bold')
        F['h3'].configure(family=ui_family, size=s(BASE + 2), weight='bold')
        F['bold'].configure(family=ui_family, size=s(BASE + 1), weight='bold')
        F['body'].configure(family=ui_family, size=s(BASE + 1))
        F['code'].configure(family=mono_family, size=s(BASE))
        style.configure('Treeview', rowheight=int(F['ui'].metrics('linespace') * 1.3))
        zoom_lbl.set(f'{int(round(z * 100))}%')
        root.after_idle(relayout)

    def set_zoom(z):
        zoom['v'] = min(2.5, max(0.7, round(z, 2)))
        apply_fonts()

    # ---------- 樣式 / 主題 ----------
    style = ttk.Style(root)
    style.theme_use('clam')          # clam 可以完整自訂顏色，淺色深色都一致
    theme = {'mode': cfg.get('theme', 'auto'), 'cur': None, 'os_dark': detect_os_dark()}
    text_widgets: List[tk.Text] = []
    list_widgets: List[tk.Listbox] = []

    def resolved():
        if theme['mode'] in ('light', 'dark'):
            return theme['mode']
        return 'dark' if theme['os_dark'] else 'light'

    def set_titlebar_dark(dark: bool):
        if not sys.platform.startswith('win'):
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            val = ctypes.c_int(1 if dark else 0)
            for attr in (20, 19):    # DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 2004+ 為 20，舊版 19)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val),
                                                               ctypes.sizeof(val)) == 0:
                    break
        except Exception:
            pass

    def apply_theme(force=False):
        name = resolved()
        if name == theme['cur'] and not force:
            return
        theme['cur'] = name
        c = THEMES[name]
        root.configure(bg=c['bg'])
        canvas.configure(bg=c['bg'])
        st = style
        st.configure('.', background=c['bg'], foreground=c['fg'], fieldbackground=c['field'],
                     bordercolor=c['border'], lightcolor=c['bg'], darkcolor=c['bg'], troughcolor=c['trough'],
                     selectbackground=c['sel_bg'], selectforeground=c['sel_fg'], insertcolor=c['fg'],
                     focuscolor=c['accent'], font=F['ui'])
        st.map('.', foreground=[('disabled', c['disabled'])])
        st.configure('TFrame', background=c['bg'])
        st.configure('TLabel', background=c['bg'], foreground=c['fg'])
        st.configure('Muted.TLabel', foreground=c['muted'], font=F['small'])
        st.configure('Title.TLabel', font=F['title'], foreground=c['h'])
        st.configure('Status.TLabel', foreground=c['muted'])
        st.configure('TLabelframe', background=c['bg'], bordercolor=c['border'], lightcolor=c['bg'],
                     darkcolor=c['bg'])
        st.configure('TLabelframe.Label', background=c['bg'], foreground=c['h'], font=F['bold'])
        st.configure('TButton', background=c['btn'], foreground=c['fg'], bordercolor=c['border'],
                     lightcolor=c['btn'], darkcolor=c['btn'], padding=(12, 5), focusthickness=1)
        st.map('TButton', background=[('disabled', c['bg']), ('pressed', c['btn_press']), ('active', c['btn_hover'])],
               foreground=[('disabled', c['disabled'])],
               lightcolor=[('active', c['btn_hover'])], darkcolor=[('active', c['btn_hover'])])
        st.configure('Accent.TButton', background=c['accent'], foreground=c['accent_fg'],
                     lightcolor=c['accent'], darkcolor=c['accent'], bordercolor=c['accent'])
        st.map('Accent.TButton', background=[('disabled', c['btn']), ('active', c['accent_hover'])],
               foreground=[('disabled', c['disabled'])],
               lightcolor=[('active', c['accent_hover'])], darkcolor=[('active', c['accent_hover'])])
        st.configure('Small.TButton', padding=(6, 2))
        st.configure('TEntry', fieldbackground=c['field'], foreground=c['field_fg'], bordercolor=c['border'],
                     lightcolor=c['field'], darkcolor=c['field'], insertcolor=c['field_fg'], padding=4)
        st.map('TEntry', bordercolor=[('focus', c['accent'])], lightcolor=[('focus', c['accent'])])
        st.configure('TCheckbutton', background=c['bg'], foreground=c['fg'], indicatorbackground=c['field'],
                     indicatorforeground=c['accent'], indicatormargin=(0, 0, 6, 0))
        st.map('TCheckbutton', background=[('active', c['bg'])],
               indicatorbackground=[('selected', c['field']), ('active', c['btn_hover'])])
        st.configure('TRadiobutton', background=c['bg'], foreground=c['fg'], indicatorbackground=c['field'],
                     indicatorforeground=c['accent'])
        st.map('TRadiobutton', background=[('active', c['bg'])])
        st.configure('TCombobox', fieldbackground=c['field'], foreground=c['field_fg'], background=c['btn'],
                     arrowcolor=c['fg'], bordercolor=c['border'], lightcolor=c['field'], darkcolor=c['field'],
                     padding=3)
        st.map('TCombobox', fieldbackground=[('readonly', c['field'])], foreground=[('readonly', c['field_fg'])],
               selectbackground=[('readonly', c['field'])], selectforeground=[('readonly', c['field_fg'])],
               background=[('active', c['btn_hover'])])
        st.configure('TNotebook', background=c['bg'], bordercolor=c['border'], tabmargins=(2, 4, 2, 0))
        st.configure('TNotebook.Tab', background=c['tab'], foreground=c['muted'], bordercolor=c['border'],
                     lightcolor=c['tab'], padding=(14, 6))
        st.map('TNotebook.Tab', background=[('selected', c['tab_sel'])], foreground=[('selected', c['fg'])],
               lightcolor=[('selected', c['tab_sel'])], expand=[('selected', (1, 1, 1, 0))])
        st.configure('TPanedwindow', background=c['sash'])
        st.configure('Sash', sashthickness=6, gripcount=0, background=c['sash'])
        st.configure('pla.Horizontal.TProgressbar', background=c['accent'], troughcolor=c['trough'],
                     bordercolor=c['border'], lightcolor=c['accent'], darkcolor=c['accent'])
        st.configure('Vertical.TScrollbar', background=c['btn'], troughcolor=c['bg'], bordercolor=c['bg'],
                     arrowcolor=c['muted'], lightcolor=c['btn'], darkcolor=c['btn'])
        st.map('Vertical.TScrollbar', background=[('active', c['btn_hover'])])
        st.configure('TSeparator', background=c['border'])
        root.option_add('*TCombobox*Listbox.background', c['field'])
        root.option_add('*TCombobox*Listbox.foreground', c['field_fg'])
        root.option_add('*TCombobox*Listbox.selectBackground', c['sel_bg'])
        root.option_add('*TCombobox*Listbox.selectForeground', c['sel_fg'])
        for t in text_widgets:
            t.configure(bg=c['text_bg'], fg=c['text_fg'], insertbackground=c['text_fg'],
                        selectbackground=c['sel_bg'], selectforeground=c['sel_fg'],
                        highlightbackground=c['border'], highlightcolor=c['accent'])
        help_txt.tag_configure('h1', foreground=c['h'])
        help_txt.tag_configure('h2', foreground=c['h'])
        help_txt.tag_configure('h3', foreground=c['fg'])
        help_txt.tag_configure('code', background=c['code_bg'])
        help_txt.tag_configure('icode', background=c['code_bg'])
        help_txt.tag_configure('rule', foreground=c['border'])
        out_txt.tag_configure('warn', foreground=c['warn'])
        out_txt.tag_configure('ok', foreground=c['ok'])
        out_txt.tag_configure('muted', foreground=c['muted'])
        for t in list_widgets:
            t.configure(bg=c['text_bg'], fg=c['fg'], selectbackground=c['sel_bg'], selectforeground=c['sel_fg'],
                        highlightbackground=c['border'])
        set_titlebar_dark(name == 'dark')

    def os_theme_watcher():     # 背景執行緒: 每 3 秒看一次系統深淺色
        while True:
            time.sleep(3)
            v = detect_os_dark()
            if v is not None and v != theme['os_dark']:
                q.put(('os_theme', v))

    # ---------- 狀態 ----------
    q: 'queue.Queue' = queue.Queue()
    state = {'cancel': None, 'files': {}}
    fmt_default = cfg.get('formats') or ['html', 'xlsx']
    V = {
        'a': tk.StringVar(), 'b': tk.StringVar(),
        'out': tk.StringVar(value=cfg.get('out') or os.path.abspath('log_analysis')),
        'label_a': tk.StringVar(value='A'), 'label_b': tk.StringVar(value='B'),
        'since': tk.StringVar(), 'until': tk.StringVar(), 'since_b': tk.StringVar(), 'until_b': tk.StringVar(),
        'include': tk.StringVar(), 'exclude': tk.StringVar(),
        'max_lines': tk.StringVar(value='0'), 'max_events': tk.StringVar(value='2000000'),
        'die': tk.StringVar(value=cfg.get('die') or 'auto'),
        'listener': tk.StringVar(value=cfg.get('listener') or 'auto'),
        'rules': tk.StringVar(value=cfg.get('rules') or ''), 'threshold': tk.StringVar(value='10'),
        'collapse': tk.BooleanVar(value=True), 'events': tk.BooleanVar(value=cfg.get('events', True)),
        'charts': tk.BooleanVar(value=True),
        'theme': tk.StringVar(), 'status': tk.StringVar(value='就緒'),
    }
    TREND_TAB, HELP_TAB = 2, 3       # 分頁順序: 單一分析、比對、趨勢、說明
    FV = {f: tk.BooleanVar(value=f in fmt_default) for f in ALL_FORMATS}
    THEME_NAMES = {'auto': '跟隨系統', 'light': '淺色', 'dark': '深色'}
    V['theme'].set(THEME_NAMES.get(theme['mode'], '跟隨系統'))
    zoom_lbl = tk.StringVar(value='100%')

    # ---------- 自動換行的「流式」容器: 寬度不夠時元件自動換到下一行 ----------
    class Flow(ttk.Frame):
        def __init__(self, master, padx=4, pady=3, **kw):
            super().__init__(master, **kw)
            self.padx, self.pady = padx, pady
            self.bind('<Configure>', lambda e: self._layout(e.width))

        def add(self, w):
            w.place(x=0, y=0)
            return w

        def _layout(self, width=None):
            width = width or self.winfo_width()
            if width <= 50:     # 還沒顯示的分頁拿不到寬度: 用視窗寬度估
                width = max(300, self.winfo_toplevel().winfo_width() - 160)
            x = y = rowh = 0
            for w in self.winfo_children():
                ww, wh = w.winfo_reqwidth(), w.winfo_reqheight()
                if x > 0 and x + ww > width:
                    x, y, rowh = 0, y + rowh + self.pady, 0
                w.place(x=x, y=y)
                x += ww + self.padx * 2
                rowh = max(rowh, wh)
            h = y + rowh
            if abs(int(self.cget('height') or 0) - h) > 1:
                self.configure(height=h)

    flows: List[Flow] = []
    wraps: List[ttk.Label] = []

    def relayout():
        try:   # 視窗太窄時，右上角的外觀/字體控制換到第二行
            narrow = header.winfo_width() < hl.winfo_reqwidth() + hr.winfo_reqwidth() + 24
            hr.grid_configure(row=1 if narrow else 0, column=0 if narrow else 2,
                              sticky='w' if narrow else 'e', pady=(4, 0) if narrow else 0)
        except Exception:
            pass
        for f in flows:
            f._layout()
        for lb in wraps:
            try:
                w = lb.master.winfo_width()
                if w <= 50:
                    w = root.winfo_width() - 60
                lb.configure(wraplength=max(260, w - 24))
            except Exception:
                pass
        fit_notebook()

    def wrap_to_master(lb):
        # 捲軸出現或分頁寬度改變時也要重新換行，只靠視窗大小事件會抓到舊的寬度
        lb.master.bind('<Configure>', lambda e: lb.configure(wraplength=max(260, e.width - 24)), add='+')

    def fit_notebook():
        # ttk.Notebook 預設跟最高的分頁一樣高；改成跟目前分頁一樣高，下面的設定區才不會被擠出去
        try:
            cur = root.nametowidget(nb.select())
            if nb.index('current') == HELP_TAB:
                nb.configure(height=0)
            else:
                cur.update_idletasks()
                nb.configure(height=cur.winfo_reqheight())
        except Exception:
            pass

    # ---------- 版面 ----------
    outer = ttk.Frame(root, padding=(10, 8, 10, 8))
    outer.pack(fill='both', expand=True)

    header = ttk.Frame(outer)
    header.pack(fill='x', pady=(0, 6))
    header.columnconfigure(1, weight=1)
    hl = ttk.Frame(header)
    hl.grid(row=0, column=0, sticky='w')
    ttk.Label(hl, text='Process Log Analyzer', style='Title.TLabel').pack(side='left')
    ttk.Label(hl, text=f'  v{__version__}', style='Muted.TLabel').pack(side='left', pady=(4, 0))
    hr = ttk.Frame(header)
    hr.grid(row=0, column=2, sticky='e')
    ttk.Label(hr, text='外觀').pack(side='left', padx=(0, 4))
    cb_theme = ttk.Combobox(hr, textvariable=V['theme'], values=list(THEME_NAMES.values()), width=9,
                            state='readonly')
    cb_theme.pack(side='left', padx=(0, 12))
    ttk.Label(hr, text='字體').pack(side='left', padx=(0, 4))
    ttk.Button(hr, text='A−', style='Small.TButton', width=3,
               command=lambda: set_zoom(zoom['v'] - 0.1)).pack(side='left')
    ttk.Label(hr, textvariable=zoom_lbl, width=5, anchor='center').pack(side='left')
    ttk.Button(hr, text='A+', style='Small.TButton', width=3,
               command=lambda: set_zoom(zoom['v'] + 0.1)).pack(side='left')

    # 執行列固定在視窗最下方，視窗再小都看得到「開始分析」
    run_area = ttk.Frame(outer)
    run_area.pack(side='bottom', fill='x', pady=(6, 0))

    paned = ttk.PanedWindow(outer, orient='vertical')
    paned.pack(fill='both', expand=True)
    top_wrap = ttk.Frame(paned)
    bottom = ttk.Frame(paned)
    paned.add(top_wrap, weight=4)
    paned.add(bottom, weight=1)

    # 上半部可捲動: 視窗太矮或字放大時不會把欄位擠扁，改出現捲軸
    canvas = tk.Canvas(top_wrap, highlightthickness=0, borderwidth=0)
    vsb = ttk.Scrollbar(top_wrap, orient='vertical', command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    canvas.pack(side='left', fill='both', expand=True)
    top = ttk.Frame(canvas)
    top_win = canvas.create_window(0, 0, window=top, anchor='nw')
    scroll = {'on': False, 'fill': False}

    def update_scroll(_e=None):
        cw, ch = canvas.winfo_width(), canvas.winfo_height()
        if cw <= 1:
            return
        canvas.itemconfigure(top_win, width=cw - 2, height=ch if scroll['fill'] else 0)
        need = (not scroll['fill']) and top.winfo_reqheight() > ch + 1
        if need != scroll['on']:
            scroll['on'] = need
            if need:
                vsb.pack(side='right', fill='y', before=canvas)
            else:
                vsb.pack_forget()
                canvas.yview_moveto(0)
        canvas.configure(scrollregion=(0, 0, cw, max(ch, top.winfo_reqheight()) if not scroll['fill'] else ch))
    canvas.bind('<Configure>', update_scroll)
    top.bind('<Configure>', lambda e: root.after_idle(update_scroll))

    def wheel(e):
        w = root.winfo_containing(e.x_root, e.y_root)
        if w is None or not scroll['on'] or isinstance(w, (tk.Text, tk.Listbox)):
            return
        p_ = str(w)
        if not p_.startswith(str(top_wrap)):
            return
        if getattr(e, 'num', None) == 4 or getattr(e, 'delta', 0) > 0:
            canvas.yview_scroll(-3, 'units')
        else:
            canvas.yview_scroll(3, 'units')
    root.bind_all('<MouseWheel>', wheel, add='+')
    root.bind_all('<Button-4>', wheel, add='+')
    root.bind_all('<Button-5>', wheel, add='+')

    nb = ttk.Notebook(top)
    nb.pack(fill='x')

    def file_row(parent, r, text, var, save_dir=False, types=(('Log', '*.log *.txt *.gz'), ('全部', '*.*'))):
        ttk.Label(parent, text=text).grid(row=r, column=0, sticky='w', padx=(0, 8), pady=4)
        ttk.Entry(parent, textvariable=var).grid(row=r, column=1, sticky='ew', pady=4)

        def pickf():
            if save_dir:
                p = filedialog.askdirectory(initialdir=var.get() or os.getcwd())
            else:
                p = filedialog.askopenfilename(filetypes=list(types))
            if p:
                var.set(p)
                if not save_dir:
                    w = size_warning(p)
                    if w:
                        log(w, 'warn')
        ttk.Button(parent, text='瀏覽…', command=pickf).grid(row=r, column=2, padx=(8, 0), pady=4)

    def range_row(parent, r, text, v1, v2, hint=True):
        ttk.Label(parent, text=text).grid(row=r, column=0, sticky='w', padx=(0, 8), pady=4)
        fl = Flow(parent)
        fl.grid(row=r, column=1, columnspan=2, sticky='ew', pady=4)
        flows.append(fl)
        fl.add(ttk.Entry(fl, textvariable=v1, width=18))
        fl.add(ttk.Label(fl, text='~'))
        fl.add(ttk.Entry(fl, textvariable=v2, width=18))
        if hint:
            fl.add(ttk.Label(fl, text='例: 08:30、2031-03-14 08:30 或 2031-03-14，可留白', style='Muted.TLabel'))

    t1 = ttk.Frame(nb, padding=10)
    t1.columnconfigure(1, weight=1)
    nb.add(t1, text='單一分析')
    file_row(t1, 0, 'Process log', V['a'])
    range_row(t1, 1, '時間範圍', V['since'], V['until'])

    t2 = ttk.Frame(nb, padding=10)
    t2.columnconfigure(1, weight=1)
    nb.add(t2, text='比對兩份 Log')
    file_row(t2, 0, 'Log A (基準)', V['a'])
    file_row(t2, 1, 'Log B (比較)', V['b'])
    ttk.Label(t2, text='名稱').grid(row=2, column=0, sticky='w', padx=(0, 8), pady=4)
    fl = Flow(t2)
    fl.grid(row=2, column=1, columnspan=2, sticky='ew', pady=4)
    flows.append(fl)
    fl.add(ttk.Label(fl, text='A'))
    fl.add(ttk.Entry(fl, textvariable=V['label_a'], width=22))
    fl.add(ttk.Label(fl, text='B'))
    fl.add(ttk.Entry(fl, textvariable=V['label_b'], width=22))
    range_row(t2, 3, 'A 時間範圍', V['since'], V['until'], hint=False)
    range_row(t2, 4, 'B 時間範圍', V['since_b'], V['until_b'], hint=False)
    tip = ttk.Label(t2, text='提示: A、B 可以選同一個檔，用不同時間範圍比較前後兩段 (例如換針前後、改 recipe 前後)。'
                             '時間範圍格式: 08:30、2031-03-14 08:30 或只寫日期 2031-03-14。', style='Muted.TLabel')
    tip.grid(row=5, column=0, columnspan=3, sticky='ew', pady=(6, 0))
    wraps.append(tip)

    # 說明分頁
    tt = ttk.Frame(nb, padding=10)
    tt.columnconfigure(0, weight=1)
    nb.add(tt, text='多份趨勢')
    lf = ttk.Frame(tt)
    lf.grid(row=0, column=0, sticky='ew')
    trend_list = tk.Listbox(lf, activestyle='none', borderwidth=0, highlightthickness=1, font=F['ui'],
                            exportselection=False, selectmode='extended', height=6)
    tsb = ttk.Scrollbar(lf, command=trend_list.yview)
    trend_list.configure(yscrollcommand=tsb.set)
    tsb.pack(side='right', fill='y')
    trend_list.pack(side='left', fill='both', expand=True)
    list_widgets.append(trend_list)

    def trend_add(paths):
        have = set(trend_list.get(0, 'end'))
        for p in paths:
            if p not in have:
                have.add(p)
                trend_list.insert('end', p)
                w = size_warning(p)
                if w:
                    log(w, 'warn')

    def trend_add_files():
        trend_add(filedialog.askopenfilenames(
            filetypes=[('Log 或 JSON 摘要', '*.log *.txt *.gz *.json'), ('全部', '*.*')]))

    def trend_add_dir():
        d = filedialog.askdirectory()
        if d:
            try:
                trend_add(expand_logs([d]))
            except OSError as e:
                messagebox.showwarning('沒有 log', str(e))

    def trend_remove():
        for i in reversed(trend_list.curselection()):
            trend_list.delete(i)
    fl = Flow(tt)
    fl.grid(row=1, column=0, sticky='ew', pady=(6, 0))
    flows.append(fl)
    fl.add(ttk.Button(fl, text='加入檔案…', command=trend_add_files))
    fl.add(ttk.Button(fl, text='加入資料夾…', command=trend_add_dir))
    fl.add(ttk.Button(fl, text='移除選取', command=trend_remove))
    fl.add(ttk.Button(fl, text='全部清除', command=lambda: trend_list.delete(0, 'end')))
    fl.add(ttk.Label(fl, text='   週期差幾 % 以上要標記'))
    fl.add(ttk.Entry(fl, textvariable=V['threshold'], width=6))
    tip = ttk.Label(tt, text='提示: 加入兩份以上的 log，程式會依 log 開始時間排列，不用照順序加。'
                             '也可以加入以前輸出的 report_summary.json，不用重新解析。', style='Muted.TLabel')
    tip.grid(row=2, column=0, sticky='ew', pady=(6, 0))
    wraps.append(tip)

    t3 = ttk.Frame(nb, padding=(0, 6, 0, 0))
    nb.add(t3, text='說明')
    hp = ttk.PanedWindow(t3, orient='horizontal')
    hp.pack(fill='both', expand=True)
    toc_fr = ttk.Frame(hp)
    txt_fr = ttk.Frame(hp)
    hp.add(toc_fr, weight=1)
    hp.add(txt_fr, weight=4)
    ttk.Label(toc_fr, text='目錄', style='Muted.TLabel').pack(anchor='w', padx=4, pady=(0, 2))
    toc = tk.Listbox(toc_fr, activestyle='none', borderwidth=0, highlightthickness=1, font=F['ui'],
                     exportselection=False, height=1)   # height=1: 不撐高分頁，切到說明頁時才展開
    toc.pack(fill='both', expand=True)
    list_widgets.append(toc)
    help_txt = tk.Text(txt_fr, wrap='char', borderwidth=0, highlightthickness=1, padx=18, pady=12,
                       font=F['body'], spacing1=2, spacing3=2, cursor='arrow', height=1, width=40)
    hsb = ttk.Scrollbar(txt_fr, command=help_txt.yview)
    help_txt.configure(yscrollcommand=hsb.set)
    hsb.pack(side='right', fill='y')
    help_txt.pack(side='left', fill='both', expand=True)
    text_widgets.append(help_txt)

    # 設定
    work = ttk.Frame(top)
    work.pack(fill='both', expand=True)
    opt_box = ttk.LabelFrame(work, text='設定', padding=(10, 6))
    opt_box.pack(fill='x', pady=(8, 0))
    opt_box.columnconfigure(1, weight=1)
    file_row(opt_box, 0, '輸出資料夾', V['out'], save_dir=True)
    for r, (lab, key) in enumerate((('只看流程', 'include'), ('排除流程', 'exclude'),
                                     ('Die 流程名稱', 'die'), ('握手 listener', 'listener')), 1):
        ttk.Label(opt_box, text=lab).grid(row=r, column=0, sticky='w', padx=(0, 8), pady=3)
        ttk.Entry(opt_box, textvariable=V[key]).grid(row=r, column=1, columnspan=2, sticky='ew', pady=3)
    hint = ttk.Label(opt_box, text='流程用逗號分隔，名稱包含即可。Die 流程與握手 listener 填 auto 會自動偵測。',
                     style='Muted.TLabel')
    hint.grid(row=5, column=1, columnspan=2, sticky='ew')
    file_row(opt_box, 6, '自訂規則檔 (選用)', V['rules'], types=(('JSON', '*.json'), ('全部', '*.*')))
    wraps.append(hint)
    fl = Flow(opt_box)
    fl.grid(row=7, column=0, columnspan=3, sticky='ew', pady=(6, 2))
    flows.append(fl)
    fl.add(ttk.Label(fl, text='最多讀取行數 (0=不限)'))
    fl.add(ttk.Entry(fl, textvariable=V['max_lines'], width=11))
    fl.add(ttk.Label(fl, text='   事件數上限'))
    fl.add(ttk.Entry(fl, textvariable=V['max_events'], width=11))
    fl = Flow(opt_box)
    fl.grid(row=8, column=0, columnspan=3, sticky='ew', pady=2)
    flows.append(fl)
    fl.add(ttk.Checkbutton(fl, text='壓縮連續重複的輪詢行 (建議)', variable=V['collapse']))
    fl.add(ttk.Checkbutton(fl, text='畫圖', variable=V['charts']))
    fl.add(ttk.Checkbutton(fl, text='輸出 events.csv', variable=V['events']))
    fl = Flow(opt_box)
    fl.grid(row=9, column=0, columnspan=3, sticky='ew', pady=(2, 2))
    flows.append(fl)
    fl.add(ttk.Label(fl, text='輸出格式:'))
    for f_ in ALL_FORMATS:
        fl.add(ttk.Checkbutton(fl, text=FORMAT_LABELS[f_], variable=FV[f_]))

    for lb in wraps:
        wrap_to_master(lb)

    bar = Flow(run_area, padx=3)
    bar.pack(fill='x', pady=(2, 4))
    flows.append(bar)
    btn_run = bar.add(ttk.Button(bar, text='開始分析', style='Accent.TButton'))
    btn_cancel = bar.add(ttk.Button(bar, text='取消', state='disabled'))
    btn_html = bar.add(ttk.Button(bar, text='開啟報告', state='disabled'))
    btn_dir = bar.add(ttk.Button(bar, text='開啟輸出資料夾', state='disabled'))
    pb = ttk.Progressbar(run_area, maximum=100, style='pla.Horizontal.TProgressbar')
    pb.pack(fill='x', pady=(2, 0))
    ttk.Label(run_area, textvariable=V['status'], style='Status.TLabel').pack(anchor='w', pady=(2, 0))

    # 下半部: 輸出訊息
    ttk.Label(bottom, text='執行紀錄', style='Muted.TLabel').pack(anchor='w', pady=(4, 2))
    of = ttk.Frame(bottom)
    of.pack(fill='both', expand=True)
    out_txt = tk.Text(of, wrap='char', height=5, borderwidth=0, highlightthickness=1, padx=8, pady=6,
                      font=F['text'])
    osb = ttk.Scrollbar(of, command=out_txt.yview)
    out_txt.configure(yscrollcommand=osb.set)
    osb.pack(side='right', fill='y')
    out_txt.pack(side='left', fill='both', expand=True)
    text_widgets.append(out_txt)

    def log(s, tag=None):
        out_txt.insert('end', s + '\n', tag or ())
        out_txt.see('end')

    # ---------- 說明頁 (Markdown 子集) ----------
    def render_help(md: str):
        help_txt.configure(state='normal')
        help_txt.delete('1.0', 'end')
        toc.delete(0, 'end')
        marks = []
        ind = lambda n: int(F['body'].measure('0') * n)   # noqa: E731
        help_txt.tag_configure('h1', font=F['h1'], spacing1=6, spacing3=10)
        help_txt.tag_configure('h2', font=F['h2'], spacing1=18, spacing3=6)
        help_txt.tag_configure('h3', font=F['h3'], spacing1=10, spacing3=4)
        help_txt.tag_configure('b', font=F['bold'])
        help_txt.tag_configure('icode', font=F['code'])
        help_txt.tag_configure('code', font=F['code'], lmargin1=ind(3), lmargin2=ind(3), spacing1=0,
                               spacing3=0)
        for lvl in (1, 2, 3):
            help_txt.tag_configure(f'li{lvl}', lmargin1=ind(2 + 3 * (lvl - 1)), lmargin2=ind(4 + 3 * (lvl - 1)))
        help_txt.tag_configure('p', lmargin1=0, lmargin2=0)

        def inline(text, base_tags):
            for part in re.split(r'(\*\*[^*]+\*\*|`[^`]+`)', text):
                if not part:
                    continue
                if part.startswith('**') and part.endswith('**'):
                    help_txt.insert('end', part[2:-2], base_tags + ('b',))
                elif part.startswith('`') and part.endswith('`'):
                    help_txt.insert('end', part[1:-1], base_tags + ('icode',))
                else:
                    help_txt.insert('end', part, base_tags)

        in_code = False
        for raw in md.splitlines():
            line = raw.rstrip()
            if line.strip().startswith('```'):
                in_code = not in_code
                continue
            if in_code:
                help_txt.insert('end', line + '\n', ('code',))
                continue
            m = re.match(r'^(#{1,3})\s+(.*)$', line)
            if m:
                lvl = len(m.group(1))
                if lvl <= 2:
                    mk = f'sec{len(marks)}'
                    help_txt.mark_set(mk, 'end-1c')
                    help_txt.mark_gravity(mk, 'left')
                    marks.append(mk)
                    toc.insert('end', ('' if lvl == 1 else '  ') + m.group(2).replace('**', ''))
                help_txt.insert('end', m.group(2).replace('**', '') + '\n', (f'h{lvl}',))
                continue
            m = re.match(r'^(\s*)[-*]\s+(.*)$', line)
            if m:
                lvl = min(3, len(m.group(1).replace('\t', '  ')) // 2 + 1)
                help_txt.insert('end', ('•', '◦', '▪')[lvl - 1] + ' ', (f'li{lvl}',))
                inline(m.group(2), (f'li{lvl}',))
                help_txt.insert('end', '\n', (f'li{lvl}',))
                continue
            m = re.match(r'^(\s*)(\d+)[.)]\s+(.*)$', line)
            if m:
                lvl = min(3, len(m.group(1)) // 2 + 1)
                help_txt.insert('end', f'{m.group(2)}. ', (f'li{lvl}',))
                inline(m.group(3), (f'li{lvl}',))
                help_txt.insert('end', '\n', (f'li{lvl}',))
                continue
            if re.match(r'^\s*(-{3,}|\*{3,})\s*$', line):
                help_txt.insert('end', '\n')
                continue
            inline(line, ('p',))
            help_txt.insert('end', '\n', ('p',))
        help_txt.configure(state='disabled')

        def jump(_e=None):
            sel = toc.curselection()
            if sel and sel[0] < len(marks):
                help_txt.see('end')
                help_txt.see(marks[sel[0]])
                help_txt.yview(marks[sel[0]])
        toc.bind('<<ListboxSelect>>', jump)

    # ---------- 分頁切換: 說明頁時隱藏設定與執行紀錄 ----------
    def on_tab(_e=None):
        is_help = nb.index(nb.select()) == HELP_TAB
        scroll['fill'] = is_help
        if is_help:
            work.pack_forget()
            run_area.pack_forget()
            nb.pack_configure(fill='both', expand=True)
            if str(bottom) in [str(p) for p in paned.panes()]:
                paned.forget(bottom)
        else:
            nb.pack_configure(fill='x', expand=False)
            if not work.winfo_manager():
                work.pack(fill='both', expand=True)
            if not run_area.winfo_manager():
                run_area.pack(side='bottom', fill='x', pady=(6, 0), before=paned)
            if str(bottom) not in [str(p) for p in paned.panes()]:
                paned.add(bottom, weight=1)
        root.after_idle(relayout)
        root.after_idle(update_scroll)
    nb.bind('<<NotebookTabChanged>>', on_tab)

    # ---------- 執行 ----------
    def read_opt(prefix=''):
        def num(k, default):
            try:
                return int(str(V[k].get()).replace(',', '').strip() or default)
            except ValueError:
                raise ValueError(f'「{ {"max_lines": "最多讀取行數", "max_events": "事件數上限"}[k] }」要填整數')
        fmts = [f_ for f_ in ALL_FORMATS if FV[f_].get()]
        if not fmts:
            raise ValueError('請至少勾選一種輸出格式')
        return Options(
            collapse=V['collapse'].get(),
            since=V['since' + prefix].get().strip() or None, until=V['until' + prefix].get().strip() or None,
            include=[x.strip() for x in V['include'].get().split(',') if x.strip()],
            exclude=[x.strip() for x in V['exclude'].get().split(',') if x.strip()],
            max_lines=num('max_lines', 0), max_events=num('max_events', 2_000_000),
            die_process=V['die'].get().strip() or 'auto', listener=V['listener'].get().strip() or 'auto',
            write_events_csv=V['events'].get(), charts=V['charts'].get(), formats=fmts,
            rules=load_rules(V['rules'].get()))

    def worker(mode, args):
        cancel = state['cancel']

        def prog(p, m):
            q.put(('progress', p, m))
        try:
            if mode == 'single':
                path, out, opt = args
                R, files = run_single(path, out, opt, prog, cancel)
                q.put(('done', files, R.summary))
            elif mode == 'trend':
                paths, out, opt, th = args
                _, _, files = run_trend(paths, out, opt, th, prog, cancel)
                q.put(('done', files, files['summary']))
            else:
                a, b, out, oa, ob, la, lb = args
                A, B, C, files = run_compare(a, b, out, oa, ob, la, lb, prog, cancel)
                q.put(('done', files, files['summary']))
        except Cancelled:
            q.put(('cancelled',))
        except Exception as e:
            q.put(('error', f'{type(e).__name__}: {e}', traceback.format_exc()))

    def poll():
        try:
            while True:
                item = q.get_nowait()
                kind = item[0]
                if kind == 'progress':
                    pb['value'] = round(item[1] * 100, 1)
                    V['status'].set(item[2])
                elif kind == 'os_theme':
                    theme['os_dark'] = item[1]
                    if theme['mode'] == 'auto':
                        apply_theme()
                elif kind == 'done':
                    files, summ = item[1], item[2]
                    state['files'] = files
                    log('─' * 30, 'muted')
                    for s in summ:
                        log('• ' + s, 'warn' if s.startswith('⚠') else None)
                    log('輸出:', 'ok')
                    for k, v in files.items():
                        if k != 'summary':
                            log(f'  {v}')
                    V['status'].set('完成')
                    pb['value'] = 100
                    finish(ok=True)
                elif kind == 'cancelled':
                    V['status'].set('已取消')
                    log('已取消', 'warn')
                    finish(ok=False)
                elif kind == 'error':
                    V['status'].set('發生錯誤')
                    log('錯誤: ' + item[1], 'warn')
                    log(item[2], 'muted')
                    messagebox.showerror('錯誤', item[1])
                    finish(ok=False)
        except queue.Empty:
            pass
        root.after(100, poll)

    def finish(ok):
        btn_run.configure(state='normal')
        btn_cancel.configure(state='disabled')
        st = 'normal' if ok else 'disabled'
        btn_html.configure(state=st)
        btn_dir.configure(state=st)

    def start():
        idx = nb.index(nb.select())
        if idx == HELP_TAB:
            nb.select(0)
            return
        compare_mode, trend_mode = idx == 1, idx == TREND_TAB
        try:
            a = V['a'].get().strip()
            if not trend_mode and (not a or not os.path.isfile(a)):
                raise ValueError('請選擇 Log' + (' A' if compare_mode else ''))
            out = V['out'].get().strip() or 'log_analysis'
            opt = read_opt('')
            if trend_mode:
                paths = list(trend_list.get(0, 'end'))
                if len(paths) < 2:
                    raise ValueError('請加入至少 2 份 log')
                try:
                    th = float(V['threshold'].get().replace('%', '').strip())
                except ValueError:
                    raise ValueError('「週期差幾 % 以上要標記」要填數字')
                if not 0 < th < float('inf'):
                    raise ValueError('「週期差幾 % 以上要標記」要大於 0')
                opt.since = opt.until = None       # 時間範圍欄位屬於另外兩個分頁，趨勢看整份
                args, mode = (paths, out, opt, th), 'trend'
                log(f'開始分析 {len(paths)} 份 log 的趨勢')
            elif compare_mode:
                b = V['b'].get().strip()
                if not b or not os.path.isfile(b):
                    raise ValueError('請選擇 Log B')
                opt_b = read_opt('_b')
                for p in (a, b):
                    w = size_warning(p)
                    if w:
                        log(w, 'warn')
                args = (a, b, out, opt, opt_b, V['label_a'].get() or 'A', V['label_b'].get() or 'B')
                mode = 'compare'
                log(f'開始比對\n  A: {a}\n  B: {b}')
            else:
                w = size_warning(a)
                if w:
                    log(w, 'warn')
                args = (a, out, opt)
                mode = 'single'
                log(f'開始分析 {a}')
        except ValueError as e:
            messagebox.showwarning('設定有誤', str(e))
            return
        persist()
        state['cancel'] = threading.Event()
        btn_run.configure(state='disabled')
        btn_cancel.configure(state='normal')
        btn_html.configure(state='disabled')
        btn_dir.configure(state='disabled')
        pb['value'] = 0
        threading.Thread(target=worker, args=(mode, args), daemon=True).start()

    def open_path(p):
        if not p:
            return
        try:
            if sys.platform.startswith('win'):
                os.startfile(p)  # type: ignore[attr-defined]
            elif p.endswith('.html'):
                webbrowser.open('file://' + os.path.abspath(p))
            else:
                import subprocess
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', p])
        except Exception as e:
            messagebox.showerror('無法開啟', str(e))

    def persist():
        save_settings({'theme': theme['mode'], 'zoom': zoom['v'], 'out': V['out'].get(),
                       'die': V['die'].get(), 'listener': V['listener'].get(), 'rules': V['rules'].get(), 'events': V['events'].get(),
                       'formats': [f_ for f_ in ALL_FORMATS if FV[f_].get()],
                       'geometry': root.geometry()})

    def on_close():
        persist()
        root.destroy()

    def on_theme_pick(_e=None):
        inv = {v: k for k, v in THEME_NAMES.items()}
        theme['mode'] = inv.get(V['theme'].get(), 'auto')
        if theme['mode'] == 'auto':
            theme['os_dark'] = detect_os_dark()
        apply_theme(force=True)
        persist()

    btn_run.configure(command=start)
    btn_cancel.configure(command=lambda: state['cancel'] and state['cancel'].set())
    btn_html.configure(command=lambda: open_path(main_report_file(state['files'])))
    btn_dir.configure(command=lambda: open_path(os.path.dirname(os.path.abspath(
        main_report_file(state['files']) or V['out'].get() + os.sep))))
    cb_theme.bind('<<ComboboxSelected>>', on_theme_pick)
    root.protocol('WM_DELETE_WINDOW', on_close)

    # 快捷鍵: Ctrl +/-/0 與 Ctrl+滾輪
    for seq in ('<Control-plus>', '<Control-equal>', '<Control-KP_Add>'):
        root.bind_all(seq, lambda e: set_zoom(zoom['v'] + 0.1))
    for seq in ('<Control-minus>', '<Control-KP_Subtract>'):
        root.bind_all(seq, lambda e: set_zoom(zoom['v'] - 0.1))
    root.bind_all('<Control-0>', lambda e: set_zoom(1.0))
    root.bind_all('<Control-MouseWheel>', lambda e: set_zoom(zoom['v'] + (0.1 if e.delta > 0 else -0.1)))
    root.bind_all('<Control-Button-4>', lambda e: set_zoom(zoom['v'] + 0.1))
    root.bind_all('<Control-Button-5>', lambda e: set_zoom(zoom['v'] - 0.1))
    root.bind('<Configure>', lambda e: root.after_idle(relayout) if e.widget is root else None)

    apply_fonts()
    apply_theme(force=True)
    render_help(HELP_MD)
    log(f'Process Log Analyzer v{__version__}', 'ok')
    log('「單一分析」分析一份 log；「比對兩份 Log」比較兩份或同一份的兩個時間段；'
        '「多份趨勢」看很多份的變化；「說明」有完整使用說明。', 'muted')
    log('Ctrl + 加號 / 減號 / 滾輪 可縮放字體，Ctrl+0 還原。', 'muted')
    threading.Thread(target=os_theme_watcher, daemon=True).start()
    root.after(100, poll)
    root.after(300, relayout)

    def init_sash():
        try:
            h = paned.winfo_height()
            if h > 200:
                paned.sashpos(0, max(150, h - max(120, int(h * 0.16))))
        except Exception:
            pass
    root.after(400, init_sash)
    root.mainloop()
    return 0


# ============================================================================
# 7. 命令列
# ============================================================================
TIME_HELP = "'HH:MM[:SS]' (日期用 log 第一行那天)、'YYYY-MM-DD' (整天) 或 'YYYY-MM-DD HH:MM[:SS]'"


def _add_common(p):
    p.add_argument('-o', '--out', default='log_analysis', help='輸出資料夾 (預設 log_analysis)')
    p.add_argument('--formats', default='html,xlsx',
                   help='輸出格式, 逗號分隔: html,pdf,xlsx,md,json,png 或 all (預設 html,xlsx)。'
                        '也接受別名 excel=xlsx、markdown=md、htm=html、images=png')
    p.add_argument('--include', default='', help='只看這些流程, 逗號分隔 (名稱包含即可, 不分大小寫)')
    p.add_argument('--exclude', default='', help='排除這些流程, 逗號分隔 (在 --include 之後套用)')
    p.add_argument('--die-process', default='auto',
                   help='Die 流程名稱 (完整名稱, 分大小寫)。預設 auto = 自動選送出 BIN 回覆最多的流程')
    p.add_argument('--listener', default='auto',
                   help='Prober/Tester 握手用的 listener subprocess 名稱。'
                        '預設 auto = 自動選最常緊接在 Send Answer 之後啟動的 subprocess')
    p.add_argument('--rules', default='', help='自訂規則檔 (JSON): 時間組成分類、警示、正常的 FAILED、門檻。'
                                               '範例見 examples/rules_example.json')
    p.add_argument('--max-lines', type=int, default=0, help='最多讀幾行原始 log, 從檔案開頭算 (0=不限)')
    p.add_argument('--max-events', type=int, default=2_000_000,
                   help='壓縮後的事件數上限, 保護記憶體 (預設 2000000; 有 psutil 會依可用記憶體自動下修)')
    p.add_argument('--no-collapse', action='store_true', help='不要壓縮連續重複的輪詢行')
    p.add_argument('--no-charts', action='store_true', help='不畫圖 (報告只有文字和表格)')
    p.add_argument('--top', type=int, default=30, help='「耗時最多的步驟」要列幾筆 (預設 30)')


def _opt_from(a, since=None, until=None):
    return Options(collapse=not a.no_collapse, since=since, until=until,
                   include=[x for x in a.include.split(',') if x.strip()],
                   exclude=[x for x in a.exclude.split(',') if x.strip()],
                   max_lines=a.max_lines, max_events=a.max_events, die_process=a.die_process,
                   listener=a.listener, write_events_csv=not getattr(a, 'no_events_csv', True),
                   charts=not a.no_charts, top=a.top, rules=load_rules(a.rules),
                   formats=parse_formats(a.formats))


def _cli_progress(p, m, _last=[0.0]):
    now = time.time()
    if now - _last[0] > 1.0 or p >= 1.0:
        _last[0] = now
        print(f'\r[{p * 100:5.1f}%] {m:<60}', end='' if p < 1 else '\n', file=sys.stderr, flush=True)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] == 'gui' or argv[0] == '--gui':
        return launch_gui()
    if argv[0] not in ('analyze', 'compare', 'trend', '-h', '--help', '--version'):
        if os.path.isfile(argv[0]):
            argv = ['analyze'] + argv     # 相容 v0.1: python process_log_analyzer.py file.log
        elif not argv[0].startswith('-'):
            print(f'錯誤: 找不到檔案「{argv[0]}」，也不是子命令 (analyze / compare / trend / gui)。'
                  f'用 -h 看用法。', file=sys.stderr)
            return 1

    ap = argparse.ArgumentParser(
        description=f'Process log 解析工具 v{__version__}。請確認輸入是正確格式的 process log。',
        epilog='不帶任何參數 (或用 gui / --gui) 會開圖形介面。'
               '舊寫法: 第一個參數是存在的檔案時等同 analyze。')
    ap.add_argument('--version', action='version', version=__version__)
    sub = ap.add_subparsers(dest='cmd')
    p1 = sub.add_parser('analyze', help='分析一份 log')
    p1.add_argument('log', help='process log 檔 (.log / .txt / .gz)')
    p1.add_argument('--since', help='開始時間: ' + TIME_HELP)
    p1.add_argument('--until', help='結束時間: ' + TIME_HELP)
    _add_common(p1)
    p1.add_argument('--no-events-csv', action='store_true', help='不輸出逐筆事件 events.csv')
    p2 = sub.add_parser('compare', help='比對兩份 log (也可以是同一份的兩段時間)')
    p2.add_argument('log_a', help='Log A (基準)')
    p2.add_argument('log_b', help='Log B (比較)，可以和 A 是同一個檔，用不同時間範圍比較')
    p2.add_argument('--label-a', default='', help='報告裡 A 的名稱 (預設用檔名)')
    p2.add_argument('--label-b', default='', help='報告裡 B 的名稱 (預設用檔名)')
    p2.add_argument('--since-a', help='A 的開始時間: ' + TIME_HELP)
    p2.add_argument('--until-a', help='A 的結束時間')
    p2.add_argument('--since-b', help='B 的開始時間')
    p2.add_argument('--until-b', help='B 的結束時間')
    _add_common(p2)
    p3 = sub.add_parser('trend', help='多份 log 依時間排成趨勢，找出哪一份變慢')
    p3.add_argument('logs', nargs='+', help='兩份以上的 log、資料夾 (讀裡面第一層的 .log/.txt/.gz)、萬用字元，'
                                            '或以前 analyze 輸出的 report_summary.json')
    p3.add_argument('--threshold', type=float, default=10.0,
                    help='Die 週期中位數和其他份差幾 %% 以上要標記 (預設 10)')
    _add_common(p3)
    sub.add_parser('gui', help='開圖形介面')
    a = ap.parse_args(argv)

    try:
        if a.cmd == 'analyze':
            w = size_warning(a.log)
            if w:
                print(w, file=sys.stderr)
            R, files = run_single(a.log, a.out, _opt_from(a, a.since, a.until), _cli_progress)
            print('\n'.join('• ' + s for s in R.summary))
            print(f'\n--- 耗時最多的步驟 (前 {a.top}) ---')
            print(R.tables['步驟耗時統計'].head(a.top).to_string(index=False))
            print('\n輸出:\n  ' + '\n  '.join(str(v) for v in files.values()))
        elif a.cmd == 'compare':
            for p in (a.log_a, a.log_b):
                w = size_warning(p)
                if w:
                    print(w, file=sys.stderr)
            A, B, C, files = run_compare(a.log_a, a.log_b, a.out,
                                         _opt_from(a, a.since_a, a.until_a), _opt_from(a, a.since_b, a.until_b),
                                         a.label_a, a.label_b, _cli_progress)
            print('\n'.join('• ' + s for s in files['summary']))
            print('\n輸出:\n  ' + '\n  '.join(str(v) for k, v in files.items() if k != 'summary'))
        elif a.cmd == 'trend':
            _, _, files = run_trend(a.logs, a.out, _opt_from(a), a.threshold, _cli_progress)
            print('\n'.join('• ' + s for s in files['summary']))
            print('\n輸出:\n  ' + '\n  '.join(str(v) for k, v in files.items() if k != 'summary'))
        else:
            ap.print_help()
            return 1
    except MemoryError as e:
        print(f'\n記憶體不足: {e}', file=sys.stderr)
        return 2
    except (ValueError, OSError) as e:       # OSError: 找不到檔案、沒有寫入權限、磁碟滿…
        print(f'\n錯誤: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
