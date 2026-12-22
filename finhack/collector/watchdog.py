# -*- coding: utf-8 -*-
"""采集器守护：采集器进程不在了就把它拉起来。

为什么需要（2026-12-22 实测）：
框架给采集线程设了 12 小时运行上限（tushare_collector.max_thread_runtime = 12*60*60）。
到点仍在跑的线程被放弃、本次采集按失败退出——2026-12-21 夜里 01:13 就是这么断的，
之后没有任何东西把它重新拉起来，采集停了一整天，数据缺口一直留着。
「加个计划任务每天跑一次」解决不了：断点在一天里的任意时刻。

用法（前台跑一条命令即可，也可由 Start-Process 拉成常驻）：
    finhack collector watch --vendor=tushare --project_path=D:\\Finhack\\etf-momentum
可调参数（裸 key=value 写法）：
    watch_action=fix|run   守护时起哪个动作（默认 fix：增量修复）
    interval=60            检查间隔秒（默认 60）
    restart_delay=1800     采集器正常退出后隔多久再起（默认 1800 秒）
    once=true              只检查一次就退出（自测用）
暂停：项目目录下放一个 data/collector_watchdog.pause 文件，守护就不再拉起（想手动停采集时用）。

三条硬约束（都是踩过坑才写进来的）：
  1. 绝不和另一个采集器并行。同项目两个采集器 = 2×20 个写线程抢同一个 SQLite，
     表现为「获取数据库写入锁超时(5分钟)」，而且两边都不报错退出
     —— 2026-12-22 早上定位到的写锁根因。判定「有没有采集器在跑」用的是
     stop_helper 的同一套归属规则（命令行形状 + 项目路径），和 `finhack collector stop`
     看到的是同一批进程，不会「以为没有其实在跑」。
  2. 不做重启风暴。采集器短时间内连续退出（token 失效、额度用尽、启动即崩）→
     指数退避（backoff_base 起，backoff_cap 封顶）；正常跑完（退出码 0）→ 等 restart_delay 再起。
  3. 守护自己被关掉不影响正在跑的采集器：采集器用独立进程组 + DETACHED_PROCESS 起，
     并且**绕开 venv 的 uv 重定向器**、直接用基础解释器（见 child_python 的说明）。
     少了中间那层重定向器，就没有「重定向器的控制台被销毁 → 采集进程收到
     CTRL_CLOSE_EVENT → 0xC000013A 静默退出」这条死路。
"""
import os
import signal
import subprocess
import sys
import time
from datetime import datetime

from finhack.core.loader.stop_helper import classify, norm_path, parse_task

CLI_MODULE = 'finhack.core.command.finhack'
# 算「采集器任务」的动作：run / fix / save 都会往采集库里写
COLLECTOR_ACTIONS = ('run', 'fix', 'save')


def _ts():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


class CollectorWatchdog:
    """守护一个项目的采集器：不在就拉起，在就不管。"""

    def __init__(self, project_path, vendor='tushare', action='fix', interval=60,
                 extra_args=('auto=true',), pause_file=None, log_path=None,
                 restart_delay=1800, min_uptime=600, backoff_base=300, backoff_cap=3600,
                 stdout_dir=None, max_stdout_logs=10):
        self.project_path = os.path.abspath(project_path)
        self.vendor = vendor or 'tushare'
        self.action = action or 'fix'
        self.interval = max(10, int(interval or 60))
        self.extra_args = list(extra_args or [])
        self.pause_file = pause_file or os.path.join(self.project_path, 'data', 'collector_watchdog.pause')
        self.log_path = log_path or os.path.join(self.project_path, 'data', 'logs', 'collector_watchdog.log')
        self.restart_delay = max(0, int(restart_delay or 0))
        self.min_uptime = max(0, int(min_uptime or 0))
        self.backoff_base = max(60, int(backoff_base or 300))
        self.backoff_cap = max(self.backoff_base, int(backoff_cap or 3600))
        self.stdout_dir = stdout_dir or os.path.join(self.project_path, 'data', 'logs')
        self.max_stdout_logs = max(1, int(max_stdout_logs or 10))
        self._proc = None              # 自己拉起的那个采集器
        self._proc_started_at = 0.0
        self._fast_exits = 0           # 连续「没跑满 min_uptime 就非零退出」的次数
        self._next_start_at = 0.0
        self._seq = 0
        self._stop = False
        self._last_pause_log = 0.0

    # ------------------------------------------------------------------ 日志

    def log(self, msg):
        line = '[%s] %s' % (_ts(), msg)
        try:
            print(line, flush=True)
        except Exception:
            pass
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            with open(self.log_path, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        except OSError:
            pass

    # ------------------------------------------------------------------ 探测

    def find_collector_pids(self):
        """本项目正在跑的采集器 pid。

        判定规则直接复用 stop_helper（`finhack collector stop` 用的同一套）：
        命令行像 finhack 任务、模块是 collector、动作在 COLLECTOR_ACTIONS 里、
        项目路径等于本项目。vendor 不设限——只要本项目有采集器在跑就不起第二个。
        """
        import psutil
        base_norm = norm_path(self.project_path)
        self_pids = {os.getpid()}
        try:
            self_pids |= {p.pid for p in psutil.Process().parents()}
        except Exception:
            pass
        pids = []
        for proc in psutil.process_iter(['pid', 'cmdline']):
            try:
                cmdline = proc.info.get('cmdline')
                if not cmdline:
                    continue
                # 先按命令行粗筛再动别的：psutil 的 proc.cwd() 对某些进程会阻塞
                # （本机实测遍历全部进程时卡住不动），而 finhack 任务只有十来个。
                joined = ' '.join(str(a) for a in cmdline)
                if CLI_MODULE not in joined:
                    continue
                task = parse_task(cmdline)
                if not task or task['module'] != 'collector':
                    continue
                if task['action'] not in COLLECTOR_ACTIONS:
                    continue
                # 命令行里带项目路径就不用问进程的工作目录了（省掉 cwd() 调用）
                where = task.get('project_path')
                if not where:
                    try:
                        where = proc.cwd()
                    except Exception:
                        where = None
                if classify(task, where, 'collector', None, base_norm, self_pids, proc.pid) == 'target':
                    pids.append(proc.pid)
            except Exception:
                continue
        return sorted(set(pids))

    def paused(self):
        return os.path.exists(self.pause_file)

    # ------------------------------------------------------------------ 拉起

    def child_python(self):
        """拉起采集器要用哪个解释器。

        【2026-12-22 实测根因】Windows 上 venv 里的 Scripts\\python.exe 不是解释器本身，
        是 uv 的「重定向器」：它自己没有控制台，会给真正的解释器另开一个。
        重定向器一旦被终止，那个控制台随之销毁 → 真正干活的采集进程收到
        CTRL_CLOSE_EVENT，以 0xC000013A(STATUS_CONTROL_C_EXIT) 静默退出。
        守护拉起的采集器实测两次都是这样死的（跑了 60 秒 / 421 秒后）。

        所以这里绕开重定向器，直接用基础解释器（sys.base_prefix\\python.exe）：
        它以 DETACHED_PROCESS 起来就没有控制台，也不会有人去销毁那个控制台。
        附带好处：守护监控的 self._proc 就是真正干活的采集进程（以前盯的是重定向器，
        它死了采集器可能还活着 → 守护误判「采集器没了」又起一个 → 两个采集器抢
        同一个 SQLite 写锁，就是「获取数据库写入锁超时」的来源之一）。

        不是 venv（base_prefix == prefix）或者基础解释器不存在时，退回 sys.executable。
        """
        base_prefix = getattr(sys, 'base_prefix', '') or ''
        prefix = getattr(sys, 'prefix', '') or ''
        if base_prefix and base_prefix != prefix:
            cand = os.path.join(base_prefix, 'python.exe')
            if os.path.isfile(cand):
                return cand
        return sys.executable

    def child_env(self):
        """采集器子进程的环境变量。

        基础解释器不认识 venv 的 site-packages，所以要把框架源码根和 venv 的
        site-packages 放进 PYTHONPATH（框架自己还会用 runtime_paths.ensure_importable()
        把项目目录和项目 data/cache 补上，runtime 包在那里）。
        PYTHONUTF8=1 与框架 _ensure_utf8_mode 的「重执行一次」等价：直接进 UTF-8 模式，
        少一层进程，行为不变。
        """
        env = dict(os.environ)
        env['PYTHONUTF8'] = '1'
        env['FINHACK_UTF8_REEXEC'] = '1'
        paths = []
        try:
            import finhack
            pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(finhack.__file__)))
            if os.path.isdir(pkg_root):
                paths.append(pkg_root)
        except Exception:
            pass
        site = os.path.join(getattr(sys, 'prefix', '') or '', 'Lib', 'site-packages')
        if site and os.path.isdir(site):
            paths.append(site)
        old = env.get('PYTHONPATH')
        if old:
            paths.append(old)
        if paths:
            env['PYTHONPATH'] = os.pathsep.join(paths)
        return env

    def start_collector(self):
        self._seq += 1
        python = self.child_python()
        argv = [python, '-m', CLI_MODULE, 'collector', self.action,
                '--vendor=%s' % self.vendor, '--project_path=%s' % self.project_path]
        argv += self.extra_args
        os.makedirs(self.stdout_dir, exist_ok=True)
        out_path = os.path.join(self.stdout_dir, 'collector_watchdog_%s_%02d.log' % (self.action, self._seq))
        creationflags = 0
        if os.name == 'nt':
            creationflags = (getattr(subprocess, 'DETACHED_PROCESS', 0x8)
                             | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200)
                             | getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
        fh = open(out_path, 'ab')
        try:
            proc = subprocess.Popen(argv, cwd=self.project_path, stdout=fh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, creationflags=creationflags,
                                    env=self.child_env())
        finally:
            fh.close()
        self._proc = proc
        self._proc_started_at = time.time()
        self._prune_stdout_logs()
        self.log('已拉起采集器 pid=%s action=%s vendor=%s python=%s stdout→%s'
                 % (proc.pid, self.action, self.vendor, python, out_path))
        return proc

    def _prune_stdout_logs(self):
        """stdout 日志按序号留最近 max_stdout_logs 份，旧的删掉（可恢复删除走 os.remove）。"""
        try:
            files = sorted(f for f in os.listdir(self.stdout_dir)
                           if f.startswith('collector_watchdog_') and f.endswith('.log'))
            for old in files[:-self.max_stdout_logs]:
                try:
                    os.remove(os.path.join(self.stdout_dir, old))
                except OSError:
                    pass
        except OSError:
            pass

    # ------------------------------------------------------------------ 退避

    def _note_exit(self, code, uptime):
        """采集器退出了：按退出码和存活时长决定下次什么时候起。"""
        if code == 3221225786:
            # 0xC000013A = STATUS_CONTROL_C_EXIT：被外部控制台事件（Ctrl+C 等）终止，
            # 不是采集自己失败。本机实测：守护拉起的采集器跑到第 7 分钟被外部终止，
            # 无堆栈、服务端也没有停止请求。这种要按「重启」处理，不能当成
            # 「启动即崩」去指数退避——否则退避越滚越长，采集器几乎跑不起来。
            self._fast_exits = 0
            delay = self.backoff_base
            self._next_start_at = time.time() + delay
            self.log('采集器被外部终止（退出码 %s，跑了 %.0f 秒）→ %.0f 秒后重新拉起'
                     % (code, uptime, delay))
            return
        if code == 0:
            self._fast_exits = 0
            delay = self.restart_delay
            why = '正常退出'
        elif code == 3:
            # 框架的「采集器自己中止」码：token 无效 / 额度用尽 / 熔断中止
            # （连续 N 个日期修复失败）。是采集侧的问题，不是采集器崩了。
            self._fast_exits = 0
            delay = self.backoff_base
            why = '采集器自己中止（退出码 3：token 无效 / 额度用尽 / 连续多日修复失败熔断）'
        elif uptime < self.min_uptime:
            self._fast_exits += 1
            delay = min(self.backoff_cap, self.backoff_base * (2 ** (self._fast_exits - 1)))
            why = '连续 %d 次没跑满 %d 秒就异常退出' % (self._fast_exits, self.min_uptime)
        else:
            self._fast_exits = 0
            delay = self.backoff_base
            why = '跑了一阵才失败（多半是框架 12 小时运行上限）'
        self._next_start_at = time.time() + delay
        self.log('采集器退出：退出码=%s，跑了 %.0f 秒 → %s，%.0f 秒后再起'
                 % (code, uptime, why, delay))

    # ------------------------------------------------------------------ 主循环

    def _tick(self):
        pids = self.find_collector_pids()
        if pids:
            if self._proc is not None and self._proc.poll() is not None:
                self.log('自己拉起的采集器(pid=%s)已退出，但检测到采集器仍在运行(pid=%s)，继续等待'
                         % (self._proc.pid, ','.join(str(p) for p in pids)))
                self._proc = None
                self._fast_exits = 0
            return

        if self._proc is not None and self._proc.poll() is not None:
            code = self._proc.returncode
            uptime = time.time() - self._proc_started_at
            self._proc = None
            self._note_exit(code, uptime)

        now = time.time()
        if now < self._next_start_at:
            return
        if self.paused():
            if now - self._last_pause_log > 600:
                self._last_pause_log = now
                self.log('已暂停（%s 存在），不拉起采集器' % self.pause_file)
            return
        self.start_collector()

    def run(self, once=False):
        self._install_signals()
        self.log('采集器守护启动：项目=%s vendor=%s action=%s 间隔=%ds 暂停文件=%s'
                 % (self.project_path, self.vendor, self.action, self.interval, self.pause_file))
        try:
            while not self._stop:
                try:
                    self._tick()
                except Exception as e:
                    self.log('守护循环出错（不影响下一轮）: %r' % (e,))
                if once:
                    break
                slept = 0.0
                while slept < self.interval and not self._stop:
                    time.sleep(min(1.0, self.interval - slept))
                    slept += 1.0
        finally:
            self.log('采集器守护退出')

    def _install_signals(self):
        def _handler(signum, frame):
            self._stop = True
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handler)
            except Exception:
                pass


def _as_int(v, default):
    try:
        if v is None or v == '':
            return default
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _as_bool(v, default=False):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ('1', 'true', 'yes', 'on'):
        return True
    if s in ('0', 'false', 'no', 'off'):
        return False
    return default


def main(argv=None):
    """python -m finhack.collector.watchdog --project_path=... [--vendor=...] [...]"""
    argv = list(sys.argv[1:] if argv is None else argv)
    opts = {}
    for a in argv:
        if a.startswith('--') and '=' in a:
            k, v = a[2:].split('=', 1)
            opts[k.replace('-', '_')] = v
        elif a.startswith('--'):
            # 无值开关：--once → True
            opts[a[2:].replace('-', '_')] = True
        elif '=' in a and not a.startswith('-'):
            k, v = a.split('=', 1)
            opts[k.replace('-', '_')] = v
    project_path = opts.get('project_path') or os.getcwd()
    extra = []
    if _as_bool(opts.get('auto'), True):
        extra.append('auto=true')
    w = CollectorWatchdog(
        project_path=project_path,
        vendor=opts.get('vendor') or 'tushare',
        action=opts.get('watch_action') or 'fix',
        interval=_as_int(opts.get('interval'), 60),
        restart_delay=_as_int(opts.get('restart_delay'), 1800),
        extra_args=extra,
    )
    w.run(once=_as_bool(opts.get('once'), False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
