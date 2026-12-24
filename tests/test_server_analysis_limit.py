# -*- coding: utf-8 -*-
"""驾驶舱「因子管理」表里排名靠后的因子仍显示「未分析」的修复。

现象（2026-12-24 批量分析 308 个因子后实测）：
    MySQL factors_analysis 里已有 306 个因子的分析记录，
    但 GET /api/analysis 只返回 200 条 —— 原 SQL 写死 LIMIT 200。
    因子管理表的 IC 列（fcICOf → analysis.value）读的就是这个数组，
    于是排名 200 名之后的 106 个因子在界面上仍然显示「未分析」。

修法：LIMIT 改成可配 ?limit=，默认 1000（够覆盖整个因子库），上限 5000。
"""
import os

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rows(n=260):
    return pd.DataFrame([
        {'factor_name': 'f%03d' % i, 'IC': 0.01, 'IR': 1.0, 'Sharpe': 0.5, 'score': float(i),
         'coverage': 1.0, 'turnover': 0.5, 'start_date': '20210101', 'end_date': '20220101',
         'source': 'mining', 'formula': '', 'hash': 'h%d' % i, 'market': 'cn_stock', 'freq': '1d'}
        for i in range(n)])


class TestAnalysisLimit:
    def _app(self):
        from flask import Flask
        from finhack.server.default import api
        app = Flask(__name__)
        app.register_blueprint(api.api_bp)
        return app

    def _call(self, monkeypatch, query=''):
        from finhack.library.db import DB
        captured = {}

        def fake_select(sql, conn='finhack'):
            captured['sql'] = sql
            return _rows()

        monkeypatch.setattr(DB, 'select_to_df', fake_select)
        app = self._app()
        with app.test_request_context('/api/analysis?market=cn_stock&freq=1d' + query):
            resp = app.view_functions['api.analysis']()
            payload = resp.get_json()
        return captured['sql'], payload

    def test_default_limit_is_1000_not_200(self, monkeypatch):
        sql, payload = self._call(monkeypatch)
        assert 'LIMIT 200' not in sql, \
            '写死 LIMIT 200 会让排名靠后的因子在驾驶舱里仍显示「未分析」'
        assert 'LIMIT 1000' in sql
        assert len(payload) == 260, '默认应把整个因子库的分析结果都返回（前端自己分页）'

    def test_limit_query_param_is_honored(self, monkeypatch):
        sql, _ = self._call(monkeypatch, '&limit=50')
        assert 'LIMIT 50' in sql

    def test_bad_limit_falls_back_to_default(self, monkeypatch):
        sql, _ = self._call(monkeypatch, '&limit=abc')
        assert 'LIMIT 1000' in sql, '非法 limit 要回落到默认值，不能拼坏 SQL'

    def test_limit_is_capped(self, monkeypatch):
        sql, _ = self._call(monkeypatch, '&limit=999999')
        assert 'LIMIT 5000' in sql, 'limit 要有上限，避免一次拉爆整个表'
