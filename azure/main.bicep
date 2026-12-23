// The same hub and spokes in Azure.
//   vpn = false: the office is joined by peering. Ready in minutes, for quick practice.
//   vpn = true:  the office connects with a real IPsec tunnel to an Azure VPN gateway,
//                which is slow to create and charged for as long as it exists.
param location string = resourceGroup().location
param vpn bool = false
@description('Small and cheap. Free accounts often allow only 4 processor cores, and this lab uses 4.')
param vmSize string = 'Standard_B1s'
@description('Azure insists on a key. Nothing here accepts logins from the internet.')
param sshPublicKey string
@secure()
@minLength(32)
param vpnSharedKey string
@description('Optional: an address to warn when the month\'s cost passes the budget')
param budgetEmail string = ''
param budgetAmount int = 20
param budgetStart string = utcNow('yyyy-MM-01')

var fwIp = '10.10.1.4'
var appIp = '10.20.1.4'
var testIp = '10.30.1.4'
var officeIp = '192.168.50.4'
var office = '192.168.50.0/24'
var tags = { project: 'hub-lab', 'safe-to-delete': 'yes' }

// ------------------------------------------------------------------ firewalls on each subnet
resource fwNsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: 'nsg-hub-fw'
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        // The default rules drop traffic that is only passing through to the internet.
        name: 'inside-networks-may-use-the-firewall'
        properties: {
          priority: 100, direction: 'Inbound', access: 'Allow', protocol: '*'
          sourceAddressPrefixes: [ '10.20.0.0/16', '10.30.0.0/16', office ]
          sourcePortRange: '*', destinationAddressPrefix: '*', destinationPortRange: '*'
        }
      }
    ]
  }
}

resource spokeNsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: 'nsg-spokes'
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'web-from-office'
        properties: {
          priority: 100, direction: 'Inbound', access: 'Allow', protocol: 'Tcp'
          sourceAddressPrefix: office, sourcePortRange: '*'
          destinationAddressPrefix: '*', destinationPortRange: '80'
        }
      }
      {
        name: 'ping-from-office'
        properties: {
          priority: 110, direction: 'Inbound', access: 'Allow', protocol: 'Icmp'
          sourceAddressPrefix: office, sourcePortRange: '*'
          destinationAddressPrefix: '*', destinationPortRange: '*'
        }
      }
      {
        // Left to the hub firewall on purpose, so the lab shows that it does its job.
        name: 'other-spokes-are-stopped-by-the-hub-firewall'
        properties: {
          priority: 120, direction: 'Inbound', access: 'Allow', protocol: 'Tcp'
          sourceAddressPrefix: '10.0.0.0/8', sourcePortRange: '*'
          destinationAddressPrefix: '*', destinationPortRange: '80'
        }
      }
    ]
  }
}

resource officeNsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: 'nsg-office'
  location: location
  tags: tags
}

// ------------------------------------------------------------------ routes
resource spokeRoutes 'Microsoft.Network/routeTables@2024-05-01' = {
  name: 'rt-spokes'
  location: location
  tags: tags
  properties: {
    disableBgpRoutePropagation: true      // otherwise the VPN gateway adds a way round the firewall
    routes: [ {
      name: 'everything-to-the-firewall'
      properties: { addressPrefix: '0.0.0.0/0', nextHopType: 'VirtualAppliance', nextHopIpAddress: fwIp }
    } ]
  }
}

resource gatewayRoutes 'Microsoft.Network/routeTables@2024-05-01' = {
  name: 'rt-gateway'
  location: location
  tags: tags
  properties: {
    routes: [for s in [ { n: 'app', p: '10.20.0.0/16' }, { n: 'test', p: '10.30.0.0/16' } ]: {
      name: '${s.n}-through-the-firewall'
      properties: { addressPrefix: s.p, nextHopType: 'VirtualAppliance', nextHopIpAddress: fwIp }
    }]
  }
}

resource officeRoutes 'Microsoft.Network/routeTables@2024-05-01' = {
  name: 'rt-office'
  location: location
  tags: tags
  properties: {
    routes: vpn ? [] : [ {
      name: 'cloud-through-the-firewall'
      properties: { addressPrefix: '10.0.0.0/8', nextHopType: 'VirtualAppliance', nextHopIpAddress: fwIp }
    } ]
  }
}

// ------------------------------------------------------------------ networks
resource hub 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: 'vnet-hub'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: [ '10.10.0.0/16' ] }
    subnets: [
      { name: 'GatewaySubnet', properties: { addressPrefix: '10.10.0.0/27', routeTable: { id: gatewayRoutes.id } } }
      { name: 'firewall', properties: { addressPrefix: '10.10.1.0/24', networkSecurityGroup: { id: fwNsg.id } } }
    ]
  }
}

resource spokes 'Microsoft.Network/virtualNetworks@2024-05-01' = [for s in [ { n: 'app', o: 20 }, { n: 'test', o: 30 } ]: {
  name: 'vnet-${s.n}'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: [ '10.${s.o}.0.0/16' ] }
    subnets: [ {
      name: 'servers'
      properties: {
        addressPrefix: '10.${s.o}.1.0/24'
        networkSecurityGroup: { id: spokeNsg.id }
        routeTable: { id: spokeRoutes.id }
        defaultOutboundAccess: false        // the only way out is through the hub
      }
    } ]
  }
}]

resource officeNet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: 'vnet-office'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: [ office ] }
    subnets: [ {
      name: 'office'
      properties: {
        addressPrefix: office
        networkSecurityGroup: { id: officeNsg.id }
        routeTable: { id: officeRoutes.id }
      }
    } ]
  }
}

@batchSize(1)      // Azure refuses two peering changes on one network at once
resource hubToSpoke 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-05-01' = [for i in range(0, 2): {
  parent: hub
  name: 'to-spoke-${i}'
  properties: {
    remoteVirtualNetwork: { id: spokes[i].id }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: true               // share the hub's one VPN gateway
  }
  dependsOn: [ gateway ]
}]

resource spokeToHub 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-05-01' = [for i in range(0, 2): {
  parent: spokes[i]
  name: 'to-hub'
  properties: {
    remoteVirtualNetwork: { id: hub.id }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    useRemoteGateways: vpn
  }
  dependsOn: [ hubToSpoke ]
}]

resource officePeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-05-01' = if (!vpn) {
  parent: officeNet
  name: 'to-hub'
  properties: { remoteVirtualNetwork: { id: hub.id }, allowVirtualNetworkAccess: true, allowForwardedTraffic: true }
}

resource hubToOffice 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-05-01' = if (!vpn) {
  parent: hub
  name: 'to-office'
  properties: { remoteVirtualNetwork: { id: officeNet.id }, allowVirtualNetworkAccess: true, allowForwardedTraffic: true }
  dependsOn: [ hubToSpoke, officePeering ]
}

// ------------------------------------------------------------------ names
resource dns 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: 'lab.internal'
  location: 'global'
  tags: tags
  resource records 'A' = [for r in [ { n: 'app', ip: appIp }, { n: 'test', ip: testIp } ]: {
    name: r.n
    properties: { ttl: 60, aRecords: [ { ipv4Address: r.ip } ] }
  }]
  resource hubLink 'virtualNetworkLinks' = {
    name: 'hub'
    location: 'global'
    properties: { registrationEnabled: false, virtualNetwork: { id: hub.id } }
  }
  resource spokeLinks 'virtualNetworkLinks' = [for i in range(0, 2): {
    name: 'spoke-${i}'
    location: 'global'
    properties: { registrationEnabled: false, virtualNetwork: { id: spokes[i].id } }
  }]
}

// ------------------------------------------------------------------ VPN
resource ips 'Microsoft.Network/publicIPAddresses@2024-05-01' = [for n in [ 'hub-fw', 'office' ]: {
  name: 'pip-${n}'
  location: location
  tags: tags
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}]

resource gatewayIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = if (vpn) {
  name: 'pip-gateway'
  location: location
  tags: tags
  sku: { name: 'Standard' }
  zones: [ '1', '2', '3' ]
  properties: { publicIPAllocationMethod: 'Static' }
}

resource gateway 'Microsoft.Network/virtualNetworkGateways@2024-05-01' = if (vpn) {
  name: 'vpngw-hub'
  location: location
  tags: tags
  properties: {
    gatewayType: 'Vpn'
    vpnType: 'RouteBased'
    sku: { name: 'VpnGw1AZ', tier: 'VpnGw1AZ' }
    vpnGatewayGeneration: 'Generation1'
    ipConfigurations: [ {
      name: 'main'
      properties: {
        publicIPAddress: { id: gatewayIp!.id }
        subnet: { id: '${hub.id}/subnets/GatewaySubnet' }
      }
    } ]
  }
}

resource officeSide 'Microsoft.Network/localNetworkGateways@2024-05-01' = if (vpn) {
  name: 'lng-office'
  location: location
  tags: tags
  properties: {
    gatewayIpAddress: ips[1].properties.ipAddress
    localNetworkAddressSpace: { addressPrefixes: [ office ] }
  }
}

resource tunnel 'Microsoft.Network/connections@2024-05-01' = if (vpn) {
  name: 'cn-office'
  location: location
  tags: tags
  properties: {
    connectionType: 'IPsec'
    connectionProtocol: 'IKEv2'
    virtualNetworkGateway1: { id: gateway!.id, properties: {} }
    localNetworkGateway2: { id: officeSide!.id, properties: {} }
    sharedKey: vpnSharedKey
    ipsecPolicies: [ {                      // must match azure/office.yaml
      ikeEncryption: 'AES256', ikeIntegrity: 'SHA256', dhGroup: 'DHGroup14'
      ipsecEncryption: 'GCMAES256', ipsecIntegrity: 'GCMAES256', pfsGroup: 'PFS2048'
      saLifeTimeSeconds: 27000, saDataSizeKilobytes: 102400000
    } ]
  }
}

// ------------------------------------------------------------------ machines
module firewall 'vm.bicep' = {
  name: 'vm-hub-fw'
  params: {
    name: 'hub-fw', location: location, tags: tags, size: vmSize, sshPublicKey: sshPublicKey
    subnetId: '${hub.id}/subnets/firewall', privateIp: fwIp, publicIpId: ips[0].id, canForward: true
    setup: replace(loadTextContent('firewall.yaml'), 'RULES_FILE', base64(loadTextContent('../firewall/rules.nft')))
  }
}

module apps 'vm.bicep' = [for (a, i) in [ { n: 'app', ip: appIp, say: 'live app' }, { n: 'test', ip: testIp, say: 'test app' } ]: {
  name: 'vm-${a.n}'
  params: {
    name: a.n, location: location, tags: tags, size: vmSize, sshPublicKey: sshPublicKey
    subnetId: '${spokes[i].id}/subnets/servers', privateIp: a.ip
    setup: replace(loadTextContent('web.yaml'), 'APP_NAME', a.say)
  }
}]

var withGateway = replace(loadTextContent('office.yaml'), 'GATEWAY_IP', vpn ? gatewayIp!.properties.ipAddress : '')
var withOffice = replace(withGateway, 'OFFICE_IP', ips[1].properties.ipAddress)
module officeVm 'vm.bicep' = {
  name: 'vm-office'
  params: {
    name: 'office', location: location, tags: tags, size: vmSize, sshPublicKey: sshPublicKey
    subnetId: '${officeNet.id}/subnets/office', privateIp: officeIp, publicIpId: ips[1].id
    setup: vpn ? replace(withOffice, 'SHARED_KEY', vpnSharedKey) : '#cloud-config\n'
  }
}

// ------------------------------------------------------------------ money
resource budget 'Microsoft.Consumption/budgets@2023-11-01' = if (!empty(budgetEmail)) {
  name: 'hub-lab'
  properties: {
    category: 'Cost'
    amount: budgetAmount
    timeGrain: 'Monthly'
    timePeriod: { startDate: budgetStart }
    notifications: {
      half: { enabled: true, operator: 'GreaterThan', threshold: 50, contactEmails: [ budgetEmail ] }
      forecast: { enabled: true, operator: 'GreaterThan', threshold: 100, thresholdType: 'Forecasted', contactEmails: [ budgetEmail ] }
    }
  }
}
