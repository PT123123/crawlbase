"""用户主动触发的交互式调研，不套用定期订阅的时间表和轮数配额。"""
from harvest.safety import Safety


class InteractiveSafety(Safety):
    def should_run(self, st, *, now=None, enabled=True, force=False):
        # 始终保留登录、冷却和停机，不提供 force 绕过。
        allowed, reason = super().should_run(st, now=now, enabled=enabled, force=False)
        if allowed or reason.startswith(('interval:', 'daily_cap:')):
            return True, 'interactive'
        return False, reason
