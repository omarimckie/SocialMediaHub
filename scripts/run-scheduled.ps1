param(
    [ValidateSet("Run", "RunInstagram", "RunFacebook", "RunPinterest", "PinterestFollowup", "GenerateQueue", "SmokeTestAll")]
    [string]$Action = "Run",
    [string]$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$PythonExe = "",
    [switch]$DryRun,
    [switch]$GenerateQueueForce
)

$ErrorActionPreference = "Stop"

if (-not $PythonExe) {
    $venvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        $PythonExe = $venvPy
    }
    else {
        $py = Get-Command python -ErrorAction SilentlyContinue
        if (-not $py) {
            throw "Could not find Python (.venv or PATH). Install Python or pass -PythonExe."
        }
        $PythonExe = $py.Source
    }
}

if (-not (Test-Path (Join-Path $ProjectRoot "env"))) {
    throw "Missing env file at '$ProjectRoot\env'. Create it in the project root before scheduling."
}

$logsDir = Join-Path $ProjectRoot "logs"
if (-not (Test-Path $logsDir)) {
    New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
}

$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
$safeAction = $Action -replace "[^A-Za-z0-9_-]", "_"
$runLog = Join-Path $logsDir "scheduled-$safeAction.log"
$errLog = Join-Path $logsDir "scheduled-$safeAction-error.log"

$cmdLabel = switch ($Action) {
    "Run" { if ($DryRun) { "-m social_auto run --dry-run" } else { "-m social_auto run" } }
    "RunInstagram" { if ($DryRun) { "-m social_auto run --dry-run --service instagram" } else { "-m social_auto run --service instagram" } }
    "RunFacebook" { if ($DryRun) { "-m social_auto run --dry-run --service facebook" } else { "-m social_auto run --service facebook" } }
    "RunPinterest" { if ($DryRun) { "-m social_auto run --dry-run --service pinterest" } else { "-m social_auto run --service pinterest" } }
    "PinterestFollowup" { if ($DryRun) { "-m social_auto run --dry-run --pinterest-followup" } else { "-m social_auto run --pinterest-followup" } }
    "SmokeTestAll" { if ($DryRun) { "-m social_auto smoke-test --dry-run --service all" } else { "-m social_auto smoke-test --service all" } }
    "GenerateQueue" {
        $f = if ($GenerateQueueForce) { " --force" } else { "" }
        if ($DryRun) { "-m social_auto generate-queue --dry-run$f" } else { "-m social_auto generate-queue$f" }
    }
}
"[$stamp] START $cmdLabel" | Add-Content -Path $runLog -Encoding UTF8

Push-Location $ProjectRoot
try {
    switch ($Action) {
        "Run" {
            if ($DryRun) {
                & $PythonExe -m social_auto run --dry-run *>&1 | Tee-Object -FilePath $runLog -Append
            }
            else {
                & $PythonExe -m social_auto run *>&1 | Tee-Object -FilePath $runLog -Append
            }
        }
        "RunInstagram" {
            if ($DryRun) {
                & $PythonExe -m social_auto run --dry-run --service instagram *>&1 | Tee-Object -FilePath $runLog -Append
            }
            else {
                & $PythonExe -m social_auto run --service instagram *>&1 | Tee-Object -FilePath $runLog -Append
            }
        }
        "RunFacebook" {
            if ($DryRun) {
                & $PythonExe -m social_auto run --dry-run --service facebook *>&1 | Tee-Object -FilePath $runLog -Append
            }
            else {
                & $PythonExe -m social_auto run --service facebook *>&1 | Tee-Object -FilePath $runLog -Append
            }
        }
        "RunPinterest" {
            if ($DryRun) {
                & $PythonExe -m social_auto run --dry-run --service pinterest *>&1 | Tee-Object -FilePath $runLog -Append
            }
            else {
                & $PythonExe -m social_auto run --service pinterest *>&1 | Tee-Object -FilePath $runLog -Append
            }
        }
        "PinterestFollowup" {
            if ($DryRun) {
                & $PythonExe -m social_auto run --dry-run --pinterest-followup *>&1 | Tee-Object -FilePath $runLog -Append
            }
            else {
                & $PythonExe -m social_auto run --pinterest-followup *>&1 | Tee-Object -FilePath $runLog -Append
            }
        }
        "SmokeTestAll" {
            if ($DryRun) {
                & $PythonExe -m social_auto smoke-test --dry-run --service all *>&1 | Tee-Object -FilePath $runLog -Append
            }
            else {
                & $PythonExe -m social_auto smoke-test --service all *>&1 | Tee-Object -FilePath $runLog -Append
            }
        }
        "GenerateQueue" {
            $gq = @("-m", "social_auto", "generate-queue")
            if ($DryRun) { $gq += "--dry-run" }
            if ($GenerateQueueForce) { $gq += "--force" }
            & $PythonExe @gq *>&1 | Tee-Object -FilePath $runLog -Append
        }
    }
    $exitCode = $LASTEXITCODE
    $endStamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    if ($exitCode -eq 0) {
        "[$endStamp] END success" | Add-Content -Path $runLog -Encoding UTF8
    }
    else {
        "[$endStamp] END failure exit=$exitCode" | Add-Content -Path $errLog -Encoding UTF8
    }
    exit $exitCode
}
finally {
    Pop-Location
}
