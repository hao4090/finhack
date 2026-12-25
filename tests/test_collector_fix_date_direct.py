# -*- coding: utf-8 -*-
"""采集器 fix：修某一天时按日期直取，不再走「删表尾 + 取最新一天」的兜底。

【2026-12-25 实测事故】astock_index_daily 一夜之间少了 174,714 行、缺失交易日 34 → 53，
fund_daily 的 20261214 整日空掉。两条原因叠在一起：

  ① _fix_missing_dates 先 DELETE 目标日，再去取数；
  ② fund_daily / index_daily / cb_daily / fut_daily 不在「能按日期取数」的白名单里，
     兜底是 helper.getDataWithLastDate = 删表尾 + 取最新一天 →
       · 请求的那一天永远补不回来（astock_index_daily 的 20170103~20170310 整段 44 个交易日被吃光）；
       · 表内最后一天每 3 分钟被改写成另一种口径（10000 行 → 9457 行），基准行数跟着变。

这几个接口 tushare 原生接受 trade_date（实测 pro.index_daily(trade_date='20170308')
一次返回当天全部 8396 个指数），现在按日期直取：取到什么写什么，取不到就原样保留旧数据。

全部用假接口 + 临时 SQLite，不碰生产库、不联网。
fixture（临时项目目录 / 临时检查点目录）复用 test_collector_delete_then_write。
"""
import datetime

import pandas as pd
import pytest

import test_collector_delete_then_write as base
from test_collector_delete_then_write import project  # noqa: F401 - pytest fixture（注册到本模块）

TABLE = 'astock_index_daily'
COLS = ('ts_code TEXT, trade_date TEXT, close REAL, open REAL, high REAL, low REAL, '
        'pre_close REAL, change REAL, pct_chg REAL, vol REAL, amount REAL')
DAY = '20260101'


def _ymd(d):
    return d.strftime('%Y%m%d')


D = [_ymd(datetime.date.today() - datetime.timedelta(days=i)) for i in range(1, 4)]


def _df(day, rows=3):
    return pd.DataFrame([
        {'ts_code': '00030%d.SH' % i, 'trade_date': day, 'close': 100.0 + i, 'open': 99.0,
         'high': 101.0, 'low': 98.0, 'pre_close': 99.5, 'change': 0.5, 'pct_chg': 0.5,
         'vol': 1000.0, 'amount': 1000.0}
        for i in range(rows)])


class FakePro:
    def __init__(self, data=None):
        self.data = data or {}
        self.calls = []

    def __getattr__(self, api):
        def f(trade_date=None, **kw):
            self.calls.append((api, trade_date))
            df = self.data.get(api, {}).get(trade_date)
            return pd.DataFrame() if df is None else df
        return f


class NeverCalledCollector:
    """采集类方法：走它就等于走「删表尾 + 取最新一天」的兜底，必须不被调用。"""

    @staticmethod
    def index_daily(pro, db, **kw):
        raise AssertionError('不能走采集类方法 index_daily')


def _collector(monkeypatch, pro=None):
    from finhack.collector.tushare import tushare_collector as tc
    c = tc.TushareCollector.__new__(tc.TushareCollector)
    c.abort_reason = ''
    c._fix_fail_streak = 0
    c._fix_skipped_gap_count = 0
    c.FIX_GAP_AFTER = 3
    c.db = 'tushare'
    c.pro = pro if pro is not None else FakePro()
    monkeypatch.setattr(tc.time, 'sleep', lambda s: None)
    return c


def _create_table(p, table=TABLE):
    import sqlite3
    con = sqlite3.connect(p.sq)
    con.execute('CREATE TABLE %s(%s)' % (table, COLS))
    con.execute("INSERT INTO %s VALUES ('000300.SH','%s',3900,3900,3910,3890,3890,10,0.25,10,10)" % (table, DAY))
    con.commit()
    con.close()


def _rows(p, table=TABLE):
    import sqlite3
    con = sqlite3.connect(p.sq)
    try:
        return sorted(con.execute('SELECT ts_code, trade_date FROM %s' % table).fetchall())
    finally:
        con.close()


class TestDateCapableMethods:
    def test_the_four_methods_are_date_capable(self):
        from finhack.collector.tushare.tushare_collector import TushareCollector
        for m in ('daily', 'daily_basic', 'fx_daily', 'fund_daily', 'index_daily', 'cb_daily', 'fut_daily'):
            assert TushareCollector._method_supports_date(m) is True, m

    def test_methods_without_trade_date_stay_inconclusive(self):
        """这些接口的日期参数不是 trade_date，兜底仍然是「取最新数据」。"""
        from finhack.collector.tushare.tushare_collector import TushareCollector
        for m in ('fund_nav', 'index_weight', 'fund_share'):
            assert TushareCollector._method_supports_date(m) is False, m


class TestFixSingleDateByDate:
    def test_fetches_by_date_and_replaces_that_day(self, project, monkeypatch):
        pro = FakePro({'index_daily': {DAY: _df(DAY)}})
        c = _collector(monkeypatch, pro)
        _create_table(project)
        ok = c._fix_single_date_data(NeverCalledCollector, 'index_daily', DAY, TABLE)
        assert ok is True
        assert pro.calls == [('index_daily', DAY)], '必须按目标日期请求一次'
        rows = _rows(project)
        assert len(rows) == 3, '旧的那一行要被替换掉，不是追加出两份'
        assert all(d == DAY for _, d in rows)

    def test_empty_result_keeps_the_old_rows(self, project, monkeypatch):
        """接口按日期返回空 = 那天本来就没数据：不能把已有数据删掉。"""
        pro = FakePro({})
        c = _collector(monkeypatch, pro)
        _create_table(project)
        ok = c._fix_single_date_data(NeverCalledCollector, 'index_daily', DAY, TABLE)
        assert ok is False
        assert c._fix_last_result_empty is True, '空结果要标出来，调用方据此记成已知缺口'
        assert len(_rows(project)) == 1, '取不到就不能动这一天的数据'

    def test_request_error_is_not_treated_as_empty(self, project, monkeypatch):
        class Boom:
            def __getattr__(self, api):
                def f(**kw):
                    raise RuntimeError('token 无效')
                return f
        c = _collector(monkeypatch, Boom())
        _create_table(project)
        ok = c._fix_single_date_data(NeverCalledCollector, 'index_daily', DAY, TABLE)
        assert ok is False
        assert c._fix_last_result_empty is False, '真抛错要算数据源问题（熔断），不是空结果'
        assert len(_rows(project)) == 1


class TestNoPreDelete:
    def test_target_day_is_not_deleted_before_fetching(self, project, monkeypatch):
        """修某一天时不能先把它删掉——取不到就只剩一天空表（2026-12-25 的事故根因）。"""
        from finhack.collector.tushare import tushare_collector as tc
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        deletes = []
        monkeypatch.setattr(tc.DB, 'exec', lambda sql, *a, **k: deletes.append(sql))
        c._fix_single_date_data = lambda *a, **k: False
        c._fix_missing_dates(None, 'index_daily', D[:2], TABLE)
        assert not [s for s in deletes if 'DELETE' in str(s).upper()], \
            '目标日不能在取数之前被删掉：取不到就永远缺这一天'

    def test_failing_fetch_leaves_the_day_intact(self, project, monkeypatch):
        c = _collector(monkeypatch)
        c._token_problem = lambda: ''
        _create_table(project)
        c._fix_single_date_data = lambda *a, **k: False
        c._fix_missing_dates(None, 'index_daily', [DAY], TABLE)
        assert len(_rows(project)) == 1, '修不好的一天要原样保留'


class TestLegacyKnownGap:
    def _gap(self, monkeypatch, table, day, times=3):
        from finhack.collector.tushare.astockprice import tsAStockPrice
        for _ in range(times):
            tsAStockPrice.note_failure('fix', table, day)

    def test_legacy_gap_no_longer_blocks_a_date_capable_method(self, project, monkeypatch):
        """老缺口记的理由是「接口不支持按历史日期取数」——现在能按日期取了，就不该再挡住。"""
        c = _collector(monkeypatch)
        self._gap(monkeypatch, TABLE, DAY)
        assert c._is_fix_known_gap(TABLE, DAY, 'index_daily') is False
        assert c._is_fix_known_gap(TABLE, DAY, 'fund_daily') is False

    def test_fx_daily_gap_still_blocks(self, project, monkeypatch):
        """fx_daily 的空是「那天本来就是外汇休市日」，永远补不上 → 仍然要跳过。"""
        c = _collector(monkeypatch)
        self._gap(monkeypatch, 'fx_daily', DAY)
        assert c._is_fix_known_gap('fx_daily', DAY, 'fx_daily') is True

    def test_gap_of_a_method_without_trade_date_still_blocks(self, project, monkeypatch):
        c = _collector(monkeypatch)
        self._gap(monkeypatch, 'fund_nav', DAY)
        assert c._is_fix_known_gap('fund_nav', DAY, 'fund_nav') is True
