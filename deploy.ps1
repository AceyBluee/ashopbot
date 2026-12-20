param(
    [ValidateSet("staging", "prod")]
    [string]$Env = "staging",
    [string]$HostAlias = "ashop-vps",
    [switch]$ConfirmProd,
    [switch]$NoRestart
)

$ErrorActionPreference = "Stop"

if ($Env -eq "prod" -and -not $ConfirmProd) {
    throw "Refusing to deploy to PRODUCTION without explicit -ConfirmProd flag. Default is -Env staging."
}

if ($Env -eq "staging") {
    $RemoteDir = "/home/ashop/ashopbot-staging"
    $ServiceName = "ashop-bot-staging"
    $DbName = "staging_orders.db"
    $Port = 8002
} else {
    $RemoteDir = "/home/ashop/ashopbot"
    $ServiceName = "ashop-bot"
    $DbName = "ashop_orders.db"
    $Port = 8000
}

$VenvPy = "/home/ashop/ashopbot/venv/bin/python"
$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$remoteTar = "/tmp/ashop_deploy_${Env}_${ts}.tar.gz"
$tmpTar = Join-Path $env:TEMP ("ashop_deploy_${Env}_${ts}_" + [guid]::NewGuid().ToString("N") + ".tar.gz")

Push-Location $PSScriptRoot
try {
    $pyFiles = Get-ChildItem -File -Filter "*.py" | Select-Object -ExpandProperty Name
    if (-not $pyFiles -or $pyFiles.Count -eq 0) {
        throw "No Python files found in $PSScriptRoot"
    }

    Write-Host "[1/6] Local syntax check (py_compile) for env=$Env..."
    & python -m py_compile $pyFiles
    if ($LASTEXITCODE -ne 0) {
        throw "Local py_compile failed with exit code $LASTEXITCODE"
    }

    $itemsToPack = @()
    $itemsToPack += $pyFiles
    if (Test-Path "requirements.txt") { $itemsToPack += "requirements.txt" }
    if (Test-Path "assets") { $itemsToPack += "assets" }

    Write-Host "[2/6] Packing $($pyFiles.Count) Python files, requirements, and safe assets (excluding real receipts)..."
    & tar.exe -czf $tmpTar `
        --exclude="__pycache__" `
        --exclude="*.pyc" `
        --exclude=".env" `
        --exclude="*.db" `
        --exclude="*.db-wal" `
        --exclude="*.db-shm" `
        --exclude="backups" `
        --exclude="assets/realkpayexample.jpg" `
        -- $itemsToPack
    if ($LASTEXITCODE -ne 0) {
        throw "tar.exe failed with exit code $LASTEXITCODE"
    }

    Write-Host "[3/6] Uploading archive to ${HostAlias}:${remoteTar}..."
    & scp.exe -o BatchMode=yes $tmpTar "${HostAlias}:${remoteTar}"
    if ($LASTEXITCODE -ne 0) {
        throw "scp.exe failed with exit code $LASTEXITCODE"
    }

    Write-Host "[4/6] Taking pre-deploy SQLite online backup & extracting to $RemoteDir..."
    $backupScript = @"
import os, sqlite3, datetime
db_path = os.path.join('$RemoteDir', '$DbName')
if os.path.exists(db_path):
    bdir = os.path.join('$RemoteDir', 'backups')
    os.makedirs(bdir, exist_ok=True)
    ts = datetime.datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    dst_path = os.path.join(bdir, f'pre_deploy_{ts}.db')
    src = sqlite3.connect(db_path, timeout=10.0)
    dst = sqlite3.connect(dst_path)
    src.backup(dst)
    dst.close()
    src.close()
    print('Pre-deploy backup saved:', dst_path, os.path.getsize(dst_path), 'bytes')
else:
    print('No DB file found yet at', db_path)
"@
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($backupScript))
    $remoteCmd = "echo $b64 | base64 -d | $VenvPy -; if [ `$? -ne 0 ]; then exit 1; fi; tar -xzf '$remoteTar' -C '$RemoteDir' && rm -f '$remoteTar' && cd '$RemoteDir' && $VenvPy -m py_compile *.py"
    & ssh.exe -o BatchMode=yes $HostAlias $remoteCmd
    if ($LASTEXITCODE -ne 0) {
        throw "Remote backup/extract/compile failed with exit code $LASTEXITCODE"
    }

    if (-not $NoRestart) {
        Write-Host "[5/6] Restarting $ServiceName..."
        & ssh.exe -o BatchMode=yes $HostAlias "sudo /usr/bin/systemctl restart $ServiceName"
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to restart $ServiceName (exit code $LASTEXITCODE)"
        }
        Start-Sleep -Seconds 3
        Write-Host "[6/6] Verifying $ServiceName and /api/health on port $Port..."
        & ssh.exe -o BatchMode=yes $HostAlias "sudo /usr/bin/systemctl is-active $ServiceName && curl -sf --max-time 5 http://127.0.0.1:$Port/api/health && echo '' && sudo /usr/bin/journalctl -u $ServiceName -n 20 --no-pager"
        if ($LASTEXITCODE -ne 0) {
            throw "$ServiceName health verification failed (exit code $LASTEXITCODE)"
        }
    } else {
        Write-Host "[5/6] Skipping restart (-NoRestart specified)."
    }

    Write-Host "Deploy ($Env) completed successfully."
}
finally {
    if (Test-Path $tmpTar) {
        Remove-Item -Force $tmpTar -ErrorAction SilentlyContinue
    }
    Pop-Location
}
