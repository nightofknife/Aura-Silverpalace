using System.IO;
using System.Windows;
using System.Windows.Controls;

namespace Aura.SilverCity;

public partial class MainWindow
{
    GameConnection? connection;
    TextBlock? clientLine, bridgeLine, launcherLine;
    Button? launchButton, waitButton;
    CancellationTokenSource? connectionWait;

    void ConnectionPage()
    {
        PageTitle("游戏连接","检查客户端和本机桥接。连接成功后再从侧栏选择玩法。");
        launcherLine=Txt("",13,muted);
        clientLine=Txt("",13,muted);
        bridgeLine=Txt("",13,muted);
        launchButton=Command("打开启动器并等待",async ()=>await WaitForConnection(true),true);
        waitButton=Command("等待连接",async ()=>await WaitForConnection(false));
        var refresh=Command("立即检测",async ()=>await Run("status"));
        static FrameworkElement Step(string number,string title,TextBlock detail)
        {
            var marker=Txt(number,15,teal,true);
            marker.Width=38;
            var dock=new DockPanel();
            dock.Children.Add(marker);
            dock.Children.Add(Col(Txt(title,16,ink,true),Space(detail,5)));
            return Space(dock,6,0,0,16);
        }
        var status=Col(Step("01","官方启动器",launcherLine),Step("02","游戏客户端",clientLine),
            Step("03","基础桥接",bridgeLine));
        var buttons=new WrapPanel();
        buttons.Children.Add(Space(launchButton,top:5,right:10));
        buttons.Children.Add(Space(waitButton,top:5,right:10));
        buttons.Children.Add(Space(refresh,top:5));
        status.Children.Add(buttons);
        Add(Panel(status));
        Add(Space(Txt("请在官方启动器里手动启动游戏。助手只连接已有桥接。小游戏、战斗和历练会在任务开始时单独检查宿主接口。",13,muted),16));
        Add(Space(Txt("等待期间每 2 秒检查一次，最多 3 分钟。可随时停止等待，不会关闭游戏。",13,muted),6));
        var auto=new CheckBox {Content="空闲时每 12 秒重新检测，恢复连接后不自动重跑任务",IsChecked=options.AutoCheck};
        auto.Click+=(_,_)=>{ options.AutoCheck=auto.IsChecked==true; SaveOptions(); };
        Add(Space(auto,17));
        UpdateConnectionPage();
    }

    void UpdateConnectionPage()
    {
        if(page!="connection" || clientLine==null || bridgeLine==null || launcherLine==null ||
            launchButton==null || waitButton==null) return;
        string? path=OfficialLauncher.Locate();
        launcherLine.Text=path ?? "未找到已注册的官方启动器。请手动打开游戏后选择「等待连接」。";
        clientLine.Text=connection?.Client ?? "正在检查游戏状态…";
        bridgeLine.Text=connection?.Bridge ?? linkMessage;
        bridgeLine.Foreground=ColorOf(connection?.Ready==true?teal:muted);
        launchButton.Visibility=path!=null && connection?.CanLaunch==true ? Visibility.Visible:Visibility.Collapsed;
        waitButton.Visibility=connection?.Ready==true ? Visibility.Collapsed:Visibility.Visible;
    }

    void DisplayStatus(GameConnection state, bool monitor)
    {
        var old=connection;
        connection=state;
        string message=state.Ready ? state.Client+"  ·  桥接已就绪" : state.Message;
        SetConnection(state.Ready,message,state.Caption);
        UpdateConnectionPage();
        if (monitor && old!=null && (old.Ready!=state.Ready || state.Ready && old.Pid!=state.Pid))
            Log("游戏连接",state.Ready ? message : "连接中断  ·  "+message);
        ticks=0;
    }

    async Task WaitForConnection(bool open)
    {
        if (busy || closing) return;
        stopping=false;
        current="游戏连接";
        using var cancel=new CancellationTokenSource();
        connectionWait=cancel;
        cancel.CancelAfter(TimeSpan.FromMinutes(3));
        SetBusy(true,true);
        Stop.Content="停止等待";
        Job.Text="正在等待游戏连接";
        Hint.Text="正在检查游戏和本机桥接…";
        try
        {
            void Launch()
            {
                OfficialLauncher.Open();
                Log(current,"已请求打开官方启动器，请在启动器中启动游戏。");
            }
            var state=await GameConnection.WaitAsync(
                async ()=>GameConnection.Parse(await worker.Request("status")),
                next=>{ DisplayStatus(next,false); Hint.Text=next.Bridge; },
                open ? Launch : null, cancel.Token, TimeSpan.FromSeconds(2));
            Job.Text=state.Ready?"游戏已连接":"连接需要处理";
            Hint.Text=state.Ready?state.Bridge:state.Message;
            Log(current,linkMessage);
        }
        catch(OperationCanceledException)
        {
            Job.Text=stopping?"已停止等待":"等待连接超时";
            Hint.Text=linkMessage;
            Log(current,Job.Text+"  ·  "+linkMessage);
        }
        catch(Exception ex)
        {
            Job.Text="未完成连接";
            Hint.Text=ex.Message;
            if(!worker.Ready)
            {
                connection=null;
                SetConnection(false,ex.Message,"检查失败");
                UpdateConnectionPage();
            }
            Log(current,ex.Message);
        }
        finally
        {
            connectionWait=null;
            Hint.ToolTip=Hint.Text;
            SetBusy(false,false);
            ticks=0;
            if(closing) _=Dispatcher.BeginInvoke(Close);
        }
    }
}
