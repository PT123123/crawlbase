# 贝壳东莞房源采集

基于本机 crawlbase 的 Patchright tier 3 和可见 Edge 浏览器，抓取东莞「普通住宅、总价≤50万元」挂牌列表。遇到验证码时停止自动采集并等待真人操作，不尝试绕过。

## 运行

在 `$env:USERPROFILE\Desktop\housing` 工作目录执行：

```powershell
& "$env:USERPROFILE\Desktop\crawlbase\.venv\Scripts\python.exe" "$env:USERPROFILE\Desktop\crawlbase\beike\collect_dongguan.py" --start-page 1 --max-pages 20 --login
```

`--start-page` 用于下一批接续页码；`--max-pages` 每批最大20页。启动 `--login` 会在可见 Edge 中打开筛选页，真人完成登录或验证后才继续。

需要累计多个批次时，把上一批最新的 `listings.json` 通过 `--merge-from` 传入；输出会按房源ID去重，并保留此前的页记录。例如：

```powershell
& "$env:USERPROFILE\Desktop\crawlbase\.venv\Scripts\python.exe" "$env:USERPROFILE\Desktop\crawlbase\beike\collect_dongguan.py" --start-page 27 --max-pages 20 --login --merge-from "data\browser-captures\beike-dongguan-<上一批时间>\listings.json"
```

## 数据与登录态

运行时工作目录设为 housing，因此原始页面证据和 CSV/JSON/报告保存在 housing 的 `data/browser-captures/beike-dongguan-<时间>/`。Edge 持久 profile 和 Playwright storage-state 保存在 housing 的 `.local/beike-profile/`，不会复制到可共享的采集目录。

入口脚本 `housing/scripts/collect-beike-dongguan.py` 仅负责转发；采集、筛选校验、分页和导出逻辑以本目录的 `collect_dongguan.py` 为准。
