param()

$ErrorActionPreference = "Stop"

$names = @(
    "SocialMediaAuto_Buffer_Instagram",
    "SocialMediaAuto_Buffer_Facebook",
    "SocialMediaAuto_Buffer_Primary",
    "SocialMediaAuto_Buffer_Pinterest",
    "SocialMediaAuto_GenerateQueue",
    "SocialMediaAuto_Buffer_Run"
)

foreach ($TaskName in $names) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "Removed task '$TaskName'."
    }
}

Write-Output "Done."
