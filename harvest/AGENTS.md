# AGENTS.md — harvest 子系统调用契约

给**其他 Agent / 程序**看的。harvest 是 crawlbase 之上的「平台采集 → RSS 输出」层；
底层五档能力的调用契约见仓库根 [AGENTS.md](../AGENTS.md)，本文只写 harvest 自己的。

---

## 0. 三句话上手

```bash
# 用仓库 venv（依赖齐全）
PY=.venv/Scripts/python.exe

# 看有哪些 feed、什么状态、支持哪些平台/格式
$PY -m harvest list

# 不碰网络，算一轮谁会跑、谁被跳过、为什么
$PY -m harvest plan

# 采集一轮并刷新 RSS（自动跳过未登录/冷却中/未到期的 feed）
$PY -m harvest run

# 纯离线：重生成 RSS/OPML/手机扫码页（--base-url 覆盖对外基址）
$PY -m harvest regen

# 给手机连：--host auto 按对外基址决定绑定地址，出服务前自动 regen 一次
#            顺手用 mDNS 广播 _yueliu-relay._tcp，手机上搜得到（--no-mdns 关掉）
$PY -m harvest serve --host auto
```

- **stdout 恒为一个 JSON 对象**（`harvest/1` 信封），人类日志走 stderr。
- **退出码**：`0` 成功 / `1` 运行失败 / `2` 参数或配置不合法 / `3` 环境缺失 / `5` 触发熔断（有 feed 被拦/停机）。
- 失败信封里 `error.code` 常见：`BAD_CONFIG`（feeds.json 问题）、`RUNTIME_ERROR`、`NEEDS_LOGIN`（`discover` 时未登录，退出码 3）、
   `BLOCKED`（`discover` 遇到风控，退出码 5）。

## 1. 信封

```json
{
  "protocol": "harvest/1",
  "ok": true,
  "action": "run",
  "data": {
    "feeds": [
      {"feed": "xhs-example", "platform": "xiaohongshu", "status": "ok",
       "new_items": 3, "total_items": 23, "output": "C:/.../harvest/out/xhs-example.xml",
       "reason": "due", "would_run": true, "last_status": "ok", "known_items": 23}
    ],
    "seconds": 41.2
  },
  "meta": {"version": "0.1.0"}
}
```

`status` 取值语义：

| status | 含义 | 调用方该做什么 |
| --- | --- | --- |
| `ok` | 采集成功 | 读 `output` 指向的 RSS |
| `skipped` | 计划外跳过 | 看 `reason`：`disabled` / `interval` / `daily_cap` / `cooling` / `suspended` |
| `needs_login` | 登录态缺失 | 提示用户跑 `login --feed <id>`，**不要**反复重试 run |
| `blocked` / `suspended` | 疑似被风控 | **熔断已触发**，升档重试是大忌；等冷却或人工 `reset` |
| `error` | 运行/解析失败 | 看 `error` 字段；多为页面结构变化或环境问题 |

## 2. 命令表

| 命令 | 网络开销 | 说明 |
| --- | --- | --- |
| `list` | 无 | feeds + 平台/格式清单 + 每个状态 |
| `plan [--feed] [--force]` | 无 | 只算不跑；排第一步用这个 |
| `run [--feed] [--force] [--shutdown]` | 有 | 采集；`--force` 只豁免限速/冷却，不豁免停机与登录缺失 |
| `login --feed <id> [--timeout s]` | 有（登录页） | 弹真浏览器等人登录，cookie 出现即收工；**必须有人在场** |
| `check [--feed]` | 无页面导航 | 只读 cookie 验登录态 |
| `discover [--platform zhihu] [--source self|followees|both] [--limit N] [--apply]` | 有（站内 API） | 自动发现订阅目标并合并进 feeds.json；未登录返 `NEEDS_LOGIN`（退出码 3），`--apply` 才会写文件 |
| `reset --feed <id>` | 无 | 清除被拦停机/冷却 —— 仅在人工确认没被风控后使用 |
| `regen [--base-url]` | 无 | 离线重生成 RSS/`index.html`/`feeds.opml` + 手机侧三页 |
| `serve [--host auto --port --base-url --allow-commands --no-mdns]` | 本地监听 | 把 `out/` 挂成 HTTP；**阻塞**，所以信封在 `serve_forever` 之前就打到 stdout（`data.bind/base_url/subscribe/index`），靠 stdout 取地址的调用方不会卡住。带 `--allow-commands` 时多一个**采集命令口**（见 2.6），信封里会有 `data.commands.pair/token_source`。默认还会用 mDNS 广播 `_yueliu-relay._tcp.local.`（`--no-mdns` 关；`--host 127.0.0.1` 时不公告）——公告结果只写在 stderr 横幅里，**不进信封**，且注册失败绝不会带走服务 |

### `regen` / `serve` 的信封字段

```json
{"index": "...out/index.html", "opml": "...out/feeds.opml",
 "base_url": "http://192.0.2.20:8099",
 "pages": {"subscribe.html": "...", "go.html": "...", "reader.html": "..."},
 "subscribe": "...out/subscribe.html"}
```

`base_url` 是**这次产物的对外基址**（RSS 的 `atom:link`、`go.html` 里的绝对地址、二维码内容都从它拼），
`pages` 只给本地路径。改基址必须 `regen`（或 `serve` 自己先 regen 一次），否则二维码里还是老 IP。

## 2.5 对外基址与手机扫码（跨仓库契约）

- **基址优先级**：`--base-url` > 环境变量 `HARVEST_BASE_URL` > `feeds.json::serve_base_url` > `auto`。
  `auto` = `netinfo.detect_lan_ip()` 探测到的本机局域网 IPv4；探测不到（没连 WiFi）回落 `127.0.0.1`。
- **`--host auto` 不是「永远 0.0.0.0」**：基址是回环就绑回环，基址是可达地址才绑 `0.0.0.0`。
- **OPML 里写相对地址**（`xmlUrl="zhihu-x.xml"`），`base_url` 再怎么写都不进 OPML。
  消费侧 myFeed 会按用户填的 PC 地址重基（`RelayRules.rebaseUrl`），PC 本机浏览器按 OPML 自身地址解析；
  把局域网 IP 写死进 OPML 是 bug —— 一边填 mDNS 名、一边 DHCP 换 IP 都会错。
- **二维码编的是 `http://<base>/go.html?f=<id>`，不是 `myfeed://` 深链**（相机对自定义协议不可靠）；
  深链由页面上的按钮触发。App 侧只认 `myfeed://relay-sync?base=` 与 `myfeed://subscribe?url=&title=`。
- **只有 `enabled` 且 `out/` 里真有 XML 的 feed 才出二维码**，未就绪的只进健康度表 —— 扫出一个 404 比扫不到更糟。
- `qrcode` 不在依赖里也不会崩：二维码降级成文字地址，`subscribe.html` 顶部黄条会说明。

## 2.6 采集命令口（手机 → 电脑，跨仓库契约）

`serve --allow-commands` 才存在，**默认关**。它把「按 `harvest run`」这个按钮交到局域网里的设备手上，
所以它的每一条约束都是围绕这件事写的（实现：`harvest/command.py`，路由：`serve.py` 的
`do_GET`/`do_POST`）。

| 端点 | 方法 | 状态码 | 信封里的内容 |
| --- | --- | --- | --- |
| `/command/plan` | POST | 200 | `data.plan` = 每条 feed 一行（`feed/platform/enabled/would_run/reason/last_status/known_items`），与 CLI 的 `plan` 同一份数据 |
| `/command/run` | POST，body 可选 `{"feed":"<id>"}` | **202** 受理 | `data.accepted/job{action,feed,started_at}/next`；`started_at` 是 **epoch 秒** |
| `/command/run` | 同上 | 400 `BAD_FEED` | 配置里没这条 id —— 当场拒，`data.feeds` 附上全部 id；不留给线程去抛 KeyError |
| `/command/run` | 同上 | 409 `BUSY` | 已经有一轮在跑，`data.current` 是它那一条；**不排队** |
| `/command/regen` | POST | 200 | 与 CLI 的 `regen` 同字段（`opml/base_url/pages/...`），纯离线 |
| `/command/status` | GET | 200 | `data.running/feed/started_at/finished_at/outcome/error` |
| `/pair` | GET | 200 | 配对页：二维码 + `myfeed://relay-sync?base=…&tok=…` |
| `/command/<别的>` | POST | 404 `BAD_ACTION` | — |
| 没开命令口时任何 `/command/*` | POST | 404 `NOT_FOUND` | 「这台电脑没开命令口（serve --allow-commands）」 |
| 命令口内部异常 | — | 500 `RUNTIME_ERROR` | `类型名: 消息` |

四条不能松的：

1. **鉴权**：`Authorization: Bearer <token>`，前缀大小写敏感，比对走 `secrets.compare_digest`。
   token = `secrets.token_urlsafe(12)`，存在 **`harvest/state/command_token`**，重启复用（旧配对不失效）。
   **绝不能写进 `out/`** —— 那个目录整个被 HTTP 暴露，写进去等于 GET 一下就拿到钥匙。
   `--command-token <值>` 可临时固定一份（信封里 `token_source` 会说明是 `cli` 还是文件），
   给「两台设备要长期配着」用；默认路径不要动它。
2. **`run` 是受理不是跑完**：一轮要开调试浏览器、几十秒起步，HTTP 长连接在手机上必然被掐。
   所以 202 之后靠 `GET /command/status` 轮询；`status` 的字段是给消费侧算「在跑 / 跑完 / 失败」用的，
   不是给人读的一整段日志。
3. **一次只跑一个**：`_job_lock.acquire(blocking=False)` 拿不到就 409。排队会让手机上长得像
   「点了没反应」，也会在电脑上留下一串莫名的一轮。
4. **限速一条都不绕**：这里只是把 `harvest run` 换个人按下，`Safety.should_run` 的
   `interval/daily_cap/cooling/needs_login/suspended/disabled` 全部照旧。
   **`force` 不在这个口上暴露** —— 绕过限速是人的决定，不该由手机上一个按钮替他做。

**配对页深链的编码规则**（改了会让手机静默失败，务必照做）：

```python
link = "myfeed://relay-sync?base=" + quote(base_url, safe="") + "&tok=" + quote(token, safe="")
#  HTML 属性里再 html.escape(link, quote=True)   （`&` → `&amp;`）
#  二维码走 api.qrserver.com，所以 data= 参数还要再编一次（`%3A` → `%253A`）
```

`base` 不编码会被消费侧按 `?`/`&` 切 query 切掉端口（`http://` 里那两个字符就是分隔符）；
二维码那层少编一次，出来的图看着正常、扫出来是残缺地址。配对页**不印 token**：消费侧 myFeed
没有手填 token 的入口，印出来只是多一处可拍照的凭据；页面上要写清开关叫什么、反悔删哪个文件。

实测（2026-09-28，`serve --host 192.0.2.34 --port 8099 --allow-commands`）：`plan` 带 token
**200 / 0.10s**（24 行，含两条 `enabled=false` 的样例源），不带 token **401**，`/pair` 200 且深链
与二维码均为编码过、页面不含 token，`feeds.opml` 照旧 200。**注意这台绑的是局域网网卡，
`127.0.0.1:8099` 连不上** —— 本机自查要用那个局域网 IP，别以为服务死了。
`202 + 轮询 / 400 / 404` 是在本机另一台试验服务（`127.0.0.1:8199`）上量的，`run` 当时点的是一条
`enabled=false` 的源 —— 它会被 `Safety` 直接挡掉，不会拿登录态去打目标站点。


## 3. 安全红线（改代码前必读）

1. **采集档位白名单只有第 2 档**（`config.py::ALLOWED_TIERS`）。第四/五档对这些平台
   是「省资源换封号」，harvest 的配置层直接拒绝。要放开必须同时过一遍风控评估。
2. 限速/熔断全部落在 `harvest/state/<feed>.json`，跨进程生效 —— 别写绕过它的脚本。
3. `suspended` 状态必须人工 `reset`，`--force` 也豁免不了 —— 这是故意的。
4. cookie 只读不落盘（`include_values=False`），状态文件里没有凭据。
5. 多进程互斥锁在 `state/.run.lock`，别并发跑两个 `run`。
6. `serve` 是**无鉴权的只读静态目录**，内容是私人订阅。只在自己家里那套网络下绑局域网
   （`--host auto` 会真绑 `0.0.0.0`，Windows 防火墙入站规则要用户自己放行）；
   要往公网走就加反向代理 + 鉴权，别在 harvest 里塞「差不多得了」的口令。
   bridge 的调试端口始终只听 `127.0.0.1`，那是另一回事，别动。
   mDNS 公告同属这条暴露面：它只让局域网里的人**找到这台机器**，找到之后读的仍是同一个无鉴权目录。
   Windows 自带的「mDNS (UDP-In)」规则按程序放行且只绑 `svchost.exe`，管不到 venv 的 `python.exe`，
   所以手机第一次要搜到得放行 UDP 5353 入站（管理员，用户自己点，harvest 不自动申请）；
   本机自己收发不过防火墙，**电脑上 browse 得到不等于手机搜得到**，别拿它当验收。
7. **命令口是上面那条的一个例外开关**（2.6）。它把「拿你的登录态去打目标站点」这件事变成一次
   HTTP POST，所以：默认关；要开就在自家 WiFi 下开；`/pair` 本身**不带鉴权**（先有配对页才谈得上
   拿 token），所以任何能连上这个端口的设备都能扫码拿到 token —— 这正是「只在家里开」的理由，
   不是可以拿去公网的理由。反悔的办法是去掉开关重启，或删 `state/command_token`（旧配对立刻失效）。
   要加新动作进这个口之前，先问它会不会**绕过**第 2/3 条里的任何一条限速或停机。

## 4. 扩展点

- **平台**：`platforms/<name>.py` + 模块级 `PLATFORM = <BasePlatform 实例>`，按 `id` 自动注册。
- **格式**：`formats/<name>.py` + 模块级 `FORMAT = <BaseFormat 实例>`，
  在 `config.py::ALLOWED_FORMATS` 加白名单。
- 解析逻辑必须是**纯函数**（JS 产出 dict → FeedItem），保证能进离线测试。
- 测试：`./.venv/Scripts/python.exe -m pytest harvest/tests -q` —— 全离线，改完必跑。

## 5. 文件与目录

| 路径 | 用途 |
| --- | --- |
| `harvest/config/feeds.json` | 订阅配置（`feeds.example.json` 是模板；占位 target 自动视为未启用） |
| `harvest/state/<feed>.json` | 每个 feed 的状态：限速计数、登录标记、已见条目 |
| `harvest/out/<feed>.xml` | RSS 产物；`index.html` 与 `feeds.opml` 是给外部消费者的索引 |
| `harvest/out/subscribe.html` | 手机扫码墙（二维码 + 采集状态/健康度） |
| `harvest/out/go.html?f=<id>` | 扫码后的桥接页，`f=__relay__`/缺省 = 整包 relay 同步 |
| `harvest/out/reader.html` | 不装 App 的可读条目页 |
| `harvest/netinfo.py` | 对外基址的唯一来源（局域网 IPv4 探测 / `serve_base_url` 判定） |
| `harvest/mdns.py` | 局域网公告 `_yueliu-relay._tcp.local.`（`_tcp.local` 的 FQDN 写法）；类型名/`role`/TXT 是跨仓库契约，手机侧在 `LanRules.kt`，两边各有测试钉字面量。依赖 `zeroconf`（`harvest/requirements.txt`），缺它只降级成「手机得手填地址」 |
| `harvest/command.py` | 采集命令口：token、单飞锁、异步 run 的 job 状态、`/pair` 页渲染（2.6） |
| `harvest/state/command_token` | 命令口的钥匙（`token_urlsafe(12)`，`0600`）。**故意不在 `out/` 里**；删掉它 = 所有配对失效 |
| 环境变量 | `HARVEST_CONFIG` / `HARVEST_STATE_DIR` / `HARVEST_OUT_DIR` 可改默认位置；`HARVEST_BASE_URL` 覆盖对外基址 |
