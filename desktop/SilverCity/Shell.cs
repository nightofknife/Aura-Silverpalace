using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;

namespace Aura.SilverCity;

public partial class MainWindow
{
    readonly WorkbenchSession work=new();
    readonly Dictionary<string,string> pageNames=[];
    bool? sideExpanded;
    readonly Dictionary<string,(Border Ring,TextBlock Icon)> railIcons=[];
    bool isCompact;
    TextBlock? userLabel,sceneLabel,homeState,homeNote;
    Button? grabLauncher,homeHost;
    static readonly Dictionary<string,string> Routes=new()
    {
        ["start_game"]="start_game",["close_game"]="close_game",["auto_play"]="auto_play",
        ["growth"]="growth",["materials"]="materials",["training"]="training",["assist"]="assist",["markers"]="markers",
        ["coffee"]="coffee",["vine"]="vine",["resume"]="vine",["combat"]="combat",["rewards"]="rewards"
    };

    void ApplyTheme()
    {
        Gilded=options.Gilded;
        large=options.LargeText;
        FontSize=large?15:14;
        for(int size=11;size<=15;size++)Resources["WillowText"+size]=TextSize(size);
        Resources["ShowOrnament"]=Gilded?Visibility.Visible:Visibility.Collapsed;
        Resources["PanelEdge"]=ColorOf(Gilded?Willow.Gold:Willow.Rule);
        Resources["PrimaryTrim"]=Gilded?"GildedAction":"Plain";
        WindowTrim.Visibility=Gilded?Visibility.Visible:Visibility.Collapsed;
        TitleArt.Source=Willow.Crest;
        menu.Clear(); navLabels.Clear(); pageNames.Clear();railIcons.Clear();
        Tools.Children.Clear(); BottomNav.Children.Clear(); Nav.Children.Clear(); Person.Children.Clear();
        BuildNav();
        Navigate(page);
        ResizeShell();
    }

    void BuildNav()
    {
        void Section(string title)
        {
            var row=Row(Txt(title,12,Willow.Brass,true));
            row.Children.Add(Space(Ornament(Willow.Sprig,80),left:10));
            Nav.Children.Add(Space(row,18,11,0,8));
        }
        void Item(string k,string title,string glyph)
        {
            var label=Txt(title,15,ink);
            var icon=Glyph(glyph,16,muted);
            var b=Bare(Row(icon,Space(label,left:13)),()=>Navigate(k));
            b.Height=43;b.Padding=new(12,0,5,0);
            b.HorizontalContentAlignment=HorizontalAlignment.Left;
            AutomationProperties.SetName(b,title);
            menu[k]=b;navLabels[k]=label;pageNames[k]=title;
            Nav.Children.Add(Space(b,bottom:2));
        }
        void Tool(string symbol,string name,Action action,bool bottom=false,string? key=null)
        {
            var icon=Glyph(symbol,20);
            icon.HorizontalAlignment=HorizontalAlignment.Center;
            var ring=new Border{Width=43,Height=43,CornerRadius=new CornerRadius(22),Child=icon,
                BorderThickness=new Thickness(1),BorderBrush=Brushes.Transparent};
            var b=Bare(ring,action);
            b.Width=b.Height=43;
            b.Padding=b.BorderThickness=new Thickness(0);
            if(!bottom)railIcons[key??"home"]=(ring,icon);
            b.ToolTip=name;
            AutomationProperties.SetName(b,name);
            if(key!=null){menu[key]=b; pageNames[key]=name;}
            (bottom?BottomNav:Tools).Children.Add(Space(b,bottom:9));
        }
        Tool("\uE80F","任务工作台",()=>{sideExpanded=true;ResizeShell();Navigate("home");});
        Tool("\uE707","探索地图",()=>Navigate("maps"),key:"maps");
        Tool("\uE77B","角色信息",()=>Navigate("pose"),key:"pose");
        Tool("\uE81C","运行记录",()=>Navigate("log"),key:"log");
        Tool("\uE839","连接管理",ShowConnection,true);
        Tool("\uE700","展开或收起任务列表",()=>{sideExpanded=SideWidth.Width.Value==0;ResizeShell();},true);
        Item("home","工作台","\uECA5");
        Section("自动游戏");
        Item("auto_play","自动玩游戏","\uE7FC");
        Section("目标托管");
        Item("growth","角色养成","\uE9D9");
        Section("指定任务");
        Item("start_game","启动游戏","\uE768");
        Item("training","关卡历练","\uEA18");
        Item("materials","材料采集","\uE7B8");
        Item("coffee","咖啡工坊","\uEC32");
        Item("vine","红藤秘弈","\uE8C8");
        Item("rewards","日常奖励","\uE734");
        Item("combat","当前战斗","\uE8F1");
        Item("close_game","关闭游戏","\uE7E8");
        Section("实时辅助");
        Item("assist","战斗辅助","\uEA18");
        Item("markers","地图标注","\uE707");
        Person.Children.Add(Divider());
        userLabel=Txt("尚未连接",14,ink,true);
        sceneLabel=Txt("请先启动宿主",12,muted);
        var medallion=new Border {Width=35,Height=35,Background=ColorOf(Willow.Wash),
            BorderBrush=ColorOf(Willow.Gold),BorderThickness=new(1),CornerRadius=new(18),
            Child=new TextBlock {Text="\uE77B",FontFamily=new FontFamily("Segoe MDL2 Assets"),
                FontSize=16,Foreground=ColorOf(teal),HorizontalAlignment=HorizontalAlignment.Center}};
        Person.Children.Add(Space(Pair(Space(Col(userLabel,sceneLabel),left:3),medallion),9,6,7,2));
        pageNames["settings"]="偏好设置";
    }

    void ResizeShell()
    {
        double w=Shell.ActualWidth>0?Shell.ActualWidth:Width;
        isCompact=w<1040;
        bool expanded=sideExpanded??(w>=1240);
        SideWidth.Width=new GridLength(expanded?204:0);
        Side.Visibility=expanded?Visibility.Visible:Visibility.Collapsed;
        if(isCompact)
        {
            // A flyout must not compress the data grid when the rail is open.
            Grid.SetColumn(Workspace,1);
            Grid.SetColumnSpan(Workspace,2);
            System.Windows.Controls.Panel.SetZIndex(Side,2);
        }
        else
        {
            Grid.SetColumn(Workspace,2);Grid.SetColumnSpan(Workspace,1);
        }
        TitleRow.Margin=isCompact?new(16,8,16,8):new(25,13,25,13);
        Body.Margin=isCompact?new(16,0,16,18):new(25,0,25,23);
        LayoutDashboard();
        UpdateCrest();
    }
    void UpdateCrest()
    {
        double width=TitleRow.ActualWidth;
        double available=width-2*Math.Max(HeadingGroup.ActualWidth+16,TitleActions.ActualWidth+16);
        bool show=Gilded && available>=115 && width>=680;
        TitleArt.Visibility=show?Visibility.Visible:Visibility.Collapsed;
        if(show)TitleArt.Width=Math.Min(Math.Min(width*.31,315),available);
    }

    void Navigate(string next)
    {
        if(next=="connection"){ShowConnection();return;}
        if(next!=page)HideConnection();
        page=next;
        if(isCompact && sideExpanded==true){sideExpanded=false;ResizeShell();}
        bool workspace=page=="home" && work.HasRun;
        string highlight=workspace?Routes.GetValueOrDefault(work.Command,"home"):next;
        foreach(var (k,b) in menu)
        {
            if(!navLabels.ContainsKey(k))continue;
            bool selected=k==highlight;
            b.Background=selected?ColorOf(Willow.Selected):Brushes.Transparent;
            b.BorderBrush=selected && Gilded ? ColorOf(Willow.Gold):Brushes.Transparent;
            b.BorderThickness=selected?new(3,1,0,1):new(1);
            if(navLabels.TryGetValue(k,out var label))
            {
                label.Foreground=ColorOf(selected?teal:ink);
                label.FontWeight=selected ? FontWeights.DemiBold:FontWeights.Normal;
            }
        }
        foreach(var (key,(ring,icon)) in railIcons)
        {
            bool selected=key==(railIcons.ContainsKey(highlight)?highlight:"home");
            ring.BorderBrush=selected&&Gilded?ColorOf(Willow.Gold):Brushes.Transparent;
            ring.Background=selected?ColorOf(teal):Brushes.Transparent;
            icon.Foreground=ColorOf(selected?Willow.Warm:teal);
        }
        var path=highlight switch {
            "home"=>"任务概览","growth"=>"目标托管    ›    角色养成","auto_play"=>"自动游戏    ›    自动玩游戏",
            "assist"=>"实时辅助    ›    战斗辅助",
            "markers"=>"实时辅助    ›    地图标注",
            "settings" or "log" or "maps" or "pose"=>pageNames[highlight],
            _=>"指定任务    ›    "+pageNames.GetValueOrDefault(highlight,"任务进度")
        };
        Crumb.Text="工作台    ›    "+path;
        Body.Children.Clear(); linkNote=recent=null; records=null; actions.Clear();
        homeState=homeNote=null; grabLauncher=homeHost=null;
        combatForm=null;updateCombatEstimate=updateGameEstimate=null;rewardTarget=null;rewardForm=null;rewardResults.Clear();
        updateAssist=null;
        updateMarkers=null;
        updateAutoPlay=null;
        categoryBox=stageBox=difficultyBox=null;
        readers.Clear();ClearDashboard();
        if(next!="pose")autoPose=false;
        Scroller.ScrollToTop();
        switch(next)
        {
            case "home": if(workspace)Dashboard();else Home();break;
            case "growth": GrowthPage();break;
            case "auto_play": AutoPlayPage();break;
            case "start_game" or "close_game": GameTaskPage(next);break;
            case "coffee": Game(true);break;
            case "vine": Game(false);break;
            case "training":currentFight=false;CombatPage();break;
            case "combat":currentFight=true;CombatPage();break;
            case "assist":AssistPage();break;
            case "rewards": RewardsPage();break;
            case "materials": MaterialsPage();break;
            case "markers":MarkersPage();break;
            case "maps": Maps();break;
            case "pose": Pose();break;
            case "log": Logs();break;
            case "settings": Settings();break;
        }
        UpdateChrome();
        UpdateConnectionPage();
    }

    void UpdateChrome()
    {
        bool dashboard=page=="home" && work.HasRun;
        bool viewingMarkers=page=="markers" && work.Active && work.Command=="markers";
        ReturnButton.Visibility=work.HasRun&&!dashboard&&!viewingMarkers?Visibility.Visible:Visibility.Collapsed;
        ReturnButton.Content=running?"返回当前任务":"查看上次结果";
        Stop.Visibility=DrawerStop.Visibility=running?Visibility.Visible:Visibility.Collapsed;
        DrawerStop.Content=Stop.Content;
        DrawerStop.IsEnabled=Stop.IsEnabled;
        RunLabel.Text=dashboard?" ·  "+work.StateText:"";
        RunLabel.Foreground=ColorOf(work.State is RunState.Review or RunState.Failed?Willow.Wine:Willow.Brass);
        Elapsed.Visibility=running||dashboard?Visibility.Visible:Visibility.Collapsed;
        DismissNotice.Visibility=busy?Visibility.Collapsed:Visibility.Visible;
        TaskStrip.Visibility=!viewingMarkers && (!dashboard || running&&!work.Active) && (running||Job.Text.Length!=0)?Visibility.Visible:Visibility.Collapsed;
        LayoutDashboard();
        UpdateCrest();
    }

    void Home()
    {
        PageTitle("工作台","先启动常驻宿主，再启动游戏。");
        homeState=Txt("正在检查启动顺序",20,teal,true);
        homeNote=Txt(StartupInfo.Instructions,14,muted);
        homeHost=Click("启动常驻宿主",async ()=>await InspectStartup(true,true),true);
        grabLauncher=Click("启动游戏",async ()=>{
            if(OfficialLauncher.Locate()!=null)await Run("start_game");
            else await WaitForConnection(false);
        },true);
        var controls=new WrapPanel();
        controls.Children.Add(Space(homeHost,right:10,bottom:5));
        controls.Children.Add(Space(grabLauncher,right:10,bottom:5));
        controls.Children.Add(Space(Click("管理连接",ShowConnection),right:10,bottom:5));
        controls.Children.Add(Space(Command("检查环境",async ()=>await Run("check")),bottom:5));
        Add(Panel(Col(homeState,Space(homeNote,9,0,0,18),controls),Willow.Wash));
        if(File.Exists(ReceiptPath))
        {
            Add(Space(Panel(Pair(Col(Txt("上次任务待核对",16,Willow.Wine,true),
                Space(Txt("请核对最后一次消耗与奖励，未确认前不会自动继续。",13,muted),5)),
                Click("查看运行记录",()=>Navigate("log"))),padding:18),13));
        }
        var automatic=Panel(Col(Pair(Txt("自动游戏",19,teal,true),
            Click("自动玩游戏   ›",()=>Navigate("auto_play"),true)),
            Space(Txt("优先培养指定角色，用剩余精力备料。自动分配小游戏行程、收取奖励与购置地产。",14,muted),10)),padding:18);
        var managed=Panel(Col(Pair(Txt("目标托管",19,teal,true),
            Click("设置养成目标   ›",()=>Navigate("growth"))),
            Space(Txt(string.IsNullOrWhiteSpace(options.LastGoal)?"选定角色、等级与技能，先核对材料缺口和本次预算。":
                "上次保存  ·  "+options.LastGoal,14,muted),10)),padding:18);
        Add(Space(Two(automatic,managed),16));
        var quick=new UniformGrid {Columns=4};
        quick.SizeChanged+=(_,e)=>quick.Columns=e.NewSize.Width<820?2:4;
        foreach(var (key,detail) in new (string,string)[]{
            ("start_game","启动客户端，进入大世界"),
            ("training","选择关卡、难度与奖励份数"),("materials","核对背包，收集可再生材料"),("rewards","检查可领状态与房产派遣"),
            ("coffee","补齐三星、刷任务或峰值营业"),("vine","通关、挑战、领奖与续局"),("combat","仅接管当前一场战斗"),
            ("close_game","退出游戏和启动器，清理残留")})
        {
            var button=Click(Panel(Col(Pair(Txt(pageNames[key],16,teal,true),Glyph("\uE76C",13,Willow.Brass)),
                Space(Txt(detail,13,muted),7)),padding:18),()=>Navigate(key));
            button.HorizontalContentAlignment=HorizontalAlignment.Stretch;
            button.Background=Brushes.Transparent;
            button.BorderThickness=button.Padding=new(0);
            button.Margin=new(5,5,5,5);
            AutomationProperties.SetName(button,pageNames[key]);
            quick.Children.Add(button);
        }
        Add(Space(Pair(Txt("指定任务",18,teal,true),Bare("运行记录  ›",()=>Navigate("log"))),14));
        Add(Space(quick,4,-5,-5));
        recent=Txt(lastMessage,13,muted);
        Add(Space(recent,9));
    }

    void DismissNotice_Click(object sender,RoutedEventArgs e)
    {
        if(busy)return;
        Job.Text=Hint.Text="";
        UpdateChrome();
    }

    void Return_Click(object sender,RoutedEventArgs e)=>Navigate("home");
    void Settings_Click(object sender,RoutedEventArgs e)=>Navigate("settings");
    void Expand_Click(object sender,RoutedEventArgs e)=>WindowState=WindowState==WindowState.Maximized?WindowState.Normal:WindowState.Maximized;
    void Logs_Click(object sender,RoutedEventArgs e)=>Navigate("log");
}
