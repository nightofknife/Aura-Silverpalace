using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Automation;
using System.Text.Json;
using Microsoft.Win32;

namespace Aura.SilverCity;

public partial class MainWindow
{
    internal static bool Gilded { get; private set; }=true;
    static bool large=true;
    const string teal=Willow.Green, muted=Willow.Muted, ink=Willow.Ink;
    static Brush ColorOf(string color) => Willow.Brush(color);
    static double TextSize(double size) => large && size<=15 ? Math.Max(size+1,14) : size;
    static TextBlock Txt(string text, double size=14, string color=ink, bool bold=false)
    {
        var label=new TextBlock {Text=text,Foreground=ColorOf(color),FontSize=TextSize(size),
            FontFamily=size>=17?Willow.Serif:new FontFamily("Microsoft YaHei UI"),
            FontWeight=bold?FontWeights.DemiBold:FontWeights.Normal};
        // Some editors survive page changes to retain their latest receipt.
        if(size>=11&&size<=15)label.SetResourceReference(TextBlock.FontSizeProperty,"WillowText"+size);
        return label;
    }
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
    static Border Panel(UIElement content,string fill=Willow.Paper,double padding=23)
    {
        var card=new WillowPanel {Child=content,Background=ColorOf(fill),Padding=new Thickness(padding),
            CornerRadius=new CornerRadius(3),BorderThickness=new Thickness(1)};
        card.SetResourceReference(Border.BorderBrushProperty,"PanelEdge");
        return card;
    }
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
            b.Background=ColorOf(teal); b.Foreground=ColorOf(Willow.Warm); b.BorderBrush=ColorOf(Gilded?Willow.Gold:teal);
            b.SetResourceReference(TagProperty,"PrimaryTrim");
            b.FontWeight=FontWeights.DemiBold;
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
    static Grid Split(FrameworkElement primary,FrameworkElement secondary,double right=336,double breakpoint=777)
    {
        var grid=new Grid();
        grid.ColumnDefinitions.Add(new());
        grid.ColumnDefinitions.Add(new(){Width=new GridLength(right)});
        grid.RowDefinitions.Add(new(){Height=GridLength.Auto});
        grid.RowDefinitions.Add(new(){Height=GridLength.Auto});
        grid.Children.Add(primary);
        grid.Children.Add(secondary);
        void Layout(bool compact)
        {
            grid.ColumnDefinitions[1].Width=new GridLength(compact?0:right);
            Grid.SetColumn(secondary,compact?0:1);
            Grid.SetRow(secondary,compact?1:0);
            primary.Margin=compact?new(0,0,0,16):new(0,0,18,0);
        }
        Layout(false);
        grid.SizeChanged+=(_,e)=>{if(e.WidthChanged)Layout(e.NewSize.Width<breakpoint);};
        return grid;
    }

    static FrameworkElement Ornament(ImageSource source,double width)
    {
        var ornament=new Image {Source=source,Width=width,Stretch=Stretch.Uniform,IsHitTestVisible=false};
        ornament.SetResourceReference(VisibilityProperty,"ShowOrnament");
        return ornament;
    }

    static FrameworkElement SprigHeading(string title) =>
        Row(Txt(title,19,ink,true),Space(Ornament(Willow.Sprig,82),left:16));

    static FrameworkElement Divider()
    {
        var grid=new Grid {Height=18};
        grid.Children.Add(new Border {Height=1,Background=ColorOf(Gilded?"#C2AA73":Willow.Rule)});
        if(Gilded)grid.Children.Add(new Border {Width=124,Background=ColorOf(Willow.Paper),Child=Ornament(Willow.Divider,116)});
        return grid;
    }

    static CheckBox Toggle(string label,string note,bool value,Action<bool> changed)
    {
        var box=new CheckBox {Style=(Style)Application.Current.FindResource("Switch"),IsChecked=value,
            Content=Col(Txt(label,14,ink,true),Space(Txt(note,13,muted),4)),HorizontalAlignment=HorizontalAlignment.Stretch};
        AutomationProperties.SetName(box,label);
        box.Click+=(_,_)=>changed(box.IsChecked==true);
        return box;
    }

    static Button Bare(object title,Action action)
    {
        var b=Click(title,action);
        b.Style=(Style)Application.Current.FindResource("IconButton");
        b.Foreground=ColorOf(teal);
        return b;
    }

    void PageTitle(string title,string description)
    {
        Heading.Text=title;
        Description.Text=description;
        Description.Visibility=description.Length>0?Visibility.Visible:Visibility.Collapsed;
    }

    void Add(UIElement item) => Body.Children.Add(item);

    void Logs()
    {
        PageTitle("运行日志","查看最近的任务、领奖次数和停止原因。完整记录保存在本机。");
        var b = Click("打开记录目录",()=>Open(data));
        Add(Pair(Txt("最近 500 条",15,ink,true),b));
        records=new TextBox {Height=Math.Max(250,ActualHeight-305),AcceptsReturn=true,IsReadOnly=true,TextWrapping=TextWrapping.Wrap,
            VerticalScrollBarVisibility=ScrollBarVisibility.Auto,VerticalContentAlignment=VerticalAlignment.Top,FontSize=13,
            Background=ColorOf(Willow.Paper),Padding=new Thickness(16),BorderBrush=ColorOf(Willow.Gold)};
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
        PageTitle("偏好设置","设置随助手保存在「本地数据」中。");
        CheckBox Choice(string name,string note,bool value,Action<bool> set)=>
            Space(Toggle(name,note,value,v=>{set(v);SaveOptions();}),19);
        var appearance=Panel(Col(SprigHeading("外观与窗口"),
            Choice("鎏金柳枝","为窗口和面板添加金边与花饰。",options.Gilded,v=>{options.Gilded=v;ApplyTheme();}),
            Choice("大字号","放大正文、任务说明和表单。",options.LargeText,v=>{options.LargeText=v;ApplyTheme();}),
            Choice("窗口置顶","将助手保持在其他窗口上方。",options.Pin,v=>Topmost=options.Pin=v),
            Choice("自动打开地图","读取进度后在浏览器中显示结果。",options.OpenAfterRefresh,v=>options.OpenAfterRefresh=v)));
        var launch=Panel(Col(SprigHeading("启动与连接"),
            Space(Info(StartupInfo.Instructions),16),
            Choice("自动启动常驻宿主","已有配套宿主时复用。",options.AutoHost,v=>options.AutoHost=autoStartPending=v),
            Choice("自动检测游戏","空闲时每 12 秒检查连接。",options.AutoCheck,v=>options.AutoCheck=v),
            Choice("退出时关闭自有宿主","外部启动的宿主和游戏都会保留。",options.CloseHost,v=>options.CloseHost=v)));
        Add(Two(appearance,launch));
        Add(Space(Panel(Pair(Col(Txt("高清 3D 地图",16,ink,true),
            Space(Txt(File.Exists(options.Map3D)?"已选择独立地图首页。":"选择本地地图资源包的 index.html。",13,muted),5)),
            Click("重新选择",()=>Open3D(true)))),15));
        var about=Col(Txt($"白银之城助手   {Version}",17,teal,true),Space(Txt("Windows x64  ·  管理员权限",13,muted),6));
        Add(Space(Panel(Pair(about,Row(Command("检查环境",async ()=>await Run("check")),
            Space(Click("使用说明",()=>Open(Path.Combine(Root,"使用说明.txt"))),left:10)))),15));
    }
}
