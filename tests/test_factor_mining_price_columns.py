# -*- coding: utf-8 -*-
"""挖掘的公式没引用 $open 时，不能被静默丢掉。

【2026-12-25 实测】factorMining.openai 的分析帧是 `df_check[['open','close']]`，
但 df_check 来自 alphaEngine.get_df —— 它只加载公式自己引用到的列。
公式没写 $open 时 df_check 里没有 open → KeyError → 被外层 except 吞成
「挖掘公式处理失败」→ 这条公式既不分析也不入库，白扔。

实测 P2（ETF 专用）那批 12 条里有 6 条不含 $open，等于白扔一半候选。
analys 算前瞻收益本来就要 open/close，所以这里补齐价格列即可。
"""
import os
import sys

import pandas as pd

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)


def _frame(cols):
    idx = pd.MultiIndex.from_product(
        [pd.to_datetime(['2024-01-02', '2024-01-03']), ['000300.SH']],
        names=['time', 'code'])
    data = {c: [float(i + 1) for i in range(2)] for c in cols}
    return pd.DataFrame(data, index=idx)


def _patch_mining(monkeypatch, formula, get_df_cols, px_cols, calc_ok=True):
    """把 openai() 依赖的外部件全换成假的，返回一个「analys 收到什么」的收集器。"""
    from finhack.factor.default import factorMining as fm
    from finhack.factor.default.alphaEngine import alphaEngine
    from finhack.factor.default.factorAnalyzer import factorAnalyzer
    from finhack.factor.default.factorManager import factorManager
    from finhack.library.ai import AI

    seen = {'analys': [], 'px_loads': 0}

    monkeypatch.setattr(AI, 'load_prompt', staticmethod(lambda name: '因子列表：close\n模板'))
    monkeypatch.setattr(AI, 'ChatGPT', staticmethod(lambda p, m='': formula))
    monkeypatch.setattr(factorManager, 'list_factors',
                        staticmethod(lambda market=None, freq=None: ['close', 'open']))
    monkeypatch.setattr(alphaEngine, 'get_df',
                        staticmethod(lambda **kw: _frame(get_df_cols)))
    monkeypatch.setattr(alphaEngine, 'calc',
                        staticmethod(lambda formula='', df=None, **kw: pd.Series(
                            [1.0, 2.0], index=_frame(get_df_cols).index)))

    def _fake_load(matrix_list=[], vector_list=[], code_list=[], market='cn_stock',
                   freq='1m', start_date='', end_date='', cache=False):
        seen['px_loads'] += 1
        return _frame(px_cols)

    monkeypatch.setattr(factorManager, 'loadFactors', staticmethod(_fake_load))

    def _fake_analys(factor_name, df=None, **kw):
        seen['analys'].append(df)
        return (factor_name, 0.01, 0.05, 0.1, 0.25, 1.0, 0.3)

    monkeypatch.setattr(factorAnalyzer, 'analys', staticmethod(_fake_analys))
    return seen


class TestMiningPriceColumns:
    def test_formula_without_open_still_analysed(self, monkeypatch):
        """公式只用了 $close：也要能进 analys（拿得到 open/close 就能算前瞻收益）。"""
        from finhack.factor.default import factorMining as fm
        seen = _patch_mining(monkeypatch,
                             formula='rank(ts_rank($close,5))',
                             get_df_cols=['close'], px_cols=['open'])
        fm.factorMining.gpt('prompt', '', [], market='cn_fund', freq='1d', max_rounds=1)
        assert seen['analys'], '没引用 $open 的公式被静默丢掉了'
        got = seen['analys'][0]
        assert 'open' in got.columns, list(got.columns)
        assert 'close' in got.columns, list(got.columns)

    def test_formula_with_open_does_not_reload_price(self, monkeypatch):
        """公式本身就带 $open：不该再多取一次价格（别把正常路径变慢）。"""
        from finhack.factor.default import factorMining as fm
        seen = _patch_mining(monkeypatch,
                             formula='rank(ts_rank($close,5))-rank(ts_rank($open,5))',
                             get_df_cols=['close', 'open'], px_cols=['open'])
        fm.factorMining.gpt('prompt', '', [], market='cn_fund', freq='1d', max_rounds=1)
        assert seen['analys'], '公式没进 analys'
        assert seen['px_loads'] == 0, '不该重复加载价格列，实际加载了 %d 次' % seen['px_loads']

    def test_price_load_failure_skips_without_crashing(self, monkeypatch):
        """补价格失败就跳过这条，不能让整轮挖掘崩掉。"""
        from finhack.factor.default import factorMining as fm
        from finhack.factor.default.factorManager import factorManager
        seen = _patch_mining(monkeypatch,
                             formula='rank(ts_rank($close,5))',
                             get_df_cols=['close'], px_cols=['open'])

        def _boom(**kw):
            raise RuntimeError('数据源挂了')

        monkeypatch.setattr(factorManager, 'loadFactors', staticmethod(_boom))
        res = fm.factorMining.gpt('prompt', '', [], market='cn_fund', freq='1d', max_rounds=1)
        assert res['rounds'] == 1
        assert not seen['analys'], '取不到价格就不该进 analys'
