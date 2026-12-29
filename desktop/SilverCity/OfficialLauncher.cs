using Microsoft.Win32;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;

namespace Aura.SilverCity;

internal static class OfficialLauncher
{
    const string Registration = @"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\SilverPalaceLauncherCN";

    public static string? Locate()
    {
        foreach (var view in new[] {RegistryView.Registry64, RegistryView.Registry32})
        {
            using var machine = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, view);
            using var key = machine.OpenSubKey(Registration);
            if (key?.GetValue("InstallLocation") is not string root || !Path.IsPathFullyQualified(root)) continue;
            var file = Path.Combine(root,"Launcher.exe");
            if (File.Exists(file)) return file;
        }
        return null;
    }

    // The WPF application runs elevated. Resolve only the registered desktop launcher,
    // check its signature and publisher, and never take command lines from user settings.
    public static void Open()
    {
        string file = Locate() ?? throw new FileNotFoundException("未找到官方启动器。请自行启动游戏，再选择「等待连接」。");
        using var guard = File.Open(file, FileMode.Open, FileAccess.Read, FileShare.Read);
        if (!IsOfficial(file))
            throw new InvalidOperationException("无法确认官方启动器的签名或产品信息，未启动。请使用官方启动器手动打开游戏。");
        using var launched = Process.Start(new ProcessStartInfo(file)
        {
            WorkingDirectory = Path.GetDirectoryName(file)!,
            UseShellExecute = false, WindowStyle = ProcessWindowStyle.Minimized
        }) ?? throw new InvalidOperationException("官方启动器未能打开。");
    }

    internal static bool IsOfficial(string file)
    {
        if (FileVersionInfo.GetVersionInfo(file).ProductName != "SilverPalace Launcher") return false;
        Guid policy = new("00AAC56B-CD44-11D0-8CC2-00C04FC295EE");
        var path = Marshal.StringToCoTaskMemUni(file);
        var pointer = Marshal.AllocHGlobal(Marshal.SizeOf<TrustFile>());
        try
        {
            var f = new TrustFile { Size = (uint)Marshal.SizeOf<TrustFile>(), Path = path };
            Marshal.StructureToPtr(f,pointer,false);
            var data = new TrustData { Size = (uint)Marshal.SizeOf<TrustData>(), UiChoice=2,
                UnionChoice=1, File=pointer, Flags=0x1000 }; // no UI, file, cached trust data
            if (WinVerifyTrust(-1,ref policy,ref data) != 0) return false;
            // This overload reads an Authenticode-signed executable, not a standalone certificate.
#pragma warning disable SYSLIB0057
            using var signer = X509Certificate.CreateFromSignedFile(file);
#pragma warning restore SYSLIB0057
            return signer.Subject.Split(',',StringSplitOptions.TrimEntries).Contains("CN=上海乐元素世界科技有限公司");
        }
        finally { Marshal.FreeHGlobal(pointer); Marshal.FreeCoTaskMem(path); }
    }

    [StructLayout(LayoutKind.Sequential)]
    struct TrustFile
    {
        public uint Size;
        public nint Path, File, Subject;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct TrustData
    {
        public uint Size;
        public nint Policy, Client;
        public uint UiChoice, Revocation, UnionChoice;
        public nint File;
        public uint StateAction;
        public nint State, Url;
        public uint Flags, UiContext;
        public nint SignatureSettings;
    }
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern int WinVerifyTrust(nint window,ref Guid action,ref TrustData data);
}
