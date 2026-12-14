#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
產生一份完全虛構的 process log，給 README、測試與試用使用。
Generate a fully synthetic process log for the README, the tests and for trying the tool.

所有流程名稱、步驟名稱、數值與日期都是編的，不對應任何真實機台或 recipe。
Every process name, step name, value and date is made up and does not describe any real tool or recipe.

用法 / usage:
    python examples/make_sample_log.py                      # 寫出 examples/sample_process.log
    python examples/make_sample_log.py -o my.log --dies 60 --seed 7

虛構的流程 / fictional processes:
    Main            mainprocess：熱機計時、啟動各 subprocess 並每 60 秒輪詢一次
    Wafer Align     subprocess：晶圓對位 (移動、自動對焦、延遲)
    Die_Test        subprocess：逐顆 die 量測 (送 XY、光學掃描、等 Tester、送 BIN)，Die 流程
    Tester Link     subprocess：每次送出回覆後啟動，等 Tester 下一個指令 (不寫自己的 log)
    Clean Needles   subprocess：每 25 顆 die 清針一次
    Copy Results    subprocess：最後複製結果，故意設計成失敗 (示範警示)
    Monitor         背景監看，持續輪詢 (示範 FAILED 輪詢與壓縮)
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import random

SETTINGS = r'C:\Recipes\Demo'


class Log:
    def __init__(self, t0: dt.datetime):
        self.t0 = t0
        self.rows = []      # (秒, 序號, 行)

    def add(self, t: float, proc: str, sid: int, step: str, msg: str, extra: str = ''):
        ts = self.t0 + dt.timedelta(seconds=t)
        stamp = f'{ts.month}/{ts.day}/{ts.year} {ts:%H:%M:%S}.{ts.microsecond // 1000:03d}'
        line = f'{stamp}\tBackground({proc})\t{sid}\t"{step}":\t{msg}' + (f'\t{extra}' if extra else '')
        self.rows.append((round(t, 3), len(self.rows), line))

    def text(self) -> str:
        return '\r\n'.join(r[2] for r in sorted(self.rows)) + '\r\n'


def ok(step):
    return f'{step} successfull. '


def run_sub(log: Log, main: str, sid: int, sub: str, t: float) -> float:
    log.add(t, main, sid, f'Run {sub}', f'Run Background Process successfull.  Starting Process: {sub} '
                                        f'({SETTINGS}\\{sub}.prog)')
    return t + 0.01


def wait_sub(log: Log, main: str, sid: int, sub: str, t_start: float, t_end: float, result='OK'):
    """mainprocess 每 60 秒輪詢一次 subprocess 狀態，直到結束。"""
    t = t_start + 60
    while t < t_end:
        log.add(t, main, sid, f'Check Process State: {sub}',
                f'Check Background Process State FAILED. {sub} Running Not Finished ExecResult: Not OK')
        t += 60
    t = max(t_end + 0.004, t_start + 0.01)
    ok_ = 'OK' if result == 'OK' else 'Not OK'
    log.add(t, main, sid, f'Check Process State: {sub}',
            f'Check Background Process State successfull. {sub} Not Running Finished ExecResult: {ok_}')
    return t


def handshake(log: Log, proc: str, sid: int, answer: str, t: float, wait: float) -> float:
    """送出回覆，再啟動 Tester Link 等下一個指令。Tester Link 本身不寫 log。"""
    t += 0.003
    log.add(t, proc, sid, 'Ethernet Server Send Answer', f'Ethernet Server Send Answer successfull. "{answer}"')
    t = run_sub(log, proc, sid + 1, 'Tester Link', t + 0.004)
    t += wait
    log.add(t, proc, sid + 2, 'Check Process State: Tester Link',
            'Check Background Process State successfull. Tester Link Not Running Finished ExecResult: OK')
    return t


def make(dies: int = 40, seed: int = 2031, start='2031-03-14 08:00:00') -> str:
    rnd = random.Random(seed)
    log = Log(dt.datetime.fromisoformat(start))
    g = lambda mu, sd, lo=0.001: max(lo, rnd.gauss(mu, sd))   # noqa: E731

    # ---------------- Monitor: 背景輪詢 (每 2 秒一行 FAILED) ----------------
    # 最後再補，結束時間要等 Main 跑完才知道

    # ---------------- Main ----------------
    M = 'Main'
    t = 0.0
    log.add(t, M, 0, 'Start', ' No Result')
    t += 0.02
    log.add(t, M, 3, 'Set Timer Limit', 'Set Timer Limit Warmup_Timer successfull. ')
    # 熱機: 每 8 ms 檢查一次計時器 (示範大量輪詢)，共 20 秒
    end = t + 20
    while t < end:
        t += g(0.008, 0.002, 0.004)
        log.add(t, M, 5, 'Check Timer', 'Check Timer Warmup_Timer successfull. ')
    t += 0.01
    log.add(t, M, 6, 'Stop Timer', ' Successfull')

    # Wafer Align
    t = run_sub(log, M, 10, 'Wafer Align', t + 0.01)
    W = 'Wafer Align'
    tw = t + 0.02
    log.add(tw, W, 0, 'Start', ' No Result')
    for i in range(6):
        tw += g(2.2, 0.3)
        log.add(tw, W, 10 + i * 4, '(XY_TABLE) Move to Fiducial', ok('Move to Position') + f'X_TABLE= {rnd.uniform(-9e4, 9e4):.3f}; ')
        tw += g(8.5, 0.4)
        log.add(tw, W, 11 + i * 4, 'Autofocus', ok('Autofocus') + f'Final Position: {rnd.uniform(9e3, 9.6e3):.3f}; Time=8.5 sec')
        tw += g(0.25, 0.05)
        log.add(tw, W, 12 + i * 4, 'Shape Detection', ok('Shape Detection'),
                f'Result X: \t{rnd.uniform(-1e5, 1e5):.3f}\tResult Y: \t{rnd.uniform(-1e5, 1e5):.3f}\tScore: \t{rnd.uniform(.9, .99):.4f}')
        tw += 3.002
        log.add(tw, W, 13 + i * 4, 'Adv Delay: 3000ms', 'Advanced Delay successfull. Wait for 3000 ms')
    # 示範: 一次跳出訊息視窗，操作員 6 秒後才按
    tw += 6.2
    log.add(tw, W, 60, 'Show "Check Lens"', 'Configure Message FAILED. "Check Lens", Message Open Time: 6.200 Seconds.')
    tw += 0.01
    log.add(tw, W, 61, 'Save Data', 'Save Data successfull. Align_Seconds = %.3f' % (tw - t))
    log.add(tw + 0.001, W, 62, 'End', ' No Result')
    t = wait_sub(log, M, 11, W, t, tw)

    # Die_Test
    t = run_sub(log, M, 20, 'Die_Test', t + 0.01)
    D = 'Die_Test'
    td = t + 0.02
    log.add(td, D, 0, 'Start', ' No Result')
    td += 0.01
    log.add(td, D, 1, 'Set Global Boolean Value', ' Successfull')
    td += 60.0
    log.add(td, D, 2, 'Adv Delay: 60000ms', 'Advanced Delay successfull. Wait for 60000 ms')   # 第一顆前的穩定時間
    stall_die = max(2, dies // 2 + 3)        # 這顆 die 的 Z 軸移動會卡住 (示範異常慢步驟)
    touch = 0
    for k in range(1, dies + 1):
        r, c = 3 + (k - 1) // 8, 5 + ((k - 1) % 8) * 3
        td += g(0.75, 0.08)
        log.add(td, D, 10, 'Move to Next Die', ok('Move relative to Part'))
        td += 0.002
        log.add(td, D, 11, 'Save Data', f'Save Data successfull. Die_Index = {k}')
        z_move = g(1.2, 0.05) + (85.0 if k == stall_die else 0.0)
        td += z_move
        log.add(td, D, 12, '(Z_TABLE+) Contact Height', ok('Move Single Axis to Position plus Offset') + 'Z_TABLE= 6200.000; ')
        for j, ax in enumerate(('X_PROBE', 'Y_PROBE', 'X_PROBE', 'Y_PROBE')):
            td += g(11.4, 0.25)
            pk = rnd.uniform(11.8, 12.9)
            log.add(td, D, 20 + j, f'Profile Scan ({ax})', ok('Profile Scan'),
                    f'Maximum Measurement Value: \t{pk:.6f}\tFinal Measurement Value: \t{pk - rnd.uniform(0.1, 1.2):.6f}\t{ax}')
        td += 0.004
        log.add(td, D, 30, 'DAQ Get: Optical Power', f'DAQ Read Analog Input successfull. Value: {rnd.uniform(11, 13):.6f}')
        td = handshake(log, D, 31, f'XY {r} {c}', td, g(0.22, 0.05))
        td += 1.001
        log.add(td, D, 35, 'Adv Delay: 1000ms', 'Advanced Delay successfull. Wait for 1000 ms')
        td += g(31.5, 0.6)
        log.add(td, D, 36, 'Area Scan (X_PROBE, Y_PROBE)', ok('Area Scan'))
        td = handshake(log, D, 40, 'MEASURE YES', td, g(96.0, 4.0))       # Tester 量測時間
        td += 1.001
        log.add(td, D, 44, 'Adv Delay: 1000ms', 'Advanced Delay successfull. Wait for 1000 ms')
        touch += 1
        td += 0.002
        log.add(td, D, 45, 'Save Data', f'Save Data successfull. Touchdown_Count = {touch}')
        log.add(td + 0.002, D, 46, 'Save Data', f'Save Data successfull. Status = Passed')
        td += 0.004
        log.add(td, D, 47, 'Ethernet Server Send Answer', 'Ethernet Server Send Answer successfull. "BIN OK"')
        # 每 25 顆清一次針，清完等 60 秒
        if k % 25 == 0 and k < dies:
            ts_ = run_sub(log, D, 50, 'Clean Needles', td + 0.01)
            C = 'Clean Needles'
            tc = ts_ + 0.02
            log.add(tc, C, 0, 'Start', ' No Result')
            for i in range(10):
                tc += g(11.0, 0.5)
                log.add(tc, C, 5 + i, 'Move to Cleaning Pad', ok('Move to Position') + 'Z_TABLE= 5000.000; ')
            log.add(tc + 0.002, C, 30, 'End', ' No Result')
            td = wait_sub(log, D, 51, C, ts_, tc + 0.002)
            touch = 0
            td += 60.0
            log.add(td, D, 52, 'Adv Delay: 60000ms', 'Advanced Delay successfull. Wait for 60000 ms')
    td += 0.01
    log.add(td, D, 90, 'End', ' No Result')
    t = wait_sub(log, M, 21, D, t, td)

    # Copy Results (故意失敗，示範警示)
    t = run_sub(log, M, 30, 'Copy Results', t + 0.01)
    CR = 'Copy Results'
    tcr = t + 0.02
    log.add(tcr, CR, 0, 'Start', ' No Result')
    tcr += 0.4
    log.add(tcr, CR, 5, 'Run External Application',
            'Run External Application "copy results.zip Y:\\shared\\" FAILED. ')
    log.add(tcr + 0.001, CR, 9, 'End', ' No Result')
    t = wait_sub(log, M, 31, CR, t, tcr + 0.001, result='Not OK')
    t += 0.01
    log.add(t, M, 40, 'Save Data', 'Save Data successfull. Total_Seconds = %.3f' % t)
    log.add(t + 0.01, M, 99, 'End', ' No Result')
    t_end = t + 0.01

    # ---------------- Monitor ----------------
    tm = 0.5
    log.add(tm, 'Monitor', 0, 'Start', ' No Result')
    next_read = 60.0
    while tm < t_end - 1:
        tm += g(2.0, 0.05)
        if tm >= next_read:      # 每分鐘讀一次感測器，輪詢區塊因此一分鐘斷一次
            log.add(tm, 'Monitor', 6, 'DAQ Get: Chamber Temp', f'DAQ Read Analog Input successfull. Value: {rnd.uniform(24.8, 25.2):.3f}')
            next_read += 60.0
            continue
        log.add(tm, 'Monitor', 4, 'Compare Global Boolean Value', ' Failed')
    log.add(t_end - 0.5, 'Monitor', 9, 'End', ' No Result')
    return log.text()


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description='產生虛構的 process log / generate a synthetic process log')
    ap.add_argument('-o', '--out', default=os.path.join(here, 'sample_process.log'))
    ap.add_argument('--dies', type=int, default=40, help='die 數量 (預設 40)')
    ap.add_argument('--seed', type=int, default=2031, help='亂數種子 (預設 2031，結果可重現)')
    a = ap.parse_args()
    txt = make(a.dies, a.seed)
    with open(a.out, 'w', encoding='utf-8', newline='') as f:
        f.write(txt)
    print(f'wrote {a.out}  ({txt.count(chr(10)):,} lines)')


if __name__ == '__main__':
    main()
