"""局域网广播（mDNS / DNS-SD）—— 让手机不用先知道 IP 也能找到这台电脑。

手填 IP、扫二维码、adb 反代这三条路有个共同前提：**人得先知道地址**，而恰恰是 DHCP
重启就会换的那个东西。mDNS 把顺序倒过来：手机在同一个 WiFi 里问一句
「谁是 `_yueliu-relay._tcp`」，这台电脑自己答。

两个前提，缺一个手机就问不到（`serve` 的横幅会把当时状态原样报出来）：

1. 装了 `zeroconf`（`pip install zeroconf`）—— 公告由我们的进程自己在 5353 上发，
   不依赖系统服务；
2. 防火墙放进 **UDP 5353 入站**。Windows 自带的「mDNS (UDP-In)」只放行
   `svchost.exe`，python 自己监听的 5353 不在里面；而本机自己收发**不过防火墙**，
   所以「电脑上搜得到」证明不了手机搜得到。放行命令见 `FIREWALL_HINT`。

服务类型名是手机侧 `LanRules.RELAY_SERVICE_TYPE` 的契约，一边改了另一边必须跟着改
（`tests/test_mdns.py` 与手机侧的 `LanRulesTest` 钉着同一个字面量）。
"""

from __future__ import annotations

import socket
from typing import Any

from . import VERSION
from .netinfo import detect_lan_ip

#: 手机按这个类型浏览；末尾的点是 FQDN 的一部分，少了它 NSD 查不到。
SERVICE_TYPE = "_yueliu-relay._tcp.local."

#: 手机侧用来把这台机器分给「采集端」而不是「阅流电脑端」。
ROLE = "relay"

#: 给电脑端排障用的一行命令（要管理员 PowerShell，用户自己点）。
FIREWALL_HINT = (
    "New-NetFirewallRule -DisplayName yueliu-mdns -Direction Inbound "
    "-Protocol UDP -LocalPort 5353 -Action Allow"
)


def worth_announcing(host: str) -> bool:
    """绑回环时不公告：公告出去也是个手机打不开的地址，比不公告更误导人。"""
    return str(host or "").strip().lower() not in ("127.0.0.1", "localhost", "::1")


def instance_label() -> str:
    """公告里的机器名 —— 手机上显示的那一行就靠它认「是哪台电脑」。

    用主机名而不是「harvest」这种固定词：同 WiFi 里可能开着两台采集机，
    分不出谁是谁的列表等于没有列表。域名后缀砍掉，`DESKTOP-ABC.lan` 摆在手机
    上只会占掉一行的一半宽度。
    """
    raw = socket.gethostname().split(".")[0].strip()
    return raw or "harvest"


def txt_records() -> dict[str, str]:
    """TXT 里只放角色与版本。端口在 SRV 记录里、机器名在实例名里，不该再抄一遍。

    `v` 排障时有用：手机连不上时，电脑端报的版本号和手机指引里写的那套命令对不对得上，
    是「那边跑的是老 harvest」还是「网络不通」的第一条线索。
    """
    return {"txtvers": "1", "role": ROLE, "v": VERSION}


class Advert:
    """一次注册的句柄：`close()` 撤销公告并关掉 zeroconf 的套接字。

    生命周期跟着 `serve()` 的 `finally` —— serve 是长驻的，进程退出前不该把公告留着，
    否则手机列表里会有一台已经关掉的电脑。
    """

    def __init__(self, zeroconf: Any, info: Any, label: str, ip: str, port: int) -> None:
        self._zeroconf = zeroconf
        self._info = info
        self.label = label
        self.ip = ip
        self.port = port

    @property
    def endpoint(self) -> str:
        return f"{self.label} ({self.ip}:{self.port})"

    def close(self) -> None:
        # 撤销失败不该影响退出流程：进程都要走了，公告的 TTL 几十秒后自己过期
        try:
            self._zeroconf.unregister_service(self._info)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._zeroconf.close()
        except Exception:  # noqa: BLE001
            pass


def advertise(port: int) -> tuple[Advert | None, str]:
    """注册公告，返回 `(句柄, 一句话说明)`；句柄为 None 时说明里写的是**为什么没有**。

    说明文本直接进 `serve` 的横幅，所以它必须能让普通人判断下一步：缺包就写缺哪个包，
    没网就写没探测到局域网地址，而不是抛一个 traceback 把服务带走。
    """
    try:
        from zeroconf import ServiceInfo, Zeroconf
    except ImportError:
        return None, "没装 zeroconf：手机只能手填 IP 或扫码（pip install zeroconf）"

    ip = detect_lan_ip()
    if ip is None:
        return None, "探测不到局域网 IPv4：这台机器没连上能出网的 WiFi/网线"

    label = instance_label()
    info = ServiceInfo(
        SERVICE_TYPE,
        f"{label}.{SERVICE_TYPE}",
        addresses=[socket.inet_aton(ip)],
        port=port,
        properties=txt_records(),
    )
    try:
        zeroconf = Zeroconf()
    except Exception as exc:  # noqa: BLE001 —— 5353 被别人占死也不该带走 serve
        return None, f"mDNS 起不来：{type(exc).__name__}: {exc}"
    try:
        zeroconf.register_service(info)
    except Exception as exc:  # noqa: BLE001
        zeroconf.close()
        return None, f"mDNS 注册失败：{type(exc).__name__}: {exc}"
    return Advert(zeroconf, info, label, ip, port), f"mDNS 已公告 {ip}:{port}（{label}）"
