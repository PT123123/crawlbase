# harvest —— crawlbase 的采集订阅子系统

把五档 bridge 的能力包装成「**平台适配 → 结构化条目 → RSS 输出**」的流水线。
保号第一：**采集只允许走第 2 档（real-browser）**，即你自己日常那套真浏览器 +
真人登录态，指纹与人工上网 100% 一致；内置限速、每日配额、被拦熔断。

```
crawlbase/
├─ bridge.py …            # 五档底层能力（harvest 不直接碰网络/浏览器，全走它）
└─ harvest/               # ← 本子系统
   ├─ platforms/          # 轴一：站点适配器（xiaohongshu / zhihu / twitter）
   │  └─ base.py          #    新平台 = 新建一个文件 + PLATFORM = 实例
   ├─ formats/            # 轴二：输出格式（rss；opml 是订阅索引导出）
   │  └─ base.py          #    新格式（JSON/CSV/邮件摘要…）= 新建一个文件
   ├─ config/
   │  ├─ feeds.json       # 你的订阅配置（从 feeds.example.json 改）
   │  └─ feeds.example.json
   ├─ state/              # 运行状态（gitignore）：每个 feed 的限速计数/已见条目/登录标记
   ├─ out/                # 产物（gitignore）：RSS XML / index.html / feeds.opml / 手机侧三页
   ├─ tests/              # 离线测试（pytest，不发一个网络请求）
   ├─ runner.py           # 编排：配置×安全×平台×格式
   ├─ safety.py           # 保号中枢：限速/熔断/登录标记/进程互斥
   ├─ netinfo.py          # 对外基址：局域网 IP 探测 + serve 绑定地址判定
   ├─ mdns.py             # serve 起来时在局域网广播 _yueliu-relay._tcp，让手机不用先抄 IP
   ├─ discover.py         # 自动发现订阅目标（whoami + 关注列表 → feeds.json）
   ├─ bridge_client.py    # bridge.py 的子进程客户端（stdin 请求 → stdout JSON 信封）
   └─ cli.py              # python -m harvest …（stdout 恒为 JSON，日志走 stderr）
```

## 醒来后的操作清单（按顺序）

```bash
# 0) 用仓库自带的 venv（依赖都齐）
cd <仓库根目录>
set PY=.venv\Scripts\python.exe

# 1) 知乎登录一次：真浏览器停在登录页，你手动登录，程序每 10 秒查一次 cookie
%PY% -m harvest login --feed zhihu-example

# 2) 自动发现订阅：读「我是谁 + 我关注了谁」，直接写进 feeds.json。
#    这一步就是为了不用再手抄 url_token（它只出现在个人主页 URL 里）。
%PY% -m harvest discover --apply         # 去掉 --apply 只打印候选，不落盘
#    没实现 discover 的平台（小红书/X）仍要手填 target.id 并把 enabled 改 true，取法：
#      小红书  个人主页 https://www.xiaohongshu.com/user/profile/<id> → <id>
#      知乎    个人主页 https://www.zhihu.com/people/<url_token>（discover 已自动读，无需手填） → <url_token>
#      X       handle（不带 @）

#    手填过的平台各自登录（一条 feed 一条命令）：
%PY% -m harvest login --feed xhs-example
%PY% -m harvest login --feed twitter-example     # ⚠ X 需要系统代理已就绪

# 3) 验证登录态（只读 cookie，不访问内容页）
%PY% -m harvest check

# 4) 首轮采集（每个 feed 一次页面导航，默认每次 ≤20 条，温和起步）
%PY% -m harvest run

# 5) 给外部提供 RSS + 手机扫码
%PY% -m harvest serve --host auto   # 绑局域网可达地址；stderr 会打印 subscribe.html 的完整地址
#   想让手机也能叫电脑现采一轮，再加 --allow-commands（多一个要 token 的命令口 + /pair 配对页）
#   顺手还会用 mDNS 广播 _yueliu-relay._tcp，手机上点「搜索局域网里的电脑」就能填地址；
#   横幅会写「mDNS 已公告 <IP>:<端口>」，或写明没公告的原因（缺 zeroconf / 没局域网 IP / 注册失败）。
#   故意不广播时加 --no-mdns；--host 127.0.0.1 时根本不公告。
#   不想开服务也行：直接把 harvest/out/*.xml 文件拷走/挂静态盘

# 6) 日常：让 Windows 任务计划每 4 小时跑一次即可（内部还有每日 4 次上限兜底）
%PY% -m harvest run
```

## 扫码订阅（手机 myFeed）

`run` 或 `regen` 之后 `out/` 里除了 RSS 还有三张**静态**手机页（拷到任何静态盘都能用）：

| 文件 | 干什么 |
| --- | --- |
| `subscribe.html` | 二维码墙：整包同步一个码 + 每个**就绪**源一个码，下面是一张采集状态/健康度表 |
| `go.html?f=<id>` | 扫码后的桥接页。`f=__relay__`（或干脆不传 `f`）= 整包同步，`f=<feed id>` = 单源订阅 |
| `reader.html` | 不装 App 也能看：RSS 里的条目直接列成网页 |

**为什么二维码里编码的是 http 地址而不是 `myfeed://`**：系统相机和各家浏览器对自定义协议
的处理不一致，有的直接拒。所以码里放 `http://<本机>:8099/go.html?f=<id>`，进页面后由你点一下
「在 myFeed 中同步 / 在 myFeed 中订阅」完成跳转（浏览器要求自定义协议跳转必须有用户手势）。

App 侧收下的两条深链（见 myFeed 仓库 `data/DeepLink.kt`）：

```
myfeed://relay-sync?base=http%3A%2F%2F192.0.2.20%3A8099     整包：拉 feeds.opml 并按文件名对齐
myfeed://subscribe?url=http%3A%2F%2F…%2Fzhihu-x.xml&title=…   单源：探测一次再入库
```

`base=` 这一段**必须百分号编码**（值里带 `://` 和 `:`，不编码会被按 `?`/`&` 切 query 时切掉端口）。
开了命令口之后整包码还会多带一把钥匙：`myfeed://relay-sync?base=…&tok=…`，见下面那一节。

**换 IP 怎么办**：再扫一次整包码。OPML 里写的是**相对**地址（`xmlUrl="zhihu-x.xml"`），
App 按你这次填/扫到的基址重基，并按 `<feed id>.xml` 这个文件名对齐 —— 同名只改地址、
保留你改过的标题，不会堆出一堆永久失败的旧订阅。

**没装 qrcode 也能跑**：二维码降级成可复制的文字地址，页面顶部黄条会说明。
装一下就恢复：`./.venv/Scripts/python.exe -m pip install qrcode`（只出 SVG，不需要 Pillow）。

**地址从哪来**：`feeds.json` 的 `serve_base_url`（默认 `auto` = 自动探测本机局域网 IPv4），
优先级 `--base-url` > 环境变量 `HARVEST_BASE_URL` > `feeds.json` > `auto`。
探测不到局域网（没连 WiFi）时 auto 回落到 `127.0.0.1`，页面会直接告诉你手机扫不了。

**⚠️ 暴露面**：`serve` 是**没有任何鉴权**的只读静态目录，里面的 RSS 全是你私人订阅的内容。
`--host auto` 实际绑 `0.0.0.0`，等于同 WiFi 的人都能翻 —— 只在自己家里那套网络用；
第一次绑局域网 Windows 防火墙会弹入站规则，要不要放行是你的决定。
**mDNS 那一侧另有一条**：系统自带的「mDNS (UDP-In)」规则按程序放行且只绑 `svchost.exe`，管不到
venv 里的 `python.exe`；而本机自己收发不过防火墙，所以**在同一台电脑上搜得到，证明不了手机搜得到**。
手机第一次要搜到，得放行 UDP 5353 入站（管理员）：
`New-NetFirewallRule -DisplayName yueliu-mdns -Direction Inbound -Protocol UDP -LocalPort 5353 -Action Allow`。
公网暴露请自己加反向代理 + 鉴权，别改代码硬上。

## 手机远程控制（`serve --allow-commands`）

静态 RSS 只能让手机读**已经采好的**。这一节是反过来的那条路：手机上点一下，这台电脑去跑一轮。
默认关 —— 开了等于把「拿你的登录态去打目标站点」这个按钮交给同 WiFi 里的设备。

```powershell
%PY% -m harvest serve --host auto --port 8099 --allow-commands   # 手机浏览器开 http://<本机>:8099/pair 扫码配对
```

- **配对就是扫一次码**。token 自动存进 `harvest/state/command_token`（`out/` 之外，那个目录整个被
  HTTP 暴露着），重启 serve 不用重扫。深链多带 `&tok=`，App 扫过之后就有了这把钥匙。
- **手机能做的只有三个动作**：看这一轮谁会跑（`plan`，不碰网络）、采一轮（`run`，可指定单条）、
  重出订阅产物（`regen`，纯离线）。
- **限速、冷却、每日上限、被拦停机、登录缺失一条都不绕**。这里只是把 `harvest run` 换个人按下；
  `--force` 不在这个口上暴露 —— 绕过限速是人的决定，不该由手机上一个按钮替他做。
- **`run` 是「已受理」不是「跑完」**（一轮几十秒起步），真结果靠 `GET /command/status` 轮询；
  同时只跑一个任务，占着就回 409 而不是排队。
- **反悔**：去掉 `--allow-commands` 重启，或者删掉 `harvest/state/command_token` 再重启（旧配对立刻失效）。
  配对页 `/pair` 本身不带鉴权（先拿得到配对页才谈得上拿 token），所以这条路的边界还是那一句 ——
  **只在自家 WiFi 开**。

机器可读的字段、状态码与编码规则在 [AGENTS.md](AGENTS.md) 第 2.6 节；手机侧对应的实现与实测
记在 myFeed 仓库 `docs/crawlbase-relay.md` 追加十一。

## 保号机制（默认值，均可在 feeds.json 的 limits 里改）

| 机制 | 默认 | 说明 |
| --- | --- | --- |
| 最小采集间隔 | 4 小时/feed | 同一 feed 两次成功之间 |
| 每日上限 | 4 次/feed | 成功+失败都计入 |
| 单次条数上限 | 20 条 | 一次页面/接口至多取这么多 |
| 状态保留 | 50 条/feed | RSS 里保留的历史长度 |
| 被拦冷却 | 6 小时 | 疑似风控/挑战页后自动进冷却 |
| 当日被拦 ≥2 次 | **停机** | 必须人工 `reset` 才会再跑 |
| 未登录 | 跳过不重试 | 标记 needs_login，绝不空转轰炸 |
| 步骤节奏 | 3–8 秒随机 | 平台步骤之间的「人类停顿」 |
| 滚动 | ≤1 次 | X 主页最多往下滚一次 |

被拦/限流判定来源：bridge 信封的 `BLOCKED` / `CHALLENGE_DETECTED`、
各平台的登录墙与风控页特征（如 X 的 "Something went wrong"）。

## 命令一览

| 命令 | 作用 |
| --- | --- |
| `list` | 列出 feeds、平台、格式与当前状态 |
| `plan [--feed id] [--force]` | 不碰网络，算哪些会跑/为什么跳过 |
| `run [--feed id] [--force] [--shutdown]` | 采集一轮（自动跳过未到期/未登录/冷却中） |
| `login --feed id [--timeout s]` | 开登录页等人登录，cookie 出现即收工 |
| `check [--feed id]` | 只读 cookie 验登录态，不做页面导航 |
| `discover [--platform zhihu] [--source self|followees|both] [--limit N] [--apply]` | 自动发现订阅目标（读登录账号 + 关注列表），不用手抄 url_token |
| `reset --feed id` | 解除被拦停机/冷却（确认没被风控再用） |
| `regen [--base-url url]` | 只重生成 RSS/索引/OPML/手机三页（离线） |
| `serve [--host auto --port --base-url --no-mdns]` | 把 out/ 目录用 HTTP 提供（`--host auto` 按对外基址决定绑 `127.0.0.1` 还是 `0.0.0.0`，默认端口 8099）；出服务前自动 regen 一次。默认还会用 mDNS 广播 `_yueliu-relay._tcp`（`--no-mdns` 关掉，公告成没成功写在横幅里）。再加 `--allow-commands` 时多一个要 token 的**采集命令口**（`/command/*` + `/pair`，见上面那一节） |

stdout 恒为一个 `harvest/1` JSON 信封；退出码 `0` 成功 / `1` 运行失败 /
`2` 参数不合法 / `3` 环境缺失 / `5` 触发熔断。给其他 Agent 看的契约见
[AGENTS.md](AGENTS.md)。

## 扩展方法

**加平台**：在 `platforms/` 下新建 `douyin.py`，实现 `BasePlatform`
（必须给出 `id/domains/login_cookie_names/login_url/profile_url()/fetch()`），
文件末尾 `PLATFORM = DouyinPlatform()`。运行器自动发现，别处零改动。
解析逻辑写成纯函数（参考三个现有平台），就能进离线测试。
想让新平台支持 `harvest discover`（自动配置，用户不必手抄 id），再可选实现
`whoami(ctx)` 与 `followees(ctx, token, limit=)`，两个都返回解析好的纯字典/清单
（写法照 `platforms/zhihu.py`，对应的纯函数是 `parse_me_payload` / `parse_followees_payload`）。

**加输出格式**：在 `formats/` 下新建 `jsonfeed.py` 实现 `BaseFormat`
（`id/file_ext/render()`），末尾 `FORMAT = JsonFeedFormat()`；
在 `config.py::ALLOWED_FORMATS` 里加白名单，feeds.json 里 `"format": "jsonfeed"` 即用。

**改采集范围/节奏**：全在 `feeds.json` 的 `limits`（全局默认）与各 feed 的
`limits`（覆盖全局）里，改完 `plan --force` 看效果即可，不用动代码。

## 已知边界（诚实声明）

- 三平台的**线上解析路径还没在登录态下实测过**（配置与登录留给用户）。
  页面结构变了时的表现：抛错并记录状态，不会硬试；解析函数本身有离线测试兜底。
  首轮 `run` 后如报「没解析到任何笔记/推文」，人工开一次该主页核对结构即可，
  解析代码都在对应平台文件顶部，JS 与 Python 各一段，好改。
- `discover` 依赖站内接口 `/api/v4/me` 与 `/api/v4/members/<token>/followees`：
  只订知乎自己与关注列表，未登录时它直接报 `NEEDS_LOGIN`（退出码 3）而不是给你一份空清单。
  `--source followees --limit N` 只读第一页，不做翻页轰炸。
- X（推特）匿名直连在这台机器上超时；采集依赖你真浏览器/系统代理在线。
- 小红书新版笔记链接带 `xsec_token` 才能直达，漫游器会尽力提取并拼进链接；
  拿不到 token 时 RSS 链接可能落到主页（guid 仍然稳定，不影响订阅去重）。
- 知乎走页面内 fetch 调 `/api/v4/members/<token>/answers`（当前 v1 只做回答流，
  文章/想法是同样模式，照 zhihu.py 扩）。
- 手机扫码界面**只在离线测试里验过字节**，还没在真机上扫过（要先有一次成功的 `login` +
  `run` 才会有就绪的源可扫）。页面本身是静态 HTML，扫不开就是地址/防火墙的问题，
  不是渲染问题 —— 先看 `subscribe.html` 顶部有没有黄条。

## 测试

```bash
./.venv/Scripts/python.exe -m pytest harvest/tests -q     # 111 项离线测试，4 秒，零网络
```

二维码那三张页同样有离线测试（`tests/test_scan_portal.py`）：局域网地址用 monkeypatch 的
假 IP，断言的是「OPML 里必须是相对地址、go.html 里必须是绝对地址、二维码只给就绪的源、
`</script>` 注不进页面」。

首轮在线验证（共 5 个匿名请求，无登录态参与）：tier2 真浏览器链路 example.com 全通，
tier5 匿名 probe 若干（见上文档位记录）。

2026-09-25 追加的在线验证（同样无登录态参与）：tier2 `profile_mode=clone` 确实把日常 Edge
profile 复制进了 `.state/tier2/profile-edge`（3.3 万个文件，`du` 实测约 950MB，第一次起要几分钟，
bridge client 的 90 秒超时会报 TIMEOUT，但浏览器其实起来了）；用它访问知乎的结果是
首页跳 `/signin`、`/api/v4/me` 返回 401 `code:100` —— 说明这台机器上的 Edge 压根没登过知乎。
这份真实响应体固化成了 `tests/fixtures/zhihu_me_anon.json`，因此 `discover` 在未登录时的
行为是可测的：报 `NEEDS_LOGIN`（退出码 3），而不是给你一张空清单。
