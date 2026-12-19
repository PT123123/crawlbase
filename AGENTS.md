# AGENTS.md — crawlbase 调用契约

给**其他 Agent / 程序**看的。读完这份就能正确选档、正确调用、正确解释结果。

---

## 0. 三句话上手

```bash
# 1) 先看有哪几档、本机哪档能跑
python bridge.py --doctor

# 2) 先按 §1 的决策树选档（先贵后便宜），再按档调用
#    档位：1..5 或 os-sim|real-browser|stealth-browser|standard-browser|protocol
python bridge.py 2 navigate --param url=https://example.com    # 带真人账号的目标
python bridge.py 5 fetch    --param url=https://example.com    # 仅限匿名目标

# 3) 不想选档就让 auto 自己试 —— 先贵后便宜 2→3→4→5（第 2 档会开真浏览器，用完自己关）
python bridge.py auto --param url=https://example.com
```

- **stdout 恒为一个 JSON 对象**（日志走 stderr）。
- **退出码语义固定**：`0` 成功 / `1` 运行失败 / `2` 请求不合法 / `3` 缺依赖 / `4` 不支持的动作 / `5` 被拦截。
- 每档的完整动作表在同目录的 `capability.json`，也可以 `python bridge.py --capabilities` 一次拿全。

---

## 1. 选档决策树

按顺序问自己，第一个命中的就是答案 —— **先问「要不要像人」，再问「要不要效率」**：

```
目标带真人账号（我的订单 / 账单 / 我的收藏 / 个人中心 / 会员），
或国内大厂风控站（美团 / 淘宝 / 京东 / 抖音 / 微信 / 银行 / 票务）？          → 2（real-browser）
需要操作浏览器之外的原生桌面程序？                                        → 1（os-sim）
需要 JS 渲染 + 中等规模 + 无人值守，且不涉及行为分析？                       → 3（stealth-browser）
目标反爬弱 / 是内部系统 / 你在做原型验证？                                  → 4（standard-browser）
数据来自公开 JSON/XHR 接口，不需要 JS 渲染，且是**匿名**目标、要量要速度？    → 5（protocol）
以上都不合适，且目标价值极高、可以接受人肉速度？                            → 1（os-sim，兜底）
```

**先贵后便宜**：`2/1 → 3 → 4 → 5`。默认从最像人的可用档起步，
只有**确认「目标匿名 + 无风控 + 要量或要速度」**才往便宜的档降。

带账号的目标另有两条铁律：

- **直接点名 `2`，别只丢给 `auto`** —— `auto` 现在也是 `2 → 3 → 4 → 5`（先贵后便宜），
  但它只认 `ok`，不会替你判断「这次请求像不像人」、翻页节奏对不对。
- **第 2 档的 cookie / token 不许跨到第 5 档** —— 缺了页面 JS 现算的签名（H5guard、
  `x-ms`、`sig` 之类）就是 403，而这种 403 是记在**账号**头上，不是记在 IP 头上。

> 案例：2026-09-29 抓美团 `i.meituan.com/mttouch/page/order`，第 2 档首屏完全正常，
> 翻页那一下接口空/403 → **账号被限制**。指纹层没暴露，中的是账号行为层风控，换档救不回来。

### 什么时候必须升档

看响应里的这几个信号：

| 信号 | 含义 | 动作 |
| --- | --- | --- |
| 退出码 `5` | 被拦 | 升档 或 加代理 |
| `data.suspicion.blocked_likely = true`（第 5 档） | 疑似拦截 | 升到 3 或 2 |
| `data.challenge.blocked_likely = true`（第 3/4 档） | 挑战页 | 升到 2，或加 `wait_for_human` |
| `data.fingerprint.webdriver = true`（第 4 档） | 正常，第四档就这样 | 需要藏起来就换第 3 档 |
| `data.fingerprint.automationArtifacts` 非空（第 3 档） | 第三档没藏干净 | 换 `engine`，或升到第 2 档 |

### 什么时候才允许降档

降档是**提速手段**，不是默认动作。三个条件同时满足才降，少一个都停在原档：

1. 目标是**匿名**的（不带真人账号、失败只丢一个 IP）；
2. 便宜档的响应里**没有** `blocked_likely` / 挑战页 / 空 data 特征；
3. 你确实需要量或速度（否则没必要冒险）。

带账号的目标**不降档**，出现 403 / 空 data / 验证码就**停手**，不要换档重试。

---

## 2. 请求 / 响应 spec

### 请求

```json
{
  "protocol": "crawlbase/1",
  "action": "grab",
  "params": { "url": "https://example.com" },
  "artifacts_dir": "C:/tmp/out",
  "timeout_s": 60,
  "dry_run": false
}
```

CLI 等价写法：

```bash
--action grab --param url=https://example.com --param headless=false
--params '{"url":"...","headless":false}'      # 整个对象一次给
--request req.json  |  --request -             # 从文件 / stdin 读
```

`--param` 的 value 会先尝试按 JSON 解析：`true`/`false`/`123`/`[1,2]`/`{"a":1}` 都会得到原生类型，其余按字符串。

### 响应（成功）

```json
{
  "protocol": "crawlbase/1",
  "ok": true,
  "tier": 5,
  "tier_name": "protocol",
  "engine": "curl_cffi",
  "action": "fetch",
  "data": { "...": "动作产出，各 action 不同" },
  "artifacts": [{ "kind": "body", "path": "C:/.../x.html", "bytes": 559 }],
  "warnings": ["..."],
  "meta": { "elapsed_ms": 812 }
}
```

### 响应（失败）

```json
{
  "protocol": "crawlbase/1",
  "ok": false,
  "tier": 3,
  "tier_name": "stealth-browser",
  "engine": "patchright",
  "action": "grab",
  "error": {
    "code": "TIMEOUT",
    "message": "等待超时：wait_for 的表达式始终为假",
    "hint": "给该步加 \"optional\": true 可跳过",
    "detail": { "...": "可选的结构化信息" }
  },
  "meta": { "elapsed_ms": 15023 }
}
```

`artifacts[].path` 是**绝对路径**，可直接读取。默认落在 `<repo>/.artifacts/tierN/`，可用 `artifacts_dir` 或 `CRAWBASE_STATE_DIR` 改。

### 错误码 → 处理策略

| code | 建议动作 |
| --- | --- |
| `BAD_REQUEST` | 补参数后重试，别原样重发 |
| `INVALID_JSON` | 修 JSON |
| `UNSUPPORTED_ACTION` / `NOT_IMPLEMENTED` | 换动作或换档（看 `error.detail.supported`） |
| `MISSING_DEPENDENCY` / `BROWSER_NOT_FOUND` | 跑 bootstrap；或换一个引擎/档 |
| `CONNECT_FAILED` | 第 2 档：先 `action=launch`；第 5 档：检查代理/网络 |
| `TIMEOUT` | 调大 `timeout_s`；或确认选择器/表达式是否正确 |
| `TARGET_NOT_FOUND` | 元素/图片不存在 —— 先 `screenshot` 或 `content` 看看实际页面 |
| `NAVIGATION_FAILED` / `HTTP_ERROR` | 目标侧问题，重试或换档 |
| `BLOCKED` / `CHALLENGE_DETECTED` | **升档**，或加代理，或 `wait_for_human` |
| `SESSION_NOT_FOUND` | 会话/页面没建起来，先 `launch` / `open` |

---

## 3. 每档动作速查

> 完整参数说明与默认值见各档 `capability.json`；`python bridge.py --capabilities` 一次拿全。
> 所有档都自动支持 `capabilities`，以及 `--list-actions`。

### 第 1 档 `tier1_os_sim`（OS 级输入模拟，仅 Windows）

入口动作：`health` `screen_info` `sequence`

| 类别 | 动作 |
| --- | --- |
| 抓屏 | `screenshot` `pixel` `screen_info` |
| 鼠标 | `move` `click` `double_click` `right_click` `hover` `drag` `scroll` |
| 键盘 | `type`（人类节奏、支持中文/emoji） `key`（组合键） |
| 视觉 | `locate` `wait_for_image` `click_image`（定位+点击一条龙） |
| 窗口 | `window_list` `window_focus` |
| 录制 | `record` `replay` `trace_list` |

`sequence` 步骤词汇（**与其它档不同**，面向屏幕）：
`move` `click` `double_click` `right_click` `hover` `drag` `scroll` `type` `key` `sleep`
`locate` `wait_for_image` `click_image` `screenshot` `window_focus` `window_list` `pixel`

全局参数：`backend`(`native`/`pyautogui`) `seed` `element_size` `abort_check` `image_dir`

> 急停键默认 **F12**。运行期间会真实抢占鼠标键盘 —— 无人值守时别用这一档。

### 第 2 档 `tier2_real_browser_cdp`（复用真实浏览器）

```bash
python bridge.py 2 launch --param browser=edge            # 起一个带调试端口的真浏览器
python bridge.py 2 fingerprint                            # 证明这就是你日常的浏览器
python bridge.py 2 navigate --param url=https://site.com
python bridge.py 2 sequence --request steps.json          # 复用已登录的站点
```

动作：`status` `launch` `shutdown` `targets` `open` `activate` `close_tab` `navigate`
`eval` `content` `text` `screenshot` `pdf` `frames` `viewport` `click` `type` `key` `scroll`
`wait_for` `wait_for_selector` `cookies` `set_cookies` `storage` `snapshot` `fingerprint` `sequence`

关键参数：`port`(9222) `backend`(`cdp`/`playwright`) `url_contains` `title_contains` `index` `create`
`profile_mode`(`persistent`/`clone`/`system`)

`profile_mode` 取舍：
- `persistent`（默认）— 专用目录，登录一次长期有效。**推荐**。
- `clone` — 把真实 profile 的状态复制过来，继承现有登录态。
- `system` — 用真实默认 profile；Chrome/Edge 136+ 会忽略调试端口，**通常不可用**。

### 第 3 档 `tier3_stealth_browser`（伪装浏览器）

```bash
python bridge.py 3 engines                                 # 看有哪些引擎可用
python bridge.py 3 grab --param url=https://site.com \
    --param engine=patchright --param headless=false       # 主入口：抓 + 指纹自检
python bridge.py 3 check                                   # 打开检测页自证清白
python bridge.py 3 wait_for_human --param url=https://site.com/login \
    --param until_expression="document.cookie.includes('sid')"
```

主入口 `grab` 产出：`navigate` / `fingerprint` / `html` / `text` / `screenshot` / `challenge`。
引擎优先级 `auto`：`patchright > nodriver > seleniumbase > camoufox > playwright(+stealth_js)`。

其它动作：`launch` `fingerprint` `save_state` `wait_for_human` `sequence`
以及通用原子动作 `eval` `content` `text` `screenshot` `pdf` `click` `type` `key` `scroll`
`wait_for` `wait_for_selector` `cookies` `set_cookies` `storage` `viewport` `frames`

> `headless` 默认 `false`，**保持默认**。无头会让 UA 里出现 `HeadlessChrome`。

### 第 4 档 `tier4_standard_automation`（标准自动化）

```bash
python bridge.py 4 grab  --param url=https://site.com --param links=true
python bridge.py 4 batch --params '{"urls":["https://a.com","https://b.com"],"text":false}'
```

主入口 `grab` 产出：`navigate` / `html` / `text` / `title` / `links` / `screenshot` / `cookies`
`batch` 额外支持 `reuse_session` / `delay_s` / `stop_on_error`。

其它动作：`launch` `engines` `fingerprint` `save_state` `sequence` + 通用原子动作。

> `headless` 默认 `true`。指纹自检**预期** `webdriver=true` —— 不是 bug。

### 第 5 档 `tier5_protocol`（协议级）

```bash
python bridge.py 5 fetch --param url=https://api.site.com/data \
    --param impersonate=chrome131 --param headers='{"X-Token":"..."}'
python bridge.py 5 fetch_batch --params '{"urls":[...],"concurrency":4,"delay_s":0.5,"jitter_s":0.3}'
python bridge.py 5 probe --param url=https://site.com        # 只看状态码与 WAF 特征
python bridge.py 5 impersonate_targets                       # 列出可用的 TLS 指纹目标
python bridge.py 5 session_open --param session=mysite --param warmup_url=https://site.com/
python bridge.py 5 fetch --param url=https://site.com/me --param session=mysite
```

动作：`fetch` `fetch_batch` `probe` `impersonate_targets`
`session_open` `session_list` `session_show` `session_close`

`fetch` 产出关键字段：`status` `headers` `bytes` `text` `ok_status` `suspicion{blocked_likely,score,reasons}`
`fetch_batch` 产出：`total` `ok` `failed` `results[]`（保序，失败项带 `error`）

关键参数：`engine`(`auto`/`curl_cffi`/`tls_client`/`requests`/`httpx`) `method` `impersonate`
`headers` `referer` `json` `body` `params` `proxy` `timeout_s` `retries` `max_body_bytes`
`save_body` `session` `allow_redirects`
批量额外：`urls` `concurrency` `delay_s` `jitter_s` `stop_on_error`

> 会话落盘在 `.state/sessions/<id>.json`（可用 `CRAWBASE_STATE_DIR` 改），跨进程有效。

---

## 4. 跨档协作模式

### A. `auto` 自动降级（**先贵后便宜**）

```bash
python bridge.py auto --param url=https://site.com
# 内部顺序：2（launch + sequence 导航取正文） → 3 → 4 → 5（--allow-manual 才加 1 兜底）
# 第 2 档会开一个真浏览器窗口，auto 结束时自己关掉（复用已开着的浏览器则不动它）
# 返回值 meta.auto_attempts 会列出每一档每个动作的尝试结果与失败原因
```

> `auto` 只判断「拿没拿到内容」，不判断「像不像人」。带账号的目标仍建议直接点名 `2`，
> 并自己控节奏（见 §1 与 §4D）。

### B. 登录态跨档迁移

第 2 档（真人登录）→ 第 3/4 档（自动化）之间搬运会话：

```bash
python bridge.py 2 snapshot --param snapshot=site.json     # 导出 cookie + storage + UA + 时区
# 之后第 3/4 档用 storage_state 参数（Playwright 系）直接吃这份快照；
# 或者读 site.json 里的 cookies，用 set_cookies 动作注进去。
```

第 3 档也可以用 `save_state` 存 Playwright 原生的 storage_state JSON，之后 `--param storage_state=...`。

### C. 人工过验证码 / 登录

第 3 档：

```bash
python bridge.py 3 wait_for_human \
  --param url=https://site.com/login \
  --param until_expression="document.cookie.includes('sid')" \
  --param state=site.json
# 阻塞着等人；三种结束条件：表达式为真 / ready_file 出现 / 超时
```

第 2 档：`launch` 之后自己手动在浏览器里登录，再 `snapshot` 存下来。

### D. 探测 → 决定路线（**匿名目标**的标准流程）

```bash
# 0) 先问：这个目标带不带真人账号？带 → 直接 python bridge.py 2 …，跳过下面整段
# 1) 先探一下匿名目标是什么成色
python bridge.py 5 probe --param url=https://site.com

# 2) 没有挑战页特征 → 第五档批量
# 3) 有 → 第四档渲染看看；还是不行 → 第三档；再不行 → 第二档人工环境
```

### E. 一次调用做完一件事

优先用 `grab` / `batch` / `sequence`，而不是连续调多个原子动作 ——
少一次进程启动、少一次浏览器 launch，也少一次会话丢失的机会。

---

## 5. 环境变量

| 变量 | 作用 |
| --- | --- |
| `CRAWBASE_PYTHON` | bridge 调子进程时用的解释器（默认 `sys.executable`） |
| `CRAWBASE_STATE_DIR` | 状态根目录（会话、克隆 profile、storage_state）。默认 `<repo>/.state` |
| `CRAWBASE_ABORT_VK` | 第一档的急停键虚拟键码，默认 `0x7B`(F12) |
| `CRAWBASE_DEBUG` | 设为任意值 → 失败响应里带上 traceback |
| `PLAYWRIGHT_DOWNLOAD_HOST` | 浏览器下载镜像，如 `https://cdn.npmmirror.com/binaries/playwright` |
| `NODE_BIN` | Puppeteer 用的 node 路径 |

---

## 6. 自检与排障

```bash
python bridge.py --doctor        # 哪档能跑、缺什么
python selftest.py               # 离线自检（不联网、不碰桌面）
python selftest.py --live        # 加联网实测
python selftest.py --live --gui  # 加真实桌面实测（会开窗口、会动鼠标）
```

`--doctor` 的 `data.tiers[].probes` 会告诉你每个依赖在不在，`ready` 是综合判断。
`selftest.py` 的失败项会打印出具体断言的期望值与实际值。

单档排障：

```bash
python tier5_protocol/cli.py --list-actions
python tier5_protocol/cli.py --action capabilities
python tier3_stealth_browser/cli.py --action engines --pretty
python tier1_os_sim/cli.py --action health --pretty
```

---

## 7. harvest 子系统（平台采集 → RSS，保号优先）

小红书 / 知乎 / 推特的订阅采集走 `harvest/` 包，不直接用本文上面的通用档位：

```bash
PY=.venv/Scripts/python.exe
$PY -m harvest list          # feeds 与状态
$PY -m harvest plan          # 不碰网络，算谁会跑
$PY -m harvest run           # 采集一轮并刷新 RSS + OPML + 手机扫码页
$PY -m harvest serve --host auto   # 挂成 HTTP；对外基址自动用本机局域网 IP，手机扫码走它
```

- **采集档位白名单只有第 2 档**（真人浏览器 + 真人登录态）；限速、每日配额、
  被拦熔断全部内置，别绕过。stdout 是 `harvest/1` 信封，退出码含 `5=熔断触发`。
- **手机扫码界面**：`out/subscribe.html`（每源一个二维码 + 健康度）、`go.html?f=<id>`
  （扫码后的桥接页，按钮才跳 `myfeed://`）、`reader.html`（浏览器直读）。
  二维码编的是 http 地址而非自定义协议，OPML 里是**相对** `xmlUrl`（消费侧按自己填的
  基址重基），`serve_base_url` / `HARVEST_BASE_URL` / `--base-url` 决定对外基址。
  细节在 [harvest/AGENTS.md](harvest/AGENTS.md) 的 §2.5，那条是跨仓库契约。
- 契约细节：[harvest/AGENTS.md](harvest/AGENTS.md)；使用与登录流程：
  [harvest/README.md](harvest/README.md)。
