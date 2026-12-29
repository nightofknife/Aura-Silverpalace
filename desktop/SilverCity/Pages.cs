using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Text.Json;
using Microsoft.Win32;

namespace Aura.SilverCity;

public partial class MainWindow
{
    static Brush ColorOf(string color) => (Brush)new BrushConverter().ConvertFromString(color)!;
    const string teal="#126C61", muted="#577071", ink="#193638";
    static TextBlock Txt(string text, double size=14, string color=ink, bool bold=false) =>
        new() { Text=text, Foreground=ColorOf(color), FontSize=size,
            FontWeight=bold ? FontWeights.DemiBold : FontWeights.Normal };
    static TextBlock Glyph(string symbol, double size=17, string color=teal) =>
        new() {Text=symbol, FontFamily=new FontFamily("Segoe MDL2 Assets"), FontSize=size, Foreground=ColorOf(color)};
    static StackPanel Row(params UIElement[] items) => Stack(Orientation.Horizontal,items);
    static StackPanel Col(params UIElement[] items) => Stack(Orientation.Vertical,items);
    static StackPanel Stack(Orientation direction, params UIElement[] items)
    {
        var panel = new StackPanel {Orientation=direction};
        foreach (var child in items) panel.Children.Add(child);
        return panel;
    }
    static T Space<T>(T item, double top=0, double left=0, double right=0, double bottom=0) where T:FrameworkElement
    {
        item.Margin=new Thickness(left,top,right,bottom);
        return item;
    }
    static Border Panel(UIElement content, string fill="#FFFFFF", double padding=21) =>
        new() {Child=content,Background=ColorOf(fill),Padding=new Thickness(padding),CornerRadius=new CornerRadius(12),
            BorderThickness=new Thickness(1),BorderBrush=ColorOf("#DFE8E5")};
    static DockPanel Pair(FrameworkElement left, FrameworkElement right)
    {
        var dock=new DockPanel();
        DockPanel.SetDock(right,Dock.Right);
        right.VerticalAlignment = VerticalAlignment.Center;
        dock.Children.Add(right); dock.Children.Add(left);
        return dock;
    }
    static Grid Two(FrameworkElement left, FrameworkElement right)
    {
        var grid = new Grid();
        grid.ColumnDefinitions.Add(new()); grid.ColumnDefinitions.Add(new(){Width=new GridLength(18)}); grid.ColumnDefinitions.Add(new());
        Grid.SetColumn(right,2); grid.Children.Add(left); grid.Children.Add(right);
        return grid;
    }
    static Button Click(object label,Action run,bool primary=false)
    {
        var b = new Button {Content=label};
        if(primary)
        {
            b.Background=ColorOf(teal); b.Foreground=Brushes.White; b.BorderBrush=ColorOf(teal);
            b.Padding=new Thickness(25,11,25,11);
        }
        b.Click+=(_,_)=>run();
        return b;
    }
    Button Command(string text,Action run,bool primary=false)
    {
        var b = Click(text,run,primary);
        b.IsEnabled=!busy;
        actions.Add(b);
        return b;
    }
    void BuildNav()
    {
        void Section(string label) => Nav.Children.Add(Space(Txt(label,12,"#91B4AE"),14,14,0,6));
        void Item(string k,string title,string glyph,bool bottom=false)
        {
            var label = Txt(title,14,"#D4E8E4");
            var icon = Glyph(glyph,16,"#B3D4CB");
            var b = Click(Row(icon,Space(label,left:13)),()=>Navigate(k));
            b.Height=39; b.BorderThickness=new Thickness(0);
            b.Padding=new Thickness(14,0,7,0);
            b.HorizontalContentAlignment=HorizontalAlignment.Left;
            menu[k]=b; navLabels[k]=label;
            (bottom ? BottomNav : Nav).Children.Add(Space(b,bottom:2));
        }
        Item("home","首页","\uE80F");
        Item("connection","游戏连接","\uE839");
        Section("指定任务");
        Item("start_game","启动游戏","\uE768");
        Item("close_game","关闭游戏","\uE7E8");
        Section("小游戏");
        Item("coffee","咖啡工坊","\uEC32");
        Item("vine","红藤秘弈","\uE8C8");
        Section("大世界");
        Item("rewards","日常奖励收取","\uE734");
        Item("materials","收集材料","\uE7B8");
        Item("combat","自动战斗","\uEA18");
        Item("maps","探索地图","\uE707");
        Item("pose","角色信息","\uE77B");
        Section("管理");
        Item("log","运行日志","\uE9D5");
        Item("settings","设置","\uE713",true);
        BottomNav.Children.Add(Space(Txt("AURA    /    v"+Version,11,"#93B7AF"),11,16));
    }
    void Navigate(string next)
    {
        page=next;
        foreach(var (k,b) in menu)
        {
            b.Background=k==next ? ColorOf("#28544F") : Brushes.Transparent;
            navLabels[k].Foreground=k==next ? Brushes.White : ColorOf("#CDE2DF");
            navLabels[k].FontWeight=k==next ? FontWeights.DemiBold : FontWeights.Normal;
        }
        Body.Children.Clear(); linkNote = recent = null; records=null; actions.Clear();
        combatForm=null; updateCombatEstimate=null; rewardTarget=null;
        rewardForm=null; rewardResults.Clear();
        categoryBox=stageBox=difficultyBox=null;
        readers.Clear();
        if (next!="pose") autoPose=false;
        Scroller.ScrollToTop();
        switch(next)
        {
            case "home": Home();break;
            case "connection": ConnectionPage();break;
            case "start_game" or "close_game": GameTaskPage(next);break;
            case "coffee": Game(true);break;
            case "vine": Game(false);break;
            case "combat": CombatPage();break;
            case "rewards": RewardsPage();break;
            case "materials": MaterialsPage();break;
            case "maps": Maps();break;
            case "pose": Pose();break;
            case "log": Logs();break;
            case "settings": Settings();break;
        }
        if(verify == null && SystemParameters.ClientAreaAnimation)
            Body.BeginAnimation(OpacityProperty,new DoubleAnimation(.45,1,TimeSpan.FromMilliseconds(150)));
    }
    void PageTitle(string title,string text) { Heading.Text=title;Description.Text=text; }
    void Add(UIElement item) => Body.Children.Add(item);
    void GameTaskPage(string command)
    {
        bool start=command=="start_game";
        string title=start?"启动游戏":"关闭游戏";
        PageTitle(title,start?"在后台启动白银之城，进入大世界。":"退出游戏和官方启动器，保留常驻宿主。");
        linkNote=Txt(linkMessage,14,teal,true);
        var intro=Col(linkNote);
        foreach(var line in start ? new[]{
            "先检查并按需启动配套宿主，再从后台启动游戏。启动器持续显示「等待中」时会尝试重启一次。",
            "使用当前登录的账号，识别登录页上的「开始游戏」。遇到登录、更新或额外提示时，请手动处理。",
            "确认角色已在大世界自由活动后完成，最多等待 5 分钟。"
        } : new[]{
            "向唯一的游戏窗口请求正常退出，最多等待 30 秒。游戏窗口仍在时不会强制结束客户端。",
            "退出官方启动器，包括已缩到托盘的实例。若游戏已经退出，仍会检查启动器和残留进程。",
            "只清理已核对路径和签名的残留进程。保留常驻宿主。"
        })intro.Children.Add(Space(Txt(line,14,ink),12));
        intro.Children.Add(Space(Txt("停止任务只结束等待，已经发出的请求无法撤销。",13,muted),15));
        intro.Children.Add(Space(Row(Command(title,async ()=>await Run(command),true),
            Space(Click("游戏连接",()=>Navigate("connection")),left:10)),20));
        Add(Panel(intro));
    }
    Button Tile(bool coffee)
    {
        var art = new Artwork(coffee) {Height=148,HorizontalAlignment=HorizontalAlignment.Stretch};
        var area = new Border {Child=art};
        area.SizeChanged += (_,_) => area.Clip=new RectangleGeometry(new Rect(0,0,area.ActualWidth,area.ActualHeight+10), 10,10);
        var copy=Col(Txt(coffee?"咖啡工坊":"红藤秘弈",19,ink,true),
            Space(Txt(coffee?"补齐三星、刷任务或挑战峰值营业":"自动通关、单局挑战或重复领奖",13,muted),6));
        var b=Click(Col(area,Space(Pair(copy,Glyph("\uE72A",20)),16,19,20,19)),
                    ()=>Navigate(coffee?"coffee":"vine"));
        b.HorizontalContentAlignment=HorizontalAlignment.Stretch; b.Padding=new Thickness(0);
        return b;
    }
    void Home()
    {
        PageTitle("白银之城助手","在大世界收取奖励、采集材料、开始历练，或自动前往咖啡工坊和红藤秘弈。");
        linkNote=Txt(linkMessage,13,ink);
        var connect=Pair(Space(linkNote,0,2,12),Row(
            Click("游戏连接",()=>Navigate("connection")),
            Space(Command("检查环境",async ()=>await Run("check")),left:8)));
        Add(Panel(connect,"#E7F1ED",13));
        Add(Space(Row(Click("启动游戏",()=>Navigate("start_game"),true),
            Space(Click("关闭游戏",()=>Navigate("close_game")),left:10)),14));
        Add(Space(Two(Tile(true),Tile(false)),18));
        Add(Space(Txt("大世界",16,ink,true),22,0,0,10));
        Button Quick(string glyph,string title,string summary,string route)
        {
            var icon = new Border {Background=ColorOf("#EAF3EF"),CornerRadius=new CornerRadius(9),Padding=new Thickness(12),Child=Glyph(glyph,20)};
            var detail=Space(Txt(summary,12,muted),3);
            var b = Click(Pair(Row(icon,Space(Col(Txt(title,15,ink,true),detail),left:11)),Glyph("\uE76C",12,muted)),()=>Navigate(route));
            b.Padding=new Thickness(13,13,13,13); b.HorizontalContentAlignment=HorizontalAlignment.Stretch;
            b.SizeChanged+=(_,_)=>{
                detail.Visibility=b.ActualWidth>=236?Visibility.Visible:Visibility.Collapsed;
                icon.Visibility=b.ActualWidth>=205?Visibility.Visible:Visibility.Collapsed;
            };
            b.ToolTip=summary;
            return b;
        }
        var quick=new System.Windows.Controls.Primitives.UniformGrid {Rows=1,Columns=3};
        quick.Children.Add(Space(Quick("\uE734","日常奖励收取","日常、通行证与房产收益","rewards"),right:8,bottom:12));
        quick.Children.Add(Space(Quick("\uE7B8","收集材料","按目标采集可再生材料","materials"),left:4,right:4,bottom:12));
        quick.Children.Add(Space(Quick("\uEA18","自动战斗","历练领奖与单场战斗","combat"),left:8,bottom:12));
        Add(quick);
        Add(Two(Quick("\uE707","探索地图","收集点、宝箱与角色进度","maps"),
                Quick("\uE81D","角色信息","坐标、朝向与镜头姿态","pose")));
        recent=Txt(lastMessage,12,muted);
        recent.TextTrimming=TextTrimming.CharacterEllipsis;recent.TextWrapping=TextWrapping.NoWrap;
        var toLog=Click("查看日志",()=>Navigate("log"));
        toLog.Background=Brushes.Transparent; toLog.BorderThickness=new Thickness(0);toLog.Foreground=ColorOf(teal);
        Add(Space(Pair(recent,toLog),14));
    }

    void Logs()
    {
        PageTitle("运行日志","查看最近的任务、领奖次数和停止原因。完整记录保存在本机。");
        var b = Click("打开记录目录",()=>Open(data));
        Add(Pair(Txt("最近 500 条",15,ink,true),b));
        records=new TextBox {Height=Math.Max(250,ActualHeight-305),AcceptsReturn=true,IsReadOnly=true,TextWrapping=TextWrapping.Wrap,
            VerticalScrollBarVisibility=ScrollBarVisibility.Auto,VerticalContentAlignment=VerticalAlignment.Top,FontSize=13,
            Background=Brushes.White,Padding=new Thickness(14),BorderBrush=ColorOf("#D9E4DF")};
        if(File.Exists(LogFile)) records.Text=string.Join(Environment.NewLine,File.ReadLines(LogFile).TakeLast(500))+Environment.NewLine;
        Add(Space(records,13));
        records.Loaded+=(_,_)=>records?.ScrollToEnd();
    }

    static string AtlasName(string key) => key=="chests" ? "宝箱地图":"收集地图";
    string Snapshot(string key) => Path.Combine(data,AtlasName(key)+"·当前进度.html");
    void Maps()
    {
        PageTitle("探索地图","地图在默认浏览器中离线打开。角色回到大世界后，可读取当前进度。");
        foreach (var key in new[]{"collections","chests"})
        {
            bool chest=key=="chests";
            string name=AtlasName(key), snapshot=Snapshot(key);
            var open=Click("打开全量地图",()=>Open(Path.Combine(Root,"地图",name+".html")));
            var read=Command("读取当前进度",async ()=>await Run(key),true);
            var buttons=Row(open,Space(read,left:10));
            var panel=Col(Txt(name,18,ink,true),Space(Txt(chest?
                "416 个宝箱、64 个邮筒和 31 个觅闻锁箱标记。只过滤能核实已开的宝箱，分区数量有歧义的点位会保留。":
                "3,052 个收集点，含 371 个重点目标。可按图层和区域筛选，复制坐标或导出 CSV。",13,muted),7,0,0,16),buttons);
            if(File.Exists(snapshot))
            {
                var last=Click("打开上次进度",()=>Open(snapshot));
                buttons.Children.Add(Space(last,left:10));
                panel.Children.Add(Space(Txt($"上次读取  {File.GetLastWriteTime(snapshot):yyyy-MM-dd HH:mm:ss}   ·   换角色或拾取后请重新读取",12,muted),10));
            }
            Add(Space(Panel(panel),bottom:14));
        }
        Add(Panel(Pair(Col(Txt("高清 3D 地图",16,ink,true),Space(Txt(File.Exists(options.Map3D) ? "已连接本地独立资源包，可直接浏览主城。" : "独立资源包。首次打开时选择解压后的 index.html。",13,muted),6)),
            Click("打开 3D 地图",()=>Open3D(false)))));
    }
    void Open3D(bool choose)
    {
        if(choose || !File.Exists(options.Map3D))
        {
            var dialog=new OpenFileDialog {Title="选择独立 3D 地图首页",Filter="地图首页|index.html|HTML 文件|*.html"};
            if(dialog.ShowDialog(this)!=true) return;
            options.Map3D=dialog.FileName;
            SaveOptions();
        }
        if(Path.GetExtension(options.Map3D).Equals(".html",StringComparison.OrdinalIgnoreCase)) Open(options.Map3D);
    }
    bool autoPose;
    readonly Dictionary<string,TextBlock> coordinates=new();
    TextBlock? sampleTime;
    CheckBox? poseToggle;
    void Pose()
    {
        PageTitle("角色信息","进入大世界后读取角色和镜头信息。位置单位为厘米，角度单位为度。");
        coordinates.Clear();
        poseToggle = new CheckBox {Content="每 2 秒自动刷新", IsChecked=autoPose,VerticalAlignment=VerticalAlignment.Center};
        poseToggle.Click+=async (_,_)=>{autoPose=poseToggle.IsChecked==true;if(autoPose)await Run("pose",quiet:true);};
        Add(Pair(poseToggle, Command("读取角色信息",async ()=>await Run("pose"),true)));
        var table=Col();
        foreach (var (key,title) in new[]{("character_location","角色坐标"),("feet_location","脚底坐标"),
            ("character_rotation","角色朝向"),("character_direction","方向向量"),("camera_location","镜头坐标"),("camera_rotation","镜头姿态")})
        {
            var value=Txt("尚未读取",14,muted);
            value.FontFamily = new FontFamily("Consolas, Microsoft YaHei UI");
            coordinates[key]=value;
            var label=Txt(title,14,ink,true);label.Width=105;
            DockPanel.SetDock(label,Dock.Left);
            var line = new DockPanel();
            line.Children.Add(label);line.Children.Add(value);
            table.Children.Add(Space(line,12,3,0,12));
        }
        sampleTime=Txt("只读查询，不会移动角色。",13,muted);
        Add(Space(Panel(table),16));
        Add(Space(sampleTime,13));
    }
    void ResetPose(string msg)
    {
        if(page!="pose")return;
        foreach(var item in coordinates.Values) item.Text="—";
        if(sampleTime!=null)sampleTime.Text=msg;
        if(poseToggle!=null)poseToggle.IsChecked=false;
    }
    void ShowPose(JsonElement fields)
    {
        if(page!="pose")return;
        foreach(var (name,block) in coordinates)
        {
            block.Text = fields.TryGetProperty(name,out var obj) ?
                string.Join("     ",obj.EnumerateObject().Select(p=>$"{p.Name.ToUpperInvariant()}  {p.Value.GetDouble():0.000}")) : "—";
        }
        if(sampleTime!=null)sampleTime.Text=$"已更新  {DateTime.Now:HH:mm:ss}";
    }
    void Settings()
    {
        PageTitle("设置","偏好保存在助手目录下的「本地数据」文件夹。");
        CheckBox Choice(string name,bool value,Action<bool> set)
        {
            var c=new CheckBox {Content=name, IsChecked=value};
            c.Click+=(_,_)=>{set(c.IsChecked==true); SaveOptions();};
            return Space(c,10,0,0,12);
        }
        Add(Panel(Col(Txt("常规",17,ink,true),
            Choice("空闲时每 12 秒检查游戏连接",options.AutoCheck,v=>options.AutoCheck=v),
            Choice("保持助手窗口置顶",options.Pin,v=>Topmost=options.Pin=v),
            Choice("读取进度后自动打开地图",options.OpenAfterRefresh,v=>options.OpenAfterRefresh=v))));
        Add(Space(Panel(Pair(Col(Txt("高清 3D 地图",16,ink,true),Space(Txt("选择独立地图的本地首页。",13,muted),5)),Click("重新选择",()=>Open3D(true)))),15));
        Add(Space(Panel(Col(Txt($"白银之城助手   {Version}  ·  Windows x64  ·  管理员权限",16,ink,true),
            Space(Txt("请使用中文键鼠界面。可在「游戏连接」打开官方启动器并检测已有本机桥接。",13,muted),8,0,0,14),
            Row(Command("检查环境",async ()=>await Run("check")),Space(Click("使用说明",()=>Open(Path.Combine(Root,"使用说明.txt"))),left:10)))),15));
    }
}
