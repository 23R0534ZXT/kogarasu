$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type @'
using System;
using System.Collections.Generic;
using System.IO;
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

    public static string[] KernelPdb(string path) {
        byte[] image = File.ReadAllBytes(path);
        string[] match = null;
        var known = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            "ntkrnlmp.pdb", "ntoskrnl.pdb", "ntkrnlpa.pdb", "ntkrpamp.pdb"
        };
        for (int i = 0; i + 37 < image.Length; ++i) {
            if (image[i] != 'R' || image[i + 1] != 'S' || image[i + 2] != 'D' || image[i + 3] != 'S')
                continue;
            int zero = Array.IndexOf<byte>(image, 0, i + 24, 13);
            if (zero < 0)
                continue;
            string name = Encoding.ASCII.GetString(image, i + 24, zero - i - 24);
            if (!known.Contains(name))
                continue;
            var rawGuid = new byte[16];
            Array.Copy(image, i + 4, rawGuid, 0, 16);
            string guid = new Guid(rawGuid).ToString("N").ToUpperInvariant();
            string age = BitConverter.ToUInt32(image, i + 20).ToString();
            if (match != null && (match[0] != name || match[1] != guid || match[2] != age))
                throw new InvalidOperationException("The installed kernel has conflicting PDB identities");
            match = new[] { name, guid, age };
        }
        if (match == null)
            throw new InvalidOperationException("No kernel CodeView record found in the installed image");
        return match;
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
    $build = Get-ItemPropertyValue 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' CurrentBuildNumber
    $pdb = [DesktopWitness]::KernelPdb("$env:SystemRoot\System32\ntoskrnl.exe")
    $receipt = @{
        pid = $PID
        session = $process.SessionId
        process = "$($process.ProcessName).exe"
        station = $station
        desktop = $desktop
        title = $form.Text
        build = [int]$build
        pdb = @{ database = $pdb[0]; guid = $pdb[1]; age = [int]$pdb[2] }
    } | ConvertTo-Json -Compress
    $serial.Open()
    try { $serial.WriteLine("KOGARASU_GUI_READY $receipt") }
    finally { $serial.Dispose() }
})
[System.Windows.Forms.Application]::Run($form)
