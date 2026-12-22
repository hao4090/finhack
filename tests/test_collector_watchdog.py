"""采集器守护（finhack collector watch）的拉起方式与退避策略。

【2026-12-22 实测根因，锁在这里】
Windows 上 venv 里的 Scripts\\python.exe 不是解释器本身，是 uv 的「重定向器」：
它自己没有控制台，会给真正的解释器另开一个。重定向器一旦被终止，那个控制台
随之销毁 → 真正干活的采集进程收到 CTRL_CLOSE_EVENT，以 0xC000013A
(STATUS_CONTROL_C_EXIT) 静默退出。守护拉起的采集器实测两次都是这样死的
（跑了 60 秒 / 421 秒后）。

所以守护必须绕开重定向器，直接用基础解释器（sys.base_prefix\\python.exe）起采集器：
它以 DETACHED_PROCESS 起来就没有控制台，也不会有人去销毁那个控制台。
附带好处：守护监控的进程就是真正干活的采集进程（以前盯的是重定向器——
它死了采集器可能还活着，守护会误判「采集器没了」又起一个，两个采集器抢同一个
SQLite 写锁，就是「获取数据库写入锁超时」的来源之一）。
"""
import os
import sys

import pytest

from finhack.collector.watchdog import CollectorWatchdog


def _watchdog(tmp_path, **kw):
    return CollectorWatchdog(project_path=str(tmp_path), **kw)


def test_child_python_avoids_venv_redirector(tmp_path, monkeypatch):
    """venv 里：用基础解释器，不是 venv 里那个重定向器。"""
    w = _watchdog(tmp_path)
    monkeypatch.setattr(sys, 'prefix', r'C:\some\venv', raising=False)
    monkeypatch.setattr(sys, 'base_prefix', r'C:\base\python', raising=False)
    monkeypatch.setattr(os.path, 'isfile', lambda p: p == r'C:\base\python\python.exe')
    assert w.child_python() == r'C:\base\python\python.exe'


def test_child_python_falls_back_to_sys_executable(tmp_path, monkeypatch):
    """不是 venv（base_prefix == prefix）或基础解释器不存在：退回 sys.executable。"""
    w = _watchdog(tmp_path)
    monkeypatch.setattr(sys, 'prefix', r'C:\base\python', raising=False)
    monkeypatch.setattr(sys, 'base_prefix', r'C:\base\python', raising=False)
    assert w.child_python() == sys.executable
    monkeypatch.setattr(sys, 'prefix', r'C:\some\venv', raising=False)
    monkeypatch.setattr(sys, 'base_prefix', r'C:\other', raising=False)
    monkeypatch.setattr(os.path, 'isfile', lambda p: False)
    assert w.child_python() == sys.executable


def test_child_env_has_utf8_and_import_paths(tmp_path):
    env = _watchdog(tmp_path).child_env()
    assert env['PYTHONUTF8'] == '1'                 # 与框架 _ensure_utf8_mode 的重执行等价
    assert env['FINHACK_UTF8_REEXEC'] == '1'
    pp = env['PYTHONPATH']
    assert 'finhack' in pp.lower()                  # 框架源码根
    assert os.pathsep in pp


def test_start_collector_uses_child_python_and_env(tmp_path, monkeypatch):
    """拉起的 argv 用 child_python，环境用 child_env（不能退回 sys.executable）。"""
    w = _watchdog(tmp_path)
    monkeypatch.setattr(w, 'child_python', lambda: r'C:\base\python\python.exe')
    captured = {}

    class _FakeProc:
        pid = 4242
        def poll(self):
            return None

    def _fake_popen(argv, **kw):
        captured['argv'] = argv
        captured['kw'] = kw
        return _FakeProc()

    monkeypatch.setattr('finhack.collector.watchdog.subprocess.Popen', _fake_popen)
    w.start_collector()
    assert captured['argv'][0] == r'C:\base\python\python.exe'
    assert captured['argv'][1:3] == ['-m', 'finhack.core.command.finhack']
    assert captured['kw']['env']['PYTHONUTF8'] == '1'
    assert captured['kw']['cwd'] == str(tmp_path)
    if os.name == 'nt':
        flags = captured['kw']['creationflags']
        assert flags & getattr(__import__('subprocess'), 'DETACHED_PROCESS')
        assert flags & getattr(__import__('subprocess'), 'CREATE_NEW_PROCESS_GROUP')


def test_pause_file_stops_starting(tmp_path):
    w = _watchdog(tmp_path)
    assert not w.paused()
    os.makedirs(os.path.dirname(w.pause_file), exist_ok=True)
    open(w.pause_file, 'w').close()
    assert w.paused()


def test_backoff_rules(tmp_path):
    """退避：正常退出等 restart_delay；启动即崩指数退避；跑了一阵才失败按重启处理；
    0xC000013A（外部终止）重置计数。"""
    import time
    w = _watchdog(tmp_path, restart_delay=1800, backoff_base=300, backoff_cap=3600)

    def _delay():
        return w._next_start_at - time.time()

    w._note_exit(0, 100000)
    assert w._fast_exits == 0 and 1799 < _delay() <= 1801

    w._note_exit(1, 10)                     # 启动即崩
    assert w._fast_exits == 1 and 299 < _delay() <= 301
    w._note_exit(1, 10)                     # 又崩一次 → 翻倍
    assert w._fast_exits == 2 and 599 < _delay() <= 601

    w._note_exit(1, 10000)                  # 跑了一阵才失败 → 按「重启」处理，计数清零
    assert w._fast_exits == 0 and 299 < _delay() <= 301

    w._note_exit(3221225786, 60)            # 0xC000013A 外部终止 → 计数清零，300s 后重拉
    assert w._fast_exits == 0 and 299 < _delay() <= 301

    w._note_exit(3, 1443)                   # 采集器自己中止（token/额度/熔断）→ 不算「崩了」
    assert w._fast_exits == 0 and 299 < _delay() <= 301
