using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;

namespace Aura.SilverCity;

// An external instance may lend its UI to the assistant. Only the process
// started here can be closed on exit, even after PID reuse.
internal readonly record struct HostIdentity(int Pid, long Started);
internal sealed record HostStatus(string Caption, string Detail, HostIdentity? Identity = null,
    bool Owned = false, bool CanStart = false, bool Compatible = false);

internal interface IHostSystem
{
    bool Installed { get; }
    HostIdentity[] Find();
    HostIdentity[] Clients();
    bool Approved(HostIdentity host);
    bool Initialized(HostIdentity host);
    HostIdentity Start();
    bool Reveal(HostIdentity host);
    bool Close(HostIdentity host);
}

internal enum StartOrder { WaitingForHost, WaitingForGame, HostFirst, GameFirst, MultipleGames, Unknown }

internal sealed record StartupInfo(HostStatus Host,StartOrder Order,HostIdentity? Game=null)
{
    public const string Instructions="请先启动常驻宿主，再启动游戏。";
    public bool CanLaunch => Order==StartOrder.WaitingForGame && Host.Compatible;
    public bool CanRun => Order==StartOrder.HostFirst && Host.Compatible;
    public bool CanStart => Host.CanStart && Order==StartOrder.WaitingForHost;
    public bool Allows(string command) => command switch
    {
        "start_game" => CanLaunch || CanRun,
        "close_game" => Order is not (StartOrder.MultipleGames or StartOrder.Unknown),
        _ => CanRun
    };
    public bool SameSession(StartupInfo other) => CanRun && other.CanRun && Game!=null && Game==other.Game
        && Host.Identity!=null && Host.Identity==other.Host.Identity;
    public string Caption => Order switch
    {
        StartOrder.WaitingForGame => "等待游戏",
        StartOrder.GameFirst => "请重启游戏",
        StartOrder.MultipleGames => "多个客户端",
        StartOrder.HostFirst => "等待连接",
        StartOrder.Unknown => "请检查启动顺序",
        _ => Host.Caption
    };
    public string Guidance => Order switch
    {
        StartOrder.GameFirst => (Host.Compatible?"游戏先于宿主启动，当前会话无法正常工作。":
            "游戏已在运行，但常驻宿主未启动或已退出。")+"请退出游戏，确认常驻宿主已启动，再重新启动游戏。",
        StartOrder.MultipleGames => "请只保留一个游戏客户端。"+Instructions,
        StartOrder.WaitingForGame => "常驻宿主已启动。选择「启动游戏」即可进入大世界。",
        StartOrder.HostFirst => "已确认常驻宿主先于游戏启动，正在核对角色连接。",
        StartOrder.Unknown => "暂时无法确认启动顺序，请重新检测。"+Instructions,
        _ => Instructions+Host.Detail+(Game!=null?" 请先退出游戏，待宿主就绪后再重新启动。":"")
    };
    public static StartupInfo Evaluate(HostStatus host,HostIdentity[] clients)
    {
        if (clients.Length>1) return new(host,StartOrder.MultipleGames);
        if (clients.Length==0) return new(host,host.Compatible?StartOrder.WaitingForGame:StartOrder.WaitingForHost);
        var game=clients[0];
        if (!host.Compatible || host.Identity is not { } id)
            return new(host,host.CanStart?StartOrder.GameFirst:StartOrder.WaitingForHost,game);
        return new(host,id.Started < game.Started ? StartOrder.HostFirst : StartOrder.GameFirst,game);
    }
}

internal sealed class HostManager(IHostSystem system)
{
    readonly object gate = new();
    HostIdentity? owned, verified;

    // Check the actual client process, even if the game bridge isn't loaded.
    // A launcher or monitor by itself is not a running game.
    public StartupInfo CheckOrder(bool start=false)
    {
        lock (gate)
        {
            try
            {
                var clients=system.Clients();
                var status=Inspect(start && clients.Length==0);
                // The user might have started the game while we were waiting for the host.
                return StartupInfo.Evaluate(status,system.Clients());
            }
            catch(Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception
                                               or UnauthorizedAccessException or ArgumentException)
            {
                return new(new("检测失败",e.Message),StartOrder.Unknown);
            }
        }
    }

    public HostStatus Inspect(bool start = false)
    {
        lock (gate)
        {
            try
            {
                var found = system.Find();
                if (owned is { } id && !found.Contains(id)) owned=null;
                if (found.Length>1)
                    return new("多个宿主","请保留一个可用的 AuraHost，助手不会再启动一个。");
                if (found.Length==0)
                {
                    verified=null;
                    if (!system.Installed) return new("缺少宿主","请完整解压配套便携包，确保 AuraHost.exe 位于助手同一目录。");
                    if (!start) return new("未启动","可在这里启动配套的 AuraHost。", CanStart:true);
                    owned=system.Start();
                    found=system.Find();
                    if (found.Length!=1 || found[0]!=owned)
                        return new("启动未确认","未能确认唯一的宿主实例，请检查宿主窗口后重新检测。");
                    verified=owned;
                }
                var host=found[0];
                if (host!=verified)
                {
                    if (!system.Approved(host))
                        return new("版本不匹配","已有宿主与当前发行包不匹配，请先退出旧版宿主。");
                    verified=host;
                }
                bool ours=host==owned;
                if(!system.Initialized(host))
                    return new("等待宿主窗口","尚未确认宿主主窗口。请查看宿主是否有提示，处理后重新检查。",
                        host,ours);
                return new(ours?"已启动":"已复用",
                    (ours?"由本助手启动":"外部启动，退出助手时保留")+$" · PID {host.Pid}",
                    host,ours,Compatible:true);
            }
            catch(Exception ex) when (ex is IOException or InvalidOperationException or System.ComponentModel.Win32Exception
                                          or UnauthorizedAccessException or ArgumentException or NotSupportedException)
            {
                return new("需要检查",ex.Message);
            }
        }
    }

    public bool Reveal()
    {
        lock(gate)
        {
            var current=Inspect();
            return current.Identity is { } id && system.Reveal(id);
        }
    }

    public bool Release(bool close)
    {
        lock(gate)
        {
            if (owned is not { } host) return true;
            owned=null;
            if (!system.Find().Contains(host)) return true;
            if (!close) return system.Reveal(host);
            if (system.Close(host)) return true;
            system.Reveal(host); // never kill or retry a refused window close
            return false;
        }
    }
}

internal sealed class LocalHostSystem(string root) : IHostSystem
{
    // Match the approved attachment in .github/workflows/desktop-release.yml.
    // Never execute an arbitrary file substituted in an elevated portable app.
    internal const string ExpectedSha256 = "E1722AC43A2CA3309CE8F3BCD4D08F0CEEAB4FAC535C39ABE87A50B1DA820171";
    const string LegacySha256 = "46B9B3F83F922F5E0181CDC72276BF5230E0C3E861CBD8ABA65D4A3D47A53F7E";
    readonly string executable=Path.Combine(root,"AuraHost.exe");
    public bool Installed => File.Exists(executable);

    static HostIdentity Id(Process process) => new(process.Id,process.StartTime.ToUniversalTime().Ticks);
    static bool Check(Stream stream) => Convert.ToHexString(SHA256.HashData(stream)) is ExpectedSha256 or LegacySha256;

    public HostIdentity[] Find()=>Processes("AuraHost");
    public HostIdentity[] Clients()=>Processes("SilverPalaceClient-Win64-Shipping");

    static HostIdentity[] Processes(string name)
    {
        var processes=Process.GetProcessesByName(name);
        try
        {
            var result=new List<HostIdentity>();
            foreach(var p in processes)
            {
                try { if(!p.HasExited) result.Add(Id(p)); }
                catch (InvalidOperationException) when(p.HasExited) { }
            }
            return result.ToArray();
        }
        finally { foreach (var p in processes) p.Dispose(); }
    }

    static Process? Get(HostIdentity host)
    {
        Process? p=null;
        try
        {
            p=Process.GetProcessById(host.Pid);
            if (!p.HasExited && Id(p)==host) return p;
        }
        catch (ArgumentException) { }
        catch (InvalidOperationException) { }
        p?.Dispose();
        return null;
    }

    public bool Approved(HostIdentity host)
    {
        using var p=Get(host);
        if (p?.MainModule?.FileName is not string file) return false;
        using var stream=File.OpenRead(file);
        // Never silently reuse a background-only .32 host with the .33 bundle.
        string hash=Convert.ToHexString(SHA256.HashData(stream));
        if(hash==ExpectedSha256)return true;
        if(hash!=LegacySha256 || !Installed)return false;
        using var bundled=File.OpenRead(executable);
        return Convert.ToHexString(SHA256.HashData(bundled))==LegacySha256;
    }

    HostWindow? main;
    public bool Initialized(HostIdentity host)
    {
        // Once reparented, the window is no longer a desktop top-level window.
        if(main?.Identity!=host || !main.Alive)main=HostWindow.Find(host);
        return main!=null && !main.HasDialog;
    }

    public HostIdentity Start()
    {
        using var guard=File.Open(executable,FileMode.Open,FileAccess.Read,FileShare.Read);
        if (!Check(guard)) throw new InvalidOperationException("宿主文件与发行版本不符，已取消启动。请重新解压完整便携包。");
        if (Find().Length!=0) throw new InvalidOperationException("检测到其他宿主，请重新检查连接。");
        if (Clients().Length!=0) throw new InvalidOperationException("游戏已启动。请先退出游戏，启动宿主后再开始游戏。");
        using var p=Process.Start(new ProcessStartInfo(executable)
        {
            UseShellExecute=false, WorkingDirectory=root, WindowStyle=ProcessWindowStyle.Hidden
        }) ?? throw new InvalidOperationException("无法启动常驻宿主。");
        var id=Id(p);
        // Some builds show their own window after process creation. Only park
        // the verified main window. A startup error must remain accessible.
        var deadline=Stopwatch.StartNew();
        while(deadline.Elapsed<TimeSpan.FromSeconds(8))
        {
            p.Refresh();
            if (p.HasExited) throw new InvalidOperationException("宿主在初始化时退出，请检查配套文件。");
            try
            {
                if(HostWindow.Find(id) is { } window)
                {
                    window.Park();
                    break;
                }
            }
            catch(System.ComponentModel.Win32Exception)
            {
                // A window can be replaced during creation. Keep our process
                // identity even if its main window is not yet ready.
            }
            Thread.Sleep(deadline.ElapsedMilliseconds<2000?15:60);
        }
        return id;
    }

    public bool Reveal(HostIdentity host)=>HostWindow.Find(host)?.Reveal()==true;

    public bool Close(HostIdentity host)
    {
        using var p=Get(host);
        if (p==null) return true;
        if(HostWindow.Find(host)?.Close()!=true)return p.HasExited;
        return p.WaitForExit(5000);
    }
}
