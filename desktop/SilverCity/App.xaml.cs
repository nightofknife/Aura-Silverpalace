using System.IO;
using System.Security.Principal;
using System.Text;
using System.Windows;

namespace Aura.SilverCity;

public partial class App : Application
{
    private Mutex? singleton;

    protected override void OnStartup(StartupEventArgs e)
    {
        // Also cover managed launches that do not go through the native app host.
        using var identity = WindowsIdentity.GetCurrent();
        if (!new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
        {
            Shutdown(740); // ERROR_ELEVATION_REQUIRED
            return;
        }
        base.OnStartup(e);
        var verify = e.Args.Length == 2 && e.Args[0] == "--verify-interface";
        if (!verify)
        {
            singleton = new Mutex(true, @"Local\Aura.SilverCity.Desktop", out bool owner);
            if (!owner)
            {
                MessageBox.Show("助手已在运行，请切换到已打开的窗口。", "白银之城助手");
                Shutdown();
                return;
            }
        }
        DispatcherUnhandledException += (_, ev) =>
        {
            string path = Path.Combine(Path.GetTempPath(), "Aura-SilverCity-startup.log");
            File.AppendAllText(path, $"{DateTime.Now:u}  {ev.Exception}\n", Encoding.UTF8);
            if (!verify) MessageBox.Show($"窗口运行异常，错误记录保存在\n{path}\n\n{ev.Exception.Message}", "白银之城助手");
            ev.Handled = true;
            Shutdown(1);
        };
        MainWindow = new MainWindow(verify ? e.Args[1] : null);
        MainWindow.Show();
    }

    protected override void OnExit(ExitEventArgs e)
    {
        if (singleton != null)
        {
            try { singleton.ReleaseMutex(); } catch (ApplicationException) { }
            singleton.Dispose();
        }
        base.OnExit(e);
    }
}
