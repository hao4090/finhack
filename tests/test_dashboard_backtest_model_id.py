# -*- coding: utf-8 -*-
"""驾驶舱「一键验证」跑 ml_topn 报「验证中断：ml_topn 需要 model_id」的修复。

现象（2026-12-23 实测，trader_backtest_run.log 19:11:43）：
    [参数] cmdline_args={'vendor':'backtest', ..., 'strategy':'ml_topn', 'cash':'1000000'}
    ERROR - 回测运行失败: ml_topn 需要 model_id：finhack trader run ... model_id=<...>
驾驶舱提示「验证中断：ml_topn 需要 model_id…」（dashboard.html 的 verifyMatrix catch 分支）。

根因：verifyMatrix() 自己拼请求体，只有 strategy/market/freq/区间，
model_id / universe / params 全丢；而 ml_topn 在 initialize 里没有 model_id 就 raise。

修法两处：
  1) 前端 verifyMatrix()：跟「跑回测」按钮（runBacktest）取同一份回测中心表单配置；
  2) 服务端 /api/run/backtest：请求没带 model_id 时用项目 data/cache/last_model_id.txt 兜底
     （框架不改默认行为：显式传了 model_id 的一律不动；文件不存在就返回空，由策略自己报错）。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'finhack', 'widgets', 'dashboard', 'dashboard.html')

MID = '118b5b5495940bb194b0f547ed00244d'


def _verify_matrix_src():
    """取出 verifyMatrix() 整个函数体（花括号配平）。"""
    src = open(HTML, encoding='utf-8').read()
    i = src.index('async function verifyMatrix(){')
    depth, j, started = 0, i, False
    while j < len(src):
        c = src[j]
        if c == '{':
            depth += 1
            started = True
        elif c == '}':
            depth -= 1
            if started and depth == 0:
                break
        j += 1
    return src[i:j + 1]


class TestVerifyMatrixCarriesStrategyParams:
    def test_body_carries_model_id(self):
        src = _verify_matrix_src()
        assert 'body.model_id=bt.model_id' in src, \
            '一键验证必须把回测中心选的模型带上：ml_topn 没有 model_id 在 initialize 里直接抛错'

    def test_body_carries_universe_and_params(self):
        src = _verify_matrix_src()
        assert 'body.universe=' in src, '一键验证要带 universe：留空 = 全市场预加载行情，又慢又没意义'
        assert 'body.params=' in src, '一键验证要带策略参数（top_n/hold_days 等）'

    def test_window_falls_back_to_backtest_form(self):
        src = _verify_matrix_src()
        assert 'conf.start||bt.start' in src and 'conf.end||bt.end' in src, \
            '区间应回落到回测中心表单的区间，不要写死跟模型无关的默认值'

    def test_params_must_be_valid_json(self):
        src = _verify_matrix_src()
        assert '策略参数 JSON 格式错误' in src, 'params 是 JSON 字符串，格式错要在发起前就拦住'


class TestLastModelIdFallback:
    def test_reads_project_last_model_id(self, tmp_path, monkeypatch):
        from finhack.library import runtime_paths
        (tmp_path / 'cache').mkdir()
        (tmp_path / 'cache' / 'last_model_id.txt').write_text(MID + '\n', encoding='utf-8')
        monkeypatch.setattr(runtime_paths, 'data_dir', lambda: str(tmp_path))
        from finhack.server.default import api
        assert api._last_model_id() == MID

    def test_missing_file_returns_empty(self, tmp_path, monkeypatch):
        from finhack.library import runtime_paths
        monkeypatch.setattr(runtime_paths, 'data_dir', lambda: str(tmp_path))
        from finhack.server.default import api
        assert api._last_model_id() == ''

    def test_garbage_content_returns_empty(self, tmp_path, monkeypatch):
        from finhack.library import runtime_paths
        (tmp_path / 'cache').mkdir()
        (tmp_path / 'cache' / 'last_model_id.txt').write_text('不是 md5\n', encoding='utf-8')
        monkeypatch.setattr(runtime_paths, 'data_dir', lambda: str(tmp_path))
        from finhack.server.default import api
        assert api._last_model_id() == ''

    def _post(self, app, body):
        import finhack.server.default.tasks as tasks
        seen = {}

        def fake_create_task(fn, **kwargs):
            seen.update(kwargs)
            return 'tid-test'

        orig = tasks.create_task
        tasks.create_task = fake_create_task
        try:
            with app.test_request_context('/api/run/backtest', json=body):
                resp = app.view_functions['api.run_backtest']()
                payload = resp.get_json()
        finally:
            tasks.create_task = orig
        return seen, payload

    def _app(self):
        from flask import Flask
        from finhack.server.default import api
        app = Flask(__name__)
        app.register_blueprint(api.api_bp)
        return app

    def test_run_backtest_fills_missing_model_id(self, tmp_path, monkeypatch):
        from finhack.library import runtime_paths
        (tmp_path / 'cache').mkdir()
        (tmp_path / 'cache' / 'last_model_id.txt').write_text(MID, encoding='utf-8')
        monkeypatch.setattr(runtime_paths, 'data_dir', lambda: str(tmp_path))
        seen, payload = self._post(self._app(), {'strategy': 'ml_topn', 'market': 'cn_stock'})
        assert seen.get('model_id') == MID, '请求没带 model_id 时要用最近训练的模型兜底'
        assert payload.get('task_id') == 'tid-test'

    def test_run_backtest_keeps_explicit_model_id(self, tmp_path, monkeypatch):
        from finhack.library import runtime_paths
        (tmp_path / 'cache').mkdir()
        (tmp_path / 'cache' / 'last_model_id.txt').write_text(MID, encoding='utf-8')
        monkeypatch.setattr(runtime_paths, 'data_dir', lambda: str(tmp_path))
        other = 'a' * 32
        seen, _ = self._post(self._app(), {'strategy': 'ml_topn', 'model_id': other})
        assert seen.get('model_id') == other, '显式传的 model_id 不能被兜底覆盖'
