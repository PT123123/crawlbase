---
name: crawlbase
description: >-
  Five-tier anti-bot / web-scraping capability stack — the single entry point on this machine for
  anything that involves fetching, scraping, or automating a website. Use this skill whenever a task
  requires fetching page content, scraping a site, extracting data behind a login, getting past
  anti-bot protection (Cloudflare / DataDome / Akamai), driving a real browser (Playwright / Selenium
  / Puppeteer / CDP), reusing an already-logged-in browser session, impersonating a browser TLS
  fingerprint (JA3/JA4, curl_cffi), or simulating real OS-level mouse and keyboard input. Also load
  it when the user says 抓取 / 爬虫 / 反爬 / 指纹伪装 / 自动化浏览器 / 无头浏览器 / 复用登录态 /
  模拟点击 / 模拟键鼠 / 批量下载页面. Also load it when the target is data that belongs to a real
  logged-in account (我的订单 / 我的收藏 / 个人中心 / 账单 / 账号被限制 / 风控), because tier choice
  there decides whether the user's account survives. Covers five tiers from OS-level input
  simulation down to pure-HTTP protocol fetching, all behind one identical JSON contract. The code
  lives in this repository; this skill ships inside it at skills/crawlbase/.
agent_created: true
---

# crawlbase —— 五档反爬 / 抓取能力栈

一套按「拟人程度 ↔ 效率」排梯队的网页获取能力。五档各自独立，但对外的调用契约**完全一致**，
所以调用方（另一个 Agent、脚本、CI）只需要学会一次调用方式。

**核心价值是选档**：同一个 URL，用错档要么被封、要么白等十分钟。选档判断放在本文件；
契约细节、配方、坑放在 `references/playbook.md`，不要凭记忆写参数。

## 环境（一次性）

所有调用都依赖仓库自带的虚拟环境。若仓库根下没有 `.venv`：

```powershell
powershell -ExecutionPolicy Bypass -File "<仓库根>\bootstrap.ps1"
```

先体检，确认哪档现在真的能跑 —— **任何抓取任务开始前都先跑这一条**：

```bash
python "<本 skill 目录>/scripts/cb.py" --doctor
```

`cb.py` 会自己定位仓库根（顺序：`$CRAWBASE_HOME` → 脚本各级父目录 → `~/Desktop/crawlbase`），
所以从仓库里直接跑它不需要任何配置；装在别处时设 `CRAWBASE_HOME` 即可。

`summary` 里每档是 `ready` / `not-ready`。not-ready 的档直接跳过，别去猜为什么失败。

## 调用方式

用封装脚本 `scripts/cb.py` 调用，它负责定位仓库、把子进程指向仓库自带 `.venv`，
`--key value` 自动翻译成 `--param`。也可以用任意解释器启动它，依赖不会错位。

```bash
CB="python skills/crawlbase/scripts/cb.py"      # 在仓库根下；或 $CRAWBASE_HOME 里的绝对路径

$CB --doctor                                    # 环境体检
$CB --capabilities                              # 五档全部动作与参数（权威来源）
$CB auto --url https://example.com              # 自动选档（推荐起手式）
$CB 5 fetch --url https://example.com           # 指定第 5 档抓一条
$CB 3 grab --url https://example.com --engine patchright
$CB 1 click_image --image login.png
```

`--capabilities` 是**唯一权威的动作/参数清单** —— 它由各档实现实时生成，永远比文档新。
需要某个动作的确切参数时先查它，不要照抄本文件或记忆。

## 选档

**先按风险选，再按效率选。** 第 5 / 4 / 3 档这些效率档位只对「失败只丢一个匿名 IP」的目标成立。
目标一旦绑着**真人账号**，失败的代价是账号被风控 —— 那不是换档能救回来的，只能人工解封。

所以第一句永远先问：

| 第一问 | 用哪档 |
| --- | --- |
| 数据在**真人账号**下（我的订单 / 账单 / 我的收藏 / 个人中心 / 会员权益），或目标是国内大厂风控站（美团、淘宝、京东、抖音、微信、银行、票务…）？ | **第 2 档** `real-browser`，全程当人用；直接点名 `2`，别只丢给 `auto` |
| 不涉及账号，才按下面的效率表选 | ↓ |

| 问题 | 用哪档 |
| --- | --- |
| 数据来自公开 JSON / XHR 接口，不需要 JS 渲染？ | **第 5 档** `protocol` |
| 只要静态 HTML，服务端渲染？ | **第 5 档** |
| 需要 JS 渲染，但站点反爬很弱（内部系统、自建站、测试环境）？ | **第 4 档** `standard-browser` |
| 需要 JS 渲染，站点会查 `navigator.webdriver` / `cdc_` / CDP 泄漏？ | **第 3 档** `stealth-browser` |
| 必须和「你日常那个浏览器」指纹与登录态完全一致？ | **第 2 档** `real-browser` |
| 目标极强反爬（Cloudflare BM / DataDome），或要操作非浏览器程序？ | **第 1 档** `os-sim` |
| 不知道选哪个 | `auto`（先贵后便宜 `2→3→4→5`，第一个真拿到内容的胜出；第 2 档会开真浏览器，用完自己关） |

档位别名：`1`/`os-sim`、`2`/`real-browser`、`3`/`stealth-browser`、`4`/`standard-browser`、`5`/`protocol`。

**不要因为一次失败就往上跳档。** 按这个顺序处理失败：先看返回里的 `suspicion` / `challenge`
字段判断是「被识别」还是「只是没渲染出来」；没渲染出来就重试或换 `wait_until`；确实被识别才升档。
升错档的代价是数量级的耗时（第 1 档是人的速度，且会抢走用户的鼠标键盘）。

**往「快」的方向降档同样有代价**：对带账号的目标，从第 2 档往第 5 档降 = 拿真 cookie 去打
没有 JS 签名的裸接口，结果是 403 + 给账号记一笔。宁可慢，不要降。

## 三条硬约束

1. **stdout 只输出一个 JSON 对象**，日志走 stderr。调用方可以无条件 `json.loads(proc.stdout)`。
   不要往 stdout 里混任何别的输出 —— 需要调试信息就读 stderr 或写文件。
2. **退出码语义固定**：`0` 成功 / `1` 运行失败 / `2` 请求不合法 / `3` 缺依赖 / `4` 不支持的动作 /
   `5` 被目标站点拦截。**`5` 是升档信号**，`2`/`4` 是自己写错了，别重试。
3. **账号风险优先于效率。** 拿不准会不会触发风控时，一律按「会」处理并选偏人工的档。
   一旦账号被限制，自动化解不掉，只能用户本人去验证解封 —— 这是本项目唯一不可回滚的失败。
   已经中过一次（2026-09-29，美团我的订单），不要再用同一个账号复现。

## 一些不该踩的坑

- **第 1 档会真的占用鼠标键盘**，运行期间用户无法正常操作电脑。只在用户明确知情时用，
  且优先用小 `element_size` + 短 `timeout_s` 把窗口压缩到最小。急停键 `F12`。
- **第 2 档的 `profile_mode=system` 基本不可用**：Chrome/Edge 136+ 在 profile 指向默认目录时
  会忽略 `--remote-debugging-port`。用 `persistent`（推荐）或 `clone`。
- **`auto` 从第 2 档起步**（先贵后便宜），会开一个真浏览器窗口，跑完自己关；
  `--allow-manual` 只让第 1 档（真 OS 输入，抢键鼠）兜底。带账号的目标仍建议直接点名 `2` ——
  `auto` 只判断「拿没拿到内容」，不判断「像不像人」。
- **第 2 档的 cookie / token 不要跨到第 5 档**。缺了页面 JS 现算的签名（H5guard、x-ms、sig 之类）
  就是 403，而且这类 403 会被目标记到账号头上，不是记到 IP 头上。
- **带账号的目标要按人的节奏跑**：翻页/翻页加载间隔 5~15s 随机抖动，用滚动触发页面自己的加载逻辑
  而不是程序化点击，单日配额封顶，登录态用 `snapshot` 复用而不是反复登录（频繁登录本身是风控因子）。
- **账号被限制了就停手**，别拿同一个账号再试。解封只能用户本人走验证，自动化重试只会加重。
- **跨档迁移登录态**：第 2 档 `snapshot` 导出 → 第 3/4 档 `set_cookies`；
  或第 3 档 `save_state` / `wait_for_human` 存 `storage_state` 后长期复用。
- **要看到确切参数就去跑 `--capabilities`。** 本文件故意不抄动作清单，因为抄了会过期。

## 参考文件

- `references/playbook.md` —— 调用形式（`--param` / `--request` / stdin）、错误码表、
  完整选档决策树、登录态迁移、批量与限速、代理、登录/等元素/接口逆向等配方、各档专属坑。
  **动手写调用前读它**，尤其是涉及 cookie、并发、代理的时候。
- `scripts/cb.py` —— 调用封装，支持 `--where` 打印它解析到的仓库根与解释器。
