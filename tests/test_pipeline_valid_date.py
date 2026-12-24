# -*- coding: utf-8 -*-
"""驾驶舱「一键全流程」训练步失败的修复。

现象（2026-12-23 用户贴的驾驶舱日志，cn_stock）：
    成功加载因子数据，形状: (691570, 5)
    labelEngine.load_specs: 4 个标签（内置 4+配置 4 文件覆盖/扩展）
    → 停在这里，随后流水线报「训练数据为空：训练/验证区间内没有可用的特征数据…」

根因：trainer.py 的切分是 df_train=[start,valid)、df_valid=[valid,end)、df_pred=[end,…)，
验证集区间 [valid,end) 为空 → 训练器抛 UserFacingError。
而驾驶舱 runPipeline() 传的是 start=20210101 / end=20220101 / valid=20230601，
valid 晚于 end —— 验证集必然为空，换 cn_stock / cn_fund 都一样必挂。

修法两处：
  1) 服务端 finhack/api/functional.py：新增 _resolve_valid_date()，
     合法（start < valid < end）原样返回；缺失 / 越界 / 倒置取区间中点。
     run_pipeline 训练步改用解析后的切分点（不改合法输入的默认行为）。
  2) 前端 dashboard.html 的 runPipeline()：valid_date 由 20230601 改成落在窗口内的 20211001，
     确认对话框同步显示真实的训练/验证区间（原文案里的回测区间本来就是错的）。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'finhack', 'widgets', 'dashboard', 'dashboard.html')


def _html_src():
    return open(HTML, encoding='utf-8').read()


class TestResolveValidDate:
    def test_valid_inside_range_is_kept(self):
        from finhack.api.functional import _resolve_valid_date
        assert _resolve_valid_date('20210101', '20220101', '20211001') == '20211001', \
            '本来合法的切分点必须原样返回，不能改默认行为'

    def test_valid_after_end_is_moved_inside(self):
        from finhack.api.functional import _resolve_valid_date
        got = _resolve_valid_date('20210101', '20220101', '20230601')
        assert '20210101' < got < '20220101', \
            'valid 晚于 end（驾驶舱的原始配置）必须被挪进 [start,end) 内，否则验证集为空'

    def test_valid_before_start_is_moved_inside(self):
        from finhack.api.functional import _resolve_valid_date
        got = _resolve_valid_date('20210101', '20220101', '20200101')
        assert '20210101' < got < '20220101', 'valid 早于 start 同样非法'

    def test_missing_valid_is_filled(self):
        from finhack.api.functional import _resolve_valid_date
        got = _resolve_valid_date('20210101', '20220101', '')
        assert '20210101' < got < '20220101', '没传 valid 时要自己取一个合法切分点'

    def test_inverted_range_keeps_input(self):
        from finhack.api.functional import _resolve_valid_date
        assert _resolve_valid_date('20220101', '20210101', '20230601') == '20230601', \
            'end <= start 是区间本身有问题，不在这里猜，切分交给训练器报错'

    def test_missing_bounds_keeps_input(self):
        from finhack.api.functional import _resolve_valid_date
        assert _resolve_valid_date('', '', '20230601') == '20230601', \
            '没有区间可比时不擅自改用户输入'

    def test_garbage_date_falls_back_to_valid_split(self):
        from finhack.api.functional import _resolve_valid_date
        got = _resolve_valid_date('20210101', '20220101', 'not-a-date')
        assert '20210101' < got < '20220101', \
            '切分点解析不了时也要给一个能用的区间中点，不能把脏值直接喂给训练器'


class TestRunPipelineUsesResolvedValidDate:
    def _run(self, monkeypatch, **kwargs):
        from finhack.api import functional
        seen = {}

        def fake_train(*args, **kw):
            seen['args'] = args
            seen['kwargs'] = kw

        for name in ('compute_factors', 'analyze', 'backtest'):
            monkeypatch.setattr(functional, name, lambda *a, **k: None)
        monkeypatch.setattr(functional, 'train', fake_train)
        functional.run_pipeline(steps=('train',), market='cn_stock', freq='1d',
                                factor_list=['alpha191_001'], **kwargs)
        return seen

    def test_train_gets_valid_date_inside_range(self, monkeypatch):
        seen = self._run(monkeypatch, start_date='20210101', end_date='20220101',
                         valid_date='20230601')
        start, valid, end = seen['args'][2], seen['args'][4], seen['args'][5]
        assert start < valid < end, \
            'run_pipeline 必须把切分点解析到 [start,end) 内，否则训练步必然报「训练数据为空」'
        assert end == '20220101'

    def test_legal_valid_date_passed_through(self, monkeypatch):
        seen = self._run(monkeypatch, start_date='20210101', end_date='20220101',
                         valid_date='20211001')
        assert seen['args'][4] == '20211001', '合法的切分点不能被改写'

    def test_missing_valid_date_gets_one(self, monkeypatch):
        seen = self._run(monkeypatch, start_date='20210101', end_date='20220101', valid_date='')
        valid = seen['args'][4]
        assert '20210101' < valid < '20220101'


class TestDashboardPipelineValidDate:
    def _chunk(self):
        src = _html_src()
        i = src.index('function runPipeline(){')
        return src[i:i + 2500]

    def test_declared_split_is_inside_window(self):
        chunk = self._chunk()
        dates = dict(re.findall(r"(?:const\s+)?\b(\w+)='([0-9]{8})'", chunk))
        assert dates.get('start') and dates.get('end') and dates.get('valid'), \
            '一键全流程要显式声明 start/end/valid 三个日期'
        assert dates['start'] < dates['valid'] < dates['end'], \
            '前端传的 valid_date 必须落在 [start,end) 内：20230601 > 20220101 是训练必挂的根因'

    def test_body_uses_declared_dates(self):
        chunk = self._chunk()
        body = chunk[chunk.index('const body='):]
        body = body[:body.index('\n')]
        assert 'start_date:start' in body and 'end_date:end' in body and 'valid_date:valid' in body, \
            '请求体要带上声明好的三个日期，别再写死一份跟确认文案不一致的'
        assert '20230601' not in body, '请求体里不能再出现倒置的 valid_date'

    def test_confirm_dialog_shows_real_window(self):
        chunk = self._chunk()
        c = chunk[chunk.index('confirm(`'):]
        c = c[:c.index('`))return')]
        assert '20230601' not in c, '确认对话框里不能再出现倒置的 valid_date'
        assert '训练' in c and '验证' in c, '确认文案要说清训练/验证区间'
        assert '${start}' in c and '${end}' in c and '${valid}' in c, \
            '确认文案要用声明好的日期变量，不能再写死一份跟请求体不一致的区间'
