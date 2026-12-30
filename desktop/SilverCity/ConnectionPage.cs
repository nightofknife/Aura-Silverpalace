using System.Diagnostics;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace Aura.SilverCity;

public partial class MainWindow
{
    readonly HostManager hostManager = new(new LocalHostSystem(Root));
    StartupInfo startup=new(new("正在检查","正在检查配套宿主…"),StartOrder.WaitingForHost);
    GameConnection? connection;
    CancellationTokenSource? connectionWait;
    TextBlock? hostLine,clientLine,bridgeLine,hostGuide,hostCaption,clientCaption,bridgeCaption;
    Button? launchButton,waitButton,hostButton,checkButton;
    bool inspecting,autoStartPending;
    string? hostError;
    IInputElement? priorFocus;
    TextBlock? panelIssue;
    Button? copyHostPid;

    void HostShortcut_Click(object sender,RoutedEventArgs e)
    {
        ShowConnection();
        if(HostView.Embedded)SetHostPane(true);
    }

    async void CopyHostPid_Click(object sender,RoutedEventArgs e)
    {
        if(sender is not Button button || verify!=null || startup.Host.Identity is not { } id)return;
        try
        {
            Clipboard.SetText(id.Pid.ToString(System.Globalization.CultureInfo.InvariantCulture));
            button.Content="已复制";
        }
        catch(System.Runtime.InteropServices.COMException){button.Content="剪贴板忙";}
        await Task.Delay(1300);
        button.Content="复制 PID";
    }

    void ResizeDrawer()
    {
        HostShortcutText.Visibility=Shell.ActualWidth>=1040?Visibility.Visible:Visibility.Collapsed;
        bool panel=HostPane.Visibility==Visibility.Visible;
        bool narrow=panel && Shell.ActualWidth<HostView.NaturalWidth+96;
        double inset=narrow?4:10;
        DrawerBody.Margin=narrow?new(14,14,14,15):new(27,20,27,24);
        DrawerFrame.Margin=new(inset);
        double available=Math.Max(0,Shell.ActualWidth-2*inset);
        DrawerFrame.Width=panel?Math.Min(available,Math.Max(660,HostView.NaturalWidth+76)):Math.Min(available,446);
        UpdateHostJump();
    }

    void UpdateHostJump()
    {
        HostJump.Visibility=HostPane.Visibility==Visibility.Visible && HostView.CanScroll
            ?Visibility.Visible:Visibility.Collapsed;
        HostJump.Content=HostView.AtEnd?"回到顶部  ↑":"输入通道  ↓";
        AutomationProperties.SetName(HostJump,HostView.AtEnd?"回到宿主面板顶部":"跳到宿主输入通道");
    }

    void HostJump_Click(object sender,RoutedEventArgs e)=>HostView.Jump();

    void HostBack_Click(object sender,RoutedEventArgs e)
    {
        SetHostPane(false);
        hostButton?.Focus();
    }

    void SetHostPane(bool open)
    {
        HostPane.Visibility=HostBack.Visibility=open?Visibility.Visible:Visibility.Collapsed;
        DrawerScroll.Visibility=open?Visibility.Collapsed:Visibility.Visible;
        DrawerTitle.Text=open?"宿主面板":"连接管理";
        CloseDrawer.ToolTip=open?"收起面板，保持宿主运行":"关闭连接管理";
        ResizeDrawer();
        if(open)HostBack.Focus();
    }

    void OnHostViewChanged()
    {
        if(!HostView.Embedded && HostPane.Visibility==Visibility.Visible)SetHostPane(false);
        UpdateConnectionPage();
    }

    async Task OpenHostPanel()
    {
        if(startup.Host.Identity==null)
        {
            await InspectStartup(true,true);
            return;
        }
        if(!HostView.Embedded && startup.Host.Compatible && verify==null)
            HostView.Sync(startup.Host);
        if(HostView.Embedded)
        {
            SetHostPane(true);
            return;
        }
        if(verify!=null)return;
        try
        {
            if(!await Task.Run(hostManager.Reveal))hostError="未能打开宿主，请重新检查连接。";
        }
        catch(Exception ex){hostError=ex.Message;}
        UpdateConnectionPage();
    }

    void GameTaskPage(string command)
    {
        bool start=command=="start_game";
        string title=pageNames[command];
        PageTitle(title,start?"启动白银之城，进入大世界。":"退出游戏和官方启动器，保留常驻宿主。");
        homeState=Txt("",20,teal,true);
        homeNote=Txt("",14,muted);
        var controls=new WrapPanel();
        controls.Children.Add(Space(Command(title,async ()=>await Run(command),true),right:10,bottom:5));
        controls.Children.Add(Space(Click("管理连接",ShowConnection),bottom:5));
        Add(Panel(Col(homeState,Space(homeNote,9,0,0,18),controls),Willow.Wash));
        var steps=Col(SectionHeading(start?"启动顺序":"退出前请保存进度"));
        foreach(var line in start ? new[]{
            "先检查并按需启动配套宿主，再通过官方启动器打开游戏。启动器持续显示「等待中」时会尝试重启一次。",
            "使用当前登录的账号进入游戏。若弹出月卡每日奖励，助手会自动领取并关闭奖励页。",
            "账号验证、更新和其他弹窗请手动处理。助手不会购买或续订月卡。",
            "确认角色已在大世界自由活动后完成，最多等待 5 分钟。"
        } : new[]{
            "向唯一的游戏窗口请求正常退出，最多等待 30 秒。游戏窗口仍在时不会强制结束客户端。",
            "退出官方启动器，包括已缩到托盘的实例。若游戏已经退出，仍会检查启动器和残留进程。",
            "只清理已核对路径和签名的残留进程。保留常驻宿主。"
        })steps.Children.Add(Space(Txt(line,14,ink),12));
        steps.Children.Add(Space(Info("停止任务只结束等待，已经发出的请求无法撤销。"),18));
        Add(Space(Panel(steps),16));
    }

    bool ExplainInvalidOrder()
    {
        if(verify!=null || startup.Order is not (StartOrder.GameFirst or StartOrder.MultipleGames))return false;
        ShowConnection();
        _=InspectStartup(false,true);
        return true;
    }

    void Connection_Click(object sender,RoutedEventArgs e)=>ShowConnection();
    void CloseDrawer_Click(object sender,RoutedEventArgs e)=>HideConnection();
    void Curtain_Click(object sender,MouseButtonEventArgs e)=>HideConnection();

    void HideConnection()
    {
        if(!DrawerLayer.IsVisible)return;
        SetHostPane(false);
        DrawerLayer.Visibility=Visibility.Collapsed;
        if(priorFocus is UIElement {IsVisible:true} focus)focus.Focus();
        priorFocus=null;
    }

    void ShowConnection()
    {
        if(!DrawerLayer.IsVisible)priorFocus=Keyboard.FocusedElement;
        SetHostPane(false);
        DrawerLayer.Visibility=Visibility.Visible;
        ConnectionContent.Children.Clear();
        DrawerScroll.ScrollToTop();
        void AddLine(string number,string name,out TextBlock caption,out TextBlock detail)
        {
            caption=Txt("",13,teal,true);detail=Txt("",13,muted);
            var head=Pair(Txt(number+"   "+name,15,ink,true),caption);
            ConnectionContent.Children.Add(Space(Col(head,Space(detail,4)),0,0,0,10));
        }
        hostGuide=Txt("",14,teal,true);
        ConnectionContent.Children.Add(Space(Panel(hostGuide,Willow.Wash,15),0,0,0,16));
        AddLine("01","常驻宿主 · AuraHost",out hostCaption,out hostLine);
        hostButton=Click("启动常驻宿主",async ()=>await OpenHostPanel());
        hostButton.HorizontalAlignment=HorizontalAlignment.Left;
        hostButton.Padding=new(15,7,15,7);
        copyHostPid=new Button{Content="复制 PID",Padding=new(13,7,13,7)};
        copyHostPid.Click+=CopyHostPid_Click;
        AutomationProperties.SetName(copyHostPid,"复制宿主进程号");
        ConnectionContent.Children.Add(Space(Row(hostButton,Space(copyHostPid,left:9)),bottom:13));
        panelIssue=Txt("",13,Willow.Wine);
        ConnectionContent.Children.Add(Space(panelIssue,bottom:9));
        AddLine("02","游戏客户端",out clientCaption,out clientLine);
        AddLine("03","角色连接",out bridgeCaption,out bridgeLine);
        launchButton=Click("打开启动器并等待",async ()=>await WaitForConnection(true),true);
        waitButton=Click("等待连接",async ()=>await WaitForConnection(false));
        checkButton=Click("重新检查",async ()=>await InspectStartup(false,true));
        var controls=new WrapPanel();
        foreach(var b in new[]{launchButton,waitButton,checkButton})
        {
            b.Padding=b==launchButton?new(22,8,22,8):new(10,8,10,8);
            controls.Children.Add(Space(b,right:8,bottom:8));
        }
        ConnectionContent.Children.Add(controls);
        ConnectionContent.Children.Add(Space(Txt("每个玩法开始前还会核对所需接口。等待最多 3 分钟，不会自动重跑任务。",13,muted),2));
        ConnectionContent.Children.Add(Space(Divider(),9,0,0,9));
        ConnectionContent.Children.Add(Txt("启动与退出",17,teal,true));
        ConnectionContent.Children.Add(Space(Toggle("打开助手时启动宿主","已有配套宿主时直接复用。",options.AutoHost,
            value=>{options.AutoHost=value;autoStartPending=value;SaveOptions();}),15));
        ConnectionContent.Children.Add(Space(Toggle("游戏启动后自动检测","空闲时每 12 秒复查连接。",options.AutoCheck,
            value=>{options.AutoCheck=value;SaveOptions();}),15));
        ConnectionContent.Children.Add(Space(Toggle("退出时关闭本次启动的宿主","保留外部启动的实例，不关闭游戏。",options.CloseHost,
            value=>{options.CloseHost=value;SaveOptions();}),15));
        UpdateConnectionPage();
        CloseDrawer.Focus();
    }

    void ApplyStartup(StartupInfo next)
    {
        if (next.Order!=startup.Order || next.Game!=startup.Game || next.Host!=startup.Host || !next.CanRun && connection!=null)
        {
            if(startup.Game!=null && (next.Game!=startup.Game || next.Host.Identity!=startup.Host.Identity))
                InvalidateMaterialRefill();
            connection=null;
            rewardSnapshot=default;
            foreach(var value in rewardResults.Values)value.Text="等待检查";
            SetConnection(false,next.Guidance,next.Caption);
            InvalidateGrowth();
            InvalidateAutoPlay();
        }
        startup=next;
        if(!closing && verify==null)HostView.Sync(next.Host);
        UpdateConnectionPage();
    }

    void UpdateConnectionPage()
    {
        bool ready=startup.CanRun && connection?.Ready==true;
        bool locked=busy||inspecting||closing;
        var state=startup.Host;
        bool hasLauncher=OfficialLauncher.Locate()!=null;
        var guide=hostError ?? (startup.CanRun && connection!=null ? connection.Bridge :
            startup.CanLaunch && !hasLauncher?"常驻宿主已启动。未找到官方启动器，请手动启动游戏。":startup.Guidance);
        string caption=ready?"已连接":startup.CanRun&&connection!=null?connection.Caption:startup.Caption;
        if(state.Caption=="正在检查")caption="正在检查启动顺序";
        bool error=startup.Order is StartOrder.GameFirst or StartOrder.MultipleGames or StartOrder.Unknown ||
            (!state.Compatible && !state.CanStart && state.Caption!="正在检查") ||
            connection?.NeedsAttention==true || hostError!=null;
        if(userLabel!=null)userLabel.Text=ready?"角色已连接":caption;
        if(sceneLabel!=null)sceneLabel.Text=ready?"游戏 PID "+connection!.Pid:"宿主 · "+state.Caption;
        if(homeState!=null)homeState.Text=inspecting?"正在检查启动顺序…":ready?"已连接游戏，选择任务开始":caption;
        if(homeNote!=null)
        {
            homeNote.Foreground=ColorOf(error?Willow.Wine:muted);
            homeNote.Text=guide;
        }
        if(homeHost!=null)
        {
            homeHost.Visibility=startup.CanStart?Visibility.Visible:Visibility.Collapsed;
            homeHost.IsEnabled=!locked;
        }
        if(grabLauncher!=null)
        {
            grabLauncher.Visibility=startup.CanLaunch?Visibility.Visible:Visibility.Collapsed;
            grabLauncher.Content=hasLauncher?"启动游戏":"等待游戏连接";
            grabLauncher.IsEnabled=!locked;
        }
        HostShortcut.Visibility=HostView.Embedded?Visibility.Visible:Visibility.Collapsed;
        if(hostLine==null)return;
        copyHostPid!.Visibility=state.Compatible?Visibility.Visible:Visibility.Collapsed;
        copyHostPid.IsEnabled=state.Identity!=null && !inspecting;
        hostGuide!.Text=error || !startup.CanRun ? guide : StartupInfo.Instructions;
        hostGuide.Foreground=ColorOf(error?Willow.Wine:teal);
        hostCaption!.Text=state.Caption;
        hostLine.Text=state.Detail+(HostView.Embedded?"  ·  已嵌入助手":"");
        HostNote.Text=(state.Owned?"由本助手启动":"已复用外部宿主")+"    ·    "+
            (ready?"角色已连接":caption)+"    ·    收起面板后宿主继续运行";
        panelIssue!.Text=HostView.Problem??"";
        panelIssue.Visibility=HostView.Problem==null?Visibility.Collapsed:Visibility.Visible;
        if(!HostView.Embedded && HostPane.Visibility==Visibility.Visible)SetHostPane(false);
        clientCaption!.Text=startup.Order==StartOrder.MultipleGames?"多个客户端":startup.Game==null?"等待启动":"已运行";
        clientLine!.Text=startup.Game is { } game ? $"游戏 PID {game.Pid}"+(startup.Order==StartOrder.GameFirst?" · 启动顺序错误":""):
            !hasLauncher?"未找到官方启动器，请按顺序手动启动。":"请在官方启动器中手动启动游戏。";
        bridgeCaption!.Text=ready?"已连接":startup.Order==StartOrder.GameFirst?"已阻止":"待核对";
        bridgeLine!.Text=connection?.Message ?? (startup.Order==StartOrder.GameFirst?"按正确顺序重新启动游戏后再检查角色。":"宿主运行后，还需等待游戏和角色连接。");
        hostButton!.Content=state.Identity==null?"启动常驻宿主":
            HostView.Problem!=null || !state.Compatible?"查看宿主窗口":"宿主面板";
        hostButton.IsEnabled=!inspecting && (state.Identity!=null || (!locked && startup.CanStart));
        launchButton!.Visibility=startup.CanLaunch && hasLauncher?Visibility.Visible:Visibility.Collapsed;
        launchButton.IsEnabled=!locked && startup.CanLaunch && hasLauncher;
        waitButton!.Visibility=(startup.CanRun||startup.CanLaunch) && !ready?Visibility.Visible:Visibility.Collapsed;
        waitButton.IsEnabled=!locked;
        checkButton!.IsEnabled=!locked;
    }

    async Task InspectStartup(bool start,bool refresh)
    {
        if(inspecting||busy||closing||verify!=null)return;
        inspecting=true;hostError=null;
        UpdateConnectionPage();
        try
        {
            bool shouldStart=start || autoStartPending && options.AutoHost;
            var next=await Task.Run(()=>hostManager.CheckOrder(shouldStart));
            if(closing)return;
            autoStartPending=options.AutoHost && next.Order==StartOrder.GameFirst && !next.Host.Compatible;
            ApplyStartup(next);
        }
        catch(Exception ex)
        {
            hostError=ex.Message;
            ApplyStartup(new(new("检测失败",ex.Message),StartOrder.Unknown));
        }
        finally
        {
            inspecting=false;ticks=0;
            UpdateConnectionPage();
            if(closing)_=Dispatcher.BeginInvoke(Close);
        }
        if(refresh&&!closing)await Run("status",quiet:true);
    }

    void DisplayStatus(GameConnection state,bool monitor)
    {
        var old=connection;
        if(state.Ready && (!startup.CanRun || state.Pid!=startup.Game?.Pid.ToString()))
            state=new("", "", "target_changed",false,"游戏实例已变化，请重新检查连接。");
        connection=state;
        string message=state.Ready?state.Client+"  ·  基础连接已就绪":state.Message;
        SetConnection(state.Ready,message,state.Caption);
        if(!state.Ready || old?.Ready==true && old.Pid!=state.Pid)
        {
            InvalidateGrowth();
            InvalidateAutoPlay();
        }
        UpdateConnectionPage();
        if(monitor && old!=null && (old.Ready!=state.Ready || state.Ready&&old.Pid!=state.Pid))
            Log("游戏连接",state.Ready?message:"连接中断  ·  "+message);
        ticks=0;
    }

    async Task WaitForConnection(bool open)
    {
        if (busy || closing || inspecting || verify!=null)return;
        stopping=false;
        current="游戏连接";
        using var cancel=new CancellationTokenSource();
        connectionWait=cancel;
        cancel.CancelAfter(TimeSpan.FromMinutes(3));
        SetBusy(true,true);
        Stop.Content="停止等待";
        Job.Text="正在等待游戏连接";
        Hint.Text="正在检查宿主与启动顺序…";
        UpdateChrome();
        try
        {
            async Task<GameConnection> Read()
            {
                var next=await Task.Run(()=>hostManager.CheckOrder());
                cancel.Token.ThrowIfCancellationRequested();
                ApplyStartup(next);
                if(next.CanLaunch)return new("","","target_not_running",false,next.Guidance);
                if(!next.CanRun)throw new InvalidOperationException(next.Guidance);
                var status=GameConnection.Parse(await worker.Request("status"));
                if(status.Ready && status.Pid!=next.Game?.Pid.ToString())throw new InvalidOperationException("游戏进程已变化。");
                // Never reopen a launcher because an already running client has not initialized.
                return status.CanLaunch?new(next.Game!.Value.Pid.ToString(),"","waiting",false,"正在等待游戏初始化。"):status;
            }
            void Launch()
            {
                if(!hostManager.CheckOrder().CanLaunch)throw new InvalidOperationException("状态已变化，请重新检查宿主与游戏。");
                OfficialLauncher.Open();
                Log(current,"已请求打开官方启动器，请在启动器中启动游戏。");
            }
            var result=await GameConnection.WaitAsync(Read,next=>{
                if(!next.CanLaunch)DisplayStatus(next,false);
                Hint.Text=next.CanLaunch?next.Message:next.Bridge;
            },open?Launch:null,cancel.Token,TimeSpan.FromSeconds(2));
            Job.Text=result.Ready?"游戏已连接":"连接需要处理";
            Hint.Text=result.Ready?result.Bridge:result.Message;
            Log(current,Hint.Text);
        }
        catch(OperationCanceledException)
        {
            Job.Text=stopping?"已停止等待":"等待连接超时";
            Hint.Text=linkMessage;
            Log(current,Job.Text+"  ·  "+linkMessage);
        }
        catch(Exception ex)
        {
            connection=null;
            Job.Text="未完成连接";
            Hint.Text=hostError=ex.Message;
            SetConnection(false,ex.Message,"连接需要处理");
            Log(current,ex.Message);
        }
        finally
        {
            connectionWait=null;
            Hint.ToolTip=Hint.Text;
            SetBusy(false,false);
            ticks=0;
            if(closing)_=Dispatcher.BeginInvoke(Close);
        }
    }
}
