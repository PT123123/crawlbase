# crawlbase 调用手册

`SKILL.md` 只讲选档。本文件是动手写调用时要查的东西。**动作与参数以 `--capabilities` 的实时输出为准**，
本文件不重复抄全量清单，只讲调用形式、语义、配方与坑。

---

## 1. 三种调用形式

```bash
CB="python skills/crawlbase/scripts/cb.py"      # 仓库根下运行；见 SKILL.md 的仓库根解析顺序

# (a) 逐参数 —— 最常用。值会被自动尝试 JSON 解析
$CB 5 fetch --url https://example.com --impersonate chrome131 --timeout_s 20

# (b) 请求文件 —— 参数多 / 要复用 / 要留痕时
$CB 4 grab --request req.json

# (c) stdin —— 上游程序拼请求时
echo '{"url":"https://example.com","links":true}' | $CB 4 grab --request -
```

请求文件的形态：

```json
{ "action": "grab", "params": { "url": "https://example.com", "wait_until": "networkidle" } }
```

`--param` 的值按 JSON 解析，所以 `--limit 10` 是数字、`--save_body false` 是布尔、
`--headers {"A":"B"}` 是对象。想要字面量字符串就加引号：`--text '"123"'`。

通用开关（任意档可用）：

| 开关 | 作用 |
| --- | --- |
| `--list-actions` | 该档的动作清单 |
| `--pretty` | 缩进输出，人看用 |
| `--dry-run` | 只校验请求合法性，不执行 |
| `--artifacts-dir` | 指定截图/落盘产物的目录 |

## 2. 响应信封与退出码

成功：

```json
{"protocol":"crawlbase/1","ok":true,"tier":5,"action":"fetch",
 "data":{"status":200,"text":"...","headers":{...}},"meta":{"elapsed_ms":840}}
```

失败：

```json
{"protocol":"crawlbase/1","ok":false,
 "error":{"code":"BLOCKED","message":"...","hint":"..."}}
```

| 错误码 | 退出码 | 含义 | 该怎么办 |
| --- | --- | --- | --- |
| — | `0` | 成功 | 读 `data` |
| `BAD_REQUEST` | `2` | 参数缺失/类型错/档位名不认识 | 改调用，别重试 |
| `UNSUPPORTED_ACTION` | `4` | 该档没这个动作 | 查 `--list-actions`，或换档 |
| `MISSING_DEPENDENCY` | `3` | 缺 Python 包 / 缺浏览器 / 缺 Node 依赖 | 跑 `bootstrap.ps1`，或换 ready 的档 |
| `BLOCKED` | `5` | 被目标站点拦截（挑战页 / 验证码 / 429） | **升档**，或加代理 |
| `RUNTIME_ERROR` | `1` | 其它运行期失败 | 读 stderr；可原样重试一次 |

判断「被拦截」不要只看退出码 —— 第 3/5 档在 `ok:true` 的情况下也会返回可能是挑战页的内容，
必须额外看 `data` 里的判定字段。**`blocked_likely` 才是结论，`score` 只是严重度**：

- 第 5 档：`data.suspicion = {blocked_likely, score, reasons}`。
  `reasons` 里出现 `cloudflare` 只是响应头 `server: cloudflare` 的痕迹（几乎每个 CF 站点都有），
  `score=1` 属于噪声，**不是被拦**；`blocked_likely=true` 或出现验证码类 reason 才要处理。
- 第 3 档：`data.challenge = {blocked_likely, score, markers, text_len}`。
  `text_len` 是服务端渲染出来的可见文本长度 —— 页面正常时它应该是个像样的数字，
  接近 0 基本说明拿到的是空壳/挑战页。

### 响应结构速查

第 3/4 档 `grab` 与第 5 档 `fetch` 的 `data` 形状（省得靠猜）：

| 路径 | 内容 |
| --- | --- |
| `data.navigate.{url,status,waited,title}` | 第 3/4 档：导航结果 |
| `data.html.{bytes,preview,path}` | HTML 的体积 / 前 N 字符预览 / 落盘路径 |
| `data.text.{chars,content,path}` | innerText |
| `data.challenge.*` / `data.suspicion.*` | 见上 |
| `data.fingerprint.*` | UA / webdriver / 时区 / 屏幕 / WebGL / `automationArtifacts` |
| `data.seconds`（3/4 档）、`data.elapsed_ms`（5 档） | 该动作耗时 |
| 顶层 `engine` / `tier` / `tier_name` / `meta.elapsed_ms` / `artifacts[]` | 谁干的、花了多久、产物在哪 |

`artifacts[]` 是本次落盘的产物清单 —— 要拿内容优先读这里给出的**文件路径**，
而不是把 `html.preview` 当正文用（preview 是截断的）。

## 3. 选档决策树（详细）

### 3.0 第一问：这个目标带不带真人账号？

下面的整棵树都是给**匿名目标**用的。目标带着真人账号时（我的订单 / 账单 / 个人中心 / 会员权益），
或者站点是国内大厂风控体系（美团、淘宝、京东、抖音、微信、银行、票务…），**先跳过整棵树直接走第 2 档**：

```bash
$CB 2 launch                      # 真浏览器 + 真 profile，端口 9222
$CB 2 navigate --url "https://i.meituan.com/mttouch/page/order?..."
$CB 2 sequence --steps '[{"do":"scroll","delta_y":600},
  {"do":"wait_for","expression":"document.querySelectorAll('.c-order-list-item').length>20","timeout_s":20}]'
$CB 2 snapshot --snapshot site.json    # 登录态存下来，后续复用，别反复登录
```

理由是**账算得不一样**：

| | 匿名目标 | 带账号目标 |
| --- | --- | --- |
| 失败代价 | 丢一个 IP，换代理/等冷却 | **账号被限制，只能人工解封** |
| 该优化什么 | 速度、并发 | 请求是否像人、节奏、签名是否由页面 JS 现算 |
| `auto`（2→3→4→5） | 合适 | 能用，但仍建议直接点名 `2` —— auto 只判断 ok，不判断像不像人 |
| 能不能往下降档 | 能 | **不能**（见下） |

**带账号的目标不许往下降档**：把第 2 档的 cookie 拿到第 5 档直打接口，缺页面 JS 现算的签名
（H5guard、`x-ms`、`sig` 之类）就是 403，而这类 403 是记在**账号**头上的，不是记在 IP 头上。

**已经中过一次**（2026-09-29）：美团 `i.meituan.com/mttouch/page/order`，第 2 档真浏览器，
首屏 20 条完全正常（真 Edge UA、H5guard `dfpId` 正常下发、`isLogin=true`），翻页那一下
接口空/403 → **账号被限制**。指纹层根本没暴露，中的是账号行为层风控 —— 换档救不回来。
所以带账号的目标，宁可慢也按下面这套跑：

- 翻页间隔 5~15s 随机抖动，单日配额封顶；
- 用**滚动**触发页面自己的加载逻辑，别程序化点击「加载更多」；
- 让页面自己的 JS 发数据请求，不要自己拼请求重放；
- 登录态 `snapshot` 复用，别反复登录；
- 出现 403 / 空 data / 验证码 → **立刻停手**，不要换档重试。

### 3.1 匿名目标的树

```
数据在公开接口里？（F12 Network 里有 XHR/JSON）
├─ 是 → 第 5 档 fetch。最快最省，能上并发。
│        接口没逆向出来？先第 4 档 eval 抓 window.__DATA__ 之类，或在页面里跑请求。
└─ 否（要 JS 渲染 / 要静态 HTML）
   └─ 只要静态 HTML 且站点不设防 → 第 5 档（服务端渲染站点直接 fetch 就有内容）
      └─ 需要 JS 渲染
         └─ 站点有 Cloudflare / DataDome / Akamai / 指纹检测？
            ├─ 没有（内部系统、自建站、测试环境、反爬弱的公开站）
            │   → 第 4 档 grab
            ├─ 有，但只是查 navigator.webdriver / cdc_ 这类静态特征
            │   → 第 3 档 grab（引擎 auto，默认挑 patchright）
            ├─ 有，且必须与「用户日常浏览器」完全同指纹 / 复用现有登录态
            │   → 第 2 档（launch → navigate → 抓）——需要用户机器上有开着的窗口
            └─ 有，且做行为分析（mouse/scroll/JS challenge 混合）
                → 第 1 档（真 OS 输入）—— 慢、会抢键鼠、要用户知情
```

补充规则：

- **`auto` 只是「换个档再试」**，不做内容质量与风控判断。链路是**先贵后便宜**
  `2 launch+sequence → 3 grab → 4 grab → 5 fetch`，加 `--allow-manual` 才把第 1 档（抢键鼠）放最后兜底。
  第 2 档会开一个真浏览器窗口，auto 跑完自己关（复用已开的浏览器则不动它）。
  它返回的 `meta.auto_attempts` 能看到每档每个动作为什么失败，`meta.chosen_tier` 是最终胜出的档 ——
  排查时先看这两个字段。
- **失败后先诊断再升档**。`data.text.chars` 接近 0、或正文含 `cf-chl` / `Just a moment` /
  `captcha` 字样 → 是「被识别」，升档或加代理；正文有内容但缺目标元素 → 是「没渲染完 / 选择器不对」，
  这类升档没用，该调 `wait_until` / `wait_for_selector` / `settle_s`。
- **升档的代价**：第 5 档每秒几十上百请求 → 第 4 档每页 1~3 秒 → 第 3 档每页 3~10 秒 →
  第 2 档要人工环境 → 第 1 档是人的速度（还有脆性）。能第 5 档解决就别用第 3 档。
  **但这句只对匿名目标成立** —— 带账号的目标风险方向是反的：越快越危险，默认停在第 2 档。

## 4. 跨档迁移登录态

登录这件事只做一次，然后复用。三条路，按「稳定度 × 自动化程度」排：

| 办法 | 怎么做 | 适用 |
| --- | --- | --- |
| **storage_state 复用**（第 3/4 档推荐） | 第 3 档 `wait_for_human --save_state_after true`，人工登录一次存 `storage_state`；之后 `--storage_state` 直接用 | 长期无人值守跑同一站点 |
| **cookie 迁移** | 第 2 档 `snapshot` 导出 → 第 3/4 档 `set_cookies` 灌入 | 已有日常浏览器登录态，想搬到自动化环境 |
| **持久化 profile** | `--user_data_dir` 指到固定目录，第一次人工登录，之后长期有效 | 第 2/3 档，需要 localStorage 也一起留 |

第 5 档另有自己的 cookie jar：`session_open` 建会话 → `fetch --session <id>` →
跨进程落盘在 `.state/sessions/<id>.json`，`session_close` 删。注意 `session_show` 只显示
cookie 值的长度，不打印明文。

## 5. 配方

**抓一条公开页（先试最便宜的路）**

```bash
$CB 5 fetch --url https://example.com/api/list --impersonate chrome131
```

**JS 渲染页面 + 等元素 + 落盘**

```bash
$CB 4 grab --url https://example.com/list --wait_until networkidle \
  --wait_for_selector ".item" --links true --preview_chars 2000
```

**要过指纹检测的页面**

```bash
$CB 3 grab --url https://example.com --engine patchright --settle_s 3 --cookies true
```

**批量抓（第 5 档，带并发与限速）**

```bash
$CB 5 fetch_batch --urls '["https://a.com/1","https://a.com/2"]' \
  --concurrency 4 --delay_s 0.5 --jitter_s 0.3 --session mysite
```

第 4 档的 `batch` 是浏览器批量：默认**每个 URL 一个新实例**（会话隔离，但慢）；
省时间就 `--reuse_session true`，代价是 cookie 会串。

**先探测存活再看正文**

```bash
$CB 5 probe --url https://example.com          # 只拿状态码/响应头，判断 WAF
$CB 5 impersonate_targets                      # 本机 curl_cffi 支持的指纹目标
```

**传代理**

```bash
$CB 5 fetch --url https://example.com --proxy socks5://127.0.0.1:1080
$CB 3 grab  --url https://example.com --proxy http://user:pass@host:8080
```

**在页面里跑 JS 取数据（第 2/3/4 档通用逃生舱）**

```bash
$CB 3 eval --url https://example.com --expression "document.querySelector('#id').innerText"
```

**表单登录（第 2 档，复用真浏览器）**

```bash
$CB 2 launch --url https://site.com/login
$CB 2 type --selector "#user" --text "your-login-name"
$CB 2 type --selector "#pass" --text "..." 
$CB 2 click --selector "button[type=submit]"
$CB 2 wait_for_selector --selector ".avatar" --state visible
$CB 2 snapshot --snapshot mysite.json       # 把登录态存下来给第 3/4 档用
```

多步操作用 `sequence` 一次调用完成，避免反复握手（第 1~4 档都支持）：

```bash
$CB 3 sequence --steps '[{"do":"navigate","url":"https://s.com/login"},
  {"do":"type","selector":"#u","text":"your-login-name"},
  {"do":"click","selector":"#go"},
  {"do":"wait_for_selector","selector":".ok","timeout_s":20}]'
```

单步支持 `retry` / `retry_delay_s` / `continue_on_error` / `label`。

## 6. 各档专属坑

**第 1 档 os-sim**

- 真的占用鼠标键盘；**用之前必须让用户知情**。急停 `F12`（可用 `CRAWBASE_ABORT_VK` 改）。
- 目标若是管理员权限窗口，本程序也要以管理员身份运行，否则 `SendInput` 被 UIPI 拦掉。
- 模板图放 `tier1_os_sim/images/`，PNG、只裁目标元素本身、**不要用纯色图**（见下）。
- 纯色模板会让 OpenCV 的 `TM_CCOEFF_NORMED` 分母趋零 → 满屏噪声。实现里检测到模板方差 < 2
  会自动切 `TM_SQDIFF_NORMED`，但**有纹理的模板定位质量仍然明显更好**，优先选有纹理的。
- 浏览器内容坐标要用 `window_focus` 返回的**客户区矩形**做基准，不要用整窗矩形（差一个标题栏高度）。

**第 2 档 real-browser**

- `profile_mode=system` 基本不可用：Chrome/Edge 136+ 在 profile 指向默认目录时忽略
  `--remote-debugging-port`。用 `persistent`（推荐）或 `clone`。
- `launch` 会拒绝 `--enable-automation` / `--headless` / `--no-sandbox` 等会暴露身份的参数，
  别试图塞进 `extra_args`。
- 调试端口只监听 `127.0.0.1`，**不要改成 `0.0.0.0`**（等于把浏览器控制权放上局域网）。
- 一个窗口同一时刻只能做一件事；浏览器被用户关掉任务就断了。

**第 3 档 stealth-browser**

- `headless` 默认 `false` 且**强烈建议保持有头** —— 无头本身就是强特征。
- `patchright` 已自行处理 CDP 泄漏，**不要再叠 JS 补丁**，叠了反而制造新特征。
- `camoufox` 是 Firefox 分支，体积大，用前要 `python -m camoufox fetch`。
- `nodriver` 的 `evaluate` 返回 CDP 深序列化结构，实现里已由 `_unwrap_cdp()` 还原；
  如果自己直接调 nodriver API，必须自己解一层 `[['k', {'type','value'}]]`。
- 伪装是「降低被发现概率」，不是「不被发现」。被挑战页挡住时正解是换档或加代理，不是继续加补丁。

**第 4 档 standard-browser**

- 指纹自检**预期**会看到 `navigator.webdriver=true` 和 `cdc_` 属性 —— 这是设计如此，不是 bug。
  想看不到就该换第 3 档。
- 默认无头、默认框架自带 Chromium；要更像样可以 `--browser edge` 走系统 Edge。
- `puppeteer` 引擎需要先在 `tier4_standard_automation/node` 下 `npm install`。

**第 5 档 protocol**

- `impersonate` 目标要和本机 curl_cffi 版本匹配，用 `impersonate_targets` 查，别硬编码。
- TLS 指纹可以伪装，**行为节奏仍然是程序化的** —— 对 Cloudflare Bot Management 这类行为分析无效。
- `save_body` 默认 `true`（文本类）；大响应会被 `max_body_bytes`（默认 8MB）截断，需要全量就调大。

## 7. 环境与依赖

```powershell
# 首次 / 重建
powershell -ExecutionPolicy Bypass -File "<仓库根>\bootstrap.ps1"
```

已知的环境事实（重装时省时间）：

- Playwright 官方 CDN 在本机直连失败，必须设
  `PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright`（bootstrap 已带）。
- pip 走 `https://pypi.tuna.tsinghua.edu.cn/simple` 明显更快。
- 第三/四档优先用系统已装的 Chrome/Edge，而不是框架自带 Chromium —— 具体哪个在装哪个
  以 `--doctor` / `engines` 的实测结果为准，`--browser auto` 会自动落到可用那个。

自检（改完代码或换机器后跑）：

```bash
python "<仓库根>/selftest.py"            # 离线，47 项，不碰网络
python "<仓库根>/selftest.py" --live     # 加第 3/4/5 档联网实测
python "<仓库根>/selftest.py" --live --gui   # 再加第 1/2 档（会弹窗、抢键鼠）
```
