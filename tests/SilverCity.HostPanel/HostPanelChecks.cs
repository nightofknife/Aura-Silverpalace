using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Threading;

namespace Aura.SilverCity;

// Opt-in Windows integration test. Never launch a game or take ownership of
// an existing host. Run with a matching, isolated copy of the desktop bundle.
internal static class HostPanelChecks
{
    [STAThread]
    static int Main(string[] args)
    {
        if(args is not ["--verify-host-panel"])
        {
            Console.WriteLine("Use --verify-host-panel only in an isolated test output directory.");
            return 2;
        }
        var system=new LocalHostSystem(AppContext.BaseDirectory);
        if(system.Clients().Length!=0 || system.Find().Length!=0 ||
            Process.GetProcessesByName("白银之城助手").Length!=0 ||
            File.Exists(Path.Combine(AppContext.BaseDirectory,"本地数据","设置.json")))
            throw new InvalidOperationException("Please close the assistant, host and game and use a clean test directory.");
        if(!system.Installed || !File.Exists(Path.Combine(AppContext.BaseDirectory,"运行库","SilverWorker.exe")))
            throw new InvalidOperationException("Missing test bundle.");
        var app=new App();
        app.InitializeComponent();
        app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        app.Startup+=async (_,_)=>{
            int result=1;
            HostIdentity? testHost=null;
            try
            {
                foreach(var step in new[]{"close","keep","reuse"})
                {
                    Console.WriteLine($"Testing {step}");
                    var window=new MainWindow(null){ShowActivated=false,ShowInTaskbar=false,
                        WindowStartupLocation=WindowStartupLocation.Manual,Left=-3000,Top=-2000};
                    try
                    {
                        window.Show();
                        var host=await window.CheckHostPanel(step,system,id=>testHost=id);
                        Assert(host==testHost,"Host identity changed between sessions");
                    }
                    finally
                    {
                        window.Close();
                        await Until(()=>!window.IsLoaded,"Assistant did not close");
                    }
                    if(step=="close")
                    {
                        Assert(system.Find().Length==0,"Owned host still running");
                        testHost=null;
                    }
                    else
                        await Until(()=>testHost is { } id && HostWindow.Find(id) is {IsVisible:true},
                            "Host not restored as a desktop window");
                }
                result=0;
            }
            catch(Exception e){Console.Error.WriteLine(e);}
            finally
            {
                if(testHost is { } id && system.Clients().Length==0 && system.Find().Contains(id) &&
                    !await Task.Run(()=>system.Close(id)))result=1;
                Console.WriteLine(result==0?"All host panel checks passed.":"Host panel check failed.");
                app.Shutdown(result);
            }
        };
        return app.Run();
    }

    internal static void Assert(bool ok,string message)
    {
        if(!ok)throw new InvalidOperationException(message);
    }

    internal static async Task Until(Func<bool> ready,string message)
    {
        var timeout=Stopwatch.StartNew();
        while(!ready())
        {
            if(timeout.Elapsed>TimeSpan.FromSeconds(45))throw new TimeoutException(message);
            await Task.Delay(50);
        }
    }
}

public partial class MainWindow
{
    [DllImport("user32.dll")] static extern nint GetAncestor(nint window,uint flags);

    internal async Task<HostIdentity> CheckHostPanel(string step,LocalHostSystem system,Action<HostIdentity> remember)
    {
        await HostPanelChecks.Until(()=>IsLoaded && !busy && !inspecting && startup.Host.Caption!="正在检查",
            "Startup did not settle");
        if(startup.Host.Identity is not { } id)throw new InvalidOperationException(startup.Guidance);
        if(startup.Host.Owned)remember(id);
        HostPanelChecks.Assert(startup.Host.Owned==(step!="reuse") && startup.CanLaunch && worker.Ready,
            "Wrong ownership, readiness or worker");
        HostPanelChecks.Assert(system.Find().Length==1 && system.Clients().Length==0,"Unexpected processes");
        var child=HostView.Window??throw new InvalidOperationException(HostView.Problem??"Missing hosted window");
        void CheckEmbedded(bool visible)
        {
            HostPanelChecks.Assert(HostView.Embedded && child.Alive && child.IsVisible==visible &&
                GetAncestor(child.Handle,2)==new WindowInteropHelper(this).Handle && HostWindow.Find(id)==null,
                "Host must be a child of this window without an independent desktop window");
        }
        options.CloseHost=step!="keep";
        CheckEmbedded(false);
        ShowConnection();
        HostPanelChecks.Assert(hostButton!.Content.ToString()=="宿主面板","Missing integrated entry");
        await OpenHostPanel();
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(true);
        HostPanelChecks.Assert(HostBack.IsVisible && CloseDrawer.IsVisible && !DrawerScroll.IsVisible,"Panel chrome");
        SetBusy(true,true);
        HostPanelChecks.Assert(DrawerStop.IsVisible && DrawerStop.IsEnabled,"Stop unavailable inside host panel");
        RequestStop();
        HostPanelChecks.Assert(!DrawerStop.IsEnabled && stopping,"Stop did not latch");
        SetBusy(false,false);
        stopping=false;
        Width=MinWidth;Height=MinHeight;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(true);
        HostPanelChecks.Assert(HostView.ActualWidth>550 && HostView.ActualHeight>230 &&
            DrawerFrame.ActualWidth<=Shell.ActualWidth,"Compact layout");
        HostPanelChecks.Assert(HostJump.IsVisible && HostView.CanScroll,"Missing compact input-channel shortcut");
        HostJump_Click(HostJump,new RoutedEventArgs());
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        HostPanelChecks.Assert(HostView.AtEnd,"Cannot reach native emergency controls");
        HostJump_Click(HostJump,new RoutedEventArgs());
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        HostPanelChecks.Assert(!HostView.AtEnd,"Cannot return to native status");
        HostBack_Click(HostBack,new RoutedEventArgs());
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(false);
        await OpenHostPanel();
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(true);
        Navigate("settings");
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(false);
        await InspectStartup(false,false);
        HostPanelChecks.Assert(startup.CanLaunch && startup.Host.Identity==id,"Recheck lost the host");
        HostPanelChecks.Assert(HostShortcut.IsVisible && copyHostPid!.IsEnabled,"Missing host access");
        HostShortcut_Click(HostShortcut,new RoutedEventArgs());
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(true);
        WindowState=WindowState.Minimized;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        HostPanelChecks.Assert(child.Docked && HostWindow.Find(id)==null,"Minimizing detached the host");
        WindowState=WindowState.Normal;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(true);
        CloseDrawer.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        HostPanelChecks.Assert(!DrawerLayer.IsVisible && system.Find().SequenceEqual(new[]{id}),
            "Closing the panel should leave a single running host");
        CheckEmbedded(false);
        HostShortcut.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        CheckEmbedded(true); // exercise shutdown while the panel is open
        return id;
    }
}
