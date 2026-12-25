param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Install", "Status", "Uninstall", "TestCatchup")]
    [string]$Action
)

$ErrorActionPreference = "Stop"

$Root = "C:\Users\SHUBH VIRMANI\.gemini\antigravity\scratch\intraday-alpha-lab"
$Runner = Join-Path $Root "scheduler_runner.py"
$PythonW = "C:\Users\SHUBH VIRMANI\AppData\Local\Programs\Python\Python313\pythonw.exe"
$TaskPath = "\IntradayAlphaLab\"
$TaskNames = @(
    "NSE_Morning_Scan",
    "NSE_PostMarket_Audit",
    "US_Morning_Scan",
    "US_PostMarket_Audit",
    "Weekly_Fundamentals",
    "Logon_Catchup"
)

if (-not (Test-Path $PythonW)) {
    throw "pythonw.exe not found at $PythonW"
}

function New-LabSettings {
    return New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
        -MultipleInstances IgnoreNew
}

function Register-LabTask {
    param(
        [string]$Name,
        [string]$Job,
        [string]$Description,
        $Trigger
    )
    $taskAction = New-ScheduledTaskAction `
        -Execute $PythonW `
        -Argument "`"$Runner`" --job $Job" `
        -WorkingDirectory $Root
    $settings = New-LabSettings
    Register-ScheduledTask `
        -TaskPath $TaskPath `
        -TaskName $Name `
        -Action $taskAction `
        -Trigger $Trigger `
        -Settings $settings `
        -Description $Description `
        -Force | Out-Null
    Write-Output "Registered $TaskPath$Name -> --job $Job"
}

if ($Action -eq "Install") {
    $weekdays = @("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
    $usAuditDays = @("Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")

    Register-LabTask -Name "NSE_Morning_Scan" -Job "nse_morning" `
        -Description "Mon-Fri 09:25 IST: Intraday Alpha Lab NSE morning scan + headlines + dashboard." `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "09:25")

    Register-LabTask -Name "NSE_PostMarket_Audit" -Job "nse_audit" `
        -Description "Mon-Fri 15:45 IST: Intraday Alpha Lab NSE 1m/5m replay audit + playbook update." `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "15:45")

    $usMorningTriggers = @(
        (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "19:10"),
        (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "20:10")
    )
    Register-LabTask -Name "US_Morning_Scan" -Job "us_morning" `
        -Description "Mon-Fri dual trigger (EDT/EST safe) 19:10 & 20:10 IST: US morning scan (09:40 ET)." `
        -Trigger $usMorningTriggers

    $usAuditTriggers = @(
        (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $usAuditDays -At "01:45"),
        (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $usAuditDays -At "02:45")
    )
    Register-LabTask -Name "US_PostMarket_Audit" -Job "us_audit" `
        -Description "Tue-Sat dual trigger (EDT/EST safe) 01:45 & 02:45 IST: US 1m/5m replay audit (16:15 ET)." `
        -Trigger $usAuditTriggers

    Register-LabTask -Name "Weekly_Fundamentals" -Job "weekly_fundamentals" `
        -Description "Sunday 10:00 IST: Refresh live Yahoo Finance fundamentals for NSE and US universes." `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek @("Sunday") -At "10:00")

    $logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $logonTrigger.Delay = "PT30S"
    Register-LabTask -Name "Logon_Catchup" -Job "catchup" `
        -Description "At logon (+30s): Audit any pending NSE/US sessions missed while PC was asleep or off." `
        -Trigger $logonTrigger

    Write-Output "All 6 Intraday Alpha Lab tasks installed under $TaskPath"
}
elseif ($Action -eq "Status") {
    $tasks = Get-ScheduledTask -TaskPath $TaskPath -ErrorAction SilentlyContinue
    if (-not $tasks) {
        Write-Output "No tasks found under $TaskPath"
        exit 0
    }
    $rows = foreach ($t in $tasks) {
        $info = Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $t.TaskName
        [PSCustomObject]@{
            TaskName       = $t.TaskName
            State          = $t.State
            NextRunTime    = $info.NextRunTime
            LastRunTime    = $info.LastRunTime
            LastTaskResult = $info.LastTaskResult
        }
    }
    $rows | Format-Table -AutoSize
}
elseif ($Action -eq "TestCatchup") {
    Start-ScheduledTask -TaskPath $TaskPath -TaskName "Logon_Catchup"
    Start-Sleep -Seconds 4
    $info = Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName "Logon_Catchup"
    Write-Output ("Logon_Catchup LastRunTime={0} LastTaskResult={1}" -f $info.LastRunTime, $info.LastTaskResult)
}
elseif ($Action -eq "Uninstall") {
    foreach ($n in $TaskNames) {
        if (Get-ScheduledTask -TaskPath $TaskPath -TaskName $n -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $n -Confirm:$false
            Write-Output "Removed $TaskPath$n"
        }
    }
    try {
        $sched = New-Object -ComObject "Schedule.Service"
        $sched.Connect()
        $rootFolder = $sched.GetFolder("\")
        $rootFolder.DeleteFolder("IntradayAlphaLab", 0)
        Write-Output "Removed empty folder $TaskPath"
    } catch {
        Write-Output "Folder note: $($_.Exception.Message)"
    }
}
