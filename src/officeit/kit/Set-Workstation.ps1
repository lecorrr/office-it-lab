<#
.SYNOPSIS
    Перевіряє робочий комп'ютер із Windows за стандартом компанії, а з -Apply і налаштовує його.
.DESCRIPTION
    Стандарт лежить поруч, у standard.json: його разом із цим скриптом пакує
    `officeit desk kit`. Без -Apply скрипт нічого не змінює.

    Код завершення 0, коли все гаразд, і 1, коли ні.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Set-Workstation.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Set-Workstation.ps1 -Apply
#>
[CmdletBinding()]
param(
    # Привести комп'ютер до стандарту.
    [switch]$Apply,
    # Не перепитувати, чи це той комп'ютер.
    [switch]$Yes,
    # Інший стандарт, а не той, що лежить поруч.
    [string]$StandardFile
)

Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # індикатор завантаження сповільнює його в кілька разів

# Групи впізнаємо за номерами: їхні назви залежать від мови Windows.
$Administrators = 'S-1-5-32-544'
$Users = 'S-1-5-32-545'
$Uninstall = 'Microsoft\Windows\CurrentVersion\Uninstall'
$ScreenPolicy = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
$UpdatePolicy = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
$AgentSettings = 'HKLM:\SOFTWARE\GLPI-Agent'
$RustDesk = Join-Path $env:ProgramFiles 'RustDesk\rustdesk.exe'
# Тихий інсталятор інколи все ж показує вікно, якого ніхто не бачить, і чекає на відповідь.
$InstallLimitMin = 15

# Саме тут, а не в param: там Windows PowerShell, запущений із -File, ще не знає $PSScriptRoot.
if (-not $StandardFile) { $StandardFile = Join-Path $PSScriptRoot 'standard.json' }
$standard = Get-Content -Path $StandardFile -Raw -Encoding UTF8 | ConvertFrom-Json
# Те, що треба записати, бо вдруге його не побачити.
$notes = New-Object System.Collections.Generic.List[string]

function Get-RegistryValue([string]$Path, [string]$Name) {
    $item = Get-ItemProperty -Path $Path -ErrorAction SilentlyContinue
    if ($null -ne $item -and $item.PSObject.Properties[$Name]) { $item.$Name }
}

function Write-RegistryValue([string]$Path, [string]$Name, $Value) {
    if (-not (Test-Path -Path $Path)) { New-Item -Path $Path -Force | Out-Null }
    Set-ItemProperty -Path $Path -Name $Name -Value $Value
}

function Get-InstalledName {
    $places = "HKLM:\SOFTWARE\$Uninstall", "HKLM:\SOFTWARE\WOW6432Node\$Uninstall", "HKCU:\SOFTWARE\$Uninstall"
    # Не Get-ItemProperty: вона читає всі значення, і через одне зіпсоване не віддає решти.
    Get-ChildItem -Path $places -ErrorAction SilentlyContinue |
        ForEach-Object { [string]$_.GetValue('DisplayName') } |
        Where-Object { $_ }
}

function Find-MissingProgram {
    $installed = @(Get-InstalledName)
    $standard.windows.programs | Where-Object {
        $name = $_.name
        -not ($installed | Where-Object { $_.StartsWith($name, 'OrdinalIgnoreCase') })
    }
}

function Invoke-Installer([string]$Command, [string[]]$Arguments) {
    $said = Join-Path $env:TEMP 'set-workstation.log'
    $process = Start-Process -FilePath $Command -ArgumentList $Arguments -NoNewWindow -PassThru -RedirectStandardOutput $said
    $null = $process.Handle  # інакше Windows PowerShell потім не знає коду завершення
    if (-not $process.WaitForExit($InstallLimitMin * 60000)) {
        taskkill.exe /PID $process.Id /T /F | Out-Null
        throw "не завершилося за $InstallLimitMin хв, встановіть вручну"
    }
    Remove-Item -Path $said -ErrorAction SilentlyContinue
    $process.ExitCode
}

function Install-Program($Program) {
    if ($Program.PSObject.Properties['url']) {
        Install-Download -Program $Program
        return
    }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw 'немає winget, оновіть «Інсталятор програм» у Microsoft Store'
    }
    $code = Invoke-Installer -Command 'winget' -Arguments 'install', '--id', $Program.id, '--exact', '--silent',
        '--scope', 'machine', '--disable-interactivity', '--accept-package-agreements', '--accept-source-agreements'
    if ($code -ne 0) { throw ('winget: код 0x{0:X8}' -f $code) }
}

function Install-Download($Program) {
    $file = Join-Path $env:TEMP ([IO.Path]::GetFileName(([uri]$Program.url).AbsolutePath))
    try {
        Invoke-WebRequest -Uri $Program.url -OutFile $file -UseBasicParsing
        $hash = (Get-FileHash -Path $file -Algorithm SHA256).Hash
        if ($hash -ne $Program.sha256) { throw "завантажено не той файл: його SHA-256 $hash" }
        $code = Invoke-Installer -Command 'msiexec.exe' -Arguments '/i', "`"$file`"", '/qn', '/norestart'
        # 3010: встановлено, треба перезавантажити.
        if ($code -notin 0, 3010) { throw "msiexec: код $code" }
    }
    finally {
        Remove-Item -Path $file -ErrorAction SilentlyContinue
    }
}

# Одна невдача не заважає решті програм.
function Install-Missing {
    $failed = foreach ($program in @(Find-MissingProgram)) {
        try { Install-Program -Program $program }
        catch { [pscustomobject]@{ Name = $program.name; Why = $_.Exception.Message } }
    }
    if ($failed) {
        throw (($failed | Group-Object Why | ForEach-Object { "$($_.Group.Name -join ', '): $($_.Name)" }) -join '; ')
    }
}

function Get-RandomPassword {
    $bytes = New-Object byte[] 12
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    $random.GetBytes($bytes)
    $random.Dispose()
    # Кінець потрібен там, де Windows вимагає цифру й інший знак.
    "$([Convert]::ToBase64String($bytes))-7"
}

function Add-Person {
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute(
        'PSAvoidUsingConvertToSecureStringWithPlainText', '', Justification = 'It was made up here')]
    param()
    $password = Get-RandomPassword
    $secret = ConvertTo-SecureString -String $password -AsPlainText -Force
    New-LocalUser -Name $standard.login -FullName $standard.person -Password $secret | Out-Null
    Add-LocalGroupMember -SID $Users -Member $standard.login
    # Попросити новий пароль під час першого входу.
    net.exe user $standard.login /logonpasswordchg:yes | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "net user: код $LASTEXITCODE" }
    $notes.Add("Перший пароль Windows для $($standard.login): $password")
}

function Test-IsAdministrator([string]$Login) {
    # Не Get-LocalGroupMember: вона відмовляє, коли в групі є вже вилучений обліковий запис.
    $members = net.exe localgroup (Get-LocalGroup -SID $Administrators).Name
    if ($LASTEXITCODE -ne 0) { throw "net localgroup: код $LASTEXITCODE" }
    $members -contains $Login
}

function Test-Encryption {
    if (-not (Get-Command Get-BitLockerVolume -ErrorAction SilentlyContinue)) {
        throw 'тут немає BitLocker, потрібна Windows Pro'
    }
    $volume = Get-BitLockerVolume -MountPoint $env:SystemDrive
    if ("$($volume.VolumeStatus)" -eq 'EncryptionInProgress') {
        return "ще триває, готово $($volume.EncryptionPercentage)%"
    }
    if ("$($volume.ProtectionStatus)" -ne 'On') { 'диск не зашифровано' }
}

function Enable-Encryption {
    $volume = Get-BitLockerVolume -MountPoint $env:SystemDrive
    $kinds = @($volume.KeyProtector | ForEach-Object { "$($_.KeyProtectorType)" })
    if ('RecoveryPassword' -notin $kinds) {
        Add-BitLockerKeyProtector -MountPoint $env:SystemDrive -RecoveryPasswordProtector | Out-Null
    }
    if ("$($volume.VolumeStatus)" -eq 'FullyDecrypted') {
        Enable-BitLocker -MountPoint $env:SystemDrive -TpmProtector -UsedSpaceOnly -SkipHardwareTest | Out-Null
    }
    else {
        # Нова Windows 11 буває зашифрована з коробки, але ключ лежить поруч відкритим.
        if ('Tpm' -notin $kinds) {
            Add-BitLockerKeyProtector -MountPoint $env:SystemDrive -TpmProtector | Out-Null
        }
        Resume-BitLocker -MountPoint $env:SystemDrive | Out-Null
    }
    (Get-BitLockerVolume -MountPoint $env:SystemDrive).KeyProtector |
        Where-Object { "$($_.KeyProtectorType)" -eq 'RecoveryPassword' } |
        ForEach-Object { $notes.Add("Ключ відновлення BitLocker $($_.KeyProtectorId): $($_.RecoveryPassword)") }
}

function Test-Antivirus {
    $defender = Get-MpComputerStatus
    if (-not $defender.RealTimeProtectionEnabled) { return 'захист у реальному часі вимкнено' }
    if ($defender.AntivirusSignatureAge -gt 3) { "базам уже $($defender.AntivirusSignatureAge) дн." }
}

function Test-RustDesk {
    $wrong = foreach ($option in $standard.rustdesk.PSObject.Properties) {
        # Без конвеєра програма з вікном не віддає того, що друкує.
        $value = (& $RustDesk --option $option.Name | Out-String).Trim()
        if ($value -ne $option.Value) { $option.Name }
    }
    if ($wrong) { "інші налаштування: $($wrong -join ', ')" }
}

# Test повертає, що не так, або нічого, а виняток означає, що виправити це звідси не можна.
# Без Fix це справа людини. Installed каже, чи є взагалі що перевіряти.
$rules = @(
    @{
        Name = 'Версія Windows'
        Test = {
            $build = [int](Get-CimInstance -ClassName Win32_OperatingSystem).BuildNumber
            if ($build -lt $standard.windows.build) { "збірка $build, треба $($standard.windows.build): оновіть через Windows Update" }
        }
    }
    @{
        Name = 'Програми'
        Test = { $missing = @(Find-MissingProgram); if ($missing) { "бракує: $($missing.name -join ', ')" } }
        Fix  = { Install-Missing }
    }
    @{
        Name = 'Заборонені програми'
        Test = {
            $installed = @(Get-InstalledName)
            $found = $standard.forbidden | Where-Object {
                $name = $_
                $installed | Where-Object { $_.StartsWith($name, 'OrdinalIgnoreCase') }
            }
            if ($found) { "вилучіть: $($found -join ', ')" }
        }
    }
    @{
        Name = 'Обліковий запис'
        Test = { if (-not (Get-LocalUser | Where-Object Name -EQ $standard.login)) { "немає $($standard.login)" } }
        Fix  = { Add-Person }
    }
    @{
        Name = 'Права'
        Test = { if (Test-IsAdministrator -Login $standard.login) { "$($standard.login) має права адміністратора" } }
        Fix  = {
            if ($env:USERNAME -eq $standard.login) { throw 'увійдіть під адміністратором, а не під цим записом' }
            Remove-LocalGroupMember -SID $Administrators -Member $standard.login
        }
    }
    @{
        Name = 'Брандмауер'
        Test = {
            $off = Get-NetFirewallProfile | Where-Object { "$($_.Enabled)" -ne 'True' }
            if ($off) { "вимкнено для: $($off.Name -join ', ')" }
        }
        Fix  = { Set-NetFirewallProfile -All -Enabled True }
    }
    @{
        Name = 'Антивірус'
        Test = { Test-Antivirus }
        Fix  = { Set-MpPreference -DisableRealtimeMonitoring $false; Update-MpSignature }
    }
    @{
        Name = 'Оновлення Windows'
        Test = { if ((Get-RegistryValue $UpdatePolicy 'NoAutoUpdate') -eq 1) { 'автоматичні оновлення вимкнено' } }
        Fix  = { Remove-ItemProperty -Path $UpdatePolicy -Name 'NoAutoUpdate' }
    }
    @{
        Name = 'Блокування екрана'
        Test = {
            $seconds = Get-RegistryValue $ScreenPolicy 'InactivityTimeoutSecs'
            if (-not $seconds) { return 'не вмикається саме' }
            if ($seconds -gt $standard.screen_lock_min * 60) { "аж через $($seconds / 60) хв" }
        }
        # [int], бо новіший PowerShell читає з файлу довгі числа, а така довжина тут не діє.
        Fix  = { Write-RegistryValue $ScreenPolicy 'InactivityTimeoutSecs' ([int]($standard.screen_lock_min * 60)) }
    }
    @{
        Name = 'Агент GLPI'
        Installed = { Get-Service -Name 'glpi-agent' -ErrorAction SilentlyContinue }
        Test = {
            $wrong = $standard.glpi_agent.PSObject.Properties |
                Where-Object { (Get-RegistryValue $AgentSettings $_.Name) -ne $_.Value }
            if ($wrong) { "інші налаштування: $($wrong.Name -join ', ')" }
        }
        Fix  = {
            foreach ($option in $standard.glpi_agent.PSObject.Properties) {
                Write-RegistryValue $AgentSettings $option.Name $option.Value
            }
            Restart-Service -Name 'glpi-agent'
        }
    }
    @{
        Name = 'RustDesk'
        Installed = { Test-Path -Path $RustDesk }
        Test = { Test-RustDesk }
        Fix  = {
            foreach ($option in $standard.rustdesk.PSObject.Properties) {
                & $RustDesk --option $option.Name $option.Value | Out-Null
            }
        }
    }
    @{
        Name = 'Шифрування диска'
        Test = { Test-Encryption }
        Fix  = { Enable-Encryption }
    }
    # Остання, бо потім до перезавантаження Windows живе з двома назвами.
    @{
        Name = "Назва комп'ютера"
        Test = { if ($env:COMPUTERNAME -ne $standard.computer) { "зараз $env:COMPUTERNAME, а має бути $($standard.computer)" } }
        Fix  = {
            Rename-Computer -NewName $standard.computer -Force -WarningAction SilentlyContinue
            $notes.Add("Нову назву $($standard.computer) комп'ютер отримає після перезавантаження.")
        }
        Late = $true
    }
)

function Get-Problem($Rule) {
    if ($Rule.ContainsKey('Installed') -and -not (& $Rule.Installed)) { throw 'не встановлено' }
    & $Rule.Test
}

# Рівень прав: високий або системний.
if (-not (whoami.exe /groups | Select-String -SimpleMatch 'S-1-16-12288', 'S-1-16-16384')) {
    Write-Output 'Запустіть PowerShell від імені адміністратора: інакше видно не все.'
    exit 2
}
Write-Output "Стандарт для $($standard.computer), $($standard.person)"
if ($Apply -and -not $Yes) {
    $answer = Read-Host "Комп'ютер $env:COMPUTERNAME стане $($standard.computer). Продовжити? (так/ні)"
    if ($answer -ne 'так') { Write-Output 'Нічого не змінено.'; exit 2 }
}

$left = 0
foreach ($rule in $rules) {
    $state = 'гаразд'
    $problem = $null
    try {
        $problem = Get-Problem -Rule $rule
        if ($problem -and $Apply -and $rule.ContainsKey('Fix')) {
            & $rule.Fix
            $state = 'зроблено'
            $problem = if ($rule.ContainsKey('Late')) { $null } else { Get-Problem -Rule $rule }
        }
    }
    catch {
        $problem = $_.Exception.Message
    }
    if ($problem) { $state = 'НЕ ТАК'; $left += 1 }
    Write-Output ('{0,-9} {1}{2}' -f $state, $rule.Name, $(if ($problem) { ": $problem" }))
}

if (Test-Path -Path $RustDesk) {
    $notes.Add("RustDesk ID: $((& $RustDesk --get-id | Out-String).Trim())")
}
if ($notes.Count) { Write-Output ''; Write-Output 'Запишіть:'; Write-Output $notes }
if ($left) { exit 1 }
