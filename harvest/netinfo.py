"""对外可达地址：局域网 IPv4 探测与 base_url 解析。

RSS 的 atom:link、feeds.opml 的 xmlUrl、扫码界面里的深链，都必须是
**手机打得开的地址**，写死 127.0.0.1 等于导进去就永久失败。
"""

from __future__ import annotations

import socket

LOOPBACK = "127.0.0.1"


def detect_lan_ip() -> str | None:
    """本机面向局域网的 IPv4；探测不到返回 None。

    UDP connect 只设定路由、不发任何数据包，所以离线/无外网也能拿到地址。
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.05)
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
    except OSError:
        return None


def resolve_host(host: str = "auto", serve_base_url: str = "auto") -> str:
    """--host auto：基址只要不是回环，就绑 0.0.0.0 —— 同 WiFi 的手机才连得上。

    显式传了 IP（127.0.0.1 / 0.0.0.0 / 192.168.x.x）就照用，不做判断。
    """
    explicit = str(host or "").strip()
    if explicit.lower() not in ("auto", "lan", ""):
        return explicit
    raw = str(serve_base_url or "auto").strip().lower()
    if raw in ("auto", "lan", ""):
        return LOOPBACK if detect_lan_ip() is None else "0.0.0.0"
    if LOOPBACK in raw or "localhost" in raw:
        return LOOPBACK
    return "0.0.0.0"


def resolve_base_url(cfg) -> str:
    """给 RSS/OPML/二维码用的基址，形如 http://192.168.1.23:8099（无尾斜杠）。

    cfg.serve_base_url 的取值：
      auto / 空   —— 自动探测本机局域网 IPv4，探测不到退回 127.0.0.1
      192.168.1.23 —— 只给主机名，端口取 cfg.serve_port
      http://x    —— 整条照用（反代、域名、Tailscale MagicDNS 都走这种）
    """
    port = int(getattr(cfg, "serve_port", 8099) or 8099)
    raw = str(getattr(cfg, "serve_base_url", "") or "").strip()
    if raw.lower() in ("auto", "lan", ""):
        return f"http://{detect_lan_ip() or LOOPBACK}:{port}"
    if "://" in raw:
        return raw.rstrip("/")
    # 没写协议就当成「主机[:端口]」，协议按 http、端口缺省取 serve_port
    host = raw.rstrip("/")
    if ":" not in host:
        host = f"{host}:{port}"
    return f"http://{host}"
