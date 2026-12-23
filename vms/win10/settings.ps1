# settings.ps1: the Windows settings this VM is to have (recipe.env, "What the guest is set to": UAC, the clock),
# each set only when it differs. Run twice over: by oem/install.bat at the end of Windows setup, as
# C:\OEM\settings.ps1 (a new VM), and by `vms create` and `vms update` as SYSTEM through a scheduled
# task, as C:\coworker\settings.ps1 (so an existing VM gets what a new one has). It writes one line
# to C:\coworker\settings.result, which vms waits for:
#   DONE reboot=0|1 changed=<names, or none>     or     FAILED <why>
# reboot=1: a setting Windows reads only as it starts was changed since the guest started, by this
# run or an earlier one (install.bat's, or one whose restart never happened). A registry key that
# lasts only until Windows stops (a volatile one) remembers that, so the answer doesn't depend on
# the clock or on a file somebody has to remove.
$ErrorActionPreference = 'Stop'
$dir = 'C:\coworker'
$result = Join-Path $dir 'settings.result'
$pending = 'SOFTWARE\coworker-restart'
$changed = @()

function Set-Dword($path, $name, $value) {      # $true when it had to change it
    $now = (Get-ItemProperty -Path $path -Name $name -ErrorAction SilentlyContinue).$name
    if ($null -ne $now -and $now -eq $value) { return $false }
    New-ItemProperty -Path $path -Name $name -Value $value -PropertyType DWord -Force | Out-Null
    return $true
}
function Set-RestartNeeded {
    $volatile = [Microsoft.Win32.RegistryOptions]::Volatile
    $check = [Microsoft.Win32.RegistryKeyPermissionCheck]::Default
    [Microsoft.Win32.Registry]::LocalMachine.CreateSubKey($pending, $check, $volatile).Close()
}

try {
    New-Item -ItemType Directory -Force $dir | Out-Null
    Remove-Item $result -ErrorAction SilentlyContinue

    # UAC on, as Windows ships (dockurr's answer file turns it off: EnableLUA false), and an
    # administrator's elevation given without a prompt, so nothing unattended waits on one.
    # EnableLUA is read as Windows starts.
    $uac = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    if (Set-Dword $uac 'EnableLUA' 1) { $changed += 'EnableLUA'; Set-RestartNeeded }
    if (Set-Dword $uac 'ConsentPromptBehaviorAdmin' 0) { $changed += 'ConsentPromptBehaviorAdmin' }

    # The clock: QEMU gives the guest a hardware clock in the container's time, UTC (dockurr:
    # -rtc base=localtime, in a container with no time zone), and Windows reads a hardware clock as
    # local time in its own zone, Pacific time here (the answer file names none): 8 hours fast from
    # the boot (7 in summer) until its time service sets it right, mid-run. Told the hardware clock
    # is UTC, Windows is right from the boot, whatever its zone. Read as Windows starts.
    $tz = 'HKLM:\SYSTEM\CurrentControlSet\Control\TimeZoneInformation'
    if (Set-Dword $tz 'RealTimeIsUniversal' 1) { $changed += 'RealTimeIsUniversal'; Set-RestartNeeded }

    $what = if ($changed.Count) { $changed -join ',' } else { 'none' }
    Set-Content $result ("DONE reboot={0} changed={1}" -f [int](Test-Path "HKLM:\$pending"), $what)
} catch {
    Set-Content $result ("FAILED {0}" -f $_.Exception.Message)
}
