# -*- coding: utf-8 -*-
"""
Process Log Analyzer 的自動化測試，全部使用 examples/make_sample_log.py 產生的虛構 log。
Automated tests. All inputs are synthetic logs from examples/make_sample_log.py.

執行 / run:
    python -m unittest discover -s tests -v
"""
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'examples'))

import process_log_analyzer as pla  # noqa: E402
import make_sample_log as gen       # noqa: E402

DIES = 40


def stretch(text: str, factor: float) -> str:
    """把整份 log 的時間軸拉長 factor 倍 (用來驗證比對報告)。"""
    import datetime as dt
    out, t0 = [], None
    for line in text.splitlines():
        ts, rest = line.split('\t', 1)
        d, t = ts.split(' ')
        m, dd, y = map(int, d.split('/'))
        h, mi, s = t.split(':')
        x = dt.datetime(y, m, dd) + dt.timedelta(hours=int(h), minutes=int(mi), seconds=float(s))
        t0 = t0 or x
        x = t0 + (x - t0) * factor
        out.append(f'{x.month}/{x.day}/{x.year} {x:%H:%M:%S}.{x.microsecond // 1000:03d}\t{rest}')
    return '\r\n'.join(out) + '\r\n'


def to_dmy(text: str) -> str:
    out = []
    for line in text.splitlines():
        d, rest = line.split(' ', 1)
        m, dd, y = d.split('/')
        out.append(f'{dd}/{m}/{y} {rest}')
    return '\r\n'.join(out) + '\r\n'


class AnalyzerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='pla_test_')
        cls.text = gen.make(dies=DIES, seed=2031)
        cls.log = os.path.join(cls.tmp, 'sample.log')
        with open(cls.log, 'w', encoding='utf-8', newline='') as f:
            f.write(cls.text)
        cls.R = pla.analyze(cls.log, pla.Options())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _write(self, name, text):
        p = os.path.join(self.tmp, name)
        with open(p, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        return p

    # ---- 解析與耗時 ----
    def test_known_delay_duration(self):
        """步驟耗時 = 同流程相鄰兩行相減: 1000 ms 延遲應該算出約 1.00 秒。"""
        st = self.R.tables['步驟耗時統計']
        row = st[(st['process'] == 'Die_Test') & (st['step'] == 'Adv Delay: 1000ms')].iloc[0]
        self.assertAlmostEqual(row['median_s'], 1.0, delta=0.01)
        self.assertEqual(int(row['count']), 2 * DIES)

    def test_polling_collapse(self):
        """連續重複的輪詢行要壓成少數幾筆事件，executions 保留原始行數。"""
        st = self.R.tables['步驟耗時統計']
        row = st[(st['process'] == 'Main') & (st['step'] == 'Check Timer')].iloc[0]
        self.assertLessEqual(int(row['count']), 2)
        self.assertGreater(int(row['executions']), 1000)
        self.assertLess(self.R.info.events, self.R.info.raw_lines / 3)

    def test_no_collapse_keeps_lines(self):
        R = pla.analyze(self.log, pla.Options(collapse=False))
        self.assertEqual(R.info.events, R.info.kept_lines)

    # ---- 自動偵測 ----
    def test_auto_detect_die_process_and_listener(self):
        self.assertEqual(self.R.die_process, 'Die_Test')
        self.assertEqual(self.R.listener, 'Tester Link')

    def test_explicit_names_override_auto(self):
        R = pla.analyze(self.log, pla.Options(die_process='No_Such_Process', listener='Tester Link'))
        self.assertTrue(R.tables['Die週期'].empty)
        self.assertEqual(R.listener, 'Tester Link')

    # ---- Die 週期 ----
    def test_die_cycles(self):
        cyc = self.R.tables['Die週期']
        self.assertEqual(len(cyc), DIES)
        cats = [c for c in cyc.columns if c not in pla.DIE_META]
        full = cyc[~cyc['first_in_run']]
        # 週期從上一顆 BIN 起算，所以各類別秒數加總要等於週期
        diff = (full[cats].fillna(0).sum(axis=1) - full['cycle_s']).abs().max()
        self.assertLess(diff, 0.05)
        med = pla._steady(cyc)['cycle_s'].median()
        self.assertTrue(150 < med < 200, med)

    def test_handshake_attribution(self):
        hs = self.R.tables['Prober握手統計'].set_index('answer_key')
        self.assertIn('MEASURE YES', hs.index)
        self.assertTrue(85 < hs.loc['MEASURE YES', 'median_s'] < 110)
        self.assertEqual(int(hs.loc['MEASURE YES', 'count']), DIES)

    def test_subprocess_waits(self):
        cs = self.R.tables['subprocess等待']
        pairs = set(zip(cs['mainprocess'], cs['subprocess']))
        self.assertIn(('Main', 'Die_Test'), pairs)
        self.assertIn(('Main', 'Wafer Align'), pairs)
        self.assertIn(('Die_Test', 'Clean Needles'), pairs)

    # ---- 異常、警示、FAILED ----
    def test_outlier_detects_stalled_move(self):
        o = self.R.tables['異常慢步驟']
        hit = o[o['step'] == '(Z_TABLE+) Contact Height']
        self.assertEqual(len(hit), 1)
        self.assertGreater(hit.iloc[0]['dt'], 80)

    def test_alerts(self):
        names = set(self.R.tables['警示']['alert'])
        self.assertIn('subprocess 結束但 ExecResult 不是 OK', names)
        self.assertIn('外部程式 (例如壓縮/複製資料)', names)
        self.assertIn('跳出訊息視窗', names)

    def test_failed_mostly_polling(self):
        f = self.R.tables['FAILED分類']
        real = int(f.loc[f['type'] == '需檢查', 'count'].sum())
        total = int(f['count'].sum())
        self.assertGreater(total, 1000)
        self.assertLessEqual(real, 5)

    # ---- 輸入格式 ----
    def test_dmy_dates(self):
        p = self._write('dmy.log', to_dmy(self.text))
        R = pla.analyze(p, pla.Options())
        self.assertTrue(R.info.date_order.startswith('日'))
        self.assertEqual(len(R.tables['Die週期']), DIES)

    def test_gzip_input(self):
        p = os.path.join(self.tmp, 'sample.log.gz')
        with gzip.open(p, 'wt', encoding='utf-8', newline='') as f:
            f.write(self.text)
        R = pla.analyze(p, pla.Options())
        self.assertEqual(R.info.events, self.R.info.events)

    def test_bad_lines_are_skipped(self):
        p = self._write('bad.log', 'garbage line\r\n' + self.text + 'another\tbad\r\n')
        R = pla.analyze(p, pla.Options())
        self.assertEqual(R.info.bad_lines, 2)
        self.assertEqual(R.info.events, self.R.info.events)

    def test_time_window(self):
        R = pla.analyze(self.log, pla.Options(since='08:30', until='09:00'))
        self.assertGreaterEqual(R.df['ts_first'].min(), pla.pd.Timestamp('2031-03-14 08:30:00'))
        self.assertLessEqual(R.df['ts'].max(), pla.pd.Timestamp('2031-03-14 09:00:00'))

    def test_session_split(self):
        """兩份 log 接在一起、中間隔一天: 要切成兩個 session，die 不能跨越空檔。"""
        later = stretch(self.text, 1.0).replace('3/14/2031', '3/15/2031')
        p = self._write('two_sessions.log', self.text + later)
        R = pla.analyze(p, pla.Options())
        self.assertEqual(R.df['session'].nunique(), 2)
        cyc = R.tables['Die週期']
        self.assertEqual(len(cyc), 2 * DIES)
        self.assertLess(cyc['cycle_s'].max(), 600)

    # ---- 比對 ----
    def test_compare_stretched_log(self):
        """B 的時間軸拉長 10%，Die 週期中位數應該剛好多 10%。"""
        p = self._write('slow.log', stretch(self.text, 1.1))
        out = os.path.join(self.tmp, 'cmp')
        A, B, C, files = pla.run_compare(self.log, p, out, pla.Options(formats=['json']))
        a, b = A.metrics['Die 週期 中位數_s'], B.metrics['Die 週期 中位數_s']
        self.assertAlmostEqual(b / a, 1.1, delta=0.005)
        sm = C['步驟比對']
        for col in ('status', 'type', 'basis', 'delta_s', 'median_ratio'):
            self.assertIn(col, sm.columns)
        with open(files['json'], encoding='utf-8') as f:
            self.assertEqual(json.load(f)['type'], 'compare')

    # ---- 輸出 ----
    def test_all_output_formats(self):
        out = os.path.join(self.tmp, 'all')
        R, files = pla.run_single(self.log, out, pla.Options(formats=list(pla.ALL_FORMATS)))
        for k in ('html', 'pdf', 'xlsx', 'md', 'json', 'png', 'events'):
            self.assertIn(k, files)
            self.assertTrue(os.path.exists(files[k]), files[k])
        with open(files['json'], encoding='utf-8') as f:
            d = json.load(f)
        self.assertEqual(d['resolved']['die_process'], 'Die_Test')
        self.assertIn('subprocess_waits', d)

    def test_cli(self):
        out = os.path.join(self.tmp, 'cli')
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = pla.main(['analyze', self.log, '-o', out, '--formats', 'json', '--no-events-csv', '--no-charts'])
            rc_bad = pla.main(['no_such_file.log'])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(out, 'report_summary.json')))
        self.assertEqual(rc_bad, 1)


if __name__ == '__main__':
    unittest.main()
