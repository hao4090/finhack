# -*- coding: utf-8 -*-
"""采集器 fix：修不好的日期要能跳过，不能把整轮修复中断掉。

【2026-12-22 实测】守护拉起的采集器每轮跑约 24 分钟就以退出码 3 中止：
「连续 10 个日期修复失败（数据源 / 网络持续异常）」。实际原因不是数据源挂了——
tushare 的部分接口**不支持按历史日期取数**（现在的例子是 fund_nav / index_weight 这类
日期参数不是 trade_date 的接口），_fix_single_date_data 的兜底是「取最新数据」，
请求 20181023 拿回来的是当天数据，那个日期永远补不上。这样的日期一多，
熔断计数就攒到 10，整轮修复中断，后面的市场 / 表再也轮不到（实测一轮只跑到 cn_cb）。

现在：接口本身不支持按历史日期取数时，这次失败算「已知缺口」
（记进 CHECKPOINT_DIR/collector_failed_dates.json，键 fix_{表名}），
连续 3 次之后以后的 fix 直接跳过它——不再请求，也不计入熔断；
熔断只留给「本来能取到、现在取不到了」的情况（网络 / 限流 / 数据源抖动）。

【2026-12-25 修正一个错误前提】原来这里写的是「index_daily / cb_daily / fund_daily
不支持按历史日期取数」——那是不对的：tushare 这几个接口本来就接受 trade_date
（实测 pro.index_daily(trade_date='20170308') 一次返回当天全部 8396 个指数）。
正因为误判，它们走了「删表尾 + 取最新一天」的兜底，一夜之间 astock_index_daily
少了 174,714 行、20170103~20170310 整段 44 个交易日被吃光。
现在这几个接口按日期直取（见 test_collector_fix_date_direct.py），
「不支持按日期取数」的例子换成 fund_nav / index_weight 这类接口。

全部用假接口 + 临时 SQLite，不碰生产库、不联网。
fixture（临时项目目录 / 临时检查点目录）复用 test_collector_delete_then_write。
"""
import datetime

import pytest

import test_collector_delete_then_write as base
from test_collector_delete_then_write import project  # noqa: F401 - pytest fixture（注册到本模块）

TABLE = 'astock_index_daily'
NAV_TABLE = 'fund_nav'
NO_DATE_METHOD = 'fund_nav'      # 日期参数不是 trade_date：兜底是「取最新数据」


def _ymd(d):
    return d.strftime('%Y%m%d')


D = [ _ymd(datetime.date.today() - datetime.timedelta(days=i)) for i in range(1, 15) ]


def _collector(monkeypatch, gap_after=3):
    """一个不跑 __init__ 的采集器实例（__init__ 会去读真实配置 / 连库）。"""
    from finhack.collector.tushare import tushare_collector as tc
    c = tc.TushareCollector.__new__(tc.TushareCollector)
    c.abort_reason = ''
    c._fix_fail_streak = 0
    c._fix_skipped_gap_count = 0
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


class TestMethodCapability:
    def test_date_capable_methods(self):
        from finhack.collector.tushare.tushare_collector import TushareCollector
        for m in ('daily', 'daily_basic', 'fx_daily',
                  'fund_daily', 'index_daily', 'cb_daily', 'fut_daily'):
            assert TushareCollector._method_supports_date(m) is True

    def test_methods_without_trade_date_cannot_fetch_a_single_date(self):
        """这些接口的日期参数不是 trade_date，兜底是「取最新数据」，拿不到请求的那一天是必然的。"""
        from finhack.collector.tushare.tushare_collector import TushareCollector
        for m in ('fund_nav', 'index_weight', 'fund_share'):
            assert TushareCollector._method_supports_date(m) is False


class TestPermanentFailureDoesNotTripBreaker:
    def test_ten_consecutive_permanent_failures_do_not_abort(self, project, monkeypatch):
        """接口不支持按历史日期取数时：连续 12 天失败也不中止整轮修复。"""
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        calls = []
        c._fix_single_date_data = lambda *a, **k: calls.append(a[2]) or False
        fixed, failed = c._fix_missing_dates(None, NO_DATE_METHOD, D, NAV_TABLE)
        assert c.abort_reason == ''
        assert failed == D                      # 仍然算没修好，汇总里看得见
        assert fixed == []
        assert set(calls) == set(D)              # 每个日期都真的试过（每个试 3 次）
        assert len(calls) == 3 * len(D)
        assert c._fix_fail_streak == 0          # 不计入熔断
        assert _gap_count(NAV_TABLE, D[0]) == 1  # 记成已知缺口

    def test_gap_is_recorded_per_date(self, project, monkeypatch):
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        c._fix_single_date_data = lambda *a, **k: False
        c._fix_missing_dates(None, NO_DATE_METHOD, D[:3], NAV_TABLE)
        for d in D[:3]:
            assert _gap_count(NAV_TABLE, d) == 1


class TestTransientFailureStillTripsBreaker:
    def test_ten_consecutive_failures_on_a_date_capable_method_abort(self, project, monkeypatch):
        """daily 这类接口本来能按日期取：连续失败就是网络/限流，仍然要熔断。"""
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        c._fix_single_date_data = lambda *a, **k: False
        c._fix_missing_dates(None, 'daily', D, TABLE)
        assert c.abort_reason and '连续 10 个日期修复失败' in c.abort_reason
        assert _gap_count(TABLE, D[0]) == 0     # 不是「这个日期取不到」，不记已知缺口


class TestKnownGapIsSkipped:
    def test_known_gap_date_is_not_requested_again(self, project, monkeypatch):
        """连续失败到门槛之后：下一次直接跳过，连请求都不发。"""
        from finhack.collector.tushare.astockprice import tsAStockPrice
        for _ in range(3):
            tsAStockPrice.note_failure('fix', NAV_TABLE, D[0])
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        calls = []
        c._fix_single_date_data = lambda *a, **k: calls.append(a[2]) or False
        fixed, failed = c._fix_missing_dates(None, NO_DATE_METHOD, D[:2], NAV_TABLE)
        assert D[0] not in calls                 # 已确认取不到的那天：连请求都不发
        assert D[1] in calls
        assert failed == [D[0], D[1]]
        assert c._fix_skipped_gap_count == 1
        assert c.abort_reason == ''

    def test_success_clears_the_gap(self, project, monkeypatch):
        """补上了就把「已知缺口」清掉，下次它又是正常候选。"""
        from finhack.collector.tushare.astockprice import tsAStockPrice
        tsAStockPrice.note_failure('fix', TABLE, D[0])
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        monkeypatch.setattr(c, '_fix_single_date_data', lambda *a, **k: True)
        from finhack.collector.tushare import tushare_collector as tc
        monkeypatch.setattr(tc.DB, 'select_to_list', lambda *a, **k: [{'count': 10}])
        fixed, failed = c._fix_missing_dates(None, 'daily', [D[0]], TABLE)
        assert fixed == [D[0]] and failed == []
        assert _gap_count(TABLE, D[0]) == 0


class TestTokenProblemIsNotRememberedAsGap:
    def test_token_failure_aborts_and_does_not_record_gap(self, project, monkeypatch):
        """token 失效导致的失败不能记成「这个日期取不到」——换个 token 可能就修好了。"""
        c = _collector(monkeypatch)
        c._token_problem = lambda: 'data/config/ts.conf 里 token 无效'
        c._fix_single_date_data = lambda *a, **k: False
        c._fix_missing_dates(None, NO_DATE_METHOD, D[:2], NAV_TABLE)
        assert c.abort_reason == 'data/config/ts.conf 里 token 无效'
        assert _gap_count(NAV_TABLE, D[0]) == 0
