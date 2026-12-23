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

# The list of installed programs. Some entries have no name at all, as in every real registry.
function Get-ChildItem {
    param($Path)
    foreach ($name in @($null) + $Pc.programs) {
        $entry = [pscustomobject]@{ DisplayName = $name }
        $entry | Add-Member -PassThru -MemberType ScriptMethod -Name GetValue -Value { param($Value) $this.$Value }
    }
}
function Get-ItemProperty { param($Path) if ($Pc.registry.ContainsKey($Path)) { [pscustomobject]$Pc.registry[$Path] } }
function Set-ItemProperty { param($Path, $Name, $Value) $Pc.registry[$Path][$Name] = $Value }
function Remove-ItemProperty { param($Path, $Name) $Pc.registry[$Path].Remove($Name) }
function New-Item { param($Path, [switch]$Force) $Pc.registry[$Path] = @{} }
function Test-Path {
    param($Path)
    if ($Path -like 'HKLM:*') { $Pc.registry.ContainsKey($Path) }
    else { Microsoft.PowerShell.Management\Test-Path $Path }
}

if ($Pc.winget) { function winget { throw 'winget has to be started with a time limit' } }
function Invoke-WebRequest { param($Uri, $OutFile, [switch]$UseBasicParsing) Set-Content $OutFile $Pc.downloads[$Uri] -NoNewline }
function Start-Process {
    param($FilePath, $ArgumentList, [switch]$NoNewWindow, [switch]$PassThru, $RedirectStandardOutput)
    Set-Content $RedirectStandardOutput 'Progress: 100%'
    $process = [pscustomobject]@{ Id = 4321; Handle = 1; ExitCode = 0; Done = $true }
    if ($FilePath -eq 'winget') {
        $id = $ArgumentList[$ArgumentList.IndexOf('--id') + 1]
        if ($id -eq $Pc.hangs) { $process.Done = $false }
        elseif ($Pc.winget.ContainsKey($id)) { $Pc.programs += $Pc.winget[$id] }
        else { $process.ExitCode = -1978335212 }
    }
    else {
        $Pc.programs += Get-Content $ArgumentList[1].Trim('"')
        $process.ExitCode = 3010
    }
    $process | Add-Member -PassThru -MemberType ScriptMethod -Name WaitForExit -Value {
        param($Milliseconds)
        $Pc.waited_min = $Milliseconds / 60000
        $this.Done
    }
}
function taskkill.exe { $Pc.killed = $args -join ' ' }

function Get-LocalUser { foreach ($name in $Pc.users) { [pscustomobject]@{ Name = $name } } }
function New-LocalUser { param($Name, $FullName, $Password) $Pc.users += $Name; $Pc.full_name = $FullName }
function Add-LocalGroupMember { param($SID, $Member) $Pc.groups[$SID] += $Member }
function Get-LocalGroup { param($SID) [pscustomobject]@{ Name = $SID } }
function Remove-LocalGroupMember { param($SID, $Member) $Pc.groups[$SID] = @($Pc.groups[$SID] | Where-Object { $_ -ne $Member }) }
function net.exe {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'user') { $Pc.must_change_password = $args[1]; return }
    # The number is what is left of an account that was deleted.
    "Alias name     $($args[1])", '', 'Members', '', ('-' * 79)
    $Pc.groups[$args[1]]
    'S-1-5-21-3623811015-3361044348-30300820-1013', 'The command completed successfully.', ''
}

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
