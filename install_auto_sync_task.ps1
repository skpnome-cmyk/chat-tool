param(
    [string]$TaskName = "SivMeyChat_VPS_Backup",
    [int]$IntervalHours = 1,
    [string]$VpsHost = "root@153.79.248.105",
    [int]$SshPort = 22022,
    [switch]$SyncToDocker
)

$ErrorActionPreference = "Stop"

# 1. Ensure SSH Ed25519 key exists for passwordless Task Scheduler execution
$sshDir = Join-Path $env:USERPROFILE ".ssh"
$keyPath = Join-Path $sshDir "id_ed25519"
$pubPath = "$keyPath.pub"
if (!(Test-Path $sshDir)) { New-Item -ItemType Directory -Force -Path $sshDir | Out-Null }
if (!(Test-Path $keyPath)) {
    Write-Host "Generating passwordless SSH key at $keyPath ..." -ForegroundColor Cyan
    ssh-keygen -t ed25519 -f $keyPath -N '""' | Out-Null
}
if (Test-Path $pubPath) {
    $pubKey = (Get-Content $pubPath -Raw).Trim()
    Write-Host ""
    Write-Host "=== 1. INSTALL SSH KEY ON VPS (run once if not added yet) ===" -ForegroundColor Yellow
    Write-Host "ssh -p $SshPort $VpsHost `"mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '$pubKey' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys`"" -ForegroundColor Green
    Write-Host ""
}

# 2. Register Scheduled Task (runs at logon + every N hours + catches up if PC was off!)
$scriptPath = "C:\Users\MY LOVE\Desktop\Tool Chat\sync_vps_backup.ps1"
$argStr = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$scriptPath`""
if ($SyncToDocker) { $argStr += " -SyncToDocker" }

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argStr
$trigRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours $IntervalHours)
$trigLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 20) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($trigRepeat, $trigLogon) -Principal $principal -Settings $settings -Force | Out-Null

Write-Host "=== 2. WINDOWS TASK SCHEDULER INSTALLED ===" -ForegroundColor Cyan
Write-Host "Task Name       : $TaskName"
Write-Host "Interval        : Every $IntervalHours hour(s) + On Logon"
Write-Host "Missed Catch-Up : Enabled (StartWhenAvailable - runs automatically when PC turns back on)"
Write-Host "Backup Location : C:\Users\MY LOVE\Desktop\Tool Chat\vps_backup\"
