param(
    [ValidateSet('Install','Remove','Status','Check')][string]$Mode = 'Install',
    [ValidatePattern('^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')][string]$At = '08:30'
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
$awftRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$awftDigest = [System.Security.Cryptography.SHA256]::Create()
try {
    $awftHash = [BitConverter]::ToString($awftDigest.ComputeHash([Text.Encoding]::UTF8.GetBytes($awftRoot.ToLowerInvariant()))).Replace('-','').Substring(0,12)
} finally { $awftDigest.Dispose() }
$awftTaskName = 'AWFT_2026_AutoUpdate_' + $awftHash
$awftDescription = 'AWFT_AUTO_UPDATE_2026_V1|' + $awftRoot
$awftExisting = Get-ScheduledTask -TaskName $awftTaskName -ErrorAction SilentlyContinue
if ($awftExisting -and $awftExisting.Description -ne $awftDescription) {
    throw '同名工作不是這份更新工具建立的，已停止操作。'
}
if ($Mode -eq 'Remove') {
    if ($awftExisting) {
        Unregister-ScheduledTask -TaskName $awftTaskName -Confirm:$false
        Write-Output '已停用並移除此資料夾的 AWFT 自動更新排程。'
    } else { Write-Output '這個資料夾目前沒有已安裝的自動更新排程。' }
    $awftInfoFile = Join-Path $awftRoot 'awft_auto_task_info.json'
    if (Test-Path -LiteralPath $awftInfoFile) {
        $awftInfo = Get-Content -LiteralPath $awftInfoFile -Raw | ConvertFrom-Json
        $awftInfo | Add-Member -NotePropertyName enabled -NotePropertyValue $false -Force
        $awftInfo | ConvertTo-Json | Set-Content -LiteralPath $awftInfoFile -Encoding UTF8
    }
    exit 0
}
if ($Mode -eq 'Status') {
    if (-not $awftExisting) {
        Write-Output 'Windows 工作排程：尚未安裝，或已移除。'
        exit 0
    }
    $awftTaskStatus = Get-ScheduledTaskInfo -TaskName $awftTaskName
    Write-Output ('工作名稱：' + $awftTaskName)
    Write-Output ('工作狀態：' + $awftExisting.State)
    Write-Output ('上次執行：' + $awftTaskStatus.LastRunTime)
    Write-Output ('下次執行：' + $awftTaskStatus.NextRunTime)
    Write-Output ('上次結束代碼：' + $awftTaskStatus.LastTaskResult)
    exit 0
}
if ((Get-TimeZone).Id -ne 'Taipei Standard Time') {
    throw '此排程使用 Windows 本機時間。請先在 Windows 設定將時區設為「台北（UTC+08:00）」，再執行設定。'
}
$awftSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$awftTaskScript = Join-Path $awftRoot 'run_awft_scheduled.ps1'
if (-not (Test-Path -LiteralPath $awftTaskScript)) { throw '缺少 run_awft_scheduled.ps1。' }
if ($Mode -eq 'Check') {
    Get-Command Register-ScheduledTask -ErrorAction Stop | Out-Null
    Write-Output 'Windows 台北時區與排程工具檢查完成。'
    exit 0
}
$awftPowerShell = Join-Path $PSHOME 'powershell.exe'
$awftAction = New-ScheduledTaskAction -Execute $awftPowerShell -WorkingDirectory $awftRoot -Argument ('-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $awftTaskScript + '"')
$awftClock = [datetime]::ParseExact($At, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
# AWFT_NEXT_PLAN_2026_V1: summer/winter closes plus the existing daily catch-up.
$awftPlanTimes = @('01:50','02:50','04:50','05:50','06:20',$At) | Select-Object -Unique
$awftPlanTriggers = @()
foreach ($awftPlanTime in $awftPlanTimes) {
    $awftPlanClock = [datetime]::ParseExact($awftPlanTime, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
    $awftPlanTriggers += New-ScheduledTaskTrigger -Daily -At $awftPlanClock
}
$awftLogon = New-ScheduledTaskTrigger -AtLogOn -User $awftSid
$awftLogon.Delay = 'PT2M'
$awftSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 4 -RestartInterval (New-TimeSpan -Minutes 15) -ExecutionTimeLimit (New-TimeSpan -Minutes 90)
$awftPrincipal = New-ScheduledTaskPrincipal -UserId $awftSid -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $awftTaskName -Action $awftAction -Trigger ($awftPlanTriggers + @($awftLogon)) -Settings $awftSettings -Principal $awftPrincipal -Description $awftDescription -Force | Out-Null
$awftVerified = Get-ScheduledTask -TaskName $awftTaskName
if ($awftVerified.Description -ne $awftDescription) { throw '排程建立後核對失敗。' }
@{ task_name=$awftTaskName; daily_time=$At; timezone='Asia/Taipei'; directory=$awftRoot; user_sid=$awftSid; enabled=$true; installed_at=(Get-Date).ToString('o') } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $awftRoot 'awft_auto_task_info.json') -Encoding UTF8
Write-Output ('Windows 自動更新排程已建立：每天 ' + $At + '，並在登入後兩分鐘補查。')
Write-Output '電腦需保持開機、喚醒、已登入，且有網路、MySQL 已啟動。失敗時每 15 分鐘重試，最多 4 次。'
