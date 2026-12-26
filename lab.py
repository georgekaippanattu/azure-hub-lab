#!/usr/bin/env python3
"""A hub-and-spoke network on your own computer, and a game of breaking and fixing it.

  sudo python3 lab.py up             build the network
  sudo python3 lab.py check          test every path
  sudo python3 lab.py break          cause a random fault and start the clock
  sudo python3 lab.py hint           get a clue
  sudo python3 lab.py shell hub-fw   log in to a machine
  sudo python3 lab.py answer         explain the fault and repair it
  sudo python3 lab.py scores         your times so far
  sudo python3 lab.py down           remove everything

Each machine is a Linux network namespace, so your real network is never touched.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN = Path("/run/hub-lab")
SCORES = HERE / "scores.csv"
RULES = HERE / "firewall" / "rules.nft"
MACHINES = {"office-pc": "a computer in the office", "office-gw": "the office firewall and VPN",
            "internet": "the internet between them", "hub-gw": "the hub's VPN gateway",
            "hub-fw": "the hub's firewall and DNS", "app": "live app, spoke 1", "test": "test app, spoke 2"}
CABLES = [  # machine, interface, address  <->  machine, interface, address
    ("office-pc", "eth0", "192.168.50.10/24", "office-gw", "lan", "192.168.50.1/24"),
    ("office-gw", "wan", "203.0.113.2/30", "internet", "office", "203.0.113.1/30"),
    ("hub-gw", "wan", "198.51.100.2/30", "internet", "hubgw", "198.51.100.1/30"),
    ("hub-fw", "wan", "198.51.100.6/30", "internet", "hubfw", "198.51.100.5/30"),
    ("hub-gw", "hub", "10.10.1.1/24", "hub-fw", "hub", "10.10.1.4/24"),
    ("app", "eth0", "10.20.1.4/24", "hub-fw", "app", "10.20.1.1/24"),
    ("test", "eth0", "10.30.1.4/24", "hub-fw", "test", "10.30.1.1/24")]
ROUTES = [("office-pc", "default", "192.168.50.1"), ("office-gw", "default", "203.0.113.1"),
          ("hub-gw", "default", "198.51.100.1"), ("hub-fw", "default", "198.51.100.5"),
          ("hub-gw", "10.20.0.0/16", "10.10.1.4"), ("hub-gw", "10.30.0.0/16", "10.10.1.4"),
          ("hub-fw", "192.168.50.0/24", "10.10.1.1"),
          ("app", "default", "10.20.1.1"), ("test", "default", "10.30.1.1")]
DNS, WEBSITE = "10.10.1.4", "203.0.113.80"


def sh(cmd: str, check: bool = True, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, shell=True, text=True, capture_output=True, **kw)
    if check and r.returncode:
        raise RuntimeError(f"{cmd}\n{r.stderr.strip()}")
    return r


def on(machine: str, cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    return sh(f"ip netns exec lab-{machine} {cmd}", check)


def start(machine: str, *cmd: str) -> None:
    subprocess.Popen(["ip", "netns", "exec", f"lab-{machine}", *cmd], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- build
def web(machine: str, port: int, text: str) -> None:
    folder = RUN / machine
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(text + "\n")
    start(machine, sys.executable, "-m", "http.server", str(port), "-d", str(folder))


def dns_server(app: str = "10.20.1.4") -> None:
    start("hub-fw", "dnsmasq", "--keep-in-foreground", "--no-resolv", "--no-hosts", "--conf-file=/dev/null",
          f"--listen-address={DNS}", "--bind-interfaces", "--pid-file=", "--user=root",
          f"--address=/app.lab.internal/{app}", "--address=/test.lab.internal/10.30.1.4")


def vpn_side(machine: str, keys: dict, me: str, peer: str, endpoint: str, networks: str) -> None:
    if sh(f"ip -n lab-{machine} link add vpn0 type wireguard", check=False).returncode:
        if not shutil.which("wireguard-go"):
            raise RuntimeError("This Linux kernel has no WireGuard. Run: sudo apt install wireguard-go")
        # Its control socket is named after the interface, so each side gets its own folder.
        start(machine, "unshare", "-m", "sh", "-c",
              f"mkdir -p {RUN}/wg-{machine} /var/run/wireguard && mount --bind {RUN}/wg-{machine} "
              f"/var/run/wireguard && exec wireguard-go -f vpn0")
        wait(lambda: (RUN / f"wg-{machine}" / "vpn0.sock").exists(), "the VPN program")
    use_key(machine, keys[me][0])
    wg(machine, f"set vpn0 listen-port 51820 peer {keys[peer][1]} "
                f"endpoint {endpoint}:51820 allowed-ips {networks} persistent-keepalive 5")
    sh(f"ip -n lab-{machine} link set vpn0 mtu 1380 up")
    for n in networks.split(","):
        sh(f"ip -n lab-{machine} route replace {n} dev vpn0")


def wg(machine: str, cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    own = RUN / f"wg-{machine}"
    if own.exists():        # the wireguard-go fallback
        return on(machine, f"unshare -m sh -c 'mount --bind {own} /var/run/wireguard && wg {cmd}'", check)
    return on(machine, f"wg {cmd}", check)


def use_key(machine: str, private: str) -> None:
    # Newer Ubuntu only lets wg read keys in /etc/wireguard. "ip netns exec" shows each machine
    # its own copy of that folder, so any real keys on this computer stay out of sight.
    f = Path(f"/etc/netns/lab-{machine}/wireguard/lab.key")
    f.parent.mkdir(mode=0o700, exist_ok=True)
    f.touch(mode=0o600)
    f.write_text(private)
    wg(machine, "set vpn0 private-key /etc/wireguard/lab.key")
    f.unlink()


def wait(ready, what: str, seconds: float = 10) -> None:
    end = time.time() + seconds
    while not ready():
        if time.time() > end:
            raise RuntimeError(f"Gave up waiting for {what}")
        time.sleep(0.1)


def up() -> None:
    down()
    RUN.mkdir(parents=True)
    for m in MACHINES:
        sh(f"ip netns add lab-{m}")
        sh(f"ip -n lab-{m} link set lo up")
        etc = Path(f"/etc/netns/lab-{m}")
        etc.mkdir(parents=True, exist_ok=True)
        (etc / "resolv.conf").write_text(f"nameserver {DNS}\noptions timeout:1 attempts:1\n")
        (etc / "hosts").write_text("127.0.0.1 localhost\n")
    for a, ai, aip, b, bi, bip in CABLES:
        sh(f"ip link add {ai} netns lab-{a} type veth peer name {bi} netns lab-{b}")
        for m, i, ip in ((a, ai, aip), (b, bi, bip)):
            sh(f"ip -n lab-{m} addr add {ip} dev {i}")
            sh(f"ip -n lab-{m} link set {i} up")
    sh(f"ip -n lab-internet addr add {WEBSITE}/32 dev lo")
    for m, net, via in ROUTES:
        sh(f"ip -n lab-{m} route add {net} via {via}")
    for m in ("office-gw", "internet", "hub-gw", "hub-fw"):
        on(m, "sysctl -qw net.ipv4.ip_forward=1")
    on("hub-fw", f"nft -f {RULES}")
    watch = RUN / "watch.nft"
    watch.write_text("table inet watch { counter leaked { }\nchain c { type filter hook prerouting priority 0;\n"
                     "ip saddr { 10.0.0.0/8, 192.168.0.0/16 } counter name leaked\n}\n}\n")
    on("internet", f"nft -f {watch}")
    keys = {}
    for side in ("office", "hub"):
        private = sh("wg genkey").stdout.strip()
        keys[side] = (private, sh("wg pubkey", input=private).stdout.strip())
    vpn_side("office-gw", keys, "office", "hub", "198.51.100.2", "10.10.0.0/16,10.20.0.0/16,10.30.0.0/16")
    vpn_side("hub-gw", keys, "hub", "office", "203.0.113.2", "192.168.50.0/24")
    dns_server()
    web("app", 80, "live app")
    web("test", 80, "test app")
    web("internet", 443, "public website")
    state(broken=None)
    wait(lambda: all(ok for _, ok, _ in run_checks()), "the network to come up", 30)


def down() -> None:
    for m in MACHINES:
        for pid in sh(f"ip netns pids lab-{m}", check=False).stdout.split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        sh(f"ip netns del lab-{m}", check=False)
        shutil.rmtree(f"/etc/netns/lab-{m}", ignore_errors=True)
    shutil.rmtree(RUN, ignore_errors=True)


# ---------------------------------------------------------------- tests
def get(machine: str, url: str) -> bool:
    code = ("import sys,urllib.request as u;"
            "sys.exit(0 if u.build_opener(u.ProxyHandler({})).open(sys.argv[1],timeout=2).status==200 else 1)")
    return on(machine, f'timeout 5 {sys.executable} -c "{code}" {url}', check=False).returncode == 0


def ping(machine: str, ip: str) -> bool:
    return on(machine, f"ping -c1 -W1 {ip}", check=False).returncode == 0


def private_on_the_wire() -> bool:
    """Count packets with inside addresses crossing the internet. Encrypted ones don't show any."""
    on("internet", "nft reset counter inet watch leaked")
    get("office-pc", "http://10.20.1.4/")
    seen = json.loads(on("internet", "nft -j list counter inet watch leaked").stdout)
    return next(x["counter"]["packets"] for x in seen["nftables"] if "counter" in x) == 0


CHECKS = [
    ("Office reaches the hub over the VPN", lambda: ping("office-pc", DNS)),
    ("Office opens the live app by address", lambda: get("office-pc", "http://10.20.1.4/")),
    ("Office opens the live app by name", lambda: get("office-pc", "http://app.lab.internal/")),
    ("Office opens the test app by name", lambda: get("office-pc", "http://test.lab.internal/")),
    ("Live app reaches the internet through the hub", lambda: get("app", f"http://{WEBSITE}:443/")),
    ("Test can NOT open the live app", lambda: not get("test", "http://10.20.1.4/")),
    ("Live app can NOT open the test app", lambda: not get("app", "http://10.30.1.4/")),
    ("Office traffic is NOT readable on the internet", private_on_the_wire)]


def run_checks() -> list[tuple[str, bool, float]]:
    out = []
    for name, test in CHECKS:
        t = time.time()
        out.append((name, test(), time.time() - t))
    return out


# ---------------------------------------------------------------- faults
@dataclass
class Fault:
    name: str
    cause: str
    symptom: str
    hint: str
    fix: str
    azure: str


def swap_rule(find: str, new: str) -> None:
    text = RULES.read_text()
    if find not in text:
        raise RuntimeError(f"firewall/rules.nft has changed: can't find {find!r}")
    f = RUN / "rules.nft"
    f.write_text(text.replace(find, new))
    on("hub-fw", f"nft -f {f}")


def stop_program(machine: str, name: str) -> None:
    for pid in sh(f"ip netns pids lab-{machine}").stdout.split():
        if name in Path(f"/proc/{pid}/cmdline").read_text():
            os.kill(int(pid), signal.SIGKILL)


def wrong_dns() -> None:
    stop_program("hub-fw", "dnsmasq")
    time.sleep(0.3)
    dns_server(app="10.20.1.44")


def wrong_networks() -> None:
    peer = wg("office-gw", "show vpn0 peers").stdout.strip()
    wg("office-gw", f"set vpn0 peer {peer} allowed-ips 10.10.0.0/16,10.30.0.0/16")


def wrong_key() -> None:
    use_key("hub-gw", sh("wg genkey").stdout)


FAULTS = [
    Fault("Missing return route", "ip -n lab-hub-fw route del 192.168.50.0/24",
          "The office can't reach anything past the VPN, and private traffic is leaking onto the internet.",
          "Requests arrive, but do the replies know the way back? Look at `ip route` on hub-fw.",
          "On hub-fw: ip route add 192.168.50.0/24 via 10.10.1.1",
          "A route table (UDR) without a route back to the office network."),
    Fault("Firewall rule too narrow", lambda: swap_rule("ip daddr { $APP, $TEST } tcp dport 80", "ip daddr $TEST tcp dport 80"),
          "The live app won't open from the office, but the test app will.",
          "Ping works and the web page doesn't. What treats those two differently? Try `nft list ruleset` on hub-fw.",
          "On hub-fw: nft insert rule inet hub forward ip saddr 192.168.50.0/24 ip daddr 10.20.0.0/16 tcp dport 80 accept",
          "An Azure Firewall or NSG rule that leaves out one network."),
    Fault("Firewall rule too open", lambda: swap_rule("ct state invalid drop", "ip saddr $TEST ip daddr $APP accept"),
          "Every user is happy. One check still fails.",
          "Nothing is down, but something is allowed that shouldn't be. Read each accept line on hub-fw.",
          "On hub-fw: nft -a list chain inet hub forward, then nft delete rule inet hub forward handle <number>",
          "An NSG rule with source or destination set far too wide."),
    Fault("Wrong DNS record", wrong_dns,
          "The live app opens by address but not by name.",
          "Compare what the name gives you with the app's real address: `getent hosts app.lab.internal` on office-pc.",
          "Restart DNS on hub-fw with the right address: pkill -f app.lab.internal in the hub-fw shell, then "
          "dnsmasq --no-resolv --no-hosts --conf-file=/dev/null --listen-address=10.10.1.4 --bind-interfaces --pid-file= "
          "--user=root --address=/app.lab.internal/10.20.1.4 --address=/test.lab.internal/10.30.1.4",
          "An old A record in a private DNS zone after a server was rebuilt."),
    Fault("VPN doesn't carry one network", wrong_networks,
          "The office can reach the test app but not the live app, not even with ping.",
          "The tunnel is up. Which networks is it allowed to carry? Try `wg show` on office-gw.",
          "On office-gw: wg set vpn0 peer <key from wg show> allowed-ips 10.10.0.0/16,10.20.0.0/16,10.30.0.0/16",
          "A local network gateway or on-premises firewall missing an address range."),
    Fault("VPN keys don't match", wrong_key,
          "The office has lost everything in the cloud. The apps still reach the internet.",
          "Each gateway must know the other's public key. Compare the `peer` line in `wg show` on office-gw with hub-gw's own public key.",
          "On office-gw, tell the peer entry about hub-gw's new public key (wg show on hub-gw): remove the old peer, "
          "then wg set vpn0 peer <new key> endpoint 198.51.100.2:51820 allowed-ips 10.10.0.0/16,10.20.0.0/16,10.30.0.0/16 "
          "persistent-keepalive 5",
          "A pre-shared key changed on only one side of the connection."),
    Fault("Firewall doesn't forward", "ip netns exec lab-hub-fw sysctl -qw net.ipv4.ip_forward=0",
          "The hub itself answers, but nothing gets through it.",
          "The rules and routes are fine. Is hub-fw willing to pass on traffic that isn't for itself?",
          "On hub-fw: sysctl -w net.ipv4.ip_forward=1",
          "IP forwarding switched off on the firewall VM's network card. A classic."),
    Fault("Spoke has the wrong default route", "ip -n lab-app route replace default via 10.20.1.99",
          "The live app is cut off in both directions. The test app is fine.",
          "Look at it from the app's side. Where does it send its traffic? Try `ip route` on app.",
          "On app: ip route replace default via 10.20.1.1",
          "A spoke route table pointing at the wrong firewall address."),
    Fault("App has stopped", lambda: stop_program("app", "http.server"),
          "The live app doesn't open, by name or address. Ping to it works.",
          "Not every outage is the network. Is anything listening? Try `ss -ltn` on app.",
          "On app: python3 -m http.server 80 -d /run/hub-lab/app &",
          "The service on the VM stopped. Check this before blaming the network."),
]


def state(**new) -> dict:
    f = RUN / "state.json"
    s = json.loads(f.read_text()) if f.exists() else {}
    if new:
        s |= new
        f.write_text(json.dumps(s))
    return s


def cause(n: int) -> None:
    c = FAULTS[n].cause
    sh(c) if isinstance(c, str) else c()


# ---------------------------------------------------------------- commands
def cmd_check() -> bool:
    results = run_checks()
    for name, ok, _ in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    good = all(ok for _, ok, _ in results)
    s = state()
    if good and s.get("broken") is not None:
        minutes = (time.time() - s["since"]) / 60
        record(FAULTS[s["broken"]].name, minutes, s["hints"], "fixed")
        print(f"\nFixed in {minutes:.1f} minutes. It was: {FAULTS[s['broken']].name}."
              f"\nIn Azure this would be: {FAULTS[s['broken']].azure}")
        state(broken=None)
    elif s.get("broken") is not None:
        print(f"\nStill broken after {(time.time() - s['since']) / 60:.1f} minutes. Try: hint, or shell <machine>")
    return good


def record(fault: str, minutes: float, hints: int, result: str) -> None:
    new = not SCORES.exists()
    with SCORES.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "fault", "minutes", "hints", "result"])
        w.writerow([datetime.now().isoformat(timespec="minutes"), fault, f"{minutes:.1f}", hints, result])
    if os.getenv("SUDO_UID"):       # don't leave a file in your folder that only root can change
        os.chown(SCORES, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))


def cmd_break(n: int | None) -> None:
    if state().get("broken") is not None:
        raise SystemExit("Something is already broken. Fix it, or run: answer")
    n = random.randrange(len(FAULTS)) if n is None else n - 1
    if not 0 <= n < len(FAULTS):
        raise SystemExit(f"Choose a fault from 1 to {len(FAULTS)}")
    cause(n)
    state(broken=n, since=time.time(), hints=0)
    print(f"Something just broke. A user reports:\n\n  \"{FAULTS[n].symptom}\"\n\n"
          "Find it and fix it, then run: check. The clock is running.")


def current() -> Fault:
    n = state().get("broken")
    if n is None:
        raise SystemExit("Nothing is broken. Run: break")
    return FAULTS[n]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["up", "check", "break", "hint", "shell", "answer", "scores", "down"])
    p.add_argument("what", nargs="?", help="a machine for shell, or a fault number for break")
    a = p.parse_args()
    if a.command == "scores":
        print(SCORES.read_text() if SCORES.exists() else "No scores yet.")
        return
    if os.geteuid():
        raise SystemExit("Run it with sudo: it needs to create virtual machines and network cards.")
    missing = [c for c in ("ip", "nft", "wg", "dnsmasq", "ping", "sysctl") if not shutil.which(c)]
    if missing:
        raise SystemExit(f"Missing: {', '.join(missing)}. Run: sudo apt install iproute2 nftables wireguard-tools "
                         "dnsmasq-base iputils-ping procps tcpdump")
    if a.command == "up":
        up()
        print("The network is up. Machines:")
        for m, what in MACHINES.items():
            print(f"  {m:<10} {what}")
        return
    if a.command == "down":
        down()
        print("Everything is removed.")
        return
    if not (RUN / "state.json").exists():
        raise SystemExit("The network isn't running. Run: up")
    if a.command == "check":
        sys.exit(0 if cmd_check() else 1)
    elif a.command == "break":
        cmd_break(int(a.what) if a.what else None)
    elif a.command == "hint":
        print(current().hint)
        state(hints=state()["hints"] + 1)
    elif a.command == "answer":
        f, s = current(), state()
        print(f"{f.name}\n\nFix:      {f.fix}\nIn Azure: {f.azure}\n\nRepairing the network...")
        record(f.name, (time.time() - s["since"]) / 60, s["hints"], "gave up")
        up()
    elif a.command == "shell":
        if a.what not in MACHINES:
            raise SystemExit(f"Choose a machine: {', '.join(MACHINES)}")
        print(f"You're on {a.what}. Type exit to leave.")
        env = os.environ | {"PS1": f"{a.what}# "}
        cmd = ["ip", "netns", "exec", f"lab-{a.what}"]
        if (RUN / f"wg-{a.what}").exists():
            cmd += ["unshare", "-m", "sh", "-c", f"mount --bind {RUN}/wg-{a.what} /var/run/wireguard && exec bash --norc"]
        else:
            cmd += ["bash", "--norc"]
        subprocess.run(cmd, env=env)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        raise SystemExit(f"Problem: {e}")
