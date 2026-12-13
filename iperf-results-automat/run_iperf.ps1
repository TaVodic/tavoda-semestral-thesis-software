param(
    [Parameter(Mandatory=$true)][string]$IperfPath,
    [Parameter(Mandatory=$true)][ValidateSet('client','server')][string]$Mode,
    [Parameter(Mandatory=$true)][int]$Duration,
    [Parameter(Mandatory=$true)][int]$Port,
    [Parameter(Mandatory=$true)][string]$OutputFile,
    [Parameter(Mandatory=$true)][string]$BindAddress,
    [string]$ServerAddress
)
$ErrorActionPreference = 'Stop'
try {
    $iperfArguments = @('-p', "$Port", '-i', '1', '-B', $BindAddress, '-o', $OutputFile)
    if ($Mode -eq 'client') {
        $iperfArguments += @('-c', $ServerAddress, '-t', "$Duration", '-C')
    } else {
        # Python stops the server after the validated final report, or on its
        # overall timeout. A separate iperf server timer can cut a transfer short.
        $iperfArguments += @('-s', '-1')
    }
    & $IperfPath @iperfArguments
    exit $LASTEXITCODE
} catch {
    Write-Error $_
    exit 1
}
