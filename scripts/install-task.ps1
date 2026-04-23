param(
    [string]$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$PythonExe = "",
    [string]$InstagramTime = "07:00",
    [string]$FacebookTime = "08:00",
    [string]$PinterestTime = "10:00",
    [string]$GenerateQueueTime = "06:15",
    [switch]$SkipGenerateQueue,
    [switch]$DryRun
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

$runScript = Join-Path $ProjectRoot "scripts\run-scheduled.ps1"
if (-not (Test-Path $runScript)) {
    throw "Missing run script at $runScript"
}
if (-not (Test-Path (Join-Path $ProjectRoot "env"))) {
    throw "Missing env file at '$ProjectRoot\env'. Create and fill it before installing tasks."
}

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3)

$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

function Register-OneTask {
    param(
        [string]$TaskName,
        [string]$ActionName,
        [string]$AtTime,
        [string]$Description
    )
    $arg = "-NoProfile -ExecutionPolicy Bypass -File `"$runScript`" -Action $ActionName -ProjectRoot `"$ProjectRoot`" -PythonExe `"$PythonExe`""
    if ($DryRun) { $arg += " -DryRun" }
    $tr = New-ScheduledTaskTrigger -Daily -At $AtTime
    $act = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg -WorkingDirectory $ProjectRoot
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $act `
        -Trigger @($tr) `
        -Settings $settings `
        -Principal $principal `
        -Description $Description | Out-Null
}

# Remove legacy single task name from older installs
if (Get-ScheduledTask -TaskName "SocialMediaAuto_Buffer_Run" -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName "SocialMediaAuto_Buffer_Run" -Confirm:$false
    Write-Output "Removed legacy task 'SocialMediaAuto_Buffer_Run'."
}
if (Get-ScheduledTask -TaskName "SocialMediaAuto_Buffer_Primary" -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName "SocialMediaAuto_Buffer_Primary" -Confirm:$false
    Write-Output "Removed legacy task 'SocialMediaAuto_Buffer_Primary'."
}

Register-OneTask `
    -TaskName "SocialMediaAuto_Buffer_Instagram" `
    -ActionName "RunInstagram" `
    -AtTime $InstagramTime `
    -Description "SocialMediaAuto: Instagram-only Buffer draft push."

Register-OneTask `
    -TaskName "SocialMediaAuto_Buffer_Facebook" `
    -ActionName "RunFacebook" `
    -AtTime $FacebookTime `
    -Description "SocialMediaAuto: Facebook-only Buffer draft push."

Register-OneTask `
    -TaskName "SocialMediaAuto_Buffer_Pinterest" `
    -ActionName "RunPinterest" `
    -AtTime $PinterestTime `
    -Description "SocialMediaAuto: Pinterest-only Buffer draft push."

if (-not $SkipGenerateQueue) {
    Register-OneTask `
        -TaskName "SocialMediaAuto_GenerateQueue" `
        -ActionName "GenerateQueue" `
        -AtTime $GenerateQueueTime `
        -Description "SocialMediaAuto: append queue rows (honors every_n_days in config unless you add --force to the script)."
}

Write-Output ""
Write-Output "Installed/updated Windows Scheduled Tasks:"
Write-Output "  SocialMediaAuto_Buffer_Instagram  daily at $InstagramTime -> python -m social_auto run --service instagram"
Write-Output "  SocialMediaAuto_Buffer_Facebook   daily at $FacebookTime  -> python -m social_auto run --service facebook"
Write-Output "  SocialMediaAuto_Buffer_Pinterest  daily at $PinterestTime -> python -m social_auto run --service pinterest"
if (-not $SkipGenerateQueue) {
    Write-Output "  SocialMediaAuto_GenerateQueue     daily at $GenerateQueueTime -> python -m social_auto generate-queue"
}
else {
    Write-Output "  (Skipped SocialMediaAuto_GenerateQueue because -SkipGenerateQueue was set.)"
}
Write-Output ""
Write-Output "Logs folder: $(Join-Path $ProjectRoot 'logs')"
Write-Output "Test a task: Start-ScheduledTask -TaskName 'SocialMediaAuto_Buffer_Instagram'"
Write-Output "Remove all:  powershell -ExecutionPolicy Bypass -File `"$(Join-Path $ProjectRoot 'scripts\uninstall-task.ps1')`""
