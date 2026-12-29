using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;

namespace Aura.SilverCity;

sealed class Options
{
    public bool AutoCheck { get; set; } = true;
    public bool Pin { get; set; }
    public bool OpenAfterRefresh { get; set; } = true;
    public string Map3D { get; set; } = "";
}

public partial class MainWindow : Window
{
    static readonly string Root = AppContext.BaseDirectory;
    static readonly string Version = typeof(MainWindow).Assembly.GetName().Version!.ToString(3);
    readonly string data;
    readonly string? verify;
    string LogFile => Path.Combine(data, "运行日志.txt");
    string OptionsFile => Path.Combine(data, "设置.json");
    readonly WorkerClient worker = new();
    readonly HostManager hostManager = new(new LocalHostSystem(Root));
    readonly DispatcherTimer clock = new() {Interval=TimeSpan.FromSeconds(1)};
    readonly Stopwatch timer = new();
    readonly Dictionary<string,Button> menu = new();
    readonly Dictionary<string,TextBlock> navLabels = new();
    readonly List<Button> actions = [];
    readonly Options options;
    bool busy, running, closing, stopping;
    string page = "home", current = "", linkMessage = "正在检查本机游戏连接…", lastMessage = "暂无运行记录";
    int ticks;
    TextBlock? linkNote, recent;
    TextBox? records;

    public MainWindow(string? verification)
    {
        verify = verification;
        data = verification ?? Path.Combine(Root, "本地数据");
        Directory.CreateDirectory(data);
        try { options = File.Exists(OptionsFile) ? JsonSerializer.Deserialize<Options>(File.ReadAllText(OptionsFile)) ?? new() : new(); }
        catch { options = new(); }
        InitializeComponent();
        if (verify != null)
        {
            ShowActivated = false; ShowInTaskbar = false; Opacity = 0;
            WindowStartupLocation = WindowStartupLocation.Manual;
            Left = -2200; Top = -1800;
        }
        else
        {
            Width = Math.Min(Width, SystemParameters.WorkArea.Width);
            Height = Math.Min(Height, SystemParameters.WorkArea.Height);
            Topmost = options.Pin;
        }
        worker.Progress = (command,response) =>
        {
            string message=response.Text("message");
            if (command=="materials") ShowMaterials(response);
            if (!stopping) Hint.ToolTip = Hint.Text = message;
            Log(current, message);
        };
        PreviewKeyDown += (_,e) =>
        {
            if (running && e.Key==System.Windows.Input.Key.Escape)
            {
                e.Handled=true;
                RequestStop();
            }
        };
        worker.CatalogReady = () => { if (page=="combat") Navigate("combat"); };
        if (File.Exists(LogFile))
            lastMessage = File.ReadLines(LogFile).LastOrDefault() ?? lastMessage;
        Hint.Text = "启动前请打开对应的玩法页面，让游戏保持失焦且未最小化。";
        BuildNav();
        Navigate("home");
        Loaded += async (_,_) =>
        {
            if (verify != null) { await VerifyInterface(); return; }
            clock.Tick += Clock_Tick;
            clock.Start();
            await Run("status", quiet:true);
        };
        Closing += ClosingWindow;
        Closed += (_,_) => { clock.Stop(); worker.Dispose(); };
    }

    void Log(string title, string message)
    {
        var line = $"{DateTime.Now:MM-dd HH:mm:ss}    {title}    {message.ReplaceLineEndings(" ")}";
        lastMessage = line;
        if (recent != null) recent.Text = line;
        if (records != null)
        {
            records.AppendText(line + Environment.NewLine);
            records.ScrollToEnd();
        }
        try { File.AppendAllText(LogFile, line + Environment.NewLine, Encoding.UTF8); }
        catch (IOException) { Hint.Text = "无法写入本地日志，请检查目录权限和剩余空间。"; }
    }

    async void Clock_Tick(object? sender, EventArgs e)
    {
        if (running)
        {
            var t = timer.Elapsed;
            Elapsed.Text = t.TotalHours >= 1 ? $"{(int)t.TotalHours}:{t:mm\\:ss}" : t.ToString(@"mm\:ss");
        }
        if (busy || closing || confirmingTraining) return;
        ticks++;
        if (page == "pose" && autoPose && ticks % 2 == 0)
            await Run("pose", quiet:true);
        else if (options.AutoCheck && ticks >= 12)
            await Run("status", quiet:true);
    }

    void SetConnection(bool ok, string message, string? label = null)
    {
        linkMessage = message;
        LinkText.Text = label ?? (ok ? "已连接" : "未连接");
        Refresh.ToolTip = message + "\n点击重新检查";
        Light.Fill = ColorOf(ok ? "#1A9272" : "#C48640");
        if (linkNote != null) linkNote.Text = message;
    }

    void SetBusy(bool value, bool active)
    {
        busy = value;
        running = value && active;
        Refresh.IsEnabled = !value;
        foreach (var b in actions) b.IsEnabled = !value;
        if (combatForm!=null) combatForm.IsEnabled=!running;
        if (rewardForm!=null) rewardForm.IsEnabled=!running;
        UpdateMaterialControls();
        updateCombatEstimate?.Invoke();
        Stop.IsEnabled = running;
        Stop.Content = "停止任务";
        BusyBar.Visibility = running ? Visibility.Visible : Visibility.Hidden;
        BusyBar.IsIndeterminate = running;
        if (running) { timer.Restart(); Elapsed.Text = "00:00"; }
        else timer.Stop();
    }

    async Task Run(string command, object? args = null, bool confirmed = false, bool quiet = false)
    {
        if (busy || closing || verify!=null) return;
        bool lifecycle = command is "start_game" or "close_game";
        bool active = lifecycle || command is "coffee" or "vine" or "resume" or "chests" or "collections" or "combat" or "training" or "rewards" or "materials";
        stopping = false;
        current = command switch {
            "start_game" => "启动游戏", "close_game" => "关闭游戏",
            "coffee" => "咖啡工坊", "vine" => "红藤秘弈", "resume" => "红藤续局",
            "training" => "关卡历练", "combat" => "当前战斗",
            "rewards" => "日常奖励收取",
            "materials" => "收集材料",
            "collections" => "收集进度", "chests" => "宝箱进度",
            "pose" => "角色信息", "check" => "环境检查", _ => "游戏连接"
        };
        SetBusy(true,active);
        if (!quiet)
        {
            Job.Text = current + "  ·  " + (active ? "正在运行" : "正在检查");
            Hint.Text = active ? "正在核对游戏连接和当前页面…" : "请稍候…";
            if (active) Log(current, "开始运行  " + Describe(args));
        }
        try
        {
            StartupInfo? expected=null;
            if(lifecycle)
            {
                expected=await Task.Run(()=>hostManager.CheckOrder(command=="start_game"));
                if(stopping||closing)throw new OperationCanceledException();
                if(!expected.Allows(command))throw new InvalidOperationException(expected.Guidance);
                if(command=="close_game")
                {
                    var target=expected.Game is { } game?$"白银之城（PID {game.Pid}）和官方启动器":"官方启动器";
                    if(MessageBox.Show(this,$"确认关闭{target}？\n请先保存进度。助手会清理已核实的残留进程，保留常驻宿主。",
                        "关闭游戏",MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)
                        throw new OperationCanceledException();
                    confirmed=true;
                }
            }
            JsonElement result = await worker.Request(command, args, confirmed, expected);
            if (closing && !active) return;
            string type = result.Text("type"), message = result.Text("message");
            if (command=="rewards") ShowRewardResults(result);
            if (command=="materials") ShowMaterials(result);
            if (type == "error" && command!="materials")
            {
                try { File.AppendAllText(Path.Combine(data,"诊断日志.txt"), $"{DateTime.Now:u}  {command}\n{result.Text("detail")}\n"); }
                catch (IOException) { }
            }
            if (type is "error" or "busy") throw new InvalidOperationException(message);
            if (command == "status")
            {
                DisplayStatus(GameConnection.Parse(result),quiet);
                message=linkMessage;
            }
            else if (type == "result" && command == "pose")
            {
                string pid=result.Text("pid");
                DisplayStatus(new(pid,connection?.Pid==pid ? connection.Version : "","",true,message),false);
                ShowPose(result.GetProperty("fields"));
            }
            else if (type == "result" && command is "collections" or "chests")
            {
                if (page == "maps") Navigate("maps");
                if (options.OpenAfterRefresh && !closing) Open(Snapshot(command));
            }
            if (!quiet)
            {
                string reason = result.Text("reason");
                bool incomplete = reason is "unfinished" or "locked" or "lost" or "reward_unavailable" or
                    "cost_changed" or "progress_unconfirmed" or "insufficient_stamina" or "insufficient_energy"
                    || command=="materials" && !materialPreview && !result.Flag("complete")
                    || command=="combat" && reason!="outside_fight";
                Job.Text = current + "  ·  " + (command=="training" && reason=="weekly_limit" ? "本周奖励次数已用完" :
                    type == "stopped" ? "已停止" :
                    !active || command=="materials" && materialPreview ? "检查结束" : incomplete ? "已结束，请查看结果" : "已完成");
                Hint.Text = message;
                Log(current, message);
            }
        }
        catch (OperationCanceledException)
        {
            Job.Text = current + "  ·  已停止";
            Hint.Text = "已取消本次操作。";
            if (command=="materials") SetMaterialMessage(Hint.Text);
            Log(current, Hint.Text);
        }
        catch (Exception ex)
        {
            string failure=command=="materials" && !worker.Ready ? "后台连接已中断，请核对背包和当前进度。" : ex.Message;
            if (command=="materials") SetMaterialMessage(failure,true);
            if (!worker.Ready || command == "status")
            {
                connection=null;
                SetConnection(false, failure, "检查失败");
                UpdateConnectionPage();
            }
            if (command == "pose") { ResetPose(ex.Message); autoPose = false; }
            if (!quiet || command is "pose" || !worker.Ready)
            {
                Job.Text = current + "  ·  未完成";
                Hint.Text = failure;
                Log(current, failure);
            }
            ticks = 0;
        }
        finally
        {
            if (command=="materials") foreach (var row in materialRows) row.Finish();
            Hint.ToolTip = Hint.Text;
            SetBusy(false,false);
            if (closing) _ = Dispatcher.BeginInvoke(Close);
            else if(lifecycle)await Run("status", quiet:true);
        }
    }

    static string Describe(object? args)
    {
        if (args is not Dictionary<string,object> settings) return "";
        if (settings.ContainsKey("mistletoe")) return DescribeMaterials(settings);
        if (settings.TryGetValue("difficulty",out var tier))
            return $"{settings["category"]}  {settings["stage"]}  第 {tier} 阶  ·  目标 {settings["target"]} 份";
        string[] keys = ["mode","stage","times","copies","auto_retry","metric","target","settlement"];
        string[] names = ["","关卡 ","次数 ","份数 ","自动续打 ","目标 ","","结算 "];
        return string.Join("  ", keys.Select((k,i) => settings.TryGetValue(k,out var item) ?
            names[i] + (item is bool b ? b ? "开" : "关" : item) : null).Where(s => s != null));
    }

    async void Refresh_Click(object sender, RoutedEventArgs e) => await Run("status");

    void RequestStop()
    {
        if (stopping) return;
        stopping = true;
        Stop.Content = "正在停止";
        Stop.IsEnabled = false;
        if (connectionWait!=null)
        {
            Hint.Text = "正在结束本次等待。";
            connectionWait.Cancel();
            return;
        }
        Hint.Text = "正在等待当前操作结束并释放输入，请稍候。";
        worker.Stop();
    }

    void Stop_Click(object sender, RoutedEventArgs e) => RequestStop();

    void ClosingWindow(object? sender, CancelEventArgs e)
    {
        if (!busy) return;
        e.Cancel = true;
        if (closing) return;
        if (running && !stopping && MessageBox.Show(this,"任务正在运行，是否停止任务并退出？",
            "退出助手",MessageBoxButton.YesNo,MessageBoxImage.Question,MessageBoxResult.No) != MessageBoxResult.Yes) return;
        closing = true;
        clock.Stop();
        if (running) RequestStop();
        if (!busy) e.Cancel = false;
    }

    void SaveOptions()
    {
        try { File.WriteAllText(OptionsFile, JsonSerializer.Serialize(options)); }
        catch (Exception e) { Log("设置",e.Message); }
    }

    void Open(string path)
    {
        try
        {
            if (!File.Exists(path) && !Directory.Exists(path)) throw new FileNotFoundException("未找到文件，请确认已完整解压。");
            Process.Start(new ProcessStartInfo(path) {UseShellExecute=true});
        }
        catch (Exception ex) { Hint.Text = ex.Message; Log("打开文件",ex.Message); }
    }
}
