"""手机侧产物 —— 扫码订阅界面、扫码后的桥接跳转页、手机端可读条目页。

与 rss.py 的分工：rss.py 渲染「给阅读器解析的条目流」，这里渲染
「给人看、给手机扫码用的页面」，整份配置一起出，写成静态文件进 out/。
之所以做成静态文件而不是 serve 的动态路由：拷到任何静态盘都能直接用。

二维码里编码的永远是 http 地址（go.html?f=<id>），不是 myfeed:// 深链 ——
系统相机对自定义协议的处理不一致，http 才保证扫得开；进页面后由用户点一下
按钮完成跳转（浏览器要求自定义协议跳转必须有用户手势）。深链只有两种，构造点
在 render_go 的脚本里（与 App 侧 data/DeepLink.kt 的 parse 一一对应）：
myfeed://relay-sync?base=… 与 myfeed://subscribe?url=…&title=…
"""

from __future__ import annotations

import html
import json
import time

#: go.html 里代表「整包 relay 同步」的伪 feed id
ALL_KEY = "__relay__"

_CSS = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;padding:0 16px 64px;min-height:100vh;color:#E8EEF5;
 background:linear-gradient(180deg,#102A43 0%,#0A2442 60%,#061729 100%);
 font-family:system-ui,-apple-system,"Segoe UI","Noto Sans SC",sans-serif;
 -webkit-text-size-adjust:100%}
.wrap{max-width:760px;margin:0 auto}
h1{font-size:20px;margin:24px 0 4px;letter-spacing:.3px}
h2{font-size:15px;margin:32px 0 10px;color:#9FB3C8;text-transform:none;font-weight:600}
p.sub{margin:0 0 20px;color:#9FB3C8;font-size:13px;line-height:1.7}
a{color:#7CC4FF;text-decoration:none}
a:active{opacity:.7}
.card{background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.09);
 border-radius:14px;padding:16px;margin:0 0 14px}
.row{display:flex;gap:16px;align-items:flex-start}
.qr{flex:0 0 auto;background:#fff;border-radius:10px;padding:8px;line-height:0}
.qr svg{width:132px;height:132px;display:block}
.miss{width:132px;height:132px;display:grid;place-items:center;background:rgba(255,255,255,.04);
 border:1px dashed rgba(255,255,255,.2);border-radius:10px;color:#9FB3C8;font-size:11px;text-align:center;padding:8px}
.body{flex:1 1 auto;min-width:0}
.name{font-size:15px;font-weight:600;margin:0 0 2px;word-break:break-all}
.meta{font-size:12px;color:#9FB3C8;margin:0 0 10px;line-height:1.7}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;
 background:rgba(124,196,255,.16);color:#7CC4FF;margin-right:6px}
.badge.warn{background:rgba(255,194,75,.16);color:#FFC24B}
.badge.bad{background:rgba(255,122,122,.16);color:#FF7A7A}
.badge.off{background:rgba(255,255,255,.1);color:#9FB3C8}
.acts{display:flex;flex-wrap:wrap;gap:8px;font-size:13px}
.btn{display:inline-block;padding:9px 14px;border-radius:10px;background:#1E6FB8;
 color:#fff;font-size:13px;font-weight:600;border:1px solid transparent}
.btn.ghost{background:transparent;border-color:rgba(255,255,255,.2);color:#9FB3C8;font-weight:500}
input[type=text]{width:100%;padding:8px 10px;border-radius:8px;border:1px solid rgba(255,255,255,.16);
 background:rgba(0,0,0,.25);color:#E8EEF5;font-size:12px;font-family:ui-monospace,monospace}
.note{font-size:12px;color:#9FB3C8;line-height:1.8}
.item{border-bottom:1px solid rgba(255,255,255,.07);padding:13px 0}
.item:last-child{border-bottom:0}
.item .t{font-size:15px;line-height:1.5;font-weight:500}
.item .s{font-size:12px;color:#9FB3C8;margin-top:5px;line-height:1.6;word-break:break-all}
.item p{margin:6px 0 0;font-size:13px;line-height:1.6;color:#C8D6E5;
 display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.hrow{display:flex;gap:12px;justify-content:space-between;align-items:center;
 border-bottom:1px solid rgba(255,255,255,.07);padding:9px 0}
.hrow:last-child{border-bottom:0}
.hrow b{font-weight:600;font-size:14px}
.hrow>div:last-child{flex:0 0 auto;max-width:52%}
code{font-family:ui-monospace,monospace;font-size:12px;background:rgba(0,0,0,.3);
 padding:1px 5px;border-radius:5px;word-break:break-all}
"""


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _ts(ts: float | None) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—"


def qr_svg(data: str):
    """二维码内联 SVG；qrcode 没装时返回 None（调用方降级成手输提示）。"""
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
    except ImportError:
        return None
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=6, border=2)
    qr.add_data(data)
    qr.make(fit=True)
    return qr.make_image(image_factory=SvgPathImage).to_string(encoding="unicode")


def _qr_block(data: str) -> str:
    svg = qr_svg(data)
    if svg is None:
        return (f"<div class=\"miss\">二维码不可用<br>（没装 qrcode）<br>手输：{_esc(data)}</div>")
    return f"<div class=\"qr\">{svg}</div>"


def _page(title: str, subtitle: str, body: str) -> str:
    return ("<!doctype html><html lang=\"zh-cn\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{_esc(title)}</title><style>{_CSS}</style></head>"
            f"<body><div class=\"wrap\"><h1>{_esc(title)}</h1>"
            f"<p class=\"sub\">{subtitle}</p>{body}</div></body></html>")


def _json_embed(obj) -> str:
    """嵌进 <script> 的 JSON：转义所有 < ，杜绝 </script> 提前闭合。"""
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")


def render_portal(*, base_url: str, feeds: list[dict], generated_at: float | None = None,
                  warnings: list[str] | None = None) -> str:
    """订阅界面：可扫的二维码 + 全部 feed 的采集状态与健康度。

    feeds 每项需要的键：id / title / platform / url / go_url / ready / status /
    reason / items / last_success_at / needs_login / enabled。
    ready=False（没启用或还没采出文件）的只进健康度表，不出二维码 ——
    扫进去是个 404 比扫不到更糟。
    """
    now = generated_at or time.time()
    ready = [f for f in feeds if f.get("ready")]
    parts = []

    if warnings:
        parts.append("<div class=\"card\">" + "".join(
            f"<div class=\"note\">⚠️ {_esc(w)}</div>" for w in warnings) + "</div>")

    if ready:
        parts.append(f"<h2>整包同步（{len(ready)} 个源一次到位）</h2>"
                     "<div class=\"card\"><div class=\"row\">")
        parts.append(_qr_block(f"{base_url}/go.html?f={ALL_KEY}"))
        parts.append(
            "<div class=\"body\"><p class=\"name\">整包同步 · crawlbase relay</p>"
            "<p class=\"meta\">扫码 → 点「在 myFeed 中同步」→ App 拉 feeds.opml 并按文件名对齐；"
            "那边加账号、这边换 IP，再扫一次都是同一条订阅搬了地址，不会堆重复源</p>"
            f"<div class=\"acts\"><a class=\"btn ghost\" href=\"feeds.opml\">下载 OPML</a>"
            f"<a class=\"btn ghost\" href=\"reader.html\">浏览器直接看</a>"
            "</div></div></div></div>")

        parts.append("<h2>单个订阅</h2>")
        for f in ready:
            parts.append("<div class=\"card\"><div class=\"row\">")
            parts.append(_qr_block(f.get("go_url") or f"{base_url}/go.html?f={f['id']}"))
            parts.append(
                f"<div class=\"body\"><p class=\"name\">{_esc(f.get('title') or f['id'])}</p>"
                f"<p class=\"meta\">{_esc(f.get('platform'))} · {f.get('items', 0)} 条 · "
                f"上次成功 {_esc(_ts(f.get('last_success_at')))}<br>{_status_badges(f)}</p>"
                f"<div class=\"acts\">"
                f"<a class=\"btn ghost\" href=\"{_esc(f.get('url'))}\">RSS 直链</a>"
                f"<a class=\"btn ghost\" href=\"{_esc(f.get('go_url'))}\">跳转页</a>"
                "</div></div></div></div>")
    else:
        parts.append("<div class=\"card\"><p class=\"meta\">还没有能订阅的源："
                     "配好 target、<code>login</code> 再 <code>run</code> 一轮，"
                     "RSS 文件出现了这里才会有二维码。</p></div>")

    parts.append("<h2>采集状态与健康度</h2><div class=\"card\">")
    parts.append("".join(
        f"<div class=\"hrow\"><div><b>{_esc(f.get('title') or f['id'])}</b>"
        f"<div class=\"meta\" style=\"margin:2px 0 0\">{_esc(f.get('platform'))} · "
        f"{f.get('items', 0)} 条 · 成功 {_esc(_ts(f.get('last_success_at')))}</div></div>"
        f"<div style=\"text-align:right\">{_status_badges(f)}</div></div>"
        for f in feeds))
    parts.append("</div>")

    parts.append(
        f"<div class=\"card\"><div class=\"note\">对外基址 <b>{_esc(base_url)}</b><br>"
        "手机要和这台电脑在同一个 WiFi，且服务绑到局域网："
        "<code>python -m harvest serve --host auto</code><br>"
        "Windows 第一次监听会弹防火墙询问，要点允许；换网改了 IP 之后 <code>regen</code> 一次，"
        f"二维码里的地址才会跟着变。<br>生成于 {_esc(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)))}"
        "</div></div>")

    return _page("crawlbase harvest — 扫码订阅",
                 "下面每个二维码用手机相机扫，扫完在页面里点一下即可进 myFeed。",
                 "".join(parts))


def _status_badges(f: dict) -> str:
    if not f.get("enabled", True):
        return "<span class=\"badge off\">未启用</span>"
    status = str(f.get("status") or "never")
    cls = "badge" if status == "ok" else "badge bad"
    if status in ("needs_login", "never", "skipped"):
        cls = "badge warn" if status == "needs_login" else "badge off"
    reason = str(f.get("reason") or "").strip()
    text = status if not reason else f"{status}｜{reason}"
    return f"<span class=\"{cls}\">{_esc(text[:120])}</span>"


def render_go(*, base_url: str, feeds: list[dict], opml_url: str) -> str:
    """扫码落点：按 ?f= 取出对应源，给出进 App 的按钮与手输兜底。

    `f=__relay__` 走 myFeed 的 relay 同步（它会自己去拉 opml_url），
    单个源走 subscribe（App 内 probe 通过才落库）。
    """
    manifest = {str(f["id"]): {"title": str(f.get("title") or f["id"]), "url": str(f.get("url"))}
                for f in feeds}
    manifest[ALL_KEY] = {"title": "整包同步（relay）", "url": opml_url,
                         "base": base_url, "relay": True}
    body = (
        "<div class=\"card\" id=\"pick\"><p class=\"meta\">正在识别要订阅的内容…</p></div>"
        "<div class=\"card\"><p class=\"name\">手动方式</p>"
        "<div class=\"acts\"><a class=\"btn ghost\" id=\"raw\" href=\"#\">原始地址</a>"
        f"<a class=\"btn ghost\" href=\"subscribe.html\">返回二维码页</a></div>"
        "<p class=\"meta\" style=\"margin-top:10px\" id=\"copyhint\">地址（点一下即全选，"
        "可粘进 myFeed 的添加订阅源）：</p>"
        "<input type=\"text\" id=\"copy\" readonly></div>"
        "<script>"
        f"var M={_json_embed(manifest)};"
        "var k=new URLSearchParams(location.search).get('f')||'" + ALL_KEY + "';"
        "var e=M[k]||M['" + ALL_KEY + "'];"
        "var app=e.relay?('myfeed://relay-sync?base='+encodeURIComponent(e.base))"
        ":('myfeed://subscribe?url='+encodeURIComponent(e.url)+'&title='+encodeURIComponent(e.title));"
        # 全程 textContent/setAttribute 装配，标题里有尖括号也不会变成标记
        "var pick=document.getElementById('pick');pick.textContent='';"
        "var h=document.createElement('p');h.className='name';h.textContent=e.title;pick.appendChild(h);"
        "var m=document.createElement('p');m.className='meta';"
        "m.textContent='扫码已进入，点下面的按钮在 myFeed 里确认。';pick.appendChild(m);"
        "var a=document.createElement('div');a.className='acts';"
        "var b=document.createElement('a');b.className='btn';b.href=app;"
        "b.textContent=e.relay?'在 myFeed 中同步':'在 myFeed 中订阅';"
        "a.appendChild(b);pick.appendChild(a);"
        "document.getElementById('raw').href=e.url;"
        "document.getElementById('copy').value=e.relay?e.base:e.url;"
        "if(e.relay)document.getElementById('copyhint').textContent="
        "'PC 地址（myFeed 的设置页里填的就是它，长按可复制）：';"
        "document.getElementById('copy').addEventListener('click',function(){this.select();});"
        "</script>")
    return _page("crawlbase harvest — 订阅跳转", "手机与这台电脑在同一局域网时有效。", body)


def render_reader(*, feeds: list[dict], generated_at: float | None = None) -> str:
    """手机端可读的条目页：不装阅读器也能直接在浏览器里看抓到的内容。"""
    total = sum(len(f.get("feed_items") or []) for f in feeds)
    parts = []
    for f in feeds:
        items = f.get("feed_items") or []
        if not items:
            continue
        parts.append(f"<div class=\"card\" id=\"f-{_esc(f['id'])}\">"
                     f"<p class=\"name\">{_esc(f.get('title') or f['id'])}</p>"
                     f"<p class=\"meta\">{_esc(f.get('platform'))} · {len(items)} 条 · "
                     f"上次成功 {_esc(_ts(f.get('last_success_at')))}</p>")
        for it in items:
            link = it.get("url") or "#"
            parts.append(
                "<div class=\"item\">"
                f"<a class=\"t\" href=\"{_esc(link)}\">{_esc(it.get('title') or '（无标题）')}</a>"
                f"<div class=\"s\">{_esc(it.get('author') or '')} {_esc(_ts(it.get('published_at')))}</div>"
                f"<p>{_esc((it.get('content_text') or '')[:400])}</p></div>")
        parts.append("</div>")
    if not parts:
        parts.append("<div class=\"card\"><p class=\"meta\">还没有条目：先 login 再 run。</p></div>")
    parts.append(f"<div class=\"card\"><div class=\"note\">共 {total} 条 · "
                 f"<a href=\"subscribe.html\">返回二维码页</a> · "
                 f"生成于 {_esc(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(generated_at or time.time())))}"
                 "</div></div>")
    return _page("crawlbase harvest — 条目", "静态快照，regen 时刷新。", "".join(parts))


def render_pages(*, base_url: str, feeds: list[dict], generated_at: float | None = None,
                 warnings: list[str] | None = None) -> dict[str, str]:
    """一次出齐手机侧三页，返回 文件名 → 内容。base_url 不带尾斜杠。

    go.html?f= 的键名约定与 OPML 绝对地址只在这里出现，使用方不必懂 URL 结构。
    """
    rows = [{**f, "go_url": f"{base_url}/go.html?f={f['id']}"} for f in feeds]
    submittable = [f for f in rows if f.get("ready")]
    return {
        "subscribe.html": render_portal(base_url=base_url, feeds=rows,
                                        generated_at=generated_at, warnings=warnings),
        "go.html": render_go(base_url=base_url, feeds=submittable,
                             opml_url=f"{base_url}/feeds.opml"),
        "reader.html": render_reader(feeds=rows, generated_at=generated_at),
    }
