# -*- coding: utf-8 -*-
"""采集库的相对路径要按项目目录解析，不能按进程当前目录解析。

【2026-12-25 实测】补 44 天指数历史时，数据写进了 H:\\Finhack\\data\\db\\tushare.sqlite
（项目库在 D:\\Finhack\\etf-momentum\\data\\db\\tushare.sqlite，最后靠 ATTACH 搬回去的）：
db.conf 里 path=data/db/tushare.sqlite 是相对路径，SQLite 按进程 cwd 解析，
脚本在哪个目录跑就写到哪个目录——在项目目录之外跑，就「静默新建一个空库并往里写」，
写入照样报成功、退出码还是 0。
项目里其它路径（DATA_DIR / LOGS_DIR / FACTORS_DIR…）都由 BASE_DIR 派生，库文件也该一致。
"""
import os

from finhack.library.db_adpter.sqlite_adapter import SQLiteAdapter


class TestResolveDbPath:
    def test_relative_path_is_resolved_against_the_project_dir(self, monkeypatch, tmp_path):
        proj = tmp_path / 'proj'
        monkeypatch.setattr('finhack.library.runtime_paths.project_dir', lambda: str(proj))
        got = SQLiteAdapter._resolve_db_path('data/db/tushare.sqlite')
        assert got == os.path.join(str(proj), 'data/db/tushare.sqlite')

    def test_absolute_path_is_untouched(self, monkeypatch):
        monkeypatch.setattr('finhack.library.runtime_paths.project_dir', lambda: '/some/project')
        assert SQLiteAdapter._resolve_db_path('D:/x/y.sqlite') == 'D:/x/y.sqlite'

    def test_memory_db_is_untouched(self):
        assert SQLiteAdapter._resolve_db_path(':memory:') == ':memory:'

    def test_without_a_project_the_path_stays_relative(self, monkeypatch):
        """确定不了项目目录时保持原样，不改变既有行为。"""
        monkeypatch.setattr('finhack.library.runtime_paths.project_dir', lambda: None)
        assert SQLiteAdapter._resolve_db_path('data/db/tushare.sqlite') == 'data/db/tushare.sqlite'

    def test_adapter_uses_the_resolved_path(self, monkeypatch, tmp_path):
        proj = tmp_path / 'proj'
        monkeypatch.setattr('finhack.library.runtime_paths.project_dir', lambda: str(proj))
        ad = SQLiteAdapter({'type': 'sqlite', 'path': 'data/db/tushare.sqlite'})
        assert ad.db_path == os.path.join(str(proj), 'data/db/tushare.sqlite')
