param(
    [Parameter(Mandatory=$true)][string]$Ssid,
    [string]$InterfaceName = '',
    [Parameter(Mandatory=$true)][string]$EspAddress
)
$ErrorActionPreference = 'Stop'
if (-not $InterfaceName) {
    # NDIS WirelessLan=1, Native802_11=9. Do not depend on a localized alias.
    $adapters = @(Get-NetAdapter | Where-Object { $_.NdisPhysicalMedium -in @(1, 9) })
    if ($adapters.Count -ne 1) {
        $names = ($adapters | ForEach-Object { $_.Name }) -join ', '
        throw "Expected one wireless adapter, found $($adapters.Count) ($names). Specify --interface with its exact Windows name."
    }
    $InterfaceName = $adapters[0].Name
}
$profileFile = [System.IO.Path]::GetTempFileName()
try {
    $escaped = [System.Security.SecurityElement]::Escape($Ssid)
    $profile = @"
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>$escaped</name>
  <SSIDConfig><SSID><name>$escaped</name></SSID></SSIDConfig>
  <connectionType>ESS</connectionType><connectionMode>manual</connectionMode>
  <MSM><security><authEncryption><authentication>open</authentication><encryption>none</encryption><useOneX>false</useOneX></authEncryption></security></MSM>
</WLANProfile>
"@
    [System.IO.File]::WriteAllText($profileFile, $profile)
    $existing = & netsh wlan show profile "name=$Ssid" "interface=$InterfaceName" 2>&1
    if ($LASTEXITCODE -ne 0) {
        $result = & netsh wlan add profile "filename=$profileFile" "interface=$InterfaceName" user=current 2>&1
        if ($LASTEXITCODE -ne 0) { throw "Unable to add Wi-Fi profile: $result" }
    }
    $result = & netsh wlan connect "name=$Ssid" "ssid=$Ssid" "interface=$InterfaceName" 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Unable to connect Wi-Fi: $result" }
    $deadline = (Get-Date).AddSeconds(60)
    $stage = 'waiting for Wi-Fi association'
    $addresses = @()
    $ping = New-Object System.Net.NetworkInformation.Ping
    try {
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 1
            $state = & netsh wlan show interfaces 2>&1
            if ($LASTEXITCODE -ne 0) { throw "Unable to query Wi-Fi state: $state" }
            if (($state -join "`n") -notmatch "(?m)^\s*SSID\s*:\s*$([regex]::Escape($Ssid))\s*$") {
                $stage = 'waiting for Wi-Fi association'
                continue
            }
            $addresses = @(Get-NetIPAddress -InterfaceAlias $InterfaceName -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.AddressState -eq 'Preferred' -and $_.IPAddress -notlike '169.254.*' } |
                Select-Object IPAddress, PrefixLength)
            if ($addresses.Count -eq 0) { $stage = 'associated, waiting for IPv4/DHCP'; continue }
            try { $reply = $ping.Send($EspAddress, 1000) } catch { $stage = "associated with IPv4, ping error: $_"; continue }
            if ($reply.Status -eq 'Success') {
                ConvertTo-Json -InputObject $addresses -Compress
                exit 0
            }
            $stage = "associated with IPv4, ESP ping returned $($reply.Status)"
        }
        $ips = ($addresses | ForEach-Object { "$($_.IPAddress)/$($_.PrefixLength)" }) -join ', '
        throw "Wi-Fi readiness timed out for $Ssid ($EspAddress) on $InterfaceName. Last check: $stage. IPv4: $ips. Windows state: $($state -join ' ')"
    } finally { $ping.Dispose() }
} finally {
    Remove-Item -LiteralPath $profileFile -ErrorAction SilentlyContinue
}
