#!/usr/bin/env python
import locale
import os
import sys
import multiprocessing
import atexit
from finhack.core.core import Core

def child_process_action(core):
    """子进程执行函数
    
    Args:
        core: Core实例
    """
    # 注册子进程退出时的清理函数，如果有的话
    # atexit.register(Utils.child_cleanup)
    core.do_action()
    # 子进程完成任务后退出
    os._exit(0)

def _run_detached(core):
    """没有 os.fork 的平台（Windows）用独立子进程实现「后台运行」。

    【2026-12-12 开箱即用修复】原来 --background 直接 os.fork()，Windows 上是
    AttributeError: module 'os' has no attribute 'fork'——而模拟盘/实盘的常规用法就是后台运行。
    语义与 fork 版保持一致：父进程立刻返回并把子进程 PID 记进 .pids（供 finhack <module> stop 用），
    子进程用同一个解释器执行同一条命令（去掉 --background），输出追加到项目 data/logs/ 下。
    Windows 分支（creationflags）在 Linux 上无法实测，只做了静态核对。"""
    import subprocess
    argv = [a for a in sys.argv[1:] if not a.startswith('--background')]
    out = None
    try:
        log_dir = os.path.join(core.project_path or '', 'data', 'logs')
        if core.project_path and os.path.isdir(log_dir):
            name = 'background_%s_%s.out' % (core.args.module, core.args.vendor or 'default')
            out = open(os.path.join(log_dir, name), 'ab')
    except Exception:
        out = None
    kw = dict(stdin=subprocess.DEVNULL,
              stdout=out or subprocess.DEVNULL,
              stderr=subprocess.STDOUT if out else subprocess.DEVNULL,
              cwd=os.getcwd())
    if sys.platform == 'win32':
        kw['creationflags'] = (getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
                               | getattr(subprocess, 'DETACHED_PROCESS', 0)
                               | getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    else:
        kw['start_new_session'] = True
    try:
        p = subprocess.Popen([sys.executable, '-m', 'finhack.core.command.finhack'] + argv, **kw)
    except Exception as e:
        print(f"创建后台进程失败！{type(e).__name__}: {e}")
        sys.exit(1)
    finally:
        if out is not None:
            out.close()
    return p.pid


def _default_encoding_is_utf8():
    """判断进程默认编码是不是 UTF-8（等价于 locale.getpreferredencoding(False)）。"""
    try:
        enc = locale.getpreferredencoding(False) or ''
    except Exception:
        return True
    return enc.lower().replace('-', '').replace('_', '').startswith('utf')


def _ensure_utf8_mode():
    """在非 UTF-8 区域设置的 Windows 上，把整个进程切到 UTF-8 模式。

    【2026-12-18】Windows 默认 ANSI 代码页是 cp936（GBK），于是所有没写 encoding= 的
    open() 都用 GBK 去解 UTF-8 文件，直接炸 UnicodeDecodeError：
        'gbk' codec can't decode byte 0x80 in position 89: illegal multibyte sequence
    框架里有上百处 open()/read_csv() 没带 encoding（配置读取那一处已经显式 utf-8，
    其余是行情/因子/缓存文件），逐个补 encoding 不现实——Python 只在解释器启动那一刻
    读 PYTHONUTF8，进程内改 locale 对 open() 的默认编码无效（Windows 的
    locale.getpreferredencoding 只认 ANSI 代码页）。

    所以唯一可靠的做法是带着 PYTHONUTF8=1 重启一次自己。os.execv 在 Windows 不可用
    （OSError errno 12），改用子进程转发退出码：父进程只负责等待，不做任何业务。
    已经处于 UTF-8 模式（sys.flags.utf8_mode）或默认编码本来就是 UTF-8 时直接放行；
    FINHACK_UTF8_REEXEC 是防重入的哨兵。
    """
    if getattr(sys.flags, 'utf8_mode', 0):
        return
    if os.environ.get('FINHACK_UTF8_REEXEC') == '1':
        return
    if _default_encoding_is_utf8():
        return

    env = dict(os.environ)
    env['PYTHONUTF8'] = '1'
    env['FINHACK_UTF8_REEXEC'] = '1'
    argv = [sys.executable, '-m', 'finhack.core.command.finhack'] + sys.argv[1:]
    try:
        import subprocess
        rc = subprocess.call(argv, env=env)
    except Exception as e:
        print(f"UTF-8 模式重启失败（{type(e).__name__}: {e}），按当前编码继续执行")
        return
    sys.exit(rc)


def _make_stdio_safe():
    """stdout/stderr 编不了中文时（西文 Windows 控制台 cp1252、非 UTF-8 区域设置），把不可编码字符
    转成 \\uXXXX 而不是让 print 直接 UnicodeEncodeError——否则 finhack -h 都看不了。【2026-12-12】"""
    for name in ('stdout', 'stderr'):
        s = getattr(sys, name, None)
        enc = str(getattr(s, 'encoding', '') or '').lower().replace('-', '').replace('_', '')
        if not enc or enc.startswith('utf') or not hasattr(s, 'reconfigure'):
            continue
        try:
            '中文'.encode(enc)
        except Exception:
            try:
                s.reconfigure(errors='backslashreplace')
            except Exception:
                pass


def main():
    """主函数，处理命令行参数并启动框架"""
    _make_stdio_safe()
    # 初始化核心类
    core = Core()
    
    # 加载模块
    core.load_module()

    # 处理后台运行
    from finhack.library.utils import Utils
    if core.args.background:
        if not hasattr(os, 'fork'):
            # Windows：没有 os.fork，改用独立子进程（见 _run_detached）
            pid = _run_detached(core)
        else:
            # 创建子进程
            pid = os.fork()  # 创建一个新进程
            if pid == -1:  # 创建进程失败
                print("创建后台进程失败！")
                sys.exit(1)
            elif pid == 0:  # 子进程中执行
                child_process_action(core)
        if pid != 0:  # 父进程中继续执行
            if core.args.action == "stop":
                # 【2026-12-12 走查 B47】stop 自己不是任务，不记进 .pids——
                # 原来记了，这个 PID 一旦被回收再分给别的进程，下一次 stop 就会去终止它。
                print("停止后台任务！")
            else:
                Utils.write_pids(pid)
                print("启动后台任务！")
    else:
        # 注册父进程退出时的清理函数
        # atexit.register(Utils.auto_exit)
        core.do_action()


def cli_main():
    """命令行入口：先确保进程处于 UTF-8 模式，再跑 main()。

    【2026-12-18】_ensure_utf8_mode 会带着 PYTHONUTF8=1 重启一次自己，所以它必须只挂在
    「真正的命令行入口」上，不能放进 main()——main() 还会被库内代码与单测直接调用
    （tests/test_oob_stop.py 就在进程内调 main() 断言 fork/pids 行为），在那里重执行会把
    调用方的整个进程换掉。console_scripts 入口点与 `python -m` 两条命令行路径都走这里。
    """
    _ensure_utf8_mode()
    main()


if __name__ == '__main__':
    cli_main()