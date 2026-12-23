# Sets this Windows up with a kit and looks at what came of it.
# Only for a Windows that nobody needs afterwards, such as the pipeline's: it changes the name of
# the computer and its users.
#
#   .\windows.ps1 FOLDER_OF_THE_KIT
param([Parameter(Mandatory)][string]$Kit)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$setup = Join-Path $Kit 'Set-Workstation.ps1'
$standard = Get-Content -Path (Join-Path $Kit 'standard.json') -Raw -Encoding UTF8 | ConvertFrom-Json

# The rest depends on the machine: a server has no TPM, and may have neither winget nor Defender.
$certain = "Назва комп'ютера", 'Версія Windows', 'Заборонені програми', 'Обліковий запис', 'Права',
    'Брандмауер', 'Оновлення Windows', 'Блокування екрана'

function Get-Trouble([string[]]$Said) {
    $certain | Where-Object {
        $fine = '^(гаразд|зроблено) +{0}$' -f [regex]::Escape($_)
        -not ($Said -match $fine)
    }
}

Write-Host '== Look, started the way the guide says'
$said = @(powershell.exe -ExecutionPolicy Bypass -File $setup)
$said | Write-Host
if ($LASTEXITCODE -ne 1) { throw "a new computer cannot be up to the standard, got $LASTEXITCODE" }
if (-not ($said -match $standard.computer)) { throw 'the script has stopped before the first rule' }
if (Get-LocalUser | Where-Object Name -EQ $standard.login) { throw 'looking has changed something' }

Write-Host '== Set up'
$said = @(& $setup -Apply -Yes)
$said | Write-Host
$trouble = Get-Trouble $said
if ($trouble) { throw "not set up: $($trouble -join ', ')" }
$users = net.exe localgroup (Get-LocalGroup -SID 'S-1-5-32-545').Name
if ($standard.login -notin $users) { throw "$($standard.login) is not a user" }
if (-not ($said -match 'Перший пароль Windows')) { throw 'the first password was not shown' }

Write-Host '== Look again'
$said = @(& $setup)
$said | Write-Host
# The new name comes with a restart.
$trouble = Get-Trouble $said | Where-Object { $_ -ne "Назва комп'ютера" }
if ($trouble) { throw "it did not last: $($trouble -join ', ')" }
Write-Host 'The Windows kit works.'
exit 0
