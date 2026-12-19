"""mDNS 公告的契约测试 —— 全程不发真包。

服务类型名和 TXT 角色是**跨仓库契约**：手机侧 `LanRules.RELAY_SERVICE_TYPE` 写的是同一个
字面量。这里钉住它，是为了让「一边改了」在 CI 就红，而不是等到手机上「搜不到电脑」才发现。
"""

from __future__ import annotations

import socket
import sys
import types

import pytest

from harvest import mdns
from harvest.serve import _banner


class _FakeServiceInfo:
    def __init__(self, type_, name, addresses=None, port=0, properties=None):
        self.type, self.name = type_, name
        self.addresses, self.port, self.properties = addresses, port, properties


class _FakeZeroconf:
    registered: list = []
    unregistered: list = []
    closed: int = 0

    def register_service(self, info):
        type(self).registered.append(info)

    def unregister_service(self, info):
        type(self).unregistered.append(info)

    def close(self):
        type(self).closed += 1


@pytest.fixture
def fake_zeroconf(monkeypatch):
    module = types.ModuleType("zeroconf")
    module.ServiceInfo = _FakeServiceInfo
    module.Zeroconf = _FakeZeroconf
    monkeypatch.setitem(sys.modules, "zeroconf", module)
    _FakeZeroconf.registered, _FakeZeroconf.unregistered = [], []
    _FakeZeroconf.closed = 0
    return _FakeZeroconf


def test_service_type_is_the_phone_contract():
    # 手机侧 LanRulesTest 钉的是同一个串，改名必须两边一起改
    assert mdns.SERVICE_TYPE == "_yueliu-relay._tcp.local."
    assert mdns.ROLE == "relay"


def test_txt_carries_only_role_and_version():
    txt = mdns.txt_records()
    assert txt["role"] == "relay" and txt["txtvers"] == "1"
    assert txt["v"] == mdns.VERSION
    # 端口在 SRV 里、机器名在实例名里：TXT 再抄一遍就会有两份互相打架的事实
    assert "port" not in txt and "label" not in txt


@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", False), ("localhost", False), ("::1", False),
    # 空串在 http.server 里就是「所有网卡」，手机打得开，所以该公告
    ("", True), ("0.0.0.0", True), ("192.168.0.21", True),
])
def test_only_announce_when_reachable_from_lan(host, expected):
    assert mdns.worth_announcing(host) is expected


def test_missing_zeroconf_degrades_without_killing_serve(fake_zeroconf, monkeypatch):
    monkeypatch.setitem(sys.modules, "zeroconf", None)   # import 时抛 ImportError
    advert, note = mdns.advertise(8099)
    assert advert is None
    assert "zeroconf" in note and "pip install zeroconf" in note


def test_no_lan_ip_says_so(fake_zeroconf, monkeypatch):
    monkeypatch.setattr(mdns, "detect_lan_ip", lambda: None)
    advert, note = mdns.advertise(8099)
    assert advert is None and "局域网" in note


def test_registers_hostname_on_detected_ip(fake_zeroconf, monkeypatch):
    monkeypatch.setattr(mdns, "detect_lan_ip", lambda: "192.168.0.21")
    monkeypatch.setattr(mdns.socket, "gethostname", lambda: "DESKTOP-PROBE.lan")
    advert, note = mdns.advertise(8099)

    assert advert is not None and note.startswith("mDNS 已公告")
    info = fake_zeroconf.registered[0]
    assert info.name == f"DESKTOP-PROBE.{mdns.SERVICE_TYPE}"
    assert info.addresses == [socket.inet_aton("192.168.0.21")]
    assert info.port == 8099
    assert advert.endpoint == "DESKTOP-PROBE (192.168.0.21:8099)"

    advert.close()
    assert fake_zeroconf.unregistered == [info] and fake_zeroconf.closed == 1


def test_register_failure_closes_the_socket(monkeypatch):
    module = types.ModuleType("zeroconf")
    module.ServiceInfo = _FakeServiceInfo

    class Boom(_FakeZeroconf):
        def register_service(self, info):
            raise OSError("只有一个人能用 5353")

    module.Zeroconf = Boom
    Boom.closed = 0                 # closed 是从 _FakeZeroconf 继承的类计数，本测试要的是这一次
    monkeypatch.setitem(sys.modules, "zeroconf", module)
    monkeypatch.setattr(mdns, "detect_lan_ip", lambda: "192.168.1.9")

    advert, note = mdns.advertise(8099)
    assert advert is None and "mDNS 注册失败" in note
    assert Boom.closed == 1        # 半开的 socket 不能留在这儿


def test_banner_reports_discovery_and_the_firewall_step():
    lines = _banner("0.0.0.0", 8099, "http://192.168.0.21:8099", None,
                    "mDNS 已公告 192.168.0.21:8099（DESKTOP-PROBE）")
    assert any("mDNS 已公告" in line for line in lines)
    # 本机自己收发不过防火墙：不提醒这一步，人会把「电脑上搜得到」当成链路已通
    assert any("New-NetFirewallRule" in line and "5353" in line for line in lines)


def test_banner_explains_why_there_is_no_announcement():
    lines = _banner("0.0.0.0", 8099, "http://192.168.0.21:8099", None,
                    "没装 zeroconf：手机只能手填 IP 或扫码（pip install zeroconf）")
    assert any("pip install zeroconf" in line for line in lines)
    assert not any("New-NetFirewallRule" in line for line in lines)
