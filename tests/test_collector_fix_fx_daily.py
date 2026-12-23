# -*- coding: utf-8 -*-
"""采集器 fix：fx_daily（外汇）不能把整轮修复熔断掉，熔断要点名表名 + 方法。

【2026-12-23 实测】守护每轮跑约 1.7 小时后以退出码 3 中止：
「连续 10 个日期修复失败（数据源 / 网络持续异常）」。真凶不是数据源挂了，而是 fx_daily：

① fx_daily 的日历是「按工作日」生成的（外汇没有官方日历），里面混进了元旦 / 春节 /
   圣诞这些外汇休市日。tushare 按这些日期查 fx_daily 必然返回空 →
   「日期 20191225 的外汇数据为空」…连续 10 个失败就熔断，把整轮修复掐断。
   空结果 = 那天本来就没数据 = 已知缺口，不该计入熔断。

② fx_daily 的逐日 ts_code 数本来就大幅跳动（实测 2 / 10 / 35 / 101 / 181 / 272 / 470），
   「记录数变化超过 10%」全是误报（2026-12-23 一轮就报了 786 条）。
   而且质量修复是「先删再取」：单日期接口只回 122 条、批量接口回 272 条，
   修一次就把当天删成更少（20261221 的 101 个代码是 20261217 那 272 个的子集）。

③ 熔断计数是跨表累加的，原消息只有「连续 10 个日期修复失败」，
   不知道是哪张表出的问题 —— 现在点名「表 / 方法」。

全部用假接口 + 临时 SQLite，不碰生产库、不联网。
fixture（临时项目目录 / 临时检查点目录）复用 test_collector_delete_then_write。
"""
import datetime

import pytest

import test_collector_delete_then_write as base
from test_collector_delete_then_write import project  # noqa: F401 - pytest fixture（注册到本模块）

FX_TABLE = 'fx_daily'
FX_METHOD = 'fx_daily'


def _ymd(d):
    return d.strftime('%Y%m%d')


D = [_ymd(datetime.date.today() - datetime.timedelta(days=i)) for i in range(1, 15)]


def _collector(monkeypatch, gap_after=3):
    """一个不跑 __init__ 的采集器实例（__init__ 会去读真实配置 / 连库）。"""
    from finhack.collector.tushare import tushare_collector as tc
    c = tc.TushareCollector.__new__(tc.TushareCollector)
    c.abort_reason = ''
    c._fix_fail_streak = 0
    c._fix_skipped_gap_count = 0
    c._fix_last_result_empty = False
    c._fix_fail_contexts = []
    c.FIX_GAP_AFTER = gap_after
    c.db = 'tushare'
    # 不碰真库：DELETE 与「校验有没有数据」都用假的
    monkeypatch.setattr(tc.DB, 'exec', lambda *a, **k: None)
    monkeypatch.setattr(tc.DB, 'select_to_list', lambda *a, **k: [{'count': 0}])
    monkeypatch.setattr(tc.time, 'sleep', lambda s: None)
    return c


def _gap_count(table, day):
    from finhack.collector.tushare.astockprice import tsAStockPrice
    return int(tsAStockPrice._load_failed_dates().get(f'fix_{table}', {}).get(day, 0))


class TestEmptyResultIsNotFuseTrigger:
    """fx_daily 按休市日查 → 返回空 → 记成已知缺口，不计入熔断。"""

    def test_empty_is_permanent_only_for_fx(self):
        from finhack.collector.tushare.tushare_collector import TushareCollector
        assert TushareCollector._method_empty_is_permanent(FX_METHOD) is True
        # A 股日线接口返回空 = 真异常，不能当成「那天本来就没数据」
        for m in ('daily', 'daily_basic', 'index_daily'):
            assert TushareCollector._method_empty_is_permanent(m) is False

    def test_twelve_empty_fx_dates_do_not_abort(self, project, monkeypatch):
        """连续 12 个外汇休市日返回空：整轮修复照常跑完。"""
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        c._fix_single_date_data = lambda *a, **k: (setattr(c, '_fix_last_result_empty', True), False)[1]
        fixed, failed = c._fix_missing_dates(None, FX_METHOD, D, FX_TABLE)
        assert c.abort_reason == ''
        assert fixed == []
        assert failed == D
        assert c._fix_fail_streak == 0          # 不计入熔断
        for d in D:
            assert _gap_count(FX_TABLE, d) == 1  # 记成已知缺口

    def test_empty_fx_date_is_skipped_after_the_gap_threshold(self, project, monkeypatch):
        """同一个日期连续空 3 次 → 之后的 fix 连请求都不发。"""
        from finhack.collector.tushare.astockprice import tsAStockPrice
        for _ in range(3):
            tsAStockPrice.note_failure('fix', FX_TABLE, D[0])
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        calls = []
        c._fix_single_date_data = lambda *a, **k: calls.append(a[2]) or False
        fixed, failed = c._fix_missing_dates(None, FX_METHOD, D[:2], FX_TABLE)
        assert D[0] not in calls
        assert D[1] in calls
        assert c._fix_skipped_gap_count == 1
        assert c.abort_reason == ''


class TestRealFxErrorStillFuses:
    """fx_daily 真的抛错（网络 / token / 额度）：照样要熔断。"""

    def test_twelve_real_errors_abort(self, project, monkeypatch):
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        c._fix_single_date_data = lambda *a, **k: (setattr(c, '_fix_last_result_empty', False), False)[1]
        c._fix_missing_dates(None, FX_METHOD, D, FX_TABLE)
        assert c.abort_reason and '连续 10 个日期修复失败' in c.abort_reason


class TestFuseMessageNamesTableAndMethod:
    """熔断要点名是哪张表 / 哪个方法出的问题。"""

    def test_abort_reason_names_table_and_method(self, project, monkeypatch):
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        c._fix_single_date_data = lambda *a, **k: (setattr(c, '_fix_last_result_empty', False), False)[1]
        c._fix_missing_dates(None, FX_METHOD, D, FX_TABLE)
        assert FX_TABLE in c.abort_reason
        assert FX_METHOD in c.abort_reason

    def test_context_is_cleared_after_a_success(self, project, monkeypatch):
        """修好一个日期 → 连续失败计数归零，本轮攒的表 / 方法清单也清空。"""
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        c._fix_single_date_data = lambda *a, **k: (setattr(c, '_fix_last_result_empty', False), True)[1]
        # 修好了还要能查到数据才算成功（select_to_list 的 count > 0）
        from finhack.collector.tushare import tushare_collector as tc
        monkeypatch.setattr(tc.DB, 'select_to_list', lambda *a, **k: [{'count': 10}])
        c._fix_missing_dates(None, FX_METHOD, D[:1], FX_TABLE)
        assert c._fix_fail_streak == 0
        assert c._fix_fail_contexts == []

    def test_context_lists_every_table_involved(self, project, monkeypatch):
        """连续失败跨表时，两张表都要点名（计数是跨表累加的）。"""
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        c._fix_single_date_data = lambda *a, **k: (setattr(c, '_fix_last_result_empty', False), False)[1]
        c._fix_missing_dates(None, FX_METHOD, D[:5], FX_TABLE)
        c._fix_missing_dates(None, 'daily', D[5:9], 'astock_price_daily')
        c._fix_missing_dates(None, FX_METHOD, D[9:], FX_TABLE)
        text = c._fix_fail_context_text()
        assert FX_TABLE in text
        assert 'astock_price_daily' in text


class TestFxQualityCheckIsSkipped:
    """fx_daily 的「记录数突变」质量检查按配置跳过（全是误报 + 修一次瘦一次）。"""

    def test_fx_market_config_skips_quality_check(self):
        from finhack.collector.tushare import tushare_collector as tc
        import inspect
        src = inspect.getsource(tc.TushareCollector.fix)
        assert "'skip_quality_check': True" in src
        # 只有 fx_daily 这一项开了这个开关
        assert src.count("'skip_quality_check'") == 1

    def test_quality_check_is_not_run_for_a_skipped_market(self, project, monkeypatch):
        """配了 skip_quality_check 的市场：既不检查也不重修（不碰质量检查的数据库查询）。"""
        c = _collector(monkeypatch)
        called = []
        monkeypatch.setattr(c, '_check_data_quality',
                            lambda *a, **k: called.append('check') or [])
        monkeypatch.setattr(c, '_fix_quality_warnings',
                            lambda *a, **k: called.append('repair') or ([], []))
        monkeypatch.setattr(c, '_check_missing_data', lambda *a, **k: [])
        config = {'calendar': None, 'collector_class': None,
                  'skip_quality_check': True,
                  'table_method_mappings': {FX_TABLE: FX_METHOD}}
        # 表存在（否则在质量检查之前就 continue 了，测不到跳过逻辑）
        from finhack.collector.tushare import tushare_collector as tc
        adapter = tc.DB.get_adapter(c.db)
        monkeypatch.setattr(adapter, 'table_exists', lambda *a, **k: True)
        c._fix_market_data(FX_METHOD, config, datetime.date(2020, 1, 1), datetime.date(2020, 1, 31))
        assert called == []
        assert c._fix_fail_streak == 0
