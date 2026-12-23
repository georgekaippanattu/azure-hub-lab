# All nine faults, solved

**Spoilers.** Try `break`, then `hint`, before you read this. To practise one fault, use its number: `sudo python3 lab.py break 4`.

## The method

Run `check` first. The pattern of passes and failures usually tells you where to look:

| What fails | Look at | Faults |
|---|---|---|
| The office reaches nothing, not even the hub | VPN or return route | 1, 6 |
| The hub answers, but nothing behind it does | Forwarding on the firewall | 7 |
| Only the live app, from the office | Firewall rule, VPN networks or the app itself | 2, 5, 9 |
| The live app, and its own internet access | The app's routes | 8 |
| Only the name, not the address | DNS | 4 |
| Everything works but a "can NOT" check fails | A rule that's too open | 3 |

For faults 2, 5 and 9, ping from the office: `sudo python3 lab.py shell office-pc`, then `ping 10.20.1.4`. If ping fails, it's the VPN (5). If ping works, look at the firewall rule (2) and the app (9).

Always ask two questions: does the request get there, and does the reply know the way back? `tcpdump -ni any host 10.20.1.4` on hub-fw answers both.

## 1. Missing return route

**You see:** `ip route` on hub-fw has no line for the office, `192.168.50.0/24`.

**Why it breaks:** requests arrive, but the firewall sends the replies to its default route, the internet. That's also why the "NOT readable on the internet" check fails.

**Fix, on hub-fw:** `ip route add 192.168.50.0/24 via 10.10.1.1`

**In Azure:** a route table without a route back to the office.

## 2. Firewall rule too narrow

**You see:** in `nft list ruleset` on hub-fw, the "office to web apps" rule allows only `10.30.0.0/16`. The live app is `10.20.0.0/16`. Ping still works because it has its own rule.

**Fix, on hub-fw:** `nft insert rule inet hub forward ip saddr 192.168.50.0/24 ip daddr 10.20.0.0/16 tcp dport 80 accept`

**In Azure:** a firewall or NSG rule that leaves out one network.

## 3. Firewall rule too open

**You see:** an extra line on hub-fw, `ip saddr 10.30.0.0/16 ip daddr 10.20.0.0/16 accept`. The test network can reach the live app.

**Fix, on hub-fw:** run `nft -a list chain inet hub forward`, note the number after `# handle` on that line, then `nft delete rule inet hub forward handle <number>`

**Why it matters:** no user will ever report this one. Only a test that expects "blocked" finds it.

**In Azure:** an NSG rule with its source or destination set too wide.

## 4. Wrong DNS record

**You see:** `getent hosts app.lab.internal` on office-pc says `10.20.1.44`. On app, `ip -br addr` says `10.20.1.4`.

**Fix, on hub-fw:** `pkill -f app.lab.internal`, then start it with the right address:

```
dnsmasq --no-resolv --no-hosts --conf-file=/dev/null --listen-address=10.10.1.4 --bind-interfaces --pid-file= --user=root --address=/app.lab.internal/10.20.1.4 --address=/test.lab.internal/10.30.1.4
```

**In Azure:** an old A record in a private DNS zone after a server was rebuilt.

## 5. VPN doesn't carry one network

**You see:** `wg show` on office-gw lists `allowed ips: 10.10.0.0/16, 10.30.0.0/16`. The live app's `10.20.0.0/16` is missing. The tunnel itself is up.

**Fix, on office-gw:** copy the peer key from `wg show`, then

```
wg set vpn0 peer <key> allowed-ips 10.10.0.0/16,10.20.0.0/16,10.30.0.0/16
```

**In Azure:** an address range missing from the local network gateway or the office firewall.

## 6. VPN keys don't match

**You see:** the `peer:` key on office-gw is different from `public key:` on hub-gw. They should be the same. The last handshake can look recent for a few minutes, so don't rely on it.

**Fix, on office-gw:**

```
wg set vpn0 peer <old key> remove
wg set vpn0 peer <hub-gw's public key> endpoint 198.51.100.2:51820 allowed-ips 10.10.0.0/16,10.20.0.0/16,10.30.0.0/16 persistent-keepalive 5
```

**In Azure:** a pre-shared key changed on only one side.

## 7. Firewall doesn't forward

**You see:** `sysctl net.ipv4.ip_forward` on hub-fw says `0`. The firewall answers for itself but passes nothing on.

**Fix, on hub-fw:** `sysctl -w net.ipv4.ip_forward=1`

**In Azure:** IP forwarding is off on the firewall VM's network card.

## 8. Spoke has the wrong default route

**You see:** `ip route` on app says `default via 10.20.1.99`. Nothing lives there. The firewall is `10.20.1.1`.

**Fix, on app:** `ip route replace default via 10.20.1.1`

**In Azure:** a spoke route table pointing at the wrong firewall address.

## 9. App has stopped

**You see:** `ss -ltn` on app is empty, so nothing is listening on port 80. Ping works.

**Fix, on app:** `python3 -m http.server 80 -d /run/hub-lab/app &`

**In Azure:** the service on the VM stopped. Check this before blaming the network.
