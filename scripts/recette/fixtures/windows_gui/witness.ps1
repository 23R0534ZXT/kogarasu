$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class DesktopWitness {
    [DllImport("user32.dll")] public static extern IntPtr GetProcessWindowStation();
    [DllImport("user32.dll")] public static extern IntPtr GetThreadDesktop(uint threadId);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern bool GetUserObjectInformation(IntPtr handle, int index, StringBuilder value,
                                                        int length, out int needed);

    public static string Name(IntPtr handle) {
        var value = new StringBuilder(128);
        int needed;
        if (!GetUserObjectInformation(handle, 2, value, value.Capacity * 2, out needed))
            throw new InvalidOperationException("Could not read the desktop or window station name");
        return value.ToString();
    }
}
'@
$serial = [System.IO.Ports.SerialPort]::new('COM1', 115200)
$form = [System.Windows.Forms.Form]::new()
$form.Text = 'Kogarasu GUI witness'
$form.Width = 500
$form.Height = 250
$form.Add_Shown({
    $process = Get-Process -Id $PID
    $station = [DesktopWitness]::Name([DesktopWitness]::GetProcessWindowStation())
    $desk = [DesktopWitness]::GetThreadDesktop([DesktopWitness]::GetCurrentThreadId())
    $desktop = [DesktopWitness]::Name($desk)
    if (-not [Environment]::UserInteractive -or $process.SessionId -le 0 -or -not $form.Visible) {
        throw 'The test window is outside an interactive user session'
    }
    $receipt = @{
        pid = $PID
        session = $process.SessionId
        process = "$($process.ProcessName).exe"
        station = $station
        desktop = $desktop
        title = $form.Text
        build = [Environment]::OSVersion.Version.Build
    } | ConvertTo-Json -Compress
    $serial.Open()
    try { $serial.WriteLine("KOGARASU_GUI_READY $receipt") }
    finally { $serial.Dispose() }
})
[System.Windows.Forms.Application]::Run($form)
