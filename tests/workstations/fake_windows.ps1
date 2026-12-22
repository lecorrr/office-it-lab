# Runs Set-Workstation.ps1 against an invented computer. The commands below stand in for the
# ones that only Windows has: PowerShell looks for functions before it looks for commands.
param([string]$Script, [string]$StateFile, [string]$Options = '')

$PSStyle.OutputRendering = 'PlainText'
$global:Pc = Get-Content $StateFile -Raw | ConvertFrom-Json -AsHashtable
$env:COMPUTERNAME = $Pc.name
$env:USERNAME = 'setup'
$env:SystemDrive = 'C:'
$env:ProgramFiles = $Pc.program_files
$env:TEMP = [IO.Path]::GetTempPath()

function whoami.exe { if ($Pc.elevated) { 'Mandatory Label\High Mandatory Level  Label  S-1-16-12288' } }
function Get-CimInstance { [pscustomobject]@{ BuildNumber = "$($Pc.build)" } }
function Rename-Computer { param($NewName, [switch]$Force) $Pc.new_name = $NewName }

function Get-ItemProperty {
    param($Path)
    if (@($Path)[0] -like '*Uninstall*') {
        # Some entries have no name at all, as in every real registry.
        [pscustomobject]@{ UninstallString = 'x' }
        foreach ($name in $Pc.programs) { [pscustomobject]@{ DisplayName = $name } }
    }
    elseif ($Pc.registry.ContainsKey($Path)) { [pscustomobject]$Pc.registry[$Path] }
}
function Set-ItemProperty { param($Path, $Name, $Value) $Pc.registry[$Path][$Name] = $Value }
function Remove-ItemProperty { param($Path, $Name) $Pc.registry[$Path].Remove($Name) }
function New-Item { param($Path, [switch]$Force) $Pc.registry[$Path] = @{} }
function Test-Path {
    param($Path)
    if ($Path -like 'HKLM:*') { $Pc.registry.ContainsKey($Path) }
    else { Microsoft.PowerShell.Management\Test-Path $Path }
}

if ($Pc.winget) {
    function winget {
        $id = $args[$args.IndexOf('--id') + 1]
        $global:LASTEXITCODE = if ($Pc.winget.ContainsKey($id)) { 0 } else { -1978335212 }
        if ($LASTEXITCODE -eq 0) { $Pc.programs += $Pc.winget[$id] }
    }
}
function Invoke-WebRequest { param($Uri, $OutFile, [switch]$UseBasicParsing) Set-Content $OutFile $Pc.downloads[$Uri] -NoNewline }
function Start-Process {
    param($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru)
    $Pc.programs += Get-Content $ArgumentList[1].Trim('"')
    [pscustomobject]@{ ExitCode = 3010 }
}

function Get-LocalUser { foreach ($name in $Pc.users) { [pscustomobject]@{ Name = $name } } }
function New-LocalUser { param($Name, $FullName, $Password) $Pc.users += $Name; $Pc.full_name = $FullName }
function Add-LocalGroupMember { param($SID, $Member) $Pc.groups[$SID] += $Member }
function Get-LocalGroupMember { param($SID) foreach ($name in $Pc.groups[$SID]) { [pscustomobject]@{ Name = "$($Pc.name)\$name" } } }
function Remove-LocalGroupMember { param($SID, $Member) $Pc.groups[$SID] = @($Pc.groups[$SID] | Where-Object { $_ -ne $Member }) }
function net.exe { $Pc.must_change_password = $args[1]; $global:LASTEXITCODE = 0 }

function Get-NetFirewallProfile { foreach ($name in 'Domain', 'Private', 'Public') { [pscustomobject]@{ Name = $name; Enabled = $Pc.firewall[$name] } } }
function Set-NetFirewallProfile { param([switch]$All, $Enabled) foreach ($name in 'Domain', 'Private', 'Public') { $Pc.firewall[$name] = "$Enabled" -eq 'True' } }
function Get-MpComputerStatus { [pscustomobject]@{ RealTimeProtectionEnabled = $Pc.antivirus; AntivirusSignatureAge = $Pc.signature_age } }
function Set-MpPreference { param($DisableRealtimeMonitoring) $Pc.antivirus = -not $DisableRealtimeMonitoring }
function Update-MpSignature { $Pc.signature_age = 0 }
function Get-Service { param($Name) if ($Pc.programs -like 'GLPI Agent*') { [pscustomobject]@{ Name = $Name } } }
function Restart-Service { param($Name) $Pc.restarted = $Name }

if ($Pc.disk) {
    function Get-BitLockerVolume {
        $protectors = foreach ($kind in $Pc.disk.protectors) { [pscustomobject]@{ KeyProtectorType = $kind; KeyProtectorId = "{$kind}"; RecoveryPassword = '111111-222222' } }
        [pscustomobject]@{ VolumeStatus = $Pc.disk.status; ProtectionStatus = $Pc.disk.protection; EncryptionPercentage = $Pc.disk.percent; KeyProtector = @($protectors) }
    }
    function Add-BitLockerKeyProtector { param($MountPoint, [switch]$RecoveryPasswordProtector, [switch]$TpmProtector) $Pc.disk.protectors += $(if ($TpmProtector) { 'Tpm' } else { 'RecoveryPassword' }) }
    function Enable-BitLocker { param($MountPoint, [switch]$TpmProtector, [switch]$UsedSpaceOnly, [switch]$SkipHardwareTest) $Pc.disk.protectors += 'Tpm'; $Pc.disk.status = 'EncryptionInProgress'; $Pc.disk.percent = 12 }
    function Resume-BitLocker { if ($Pc.disk.protectors.Count -lt 2) { throw 'no protectors' }; $Pc.disk.protection = 'On' }
}

$parameters = @{}
foreach ($option in $Options -split ',' -ne '') { $parameters[$option] = $true }
& $Script @parameters
$code = $LASTEXITCODE
$Pc | ConvertTo-Json -Depth 5 | Set-Content $StateFile
exit $code
