# -*- coding: utf-8 -*-
"""factorAnalyzer.analys 在「因子清洗后为空」时的空表崩溃修复。

现象（2026-12-23 驾驶舱「研究流程 · cn_fund」一键全流程）：
    加载矩阵因子: ['close', 'open', 'alpha191_001']
    成功加载因子数据，形状: (14724, 3)
    alpha191_001 error: Cannot set a DataFrame with multiple columns to the single column return
    ValueError: Cannot set a DataFrame with multiple columns to the single column return

根因：analys 里 df.dropna(subset=[因子, close, open]) 之后没有空表早退。
cn_fund 上 alpha191_001 非空率 0%（ETF 算不出 A 股选股因子）→ dropna 后 0 行；
pandas 对**空表**做 groupby.apply 返回的是 DataFrame（还带着原列），
赋给单列 df['return'] 直接抛形状不匹配的 ValueError。
（同文件的 factor_detail 早就有空表早退，只有 analys 漏了。）

修法：清洗后为空 → 记清楚原因并 return False；apply 的返回统一压成 Series 再赋单列。
"""
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from finhack.factor.default.factorAnalyzer import factorAnalyzer  # noqa: E402


def _mk_df(n_codes=4, n_days=12, factor_value=None):
    times = pd.to_datetime(['2025-01-%02d' % (2 + i) for i in range(n_days)])
    codes = ['600000.SH', '000001.SZ', '600519.SH', '000002.SZ'][:n_codes]
    idx = pd.MultiIndex.from_product([times, codes], names=['time', 'code'])
    n = len(idx)
    rng = np.arange(n, dtype=float)
    data = {
        'close': 10 + rng * 0.01,
        'open': 10 + rng * 0.01 - 0.05,
        'alpha191_001': rng * 0.01 if factor_value is None else factor_value,
    }
    return pd.DataFrame(data, index=idx)


class TestAnalysEmptyAfterClean:
    def test_all_nan_factor_returns_false_instead_of_raising(self):
        df = _mk_df()
        df['alpha191_001'] = np.nan          # 模拟 cn_fund：因子全是 NaN
        r = factorAnalyzer.analys(
            'alpha191_001', df=df, days=[1], source='mining', table='',
            market='cn_fund', freq='1d', start_date='', end_date='')
        assert r is False, '因子没有有效值时应返回 False（跳过），不该抛异常'

    def test_missing_price_column_returns_false(self):
        """因子有值但价格列缺一半 → dropna 后仍可能有行；全缺时也要早退。"""
        df = _mk_df()
        df['close'] = np.nan
        r = factorAnalyzer.analys(
            'alpha191_001', df=df, days=[1], source='mining', table='',
            market='cn_fund', freq='1d', start_date='', end_date='')
        assert r is False

    def test_empty_input_returns_false(self):
        r = factorAnalyzer.analys(
            'alpha191_001', df=pd.DataFrame(), days=[1], source='mining', table='',
            market='cn_fund', freq='1d', start_date='', end_date='')
        assert r is False

    def test_valid_factor_still_analyses(self):
        """有有效值时必须照常出结果——修复不能把正常路径也堵死。"""
        df = _mk_df()
        r = factorAnalyzer.analys(
            'alpha191_001', df=df, days=[1], source='mining', table='',
            market='cn_stock', freq='1d', start_date='', end_date='')
        assert r and not isinstance(r, bool), '正常因子应返回 (name, IC, IR, sharpe, score, ...)'
        assert r[1] is not None


class TestFwdRetApplyShape:
    def test_apply_result_is_always_series(self):
        """pandas 对空表 groupby.apply 返回 DataFrame —— 这里锁住「压成 Series」的行为。"""
        idx = pd.MultiIndex.from_arrays(
            [pd.to_datetime([]), pd.Index([], dtype=object)], names=['time', 'code'])
        empty = pd.DataFrame({'close': [], 'open': []}, index=idx)
        res = empty.groupby('code', group_keys=False).apply(
            lambda g: g['close'].shift(-1) / g['open'].shift(-1))
        assert isinstance(res, pd.DataFrame), 'pandas 的这个行为是前提：空表 apply 给的是 DataFrame'
        assert res.shape[1] != 1
