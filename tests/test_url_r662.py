"""R662: a private IPv4 address inside an IPv6 one asks before web_fetch, on both cores."""
import ipaddress

import pytest

from aurora import tools

PRIVATE = ["64:ff9b::7f00:1", "64:ff9b::10.0.0.1", "64:ff9b:1::808:808", "2002:a00:1::", "2002:7f00:1::1",
           "::10.0.0.1", "::ffff:192.168.1.1", "::1", "::"]
PUBLIC = ["64:ff9b::808:808", "2002:808:808::1", "2606:4700:4700::1111", "8.8.8.8"]


@pytest.mark.parametrize("host", PRIVATE)
def test_r662_private(host):
    assert tools.url_needs_approval(f"http://[{host}]/") and not tools.public_address(ipaddress.ip_address(host))


@pytest.mark.parametrize("host", PUBLIC)
def test_r662_public(host):
    assert tools.public_address(ipaddress.ip_address(host))
