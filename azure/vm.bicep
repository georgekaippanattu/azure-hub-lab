// One small Ubuntu machine with a fixed private address.
param name string
param location string
param tags object
param size string
param subnetId string
param privateIp string
param publicIpId string = ''
param canForward bool = false
@secure()
param setup string
param sshPublicKey string

resource nic 'Microsoft.Network/networkInterfaces@2024-05-01' = {
  name: 'nic-${name}'
  location: location
  tags: tags
  properties: {
    enableIPForwarding: canForward      // without this Azure drops traffic that isn't for the machine itself
    ipConfigurations: [
      {
        name: 'main'
        properties: {
          subnet: { id: subnetId }
          privateIPAllocationMethod: 'Static'
          privateIPAddress: privateIp
          publicIPAddress: empty(publicIpId) ? null : { id: publicIpId }
        }
      }
    ]
  }
}

resource vm 'Microsoft.Compute/virtualMachines@2024-07-01' = {
  name: 'vm-${name}'
  location: location
  tags: tags
  properties: {
    hardwareProfile: { vmSize: size }
    storageProfile: {
      imageReference: { publisher: 'Canonical', offer: 'ubuntu-24_04-lts', sku: 'server', version: 'latest' }
      osDisk: { createOption: 'FromImage', deleteOption: 'Delete', managedDisk: { storageAccountType: 'Standard_LRS' } }
    }
    osProfile: {
      computerName: name
      adminUsername: 'labadmin'
      customData: base64(setup)
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: { publicKeys: [ { path: '/home/labadmin/.ssh/authorized_keys', keyData: sshPublicKey } ] }
      }
    }
    networkProfile: { networkInterfaces: [ { id: nic.id, properties: { deleteOption: 'Delete' } } ] }
    diagnosticsProfile: { bootDiagnostics: { enabled: true } }
  }
}
