# -*- coding: utf-8 -*-
"""驾驶舱「一键全流程」trader 步的日期格式修复。

现象（2026-12-24 端到端实测，valid_date 修好后流水线推进到 trader 步）：
    [参数] start=20210101, end=20220101
    开始回测: 20210101 -> 20220101
    回测运行失败: 无法解析日期: start_date=20210101, end_date=20220101

根因：回测引擎的日期口径是 'YYYY-MM-DD'（backtest_trader 的默认值就是 '2024-01-01'，
backtest_engine._generate_calendar_sync 的 date_formats 只有 '%Y-%m-%d %H:%M:%S' 和 '%Y-%m-%d'），
而驾驶舱「一键全流程」把 'YYYYMMDD' 原样透传过去 → 交易日历生成直接抛错，回测跑不起来。

修法：finhack/api/functional.py 的 backtest() 里把 8 位紧凑日期归一成带横线的格式
（只动「正好 8 位纯数字」，其余原样透传 → 默认行为不变）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'finhack', 'widgets', 'dashboard', 'dashboard.html')


class TestNormalizeBtDate:
    def test_compact_date_gets_dashes(self):
        from finhack.api.functional import _normalize_bt_date
        assert _normalize_bt_date('20210101') == '2021-01-01'
        assert _normalize_bt_date('20220101') == '2022-01-01'

    def test_dashed_date_untouched(self):
        from finhack.api.functional import _normalize_bt_date
        assert _normalize_bt_date('2025-01-02') == '2025-01-02'
        assert _normalize_bt_date('2025-01-02 15:00:00') == '2025-01-02 15:00:00'

    def test_empty_and_odd_values_untouched(self):
        from finhack.api.functional import _normalize_bt_date
        assert _normalize_bt_date('') == ''
        assert _normalize_bt_date(None) == ''
        assert _normalize_bt_date('202101') == '202101'
        assert _normalize_bt_date('2021-01-01') == '2021-01-01'


class TestBacktestPassesNormalizedDates:
    def test_argv_uses_dashed_dates(self, monkeypatch):
        from finhack.api import functional
        seen = {}

        def fake_main():
            seen['argv'] = list(sys.argv)

        monkeypatch.setitem(sys.modules, 'finhack.core.command.finhack',
                            type('m', (), {'main': staticmethod(fake_main)}))
        functional.backtest('ma_cross', market='cn_stock', freq='1d',
                            start_date='20210101', end_date='20220101')
        argv = seen['argv']
        assert 'start_time=2021-01-01' in argv, \
            '回测引擎只认 YYYY-MM-DD：紧凑日期必须先归一，否则交易日历生成直接抛「无法解析日期」'
        assert 'end_time=2022-01-01' in argv


class TestDashboardPipelineUsesCompactDates:
    def test_pipeline_body_still_compact(self):
        import re
        src = open(HTML, encoding='utf-8').read()
        i = src.index('function runPipeline(){')
        chunk = src[i:i + 2500]
        dates = dict(re.findall(r"(?:const\s+)?\b(\w+)='([0-9]{8})'", chunk))
        assert dates.get('start') == '20210101' and dates.get('end') == '20220101', \
            '因子/分析/训练三步要的是 YYYYMMDD（与 trade_date 同口径），别在前面改成横线'
        assert dates.get('valid') == '20211001'
        body = chunk[chunk.index('const body='):]
        body = body[:body.index('\n')]
        assert 'start_date:start' in body and 'end_date:end' in body, \
            '请求体把紧凑日期交给服务端，由 backtest() 归一成引擎口径'
