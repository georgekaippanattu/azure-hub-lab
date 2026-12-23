#!/usr/bin/env bash
# The hub lab in Azure.
#   ./azure/lab.sh up          quick version, office joined by peering
#   ./azure/lab.sh up --vpn    real VPN gateway (slow to create, costs money until you run down)
#   ./azure/lab.sh check       test every path
#   ./azure/lab.sh down        delete everything
# Settings: REGION (default uaenorth), VM_SIZE, BUDGET_EMAIL
set -euo pipefail
cd "$(dirname "$0")"
GROUP=rg-hub-lab
KEYS=../.lab
FAILED=0

on() {  # run a script on a machine through Azure itself, so no login port is ever open
  az vm run-command invoke -g "$GROUP" -n "vm-$1" --command-id RunShellScript --scripts "$2" \
    --query 'value[0].message' -o tsv
}

expect() {  # name, machine, script. The script must print LAB_OK.
  local answer
  answer=$(on "$2" "$3" || true)
  if [[ $answer == *LAB_OK* ]]; then echo "  PASS  $1"; else echo "  FAIL  $1"; FAILED=1; fi
}

case "${1:-}" in
  up)
    vpn=false
    [ "${2:-}" = "--vpn" ] && vpn=true
    echo "Azure subscription: $(az account show --query name -o tsv)"
    read -r -p "Build the lab there? It costs money until you run 'down'. [y/N] " yes
    [ "$yes" = y ] || exit 1
    mkdir -p "$KEYS" && chmod 700 "$KEYS"
    [ -f "$KEYS/ssh" ] || ssh-keygen -q -t ed25519 -N '' -f "$KEYS/ssh"
    [ -f "$KEYS/vpn-key" ] || (umask 077 && openssl rand -hex 24 > "$KEYS/vpn-key")
    # Settings go in a private file, because anything typed on a command line is visible to other programs.
    (umask 077 && cat > "$KEYS/parameters.json" <<JSON
{ "\$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
  "contentVersion": "1.0.0.0",
  "parameters": {
    "vpn": { "value": $vpn },
    "vmSize": { "value": "${VM_SIZE:-Standard_B1s}" },
    "budgetEmail": { "value": "${BUDGET_EMAIL:-}" },
    "sshPublicKey": { "value": "$(cat "$KEYS/ssh.pub")" },
    "vpnSharedKey": { "value": "$(cat "$KEYS/vpn-key")" } } }
JSON
    )
    az group create -n "$GROUP" -l "${REGION:-uaenorth}" --tags project=hub-lab -o none
    if $vpn; then echo "Building. The VPN gateway usually takes 30 minutes or more."; else echo "Building."; fi
    az deployment group create -g "$GROUP" -n hub-lab -f main.bicep -p "@$KEYS/parameters.json" -o none
    echo "Ready. Give the machines two minutes to finish starting, then run: ./azure/lab.sh check"
    ;;
  check)
    get='curl -fsS -m 5 --retry 2'
    if [ -n "$(az network vnet-gateway list -g "$GROUP" --query '[].name' -o tsv)" ]; then
      expect "The VPN tunnel is up" office "swanctl --list-sas | grep -q INSTALLED && echo LAB_OK"
    fi
    expect "Office opens the live app" office "$get http://10.20.1.4/ | grep -q 'live app' && echo LAB_OK"
    expect "Office opens the test app" office "$get http://10.30.1.4/ | grep -q 'test app' && echo LAB_OK"
    expect "Names work inside the cloud" app "getent hosts test.lab.internal | grep -q 10.30.1.4 && echo LAB_OK"
    expect "Live app reaches the internet through the hub" app \
      "[ \"\$(curl -s -m 10 https://api.ipify.org)\" = '$(az network public-ip show -g "$GROUP" -n pip-hub-fw --query ipAddress -o tsv)' ] && echo LAB_OK"
    expect "Test can NOT open the live app" test "curl -s -m 5 http://10.20.1.4/ || echo LAB_OK"
    expect "Live app can NOT open the test app" app "curl -s -m 5 http://10.30.1.4/ || echo LAB_OK"
    exit $FAILED
    ;;
  down)
    echo "This permanently deletes $GROUP and everything in it:"
    az resource list -g "$GROUP" --query '[].name' -o tsv | sed 's/^/  /'
    read -r -p "Delete it? [y/N] " yes
    [ "$yes" = y ] || exit 1
    az group delete -n "$GROUP" --yes
    echo "Deleted. Nothing is costing money any more."
    ;;
  *) sed -n '2,7p' "$0"; exit 1 ;;
esac
