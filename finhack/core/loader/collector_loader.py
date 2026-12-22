import sys

from finhack.core.loader.base_loader import BaseLoader


class CollectorLoader(BaseLoader):
    def run(self):
        """跑采集，返回进程退出码（Core.do_action 会把非 0 的 int 变成进程退出码）。

        【12-14 B89】原来不管结果如何都以 0 退出——全部失败、连续失败熔断中止、一只都没采到，脚本 / 定时任务
        都看不出来。退出码口径见 CollectorLoader.exit_code。
        """
        collector = self.klass
        result = collector.run()
        return self.exit_code(result, collector)

    @staticmethod
    def exit_code(result, collector) -> int:
        """采集命令的退出码：
          0  正常；**部分失败仍为 0**（生产的 tushare 全量采集常年有零星接口失败，update_all.sh 按日志判断）
          3  一只都没成功：全部失败 / 连续失败熔断中止（collector.aborted）/ 采集器硬失败（run() 返回 False 且没有 stats）
          4  写后校验未通过（采集器 run() 返回 False 且带 stats——akshare 的 collect() 校验）
        """
        stats = getattr(collector, 'stats', None)
        has_stats = isinstance(stats, dict)
        if getattr(collector, 'aborted', False):
            reason = getattr(collector, 'abort_reason', '') or '连续失败触发熔断，后面的标的没有采（重跑会从断点续抓）'
            print(f'【finhack】采集中止：{reason}。退出码 3', file=sys.stderr)
            return 3
        if has_stats:
            failed = int(stats.get('failed', 0) or 0)
            succeeded = sum(int(stats.get(k, 0) or 0) for k in ('done', 'empty', 'skipped'))
            if failed and not succeeded:
                print(f'【finhack】采集没有任何一只成功（失败 {failed} 只）。退出码 3', file=sys.stderr)
                return 3
        if result is False:
            code = 4 if has_stats else 3
            print('【finhack】采集' + ('写后校验未通过' if has_stats else '失败（硬失败）') + f'。退出码 {code}', file=sys.stderr)
            return code
        return 0

    def fix(self):
        """执行数据修复检测"""
        collector = self.klass
        if hasattr(collector, 'fix'):
            result = collector.fix()
            # 【v19 N1】采集中止（token 无效 / 额度用尽 / 表还没采过）时把原因带出来，不再只说「出现错误」
            reason = getattr(collector, 'abort_reason', '') or ''
            if result:
                print("数据修复检测成功完成")
            else:
                # 退出码 3：没有开始（token 无效 / 没填）或中途中止（额度用尽）。Core.do_action 只把 run 动作的
                # int 返回值当退出码（B89 的约定），所以这里自己结束进程；dashboard 的采集任务走子进程，按退出码判失败。
                print("数据修复检测过程中出现错误" + (f"：{reason}" if reason else ""), file=sys.stderr)
                sys.exit(3)
        else:
            print("该collector不支持fix功能")

    def count(self):
        """执行数据库统计分析"""
        collector = self.klass
        if hasattr(collector, 'count'):
            collector.count()
        else:
            print("该collector不支持count功能")

    def watch(self):
        """采集器守护：采集器进程不在了就把它拉起来。

        【2026-12-22】框架给采集线程设了 12 小时运行上限（tushare_collector.max_thread_runtime），
        到点仍在跑的线程被放弃、本次采集按失败退出——2026-12-21 夜里 01:13 实测断过一次，
        之后没有任何东西把它重新拉起来，采集停了一整天，数据缺口一直留着。

        守护本身不碰采集库，只是「看有没有采集器在跑，没有就起一个」。判定用的是
        stop_helper 的同一套归属规则（和 `finhack collector stop` 看到的是同一批进程），
        保证不会出现「以为没在跑、其实在跑」而起了第二个采集器——同项目两个采集器
        2×20 个写线程抢同一个 SQLite，就是「获取数据库写入锁超时」的根因。
        """
        from finhack.collector.watchdog import CollectorWatchdog, _as_bool, _as_int
        from runtime.constant import BASE_DIR
        args = self.args
        project_path = getattr(args, 'project_path', None) or BASE_DIR
        vendor = getattr(args, 'vendor', None) or 'tushare'
        action = getattr(args, 'watch_action', None) or 'fix'
        extra = []
        if action == 'fix' and _as_bool(getattr(args, 'auto', None), True):
            extra.append('auto=true')
        w = CollectorWatchdog(
            project_path=project_path,
            vendor=vendor,
            action=action,
            interval=_as_int(getattr(args, 'interval', None), 60),
            restart_delay=_as_int(getattr(args, 'restart_delay', None), 1800),
            extra_args=extra,
        )
        w.run(once=_as_bool(getattr(args, 'once', None), False))
