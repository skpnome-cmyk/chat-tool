param(
    [string]$VpsHost = "root@153.79.248.105",
    [int]$SshPort = 22022,
    [string]$RemoteDir = "/opt/chat-tool",
    [string]$BackupRoot = "C:\Users\MY LOVE\Desktop\Tool Chat\vps_backup",
    [switch]$SyncToDocker
)

$ErrorActionPreference = "Stop"

$dbDir = Join-Path $BackupRoot "db"
$uploadsDir = Join-Path $BackupRoot "uploads"
New-Item -ItemType Directory -Force -Path $dbDir, $uploadsDir | Out-Null

$logFile = Join-Path $BackupRoot "sync.log"
function Write-SyncLog([string]$msg) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $msg"
    Write-Host $line
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

$sshOpts = @("-p", "$SshPort", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15")
$scpOpts = @("-P", "$SshPort", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15")
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8

Write-SyncLog "Starting VPS -> PC backup sync from $VpsHost ..."

# 1. Create crash-safe SQLite snapshot on VPS (using sqlite3.Connection.backup)
$pyBackupB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("import sqlite3; s=sqlite3.connect('$RemoteDir/chat_data.db', timeout=30); d=sqlite3.connect('/tmp/chat_data_sync.db'); s.backup(d); d.close(); s.close()"))
& ssh @sshOpts $VpsHost "echo $pyBackupB64 | base64 -d | python3"
if ($LASTEXITCODE -ne 0) {
    Write-SyncLog "ERROR: SSH backup snapshot failed (exit $LASTEXITCODE). Make sure SSH key is configured."
    exit 1
}

# 2. Download DB snapshot to staging path then rotate into latest + daily snapshot
$tmpDb = Join-Path $BackupRoot "chat_data_sync.tmp.db"
& scp @scpOpts "${VpsHost}:/tmp/chat_data_sync.db" $tmpDb
if ($LASTEXITCODE -ne 0 -or !(Test-Path $tmpDb)) {
    Write-SyncLog "ERROR: SCP download DB failed."
    exit 1
}
& ssh @sshOpts $VpsHost "rm -f /tmp/chat_data_sync.db" | Out-Null

$latestDb = Join-Path $BackupRoot "chat_data_latest.db"
Copy-Item -Path $tmpDb -Destination $latestDb -Force
$dailyDb = Join-Path $dbDir ("chat_data_" + (Get-Date -Format "yyyy-MM-dd") + ".db")
Move-Item -Path $tmpDb -Destination $dailyDb -Force

# Keep last 14 daily snapshots locally
Get-ChildItem -Path $dbDir -Filter "chat_data_*.db" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 14 | Remove-Item -Force -ErrorAction SilentlyContinue
$dbKb = [math]::Round((Get-Item $latestDb).Length / 1KB, 1)
Write-SyncLog "DB synced OK: $dbKb KB -> $latestDb"

# 3. Incremental sync for uploads/ (fetch remote list of name|size in UTF-8, download only missing/changed)
$pyListB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("import os; d='$RemoteDir/uploads'; print('\n'.join(f'{n}|{os.path.getsize(os.path.join(d,n))}' for n in sorted(os.listdir(d)) if os.path.isfile(os.path.join(d,n)))) if os.path.isdir(d) else None"))
$remoteList = & ssh @sshOpts $VpsHost "PYTHONIOENCODING=utf-8 echo $pyListB64 | base64 -d | PYTHONIOENCODING=utf-8 python3"
if ($LASTEXITCODE -ne 0) {
    Write-SyncLog "WARN: Could not list remote uploads."
    $remoteList = @()
}

$downloaded = 0
$skipped = 0
foreach ($entry in $remoteList) {
    $raw = [string]$entry
    if (!$raw.Contains("|")) { continue }
    $idx = $raw.LastIndexOf("|")
    $fname = $raw.Substring(0, $idx)
    $rSize = [int64]$raw.Substring($idx + 1)
    if (!$fname) { continue }
    $localFile = Join-Path $uploadsDir $fname
    if ((Test-Path -LiteralPath $localFile) -and ((Get-Item -LiteralPath $localFile).Length -eq $rSize)) {
        $skipped++
        continue
    }
    # Windows OpenSSH scp uses SFTP by default; pass unquoted remote path (no shell single-quotes)
    & scp @scpOpts "${VpsHost}:$RemoteDir/uploads/$fname" $localFile
    if ($LASTEXITCODE -eq 0) {
        $downloaded++
    } else {
        Write-SyncLog "WARN: Failed to download upload $fname"
    }
}
Write-SyncLog "Uploads sync OK: +$downloaded new/updated ($skipped unchanged)."

# 4. Optional live Docker workspace update (-SyncToDocker)
if ($SyncToDocker) {
    $wsRoot = "C:\Users\MY LOVE\Desktop\Tool Chat"
    $wsDb = Join-Path $wsRoot "chat_data.db"
    $wsUploads = Join-Path $wsRoot "uploads"
    Write-SyncLog "Updating local Docker container (tool-chat)..."
    docker stop tool-chat | Out-Null
    Copy-Item -Path $latestDb -Destination $wsDb -Force
    New-Item -ItemType Directory -Force -Path $wsUploads | Out-Null
    Get-ChildItem -Path $uploadsDir -File | ForEach-Object {
        $dst = Join-Path $wsUploads $_.Name
        if (!(Test-Path -LiteralPath $dst) -or ((Get-Item -LiteralPath $dst).Length -ne $_.Length)) {
            Copy-Item -LiteralPath $_.FullName -Destination $dst -Force
        }
    }
    docker start tool-chat | Out-Null
    Write-SyncLog "Local Docker updated & restarted cleanly."
}

Write-SyncLog "Backup sync complete."
