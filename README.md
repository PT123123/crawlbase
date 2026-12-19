# crawlbase

五档浏览器 / 抓取自动化能力，按「拟人程度 ↔ 效率」排成一个梯队，**每档一个独立目录，对外提供同一套调用契约**。

设计目标只有一个：让上层调用者只需回答一个问题 ——「这次任务该用哪一档」，而不用关心各档内部用什么库、怎么藏指纹、怎么绕检测。

```
第 1 档  真 OS 输入              ⭐⭐⭐⭐⭐ 拟人   ⭐        自动化   极慢   极隐蔽
第 2 档  复用你的真浏览器         ⭐⭐⭐⭐   拟人   ⭐⭐      自动化   慢     很隐蔽
第 3 档  打补丁的自动化浏览器      ⭐⭐⭐     拟人   ⭐⭐⭐    自动化   中     中等
第 4 档  标准浏览器自动化         ⭐⭐       拟人   ⭐⭐⭐⭐  自动化   快     低
第 5 档  纯协议抓取              ⭐         拟人   ⭐⭐⭐⭐⭐ 自动化   极快   极低
```

---

## 快速开始

```powershell
# Windows
.\bootstrap.ps1 -Mirror          # 建 .venv + 装依赖 + 下 Chromium + 自检
.\bootstrap.ps1 -Mirror -Full    # 再加上第三档（patchright/nodriver/seleniumbase）

# Linux / macOS / Git Bash
./bootstrap.sh --mirror
```

已经装好了就直接用：

```powershell
$PY = ".\.venv\Scripts\python.exe"

& $PY bridge.py --doctor                                     # 环境体检
& $PY bridge.py --capabilities                               # 看五档各自能干什么
& $PY bridge.py auto    --param url=https://example.com      # 自动选档：先贵后便宜 2→3→4→5（会开真浏览器，用完自己关）
& $PY bridge.py 2 navigate --param url=https://example.com   # 第二档：真浏览器（带真人账号的目标用这个）
& $PY bridge.py 5 fetch  --param url=https://example.com     # 第五档：协议级（仅限匿名目标）
```

所有命令的 stdout **只有一个 JSON 对象**，退出码语义固定 —— 见下面「统一契约」。

---

## 五档速查

> **选档顺序是「先贵后便宜」**：`2/1 → 3 → 4 → 5`。默认从最像人的档起步，
> 只有确认目标是**匿名**的、无风控、还要量或速度，才往便宜的档降。
> 完整决策树见 [AGENTS.md](AGENTS.md) §1。

| 档 | 目录 | 内核 | 何时用 | 何时别用 |
| --- | --- | --- | --- | --- |
| 1 | `tier1_os_sim/` | Win32 `SendInput` + OpenCV 模板匹配 | 强反爬只有真人操作能过；已是真人登录态；需要操作**浏览器之外**的原生程序；其他档全失败时的兜底 | 需要并行、需要高频、界面会变、不能接受抢你的鼠标 |
| 2 | `tier2_real_browser_cdp/` | Chrome/Edge `--remote-debugging-port` + CDP | **带真人账号的数据（我的订单 / 账单 / 个人中心）**；个人 / 内部工具；需要长期登录态；低频高价值；要求指纹与日常上网 100% 一致 | 服务器批量部署；高并发；无人值守长跑 |
| 3 | `tier3_stealth_browser/` | patchright / nodriver / seleniumbase / camoufox | 中等规模、需 JS 渲染、站点会检测 `navigator.webdriver` 与 CDP 泄漏 | Cloudflare Bot Management 这类做行为分析的；必须与真人浏览器同指纹的场景 |
| 4 | `tier4_standard_automation/` | Playwright / Selenium / Puppeteer | 内部系统、测试环境、反爬弱的站点、快速原型 | 任何需要「像真人」的场合 |
| 5 | `tier5_protocol/` | curl_cffi / tls-client / requests / httpx | **匿名**目标的公开 JSON/XHR 接口；大规模；不需要 JS 渲染 | 需要 JS 渲染；有验证码 / 挑战页；强反爬；**任何带真人账号的目标** |

### 每档一句实话

- **第 1 档** `SendInput` 发出去的是**真实的操作系统输入事件** —— 浏览器看到的是 `isTrusted=true` 的真鼠标，没有 CDP、没有 `navigator.webdriver`、没有自动化框架。代价是速度就是人的速度，而且脚本很脆（界面一变就失效）。
- **第 2 档** 唯一的技术代价是多了 `--remote-debugging-port`。其余一切（字体、扩展、Canvas/WebGL、时区、屏幕、Cookies、LocalStorage）都是你日常那套浏览器。**它刻意拒绝** `--enable-automation` / `--headless` / `--no-sandbox` 这类会自报家门的参数。
- **第 3 档** 是「降低被发现概率」，不是「不被发现」。真被挑战页挡住时，正解是换档或加代理，不是继续叠补丁。
- **第 4 档** 指纹自检里**预期**会看到 `navigator.webdriver=true`，这是设计如此，不是 bug。
- **第 5 档** TLS/JA3 指纹可以伪装，但行为节奏仍是程序化的；它天生打不过行为分析。

---

## 统一契约

### 调用

```bash
python <tier>/cli.py --action NAME --param k=v --param k2=v2
python <tier>/cli.py --request req.json          # 复杂参数用文件
echo '{...}' | python <tier>/cli.py --request -   # 或者 stdin
python bridge.py <1..5|别名|auto> <action> [--param k=v]
```

档位别名：`1`/`os-sim`、`2`/`real-browser`、`3`/`stealth-browser`、`4`/`standard-browser`、`5`/`protocol`。

### 响应

```json
{
  "protocol": "crawlbase/1",
  "ok": true,
  "tier": 5, "tier_name": "protocol",
  "engine": "curl_cffi",
  "action": "fetch",
  "data": { "...": "动作产出" },
  "artifacts": [{ "kind": "body", "path": "C:/.../fetch_ab12cd.html", "bytes": 559 }],
  "warnings": [],
  "meta": { "elapsed_ms": 812 }
}
```

失败时 `ok=false`，并有 `error.code` / `error.message` / `error.hint`。

### 退出码

| 码 | 含义 | 调用方该怎么办 |
| --- | --- | --- |
| 0 | 成功 | — |
| 1 | 运行失败（网络/超时/找不到目标） | 可重试；或降档 |
| 2 | 请求不合法（缺参数、JSON 语法错） | 修请求 |
| 3 | 缺依赖 / 缺浏览器 | 跑 bootstrap 或换档 |
| 4 | 该档不支持这个动作 | 看 `capability.json` 换个动作 |
| 5 | 被目标站点拦截 | **升档**（5→3→2→1）或加代理 |

### 跨档统一的 `sequence`

第二 / 三 / 四档的 `sequence` 用**同一套步骤词汇**，把一串操作压成一次调用：

```json
{
  "action": "sequence",
  "params": {
    "url": "https://example.com/login",
    "steps": [
      { "do": "wait_for_selector", "selector": "#username" },
      { "do": "type", "selector": "#username", "text": "ted", "clear": true },
      { "do": "type", "selector": "#password", "text": "***" },
      { "do": "click", "selector": "button[type=submit]", "retry": 2 },
      { "do": "wait_for", "expression": "location.pathname !== '/login'", "timeout_s": 20 },
      { "do": "content", "save": true, "label": "登录后的页面" },
      { "do": "screenshot", "full_page": true },
      { "do": "snapshot", "name": "after-login.json" }
    ]
  }
}
```

步骤词汇：`navigate` `open` `eval` `content` `text` `screenshot` `pdf` `click` `type` `key`
`scroll` `wait_for` `wait_for_selector` `cookies` `set_cookies` `storage` `sleep` `viewport`
`frames` `snapshot`。

每步可带 `label` / `retry` / `retry_delay_s` / `continue_on_error` / `optional`。
别名：`goto`→`navigate`、`js`→`eval`、`fill`→`type`、`press`→`key`、`wait`→`sleep`。

第一档的 `sequence` 面向的是**屏幕操作**，词汇不同（`click_image` / `wait_for_image` / `window_focus` …），见 `tier1_os_sim/capability.json`。

---

## 目录结构

```
crawlbase/
├─ bridge.py                 统一调度器（其他 Agent 的单一入口）
├─ selftest.py               自检：--live 联网实测，--gui 真实桌面实测
├─ bootstrap.ps1 / .sh       一键建环境
├─ common/                   公共层：契约、错误、会话协议、步骤执行器、浏览器探测
│   ├─ envelope.py            请求/响应信封 + CLI 装配
│   ├─ errors.py              稳定错误码 ↔ 退出码
│   ├─ session.py             会话协议（二/三/四档共用）
│   ├─ steprun.py             sequence 步骤执行器（二/三/四档共用）
│   ├─ pwfamily.py            Playwright/Patchright 启动并驱动
│   ├─ selenium_core.py       Selenium 通用动作
│   └─ browsers.py            浏览器探测与二进制决策
├─ tier1_os_sim/             SendInput + 人类化轨迹 + 图像匹配 + 录制回放
├─ tier2_real_browser_cdp/   真实浏览器接管（CDP 裸协议 / Playwright over CDP）
├─ tier3_stealth_browser/    四个伪装引擎统一封装
├─ tier4_standard_automation/ Playwright / Selenium / Puppeteer
├─ tier5_protocol/           协议级抓取 + TLS 指纹 + 持久会话 + 并发限速
├─ harvest/                  平台采集 → RSS（小红书/知乎/X，只走第 2 档 + 限速熔断）
└─ skills/crawlbase/         给 Agent 用的 Skill（选档判断 + 调用手册 + cb.py 封装）
```

`skills/crawlbase/scripts/cb.py` 是 `bridge.py` 的薄封装：它自己定位仓库根
（`$CRAWBASE_HOME` → 脚本各级父目录 → `~/Desktop/crawlbase`），并把子进程解释器指向仓库
自带的 `.venv`，所以可以从任意目录、用任意解释器调用。整份 Skill 目录可以直接拷到
你的 Agent 的 skills 目录下使用。

`harvest/` 的契约见 [harvest/AGENTS.md](harvest/AGENTS.md)，上手见
[harvest/README.md](harvest/README.md)。它额外产出一组**手机扫码订阅页**
（`out/subscribe.html` 二维码墙 + `go.html` 桥接页），`python -m harvest serve --host auto`
之后手机在同一 WiFi 下扫码即可，深链由安卓端 RSS 阅读器 myFeed 接收。
反方向也通：`serve --allow-commands` 会多开一个要 token 的**采集命令口**，配对之后手机上点一下
就能叫这台电脑现采一轮（限速/冷却/停机照旧生效，`--force` 不在这个口上暴露）。契约见
[harvest/AGENTS.md](harvest/AGENTS.md) 第 2.6 节。

---

## 自检

```powershell
& $PY selftest.py                # 离线（不联网、不碰桌面）
& $PY selftest.py --live         # 再加第三/四/五档的联网实测
& $PY selftest.py --live --gui   # 再加油第一/二档的真实桌面实测（会开浏览器窗口、会动鼠标）
```

`--gui` 会真的启动浏览器窗口并模拟鼠标键盘 —— 跑之前先把手从鼠标上拿开。

---

## 几个必须知道的坑

**第一档**
- 运行期间**真的占用**你的鼠标键盘，别同时手动操作。默认急停键 **F12**（可用环境变量 `CRAWBASE_ABORT_VK` 改）。
- 目标是管理员权限窗口时，本程序也必须以管理员身份运行，否则 `SendInput` 会被 UIPI 拦掉（会报 `SendInput 只发出 0/n 个事件`）。
- 高 DPI 下必须让进程「按显示器感知 DPI」，代码里已经做了（`per-monitor-v2`），否则坐标和截图会错位。
- 模板图放在 `tier1_os_sim/images/`，**只裁目标元素本身**（别带背景）。纯色模板会被自动识别并换用 SQDIFF 匹配，但仍建议用有纹理的图。
- 录制回放默认**不记录你实际打出的字符**（只记 vk 码与时间），需要文本时显式传 `record_text=true`。

**第二档**
- Chrome/Edge **136+ 会在 `--user-data-dir` 指向默认配置目录时忽略 `--remote-debugging-port`**。所以默认 `profile_mode=persistent`（专用持久化目录，登录一次长期有效）。想继承现有登录态用 `profile_mode=clone`。
- 调试端口只监听 `127.0.0.1`。**不要**改成 `0.0.0.0`，那等于把浏览器控制权公开到局域网。
- `shutdown` 是优雅退出（`Browser.close`）；个别情况下没关干净再加 `--param hard=true` 按命令行匹配端口强杀。

**第三档**
- `headless` 默认 `false`，**建议保持**。无头本身就是一个强特征（UA 里会直接出现 `HeadlessChrome`）。
- `patchright` 本身已处理 CDP 泄漏，所以默认**不再**叠 JS 补丁 —— 叠了反而可能制造新特征。
- 优先用系统里已装的 Chrome/Edge（`channel`），版本号、编解码器、字体都天然对上。
- `camoufox` 是 Firefox 分支，体积大，需单独 `python -m camoufox fetch`。

**第四档**
- Puppeteer 引擎需要先在 `tier4_standard_automation/node/` 下 `npm install`。
- `batch` 默认**每个 URL 一个独立实例**（会话隔离，慢但干净）；要省时间开 `reuse_session`。

**第五档**
- `impersonate` 目标要跟本机 curl_cffi 版本匹配，用 `--action impersonate_targets` 查（当前环境有 44 个）。
- 抓取结果里的 `suspicion` / 挑战页判定不是万能的，但足够让上游决定要不要升档。

---

## 边界

这套东西是**工程工具**：它解决的是「同一份数据，用不同的采集方式在可行性、成本、暴露面之间取舍」。

- 请遵守目标站点的 `robots.txt`、服务条款与你所在地区的法律。
- 不要用它去突破登录墙、付费墙，或对同一目标做足以构成拒绝服务的高频请求（第五档的 `delay_s` / `jitter_s` 就是为此准备的）。
- 第 1 / 2 档会操作你自己的桌面与浏览器 —— 跑之前确认不会误触什么要紧的东西。

正经用它的姿态是：**先贵后便宜** —— 默认从最像人的可用档（第 2 档）起步确认可行，
确认目标是**匿名**的、无风控、还要量或速度，才降到 4 / 5 档提速。

带真人账号的目标不要往下降档：把第 2 档的 cookie 拿到第 5 档直打接口，缺页面 JS 现算的签名
（H5guard、`x-ms`、`sig` 之类）就是 403，**而这种 403 记在账号头上**。
2026-09-29 抓美团「我的订单」就是这么把账号打到被限制的 —— 指纹没暴露，中的是账号行为层风控。
