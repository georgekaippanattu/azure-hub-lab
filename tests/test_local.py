"""Builds the real network, so it needs Linux and root: sudo python3 -m pytest -q"""
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import lab  # noqa: E402

pytestmark = pytest.mark.skipif(os.geteuid() != 0 or not shutil.which("wg"), reason="needs root and the lab's tools")

# The checks each fault should break, by position in lab.CHECKS. This is what makes the clues true.
HUB, ADDR, NAME, TEST_APP, INTERNET, NO_TEST_TO_APP, _, PRIVATE = range(8)
# Without its return route the firewall sends replies to its default route: the open internet.
EXPECTED = [{HUB, ADDR, NAME, TEST_APP, PRIVATE}, {ADDR, NAME}, {NO_TEST_TO_APP}, {NAME}, {ADDR, NAME},
            {HUB, ADDR, NAME, TEST_APP}, {ADDR, NAME, TEST_APP, INTERNET}, {ADDR, NAME, INTERNET}, {ADDR, NAME}]


def key(machine):
    return lab.wg(machine, "show vpn0 public-key").stdout.strip()


def close_rule():
    rules = lab.on("hub-fw", "nft -a list chain inet hub forward").stdout
    line = next(x for x in rules.splitlines() if "10.30.0.0/16 ip daddr 10.20.0.0/16" in x)
    lab.on("hub-fw", f"nft delete rule inet hub forward handle {line.split()[-1]}")


def repair_dns():
    lab.stop_program("hub-fw", "dnsmasq")
    lab.on("hub-fw", typed(3, "dnsmasq --no-resolv"))


def typed(n, start):
    """The command exactly as the answer prints it."""
    text = lab.FAULTS[n].fix
    return text[text.index(start):]


NETS = "10.10.0.0/16,10.20.0.0/16,10.30.0.0/16"


def new_peer():
    lab.wg("office-gw", f"set vpn0 peer {lab.wg('office-gw', 'show vpn0 peers').stdout.strip()} remove")
    lab.wg("office-gw", f"set vpn0 peer {key('hub-gw')} endpoint 198.51.100.2:51820 allowed-ips {NETS} persistent-keepalive 5")


REPAIRS = [
    lambda: lab.on("hub-fw", typed(0, "ip route add")),
    lambda: lab.on("hub-fw", typed(1, "nft insert")),
    close_rule, repair_dns,
    lambda: lab.wg("office-gw", f"set vpn0 peer {key('hub-gw')} allowed-ips {NETS}"),
    new_peer,
    lambda: lab.on("hub-fw", typed(6, "sysctl")),
    lambda: lab.on("app", typed(7, "ip route")),
    lambda: lab.start("app", *typed(8, "python3").rstrip(" &").split())]


@pytest.fixture(scope="module", autouse=True)
def clean():
    yield
    lab.down()


def failing():
    return {i for i, (_, ok, _) in enumerate(lab.run_checks()) if not ok}


@pytest.mark.parametrize("n", range(len(lab.FAULTS)), ids=[f.name for f in lab.FAULTS])
def test_each_fault_breaks_what_it_says_and_can_be_fixed(n):
    lab.up()                    # up() only returns once every check passes
    lab.cause(n)
    assert failing() == EXPECTED[n]
    REPAIRS[n]()
    lab.wait(lambda: failing() == set(), "the repair", 20)


def test_leak_check_notices_unencrypted_traffic():
    lab.up()
    lab.sh("ip -n lab-office-gw route replace 10.20.0.0/16 via 203.0.113.1")       # round the tunnel
    assert not lab.private_on_the_wire()


def test_down_leaves_nothing_behind():
    lab.up()
    lab.down()
    assert "lab-" not in lab.sh("ip netns list").stdout and not lab.RUN.exists()
    assert not list(Path("/etc/netns").glob("lab-*"))
