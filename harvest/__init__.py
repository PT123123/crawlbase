"""harvest —— 站在五档 bridge 之上的「平台采集 → 结构化条目 → 输出格式」子系统。

设计为两条可扩展的轴：

    harvest/platforms/   每个站点一个适配器（xiaohongshu / zhihu / twitter …）
    harvest/formats/     每种输出一个渲染器（rss …，以后可以是别的格式）

保号优先：采集只允许走第 2 档（real-browser，真人浏览器 + 真人登录态），
内置限速、每日配额、被拦熔断；第五档/第四档不会对这三个平台生效。

入口：`python -m harvest --help`，对其他 Agent 的契约见同目录 AGENTS.md。
"""

HARVEST_PROTOCOL = "harvest/1"
VERSION = "0.1.0"
