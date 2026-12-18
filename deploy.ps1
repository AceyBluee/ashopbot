param(
    [string]$HostAlias = "ashop-vps",
    [string]$RemoteDir = "/home/ashop/ashopbot",
    [switch]$NoRestart
)

$ErrorActionPreference = "Stop"

$tmpTar = Join-Path $env:TEMP ("ashop_deploy_" + [guid]::NewGuid().ToString("N") + ".tar.gz")
Push-Location $PSScriptRoot

try {
    $pyFiles = Get-ChildItem -File -Filter "*.py" | Select-Object -ExpandProperty Name
    if (-not $pyFiles -or $pyFiles.Count -eq 0) {
        throw "No Python files found in $PSScriptRoot"
    }

    Write-Host "[1/5] Running local syntax check (py_compile)..."
    & python -m py_compile $pyFiles
    if ($LASTEXITCODE -ne 0) {
        throw "Local py_compile failed with exit code $LASTEXITCODE"
    }

    $itemsToPack = @()
    $itemsToPack += $pyFiles
    if (Test-Path "requirements.txt") {
        $itemsToPack += "requirements.txt"
    }
    if (Test-Path "assets") {
        $itemsToPack += "assets"
    }

    Write-Host "[2/5] Packing $($pyFiles.Count) Python files, requirements, and assets..."
    & tar.exe -czf $tmpTar --exclude="__pycache__" --exclude="*.pyc" --exclude=".env" --exclude="*.db" --exclude="*.db-wal" --exclude="*.db-shm" -- $itemsToPack
    if ($LASTEXITCODE -ne 0) {
        throw "tar.exe failed with exit code $LASTEXITCODE"
    }

    Write-Host "[3/5] Uploading archive to ${HostAlias}..."
    & scp.exe -o BatchMode=yes $tmpTar "${HostAlias}:/tmp/ashop_deploy.tar.gz"
    if ($LASTEXITCODE -ne 0) {
        throw "scp.exe failed with exit code $LASTEXITCODE"
    }

    Write-Host "[4/5] Extracting into $RemoteDir and running remote py_compile..."
    $remoteExtractCmd = "tar -xzf /tmp/ashop_deploy.tar.gz -C $RemoteDir && rm -f /tmp/ashop_deploy.tar.gz && cd $RemoteDir && /home/ashop/ashopbot/venv/bin/python -m py_compile *.py"
    & ssh.exe -o BatchMode=yes $HostAlias $remoteExtractCmd
    if ($LASTEXITCODE -ne 0) {
        throw "Remote extract/compile failed with exit code $LASTEXITCODE"
    }

    if (-not $NoRestart) {
        Write-Host "[5/5] Restarting ashop-bot and verifying status..."
        & ssh.exe -o BatchMode=yes $HostAlias "sudo /usr/bin/systemctl restart ashop-bot"
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to restart ashop-bot (exit code $LASTEXITCODE)"
        }
        Start-Sleep -Seconds 2
        & ssh.exe -o BatchMode=yes $HostAlias "sudo /usr/bin/systemctl is-active ashop-bot && sudo /usr/bin/journalctl -u ashop-bot -n 15 --no-pager"
        if ($LASTEXITCODE -ne 0) {
            throw "ashop-bot is not active after restart (exit code $LASTEXITCODE)"
        }
    } else {
        Write-Host "[5/5] Skipping restart (-NoRestart specified)."
    }

    Write-Host "Deploy completed successfully."
}
finally {
    if (Test-Path $tmpTar) {
        Remove-Item -Force $tmpTar -ErrorAction SilentlyContinue
    }
    Pop-Location
}
