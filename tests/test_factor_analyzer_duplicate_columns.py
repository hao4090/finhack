# -*- coding: utf-8 -*-
"""因子分析在「被分析的因子就是 close/open 本身」时的崩溃修复。

现象（2026-12-24 批量分析 cn_stock 因子库实测）：
    驾驶舱「因子管理」列出的因子里有 close / open / high / low / returns 这类价格派生因子，
    批量分析到 close 时直接报：
        TypeError: cannot convert the series to <class 'int'>
      （factorAnalyzer.analys 第 207 行 int(df[factor_name].notna().sum())）
    同样的问题也会打到「一块里同时含 close 和别的因子」的批量加载方式上：
        ValueError: cannot join with no overlapping index names

根因：analys 固定加载 ['close','open',factor_name]；当 factor_name 就是 close / open 时，
列名重复 → df[factor_name] 取到的是多列 DataFrame → .notna().sum() 返回 Series → int() 抛错。
（批量分析时一块里含 close + 名为 close 的因子，同理。）

修法（两处，外科手术式，不改其它因子的默认行为）：
  1) 加载时 matrix_list 去重（dict.fromkeys）；
  2) 外部传入的 df 若有重复列，保留第一列（同一份价格数据，取哪列都一样）。
附带：常量因子（均值=最大值）原来静默 return False，驾驶舱里表现为「未分析」却没有任何
原因说明 → 现在打一条 warning 说清「是常量因子，IC 无意义」。
"""
import os

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _fake_df(codes=('000001.SZ', '000002.SZ'), days=10):
    """造一份 time×code 的因子表：close / open / 因子列。"""
    idx = []
    for c in codes:
        for d in range(days):
            idx.append((pd.Timestamp('2021-01-04') + pd.Timedelta(days=d), c))
    n = len(idx)
    return pd.DataFrame({
        'close': [10.0 + i * 0.1 for i in range(n)],
        'open': [9.8 + i * 0.1 for i in range(n)],
        'fac': [1.0 + (i % 7) for i in range(n)],
    }, index=pd.MultiIndex.from_tuples(idx, names=['time', 'code']))


def _patch_db(monkeypatch, fa_mod):
    monkeypatch.setattr(fa_mod, '_db_exec', lambda sql, conn='finhack': True)
    monkeypatch.setattr(fa_mod, '_db_select', lambda sql, conn='finhack': pd.DataFrame())


class TestDuplicateColumns:
    def test_duplicate_column_df_does_not_raise(self, monkeypatch):
        import finhack.factor.default.factorAnalyzer as fa_mod
        from finhack.factor.default.factorAnalyzer import factorAnalyzer as FA

        _patch_db(monkeypatch, fa_mod)
        df = _fake_df()
        # 造一个「重名列」：分析 close 时列名重复
        df2 = df.copy()
        df2.columns = ['close', 'open', 'close']
        r = FA.analys('close', df=df2, market='cn_stock', freq='1d',
                      start_date='20210101', end_date='20220101', table='')
        assert r is not False, '重复列时不能直接判 False（分析失败要抛出来）'
        assert r[0] == 'close'

    def test_matrix_list_is_deduped(self, monkeypatch):
        """自加载路径：matrix_list 不能出现重复的 close/open。"""
        import finhack.factor.default.factorAnalyzer as fa_mod
        from finhack.factor.default.factorAnalyzer import factorAnalyzer as FA
        from finhack.factor.default.factorManager import factorManager

        _patch_db(monkeypatch, fa_mod)
        seen = {}

        def fake_load(matrix_list=None, **kw):
            seen['matrix_list'] = list(matrix_list)
            return _fake_df()

        monkeypatch.setattr(factorManager, 'loadFactors', staticmethod(fake_load))
        FA.analys('close', market='cn_stock', freq='1d',
                  start_date='20210101', end_date='20220101', table='')
        assert seen['matrix_list'].count('close') == 1, \
            "分析 close 本身时 matrix_list 里不能有两个 close（列名重复 → df[factor] 多列 → 崩）"
        assert seen['matrix_list'].count('open') == 1


class TestConstantFactorExplainsItself:
    def test_constant_factor_logs_reason(self, monkeypatch):
        """常量因子：跳过入库，但要说清原因（不能静默）。"""
        import finhack.factor.default.factorAnalyzer as fa_mod
        from finhack.factor.default.factorAnalyzer import factorAnalyzer as FA

        logged = []
        _patch_db(monkeypatch, fa_mod)

        class _L:
            @staticmethod
            def warning(msg, *a, **k):
                logged.append(str(msg))

            @staticmethod
            def info(msg, *a, **k):
                pass

            @staticmethod
            def error(msg, *a, **k):
                pass

            @staticmethod
            def debug(msg, *a, **k):
                pass

        monkeypatch.setattr(fa_mod.Log, 'logger', _L)
        idx = pd.MultiIndex.from_product(
            [pd.date_range('2021-01-04', periods=5), ['000001.SZ', '000002.SZ']],
            names=['time', 'code'])
        df = pd.DataFrame({'close': [10.0] * 10, 'open': [9.9] * 10, 'flat': [0.0] * 10}, index=idx)

        r = FA.analys('flat', df=df, market='cn_stock', freq='1d',
                      start_date='20210101', end_date='20220101', table='')
        assert r is False
        assert any('常量因子' in m for m in logged), \
            '常量因子跳过时必须说清原因（驾驶舱里就是「未分析」却没有任何提示）'
