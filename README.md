# Azure hub-and-spoke lab

A hub-and-spoke network you can build, break and fix. It runs free on your own computer, or in Azure with the same firewall rules.

```mermaid
flowchart TB
  O[Office<br>192.168.50.0/24] <-->|encrypted VPN| G
  subgraph H[Hub 10.10.0.0/16]
    G[VPN gateway] <--> F[Firewall]
  end
  F <--> A[Spoke 1: live app<br>10.20.0.0/16]
  F <--> T[Spoke 2: test app<br>10.30.0.0/16]
  F -->|https only| I[Internet]
```

- The office can open both apps. The apps can't reach each other.
- All traffic passes the hub firewall, including the apps' own internet access.
- Every path has a test, including the ones that must be blocked.

## Run it on your computer (free)

You need Linux. On Windows, install Ubuntu with `wsl --install` in PowerShell, then use the Ubuntu window.

```
sudo apt install iproute2 nftables wireguard-tools dnsmasq-base iputils-ping procps tcpdump
sudo python3 lab.py up
sudo python3 lab.py check
```

If it says the kernel has no WireGuard, also run `sudo apt install wireguard-go`. Each machine is a Linux network namespace, so your real network isn't touched.

## Break it and fix it

```
sudo python3 lab.py break           # a random fault, and the clock starts
sudo python3 lab.py shell hub-fw    # look around: ip route, nft list ruleset, wg show, tcpdump -ni any
sudo python3 lab.py hint
sudo python3 lab.py check           # stops the clock when everything passes
sudo python3 lab.py scores
```

There are nine faults: routes, firewall rules, DNS, VPN and a stopped app. When you fix one, it tells you what the same mistake looks like in Azure. Stuck? [SOLUTIONS.md](SOLUTIONS.md) works through all nine. **It and `lab.py` contain spoilers.**

## Run it in Azure

You need an Azure account and the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli). Run `az login` first.

```
BUDGET_EMAIL=you@example.com ./azure/lab.sh up     # quick: office joined by peering
./azure/lab.sh check
./azure/lab.sh down                                # deletes everything
./azure/lab.sh up --vpn                            # later: with a real VPN gateway
```

**This costs money until you run `down`.** The VPN gateway is the expensive part and can't be paused. A budget email is only a warning and doesn't stop anything.

## Local and Azure compared

| | On your computer | In Azure |
|---|---|---|
| Firewall rules | `firewall/rules.nft` | the same file |
| VPN | WireGuard | IPsec (IKEv2) to Azure VPN Gateway |
| Spoke routing | Linux routes | route tables (UDRs) |
| DNS | dnsmasq | private DNS zone |
| Extra protection | none | network security groups |

## Decisions worth explaining

- **A small Linux firewall, not Azure Firewall.** It costs far less, and you can see every rule and route.
- **No way in from the internet.** The machines have no open login ports. Tests run through Azure's own Run Command.
- **The spokes don't learn the VPN's routes.** Otherwise replies to the office would skip the firewall.
- **Tests for what must fail.** A rule that's too open breaks nothing users notice. Only a test that expects "blocked" finds it.
- **A leak I didn't expect.** Without its return route, the firewall sent private replies to the open internet. A test now watches for that.

## Tests

`sudo python3 -m pytest -q` builds the network for each fault, confirms that exactly the expected checks fail, applies the printed fix and confirms that everything passes again. It takes about three minutes.
