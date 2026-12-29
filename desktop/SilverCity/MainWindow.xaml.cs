using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Reflection;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;

namespace Aura.SilverCity;

sealed class Options
{
    public bool AutoCheck { get; set; } = true;
    public bool AutoHost { get; set; } = true;
    public bool CloseHost { get; set; } = true;
    public bool Gilded { get; set; } = true;
    public bool LargeText { get; set; } = true;
    public bool Pin { get; set; }
    public bool OpenAfterRefresh { get; set; } = true;
    public string Map3D { get; set; } = "";
    public string LastGoal { get; set; } = "";
    public bool AssistDodge { get; set; }
    public bool AssistParry { get; set; }
    public string[] MarkerCategories { get; set; } = ["金枝槲寄生","思维图钉"];
    public string MarkerDistrict { get; set; } = "";
    public string MarkerZone { get; set; } = "";
    public bool MarkerCamera { get; set; } = true;
    public bool HideCompletedMarkers { get; set; } = true;
    public Dictionary<string,bool> RewardEnabled { get; set; } = new();
    public Dictionary<string,string> RewardOrder { get; set; } = new();
}

public partial class MainWindow : Window
{
    static readonly string Root = AppContext.BaseDirectory;
    static readonly string Version = typeof(MainWindow).Assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion.Split('+')[0]
        ?? typeof(MainWindow).Assembly.GetName().Version!.ToString(3);
    readonly string data;
    readonly string? verify;
    string LogFile => Path.Combine(data, "运行日志.txt");
    string OptionsFile => Path.Combine(data, "设置.json");
    readonly WorkerClient worker = new();
    readonly DispatcherTimer clock = new() {Interval=TimeSpan.FromSeconds(1)};
    readonly DispatcherTimer escapePoll = new() {Interval=TimeSpan.FromMilliseconds(16)};
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    static extern short GetAsyncKeyState(int key);
    readonly Stopwatch timer = new();
    readonly Dictionary<string,Button> menu = new();
    readonly Dictionary<string,TextBlock> navLabels = new();
    readonly List<Button> actions = [];
    readonly Options options;
    bool busy, running, closing, stopping, disposed;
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
        Gilded=options.Gilded;
        large=options.LargeText;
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
        worker.Progress = OnProgress;
        // Only poll the emergency stop while a task is running. No focus changes or key grabs.
        escapePoll.Tick+=(_,_)=>{
            if(running && !stopping && (GetAsyncKeyState(0x1b)&0x8000)!=0)RequestStop();
        };
        PreviewKeyDown += (_,e) =>
        {
            if(e.Key!=System.Windows.Input.Key.Escape)return;
            if(running){RequestStop();e.Handled=true;}
            else if(HostPane.IsVisible){SetHostPane(false);hostButton?.Focus();e.Handled=true;}
            else if(DrawerLayer.IsVisible){HideConnection();e.Handled=true;}
        };
        worker.CatalogReady=()=>{if(page is "combat" or "training" or "growth" or "auto_play")Navigate(page);};
        if (File.Exists(LogFile))
            lastMessage=File.ReadLines(LogFile).LastOrDefault()??lastMessage;
        Hint.Text=StartupInfo.Instructions;
        ApplyTheme();
        HostView.Changed+=OnHostViewChanged;
        HostView.ScrollChanged+=UpdateHostJump;
        Shell.SizeChanged+=(_,_)=>{ResizeShell();ResizeDrawer();};
        Body.SizeChanged+=(_,e)=>{if(e.WidthChanged)LayoutDashboard();};
        Scroller.SizeChanged+=(_,_)=>LayoutDashboard();
        TitleRow.SizeChanged+=(_,_)=>UpdateCrest();
        TitleActions.SizeChanged+=(_,_)=>UpdateCrest();
        HeadingGroup.SizeChanged+=(_,_)=>UpdateCrest();
        Loaded+=async (_,_)=>{
            ResizeShell();
            if(verify!=null){await VerifyInterface();return;}
            clock.Tick+=Clock_Tick;
            clock.Start();
            await InspectStartup(options.AutoHost,true);
        };
        Closing+=ClosingWindow;
        Closed+=(_,_)=>{clock.Stop();escapePoll.Stop();worker.Dispose();};
    }

    void OnProgress(string command,JsonElement response)
    {
        bool position=response.Text("phase")=="position";
        string message=response.Text("message");
        if(work.Active && work.Command==command)
        {
            if(!work.Accept(response))return;
            if(!position)Job.Text=work.Title+"  ·  "+(stopping?"正在停止":PhaseName(work.Phase));
            if(command=="markers")updateMarkers?.Invoke();
            else if(page=="home")RefreshDashboard(position);
            else if(mapRun==work.RunId && work.Step is "materials" or "collect_materials")routeMap?.Update(work.Map);
        }
        if(position)return;
        if(command=="assist")updateAssist?.Invoke();
        if(command=="materials")ShowMaterials(response);
        if(command=="growth")ShowGrowth(response);
        if(!stopping)Hint.ToolTip=Hint.Text=message;
        if(message.Length!=0 && command!="markers" && (command!="assist" || response.Text("phase")=="assist_config"))Log(current,message);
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

    bool checkingRun,changingGame;
    async void Clock_Tick(object? sender, EventArgs e)
    {
        if (closing||inspecting||confirmingTask)return;
        if(running)
        {
            var t=timer.Elapsed;
            Elapsed.Text=$"{(int)t.TotalHours:00}:{t:mm\\:ss}";
            if(connectionWait==null && !changingGame && !stopping && !checkingRun && startup.CanRun)
            {
                checkingRun=true;
                try
                {
                    var id=work.RunId;
                    var before=startup;
                    var next=await Task.Run(()=>hostManager.CheckOrder());
                    if(running&&id==work.RunId&&!stopping&&
                        (!next.CanRun || next.Game!=before.Game || next.Host.Identity!=before.Host.Identity))
                    {
                        ApplyStartup(next);
                        hostError="游戏或宿主连接已变化，已请求停止。"+next.Guidance;
                        RequestStop();
                        Hint.Text=hostError;
                        UpdateConnectionPage();
                    }
                }
                finally {checkingRun=false;}
            }
        }
        if (busy || closing) return;
        if(HostView.Window is {Alive:false})
        {
            await InspectStartup(false,false);
            return;
        }
        ticks++;
        if (page=="pose" && autoPose && ticks%2==0)
            await Run("pose",quiet:true);
        else if (options.AutoCheck && ticks>=12 || autoStartPending && ticks>=2)
            await InspectStartup(autoStartPending && options.AutoHost,options.AutoCheck);
    }

    void SetConnection(bool ok, string message, string? label = null)
    {
        linkMessage = message;
        LinkText.Text = label ?? (ok ? "已连接" : "未连接");
        Refresh.ToolTip = message + "\n点击管理连接";
        Light.Fill = ColorOf(ok ? "#1A9272" : "#C48640");
        if (linkNote != null) linkNote.Text = message;
    }

    void SetBusy(bool value, bool active)
    {
        busy = value;
        running = value && active;
        escapePoll.IsEnabled=running && verify==null;
        Refresh.IsEnabled = true;
        foreach (var b in actions) b.IsEnabled = !value;
        if (combatForm!=null) combatForm.IsEnabled=!running;
        if (rewardForm!=null) rewardForm.IsEnabled=!running;
        UpdateMaterialControls();
        updateCombatEstimate?.Invoke();
        updateGameEstimate?.Invoke();
        Stop.IsEnabled = running;
        Stop.Content = "停止任务";
        BusyBar.Visibility = running ? Visibility.Visible : Visibility.Hidden;
        BusyBar.IsIndeterminate = running;
        if (running) { timer.Restart(); Elapsed.Text = "00:00:00"; }
        else timer.Stop();
        UpdateGrowthControls();
        updateAutoPlay?.Invoke();
        updateAssist?.Invoke();
        updateMarkers?.Invoke();
        UpdateChrome();
        UpdateConnectionPage();
    }

    bool confirmingTask;
    const string ChangedSession="游戏或常驻宿主已变化，本次确认已失效。请重新检查连接并核对任务。";

    StartupInfo? ConfirmTask(string prompt,string title,MessageBoxImage icon=MessageBoxImage.Question)
    {
        if(busy||closing||inspecting||verify!=null)return null;
        confirmingTask=true;
        try
        {
            var previous=startup;
            var before=hostManager.CheckOrder();
            ApplyStartup(before);
            if(!before.CanRun || previous.CanRun && !previous.SameSession(before))
            {
                hostError=before.CanRun?ChangedSession:null;
                ShowConnection();
                return null;
            }
            var answer=MessageBox.Show(this,prompt,title,MessageBoxButton.YesNo,icon,MessageBoxResult.No);
            return answer==MessageBoxResult.Yes?before:null;
        }
        finally{confirmingTask=false;}
    }

    async Task Run(string command,object? args=null,StartupInfo? approved=null,bool quiet=false)
    {
        if (busy||closing||inspecting||verify!=null)return;
        changingGame=command is "start_game" or "close_game";
        bool confirmed=approved!=null;
        var settings=args as Dictionary<string,object>;
        bool submit=Routes.ContainsKey(command) &&
            settings?.GetValueOrDefault("preview") is not true &&
            (command!="growth" || Equals(settings?.GetValueOrDefault("mode"),"execute")) &&
            (command!="auto_play" || settings?.GetValueOrDefault("mode") is "execute" or "continuous");
        bool active=submit||command is "chests" or "collections" or "materials" or "rewards" or "growth" or "auto_play";
        bool trackReceipt=!changingGame && command is not ("assist" or "markers");
        stopping=false;
        current=command switch {
            "markers"=>"地图标注","auto_play"=>"自动玩游戏",
            "start_game"=>"启动游戏","close_game"=>"关闭游戏",
            "coffee"=>"咖啡工坊","vine"=>"红藤秘弈","resume"=>"红藤续局",
            "training"=>"关卡历练","combat"=>"当前战斗","growth"=>"角色养成","assist"=>"实时防御",
            "rewards"=>"日常奖励","materials"=>"材料采集","collections"=>"收集进度",
            "chests"=>"宝箱进度","pose"=>"角色信息","check"=>"环境检查",_=>"游戏连接"
        };
        SetBusy(true,active);
        // In map guidance the player uses Esc to leave the game map.
        if(command=="markers")escapePoll.Stop();
        bool began=false, growthSubmitted=false;
        if(!quiet)
        {
            Job.Text=current+"  ·  "+(submit?"正在启动":"正在检查");
            Hint.Text=command=="check"?"正在检查本地文件…":"正在检查启动顺序和当前连接…";
            UpdateChrome();
        }
        try
        {
            if(command!="check")
            {
                if(command!="status")ApplyStartup(await Task.Run(()=>hostManager.CheckOrder(command=="start_game")));
                if(stopping||closing)throw new OperationCanceledException();
                if(!startup.Allows(command))
                {
                    if(command=="status")
                    {
                        await worker.Initialize(); // catalog only, no game query
                        SetConnection(false,startup.Guidance,startup.Caption);
                        if(!quiet){Job.Text=startup.Caption;Hint.Text=startup.Guidance;}
                        return;
                    }
                    if(!quiet)ShowConnection();
                    throw new InvalidOperationException(startup.Guidance);
                }
                if(command=="close_game")
                {
                    var target=startup.Game is { } game?$"白银之城（PID {game.Pid}）和官方启动器":"官方启动器";
                    if(MessageBox.Show(this,$"确认关闭{target}？\n请先保存进度。助手会清理已核实的残留进程，保留常驻宿主。",
                        "关闭游戏",MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)
                        throw new OperationCanceledException();
                    confirmed=true;
                }
            }
            if(approved!=null && !approved.SameSession(startup))throw new InvalidOperationException(ChangedSession);
            if(submit)
            {
                var session=startup;
                if(trackReceipt && File.Exists(ReceiptPath))
                {
                    if(!ConfirmOutstanding())throw new OperationCanceledException();
                    ApplyStartup(await Task.Run(()=>hostManager.CheckOrder()));
                    if(stopping||closing)throw new OperationCanceledException();
                    if(!session.SameSession(startup))throw new InvalidOperationException(ChangedSession);
                }
                if(command=="auto_play")InvalidateGrowth();
                else InvalidateAutoPlay();
                work.Begin(command,current,args,"正在确认游戏状态…");
                began=true;
                Log(current,"开始运行  "+Describe(args));
                if(command=="assist")updateAssist?.Invoke();
                else if(command=="markers"){updateMarkers?.Invoke();UpdateChrome();}
                else Navigate("home");
                BeginReceipt(command);
            }
            if(command=="growth"&&settings?.GetValueOrDefault("mode") is "execute" or "reconcile")
                growthSubmitted=true;
            var result=await worker.Request(command,args,confirmed,began?work.RunId:null,
                command is "status" or "check"?null:startup);
            if(closing&&!active)return;
            string type=result.Text("type"),message=result.Text("message");
            if(began)
            {
                if(!work.Accept(result))throw new IOException("未能确认本次任务的结束回执。");
                if(trackReceipt)FinishReceipt();
            }
            if(command=="rewards")ShowRewardResults(result);
            if(command=="materials")ShowMaterials(result);
            if(command=="growth")ShowGrowth(result);
            if(command=="auto_play")ShowAutoPlay(result);
            if(type=="error" && result.Text("detail").Length>0)
            {
                try {File.AppendAllText(Path.Combine(data,"诊断日志.txt"),$"{DateTime.Now:u}  {command}\n{result.Text("detail")}\n");}
                catch(IOException){ }
            }
            if(type is "error" or "busy")throw new InvalidOperationException(message);
            if(command=="status")
            {
                DisplayStatus(GameConnection.Parse(result),quiet);
                message=linkMessage;
            }
            else if(type=="result" && command=="pose")
            {
                ShowPose(result.GetProperty("fields"));
            }
            else if(type=="result" && command is "collections" or "chests")
            {
                if(page=="maps")Navigate("maps");
                if(options.OpenAfterRefresh&&!closing)Open(Snapshot(command));
            }
            if(!quiet)
            {
                Job.Text=current+"  ·  "+(began?work.StateText:type=="stopped"?"已停止":"检查结束");
                Hint.Text=message;
                Log(current,message);
            }
        }
        catch(OperationCanceledException)
        {
            Job.Text=current+"  ·  已停止";
            Hint.Text=changingGame?"已取消本次操作。":"已取消启动。";
            if(began){work.EndUnexpected(Hint.Text,false);if(trackReceipt)FinishReceipt();}
            if(command=="materials")SetMaterialMessage(Hint.Text);
            if(command=="growth")GrowthError(Hint.Text);
            if(command=="auto_play")AutoPlayError(Hint.Text);
        }
        catch(Exception ex)
        {
            string failure=command=="materials"&&!worker.Ready?"后台中断，请核对背包和当前进度。"+ex.Message:ex.Message;
            if(began)work.EndUnexpected(failure,trackReceipt);
            if(command=="materials")SetMaterialMessage(failure,true);
            if(command=="growth")GrowthError(failure);
            if(command=="auto_play")AutoPlayError(failure);
            if(!worker.Ready || command=="status")
            {
                InvalidateAutoPlay();
                connection=null;
                SetConnection(false,failure,"检查失败");
                UpdateConnectionPage();
            }
            if(command=="pose"){ResetPose(failure);autoPose=false;}
            if(!quiet || command=="pose" || !worker.Ready)
            {
                Job.Text=current+"  ·  "+(began?work.StateText:"未完成");
                Hint.Text=failure;
                Log(current,failure);
            }
            ticks=0;
        }
        finally
        {
            if(changingGame)
            {
                hostError=null;
                ApplyStartup(await Task.Run(()=>hostManager.CheckOrder()));
                changingGame=false;
                ticks=0;
            }
            if(command=="materials")foreach(var row in materialRows)row.Finish();
            Hint.ToolTip=Hint.Text;
            SetBusy(false,false);
            if(growthSubmitted && inspection.Length>0)
            {
                string notice=growthNotice;
                InvalidateGrowth();
                growthNotice=notice;
                UpdateGrowthControls();
            }
            if(began && page=="home")Navigate("home");
            if(closing)_=Dispatcher.BeginInvoke(Close);
            else if(command=="start_game" && startup.CanRun && began && work.State==RunState.Complete)
                await Run("status",quiet:true);
        }
    }

    string ReceiptPath=>Path.Combine(data,"待核对任务.txt");

    void BeginReceipt(string command)
    {
        if(command is not ("training" or "growth" or "rewards" or "coffee" or "vine" or "auto_play"))return;
        File.WriteAllText(ReceiptPath,$"{DateTime.Now:yyyy-MM-dd HH:mm:ss}  {current}");
    }

    void FinishReceipt()
    {
        if(!work.NeedsReview && File.Exists(ReceiptPath))File.Delete(ReceiptPath);
    }

    bool ConfirmOutstanding()
    {
        string task=File.ReadAllText(ReceiptPath);
        if(MessageBox.Show(this,$"上次任务未能完整核对。\n{task}\n\n请先在游戏中确认角色、库存、精力和领取结果。确认已核对并开始新的任务？\n这不会解除养成服务自己的待核对记录。","待核对任务",MessageBoxButton.YesNo,
            MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)return false;
        File.Delete(ReceiptPath);
        return true;
    }

    static string Describe(object? args)
    {
        if (args is not Dictionary<string,object> settings) return "";
        int index=Array.IndexOf(AutoGameKeys,settings.GetValueOrDefault("games") as string);
        if(index>=0)
            return (settings["mode"] is "continuous"?"持续托管":"执行一轮")+
                $"  ·  保留 {settings["reserve_energy"]} 精力  ·  {AutoGameNames[index]}  ·  "+(settings["buy_property"] is true?"自动购地":"不购地");
        if (settings.ContainsKey("mistletoe")) return DescribeMaterials(settings);
        if (settings.TryGetValue("difficulty",out var tier))
            return $"{settings["category"]}  {settings["stage"]}  第 {tier} 阶  ·  目标 {settings["target"]} 份";
        string[] keys = ["mode","stage","times","copies","auto_retry","metric","target","settlement"];
        string[] names = ["","关卡 ","次数 ","份数 ","自动续打 ","目标 ","","结算 "];
        return string.Join("  ", keys.Select((k,i) => settings.TryGetValue(k,out var item) ?
            names[i] + (item is bool b ? b ? "开" : "关" : item) : null).Where(s => s != null));
    }

    void RequestStop()
    {
        if (!running || stopping) return;
        if(work.Active)work.RequestStop();
        stopping = true;
        Stop.Content = "正在停止";
        Stop.IsEnabled = false;
        updateAssist?.Invoke();
        updateMarkers?.Invoke();
        UpdateChrome();
        if (connectionWait!=null)
        {
            Hint.Text = "正在结束本次等待。";
            connectionWait.Cancel();
            return;
        }
        Hint.Text = work.Command=="markers"?"正在停止地图标注…":"正在等待当前操作结束并释放输入，请稍候。";
        worker.Stop();
    }

    void Stop_Click(object sender, RoutedEventArgs e) => RequestStop();

    async void ClosingWindow(object? sender,CancelEventArgs e)
    {
        if(disposed || verify!=null)return;
        e.Cancel=true;
        if(!closing)
        {
            if(running&&!stopping&&MessageBox.Show(this,"任务正在运行，是否停止任务并退出？",
                "退出助手",MessageBoxButton.YesNo,MessageBoxImage.Question,MessageBoxResult.No)!=MessageBoxResult.Yes)return;
            closing=true;
            clock.Stop();
            if(running)RequestStop();
        }
        if(busy||inspecting||releasing)return;
        releasing=true;
        worker.Dispose();
        try
        {
            bool closeHost=options.CloseHost;
            // Closing an owned host underneath a running game would invalidate
            // the session even if the user immediately reopened the assistant.
            if(closeHost && await Task.Run(()=>hostManager.CheckOrder() is {Host.Owned:true,Game:not null}))
            {
                closeHost=MessageBox.Show(this,
                    "游戏仍在运行。若同时关闭常驻宿主，下次使用助手需要按顺序重启游戏。\n\n本次退出是否保留宿主？",
                    "保留游戏连接",MessageBoxButton.YesNo,MessageBoxImage.Question,MessageBoxResult.Yes)==MessageBoxResult.No;
            }
            HostView.Release(closeHost);
            if(!await Task.Run(()=>hostManager.Release(closeHost)))
                MessageBox.Show(this,"宿主未确认正常退出，已保留其窗口，请手动检查。","常驻宿主");
        }
        catch(Exception ex)
        {
            Log("关闭宿主","未确认退出，已保留原进程。"+ex.Message);
            if(HostView.Embedded)
            {
                // Never destroy an external host's parent before returning its window.
                closing=releasing=false;
                clock.Start();
                MessageBox.Show(this,"暂时无法还原宿主窗口。请处理宿主中的提示，再退出助手。","常驻宿主");
                return;
            }
        }
        disposed=true;
        _=Dispatcher.BeginInvoke(Close);
    }
    bool releasing;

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
