# -*- coding: utf-8 -*-
"""驾驶舱「因子挖掘」必填参数闸门：空串 ≠ 没传。

现象（2026-12-25 实测）：驾驶舱「因子挖掘」页点「开始挖掘」，
prompt 输入框留空（输入框 placeholder 明写「可空（GPT/Kimi 方法生效）」），
前端照样把 prompt 这个键发过来（值是空串），服务端却返回
400「缺少必填参数: prompt」→ 前端 toast「启动失败: 缺少必填参数: prompt」，任务起不来。

根因：闸门用 `not data.get(k)` 判缺失，空串被当成「没传」。
但 /api/run/mine 的 prompt 本来就可空：
  · 前端输入框 placeholder：「可空（GPT/Kimi 方法生效）」；
  · factorMining.openai：`if prompt:` 才追加「补充要求」，空串合法。

修法：区分「键没传」和「传了空串」——挖掘的 prompt 必须显式传这个键（防空 body
裸跑 LLM 计费，作者原意），但值允许为空串。其余路由行为不变。

用例：
  · prompt='' → 放行；prompt 键都没传 → 仍 400（防裸跑）
  · 其它路由（backtest 的 strategy 等）空串仍然算缺失，行为不变
  · kline_cache 的 '__any__' 语义不变
"""
import os
import sys

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)


class TestMissingRequired:
    def test_mine_prompt_empty_string_allowed(self):
        from finhack.server.default import api
        assert api._missing_required('/api/run/mine', {'prompt': ''}) == []

    def test_mine_prompt_key_missing_still_rejected(self):
        from finhack.server.default import api
        assert api._missing_required('/api/run/mine', {}) == ['prompt']

    def test_other_routes_empty_string_still_missing(self):
        from finhack.server.default import api
        assert api._missing_required('/api/run/backtest', {'strategy': ''}) == ['strategy']
        assert api._missing_required('/api/run/analyze', {'factor_name': ''}) == ['factor_name']

    def test_any_semantics_unchanged(self):
        from finhack.server.default import api
        assert api._missing_required('/api/run/kline_cache', {}) == ['__any__']
        assert api._missing_required('/api/run/kline_cache', {'market': 'cn_stock'}) == []

    def test_route_without_required_table(self):
        from finhack.server.default import api
        assert api._missing_required('/api/mining', {}) == []


class TestMineEndpoint:
    def _app(self):
        from flask import Flask
        from finhack.server.default import api
        app = Flask(__name__)
        app.register_blueprint(api.api_bp)
        return app

    def test_post_mine_with_empty_prompt_not_rejected(self, monkeypatch):
        import finhack.server.default.tasks as tasks
        monkeypatch.setattr(tasks, 'create_task', lambda func, **kw: 'stub_task')
        app = self._app()
        with app.test_client() as c:
            r = c.post('/api/run/mine', json={'method': 'gpt', 'prompt': '',
                                              'market': 'cn_stock', 'freq': '1d'})
            assert r.status_code == 200, r.get_data(as_text=True)[:200]
            assert r.get_json().get('task_id') == 'stub_task'

    def test_post_mine_without_prompt_key_rejected(self, monkeypatch):
        import finhack.server.default.tasks as tasks
        monkeypatch.setattr(tasks, 'create_task', lambda func, **kw: 'stub_task')
        app = self._app()
        with app.test_client() as c:
            r = c.post('/api/run/mine', json={'method': 'gpt', 'market': 'cn_stock'})
            assert r.status_code == 400
            assert 'prompt' in r.get_json().get('error', '')
