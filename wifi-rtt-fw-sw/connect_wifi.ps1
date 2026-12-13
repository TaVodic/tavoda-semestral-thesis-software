param(
    [Parameter(Mandatory=$true)][string]$Ssid,
    [Parameter(Mandatory=$true)][string]$Password,
    [string]$InterfaceName = '',
    [Parameter(Mandatory=$true)][string]$EspAddress
)
$ErrorActionPreference = 'Stop'
function Write-Step([string]$Message) {
    [Console]::Error.WriteLine("[$(Get-Date -Format HH:mm:ss)] Wi-Fi: $Message")
}
if (-not $InterfaceName) {
    $adapters = @(Get-NetAdapter | Where-Object { $_.NdisPhysicalMedium -in @(1, 9) })
    if ($adapters.Count -ne 1) {
        throw "Expected one wireless adapter. Set INTERFACE in run_measurements.py."
    }
    $InterfaceName = $adapters[0].Name
}
Write-Step "Using adapter '$InterfaceName'; checking profile '$Ssid'"
$profileFile = [System.IO.Path]::GetTempFileName()
try {
    $escaped = [System.Security.SecurityElement]::Escape($Ssid)
    $key = [System.Security.SecurityElement]::Escape($Password)
    $profile = @"
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>$escaped</name>
  <SSIDConfig><SSID><name>$escaped</name></SSID></SSIDConfig>
  <connectionType>ESS</connectionType><connectionMode>manual</connectionMode>
  <MSM><security>
    <authEncryption><authentication>WPA2PSK</authentication><encryption>AES</encryption><useOneX>false</useOneX></authEncryption>
    <sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>$key</keyMaterial></sharedKey>
  </security></MSM>
</WLANProfile>
"@
    [System.IO.File]::WriteAllText($profileFile, $profile)
    $existing = & netsh wlan show profile "name=$Ssid" "interface=$InterfaceName" 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Step "Reusing existing profile '$Ssid' (keeping its scope and credentials)"
    } else {
        Write-Step "Creating current-user profile '$Ssid'"
        $result = & netsh wlan add profile "filename=$profileFile" "interface=$InterfaceName" user=current 2>&1
        if ($LASTEXITCODE -ne 0) { throw "Unable to add Wi-Fi profile: $result" }
    }
    Write-Step "Requesting connection to '$Ssid'"
    $result = & netsh wlan connect "name=$Ssid" "ssid=$Ssid" "interface=$InterfaceName" 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Unable to connect Wi-Fi: $result" }
    $deadline = (Get-Date).AddSeconds(60)
    $stage = 'waiting for association'
    $lastStage = ''
    $lastReport = Get-Date
    $ping = New-Object System.Net.NetworkInformation.Ping
    try {
        while ((Get-Date) -lt $deadline) {
            if ($stage -ne $lastStage -or ((Get-Date) - $lastReport).TotalSeconds -ge 5) {
                Write-Step $stage
                $lastStage = $stage
                $lastReport = Get-Date
            }
            Start-Sleep -Seconds 1
            $connection = @(Get-NetConnectionProfile -InterfaceAlias $InterfaceName -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -eq $Ssid })
            if (-not $connection.Count) { $stage = 'waiting for association'; continue }
            $addresses = @(Get-NetIPAddress -InterfaceAlias $InterfaceName -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.AddressState -eq 'Preferred' -and $_.IPAddress -notlike '169.254.*' } |
                Select-Object IPAddress, PrefixLength)
            if (-not $addresses.Count) { $stage = 'waiting for IPv4/DHCP'; continue }
            try { $reply = $ping.Send($EspAddress, 1000) } catch { $stage = "ping error: $_"; continue }
            if ($reply.Status -eq 'Success') {
                $ipText = ($addresses | ForEach-Object { "$($_.IPAddress)/$($_.PrefixLength)" }) -join ', '
                Write-Step "Ready: '$Ssid', IPv4 $ipText, ESP $EspAddress reachable"
                $state = & netsh wlan show interfaces 2>&1
                [ordered]@{ Interface = $InterfaceName; SSID = $Ssid; Addresses = $addresses;
                    WindowsState = ($state -join [Environment]::NewLine) } | ConvertTo-Json -Depth 5 -Compress
                exit 0
            }
            $stage = "ESP ping returned $($reply.Status)"
        }
        throw "Wi-Fi readiness timed out on $InterfaceName for $Ssid. Last stage: $stage"
    } finally { $ping.Dispose() }
} finally {
    Remove-Item -LiteralPath $profileFile -ErrorAction SilentlyContinue
}
