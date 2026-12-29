using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

namespace Aura.SilverCity;

public partial class MainWindow
{
    // Exercise the real forms/renderer with offline events. This path is never
    // entered in an interactive window. No startup/host calls in verification.
    async Task VerifyWorkbench(Func<string,Task> save)
    {
        if(verify==null)throw new InvalidOperationException();
        static void Check(bool ok,string why)
        {
            if(!ok)throw new InvalidOperationException("工作台回放失败，"+why);
        }
        var host=new HostStatus("已启动","由本助手启动 · 离线回放",new(45,2),true,Compatible:true);
        var waiting=StartupInfo.Evaluate(host,[]);
        var correct=StartupInfo.Evaluate(host,[new(69,3)]);
        var wrong=StartupInfo.Evaluate(host,[new(69,1)]);
        var absent=StartupInfo.Evaluate(new HostStatus("未启动","请先启动宿主。",CanStart:true),[]);
        ApplyStartup(absent);Navigate("home");
        Check(homeHost!.IsVisible && !grabLauncher!.IsVisible,"缺少宿主时仍可打开启动器");
        await save("host-manual");
        ApplyStartup(StartupInfo.Evaluate(absent.Host,[new(69,1)]));
        Check(!homeHost!.IsVisible && !grabLauncher!.IsVisible && homeNote!.Text.Contains("退出游戏"),
            "游戏已先启动时不能补启动宿主");
        await save("host-client-first");
        ApplyStartup(wrong);
        Navigate("home");ShowConnection();
        Check(launchButton?.Visibility!=Visibility.Visible && hostGuide!.Text.Contains("退出游戏"),"顺序错误仍允许启动");
        await save("host-order");
        HideConnection();
        ApplyStartup(waiting);
        Check(grabLauncher!.Visibility==Visibility.Visible,"宿主就绪后没有启动入口");
        await save("host-waiting");
        foreach(var command in new[]{"start_game","close_game"})
        {
            Navigate(command);
            Check(actions.Count==1 && actions[0].Content.ToString()==pageNames[command],"缺少启停任务入口");
            SetBusy(true,true);
            Check(!actions[0].IsEnabled && Stop.IsEnabled,"启停任务运行期间仍能重复提交");
            SetBusy(false,false);
        }
        Navigate("home");
        var external=host with {Owned=false,Caption="已复用",Detail="外部启动，退出助手时保留"};
        ApplyStartup(StartupInfo.Evaluate(external,[]));ShowConnection();
        Check(hostLine!.Text.Contains("外部启动") && startup.CanLaunch,"外部实例状态");
        await save("host-external");
        HideConnection();
        ApplyStartup(correct);
        DisplayStatus(new("69","验证","",true,"侦探 · 已连接（离线回放）"),false);
        await VerifyAssist(save);
        await VerifyMarkers(save);
        Job.Text="";
        var parameters=new Dictionary<string,object>{
            ["max_energy"]=120,["reserve_energy"]=30,["max_hunts"]=12,["max_reviews"]=0,
            ["max_coins"]=0,["max_stamina"]=0,["skills"]="1001=auto",["goals"]="1001=50"};
        work.Begin("growth","角色养成",parameters,"开始核对角色与库存");
        SetBusy(true,true);
        Navigate("home");
        Elapsed.Text="00:08:24";
        var layer=RoadLayer.World;
        Check(layer is {Roads.Length:>0,Anchors.Count:>0},"缺少主城路网");
        var anchor=layer!.Anchors.First(p=>p.Value.Item==41030001);
        var line=layer.Roads.Where(r=>r.Length>6).OrderBy(r=>(r[^1]-anchor.Value.At).Length).First();
        var current=line[line.Length/2];
        var map=new{map_id="SP_OW_Main",revision=layer.Revision,epoch=1,player=new[]{current.X,current.Y},point=anchor.Key,
            path=new[]{line.Skip(line.Length/2).Select(p=>new[]{p.X,p.Y}).ToArray()}};
        var inventory=new{mistletoe=new{target=12,initial=10,gained=8,current=18,shortage=4,complete=false}};
        var e=JsonSerializer.SerializeToElement(new{type="progress",run_id=work.RunId,seq=1,phase="credited",
            step="collect_materials",map,materials=inventory,material_key="mistletoe",
            growth=new{title="侦探养成计划",goal="Lv.42 → Lv.50    ·    技能均衡提升    ·    自动补料",next="补料完成后重新核对角色和库存。"},
            budget=new{energy_spent=60},message="金枝槲寄生已入包，累计新增 8 个"});
        OnProgress("growth",e);
        OnProgress("growth",JsonSerializer.SerializeToElement(new{type="progress",run_id=work.RunId,seq=2,
            phase="walking",step="collect_materials",message="已选择下一处材料，正在前往采集点"}));
        Navigate("coffee");
        Check(ReturnButton.IsVisible&&Stop.IsEnabled,"切页后不能停止任务");
        Navigate("home");
        Check(work.Materials.Field("mistletoe").Number("shortage")==4 && work.Budget.Number("energy_spent")==60,"切页丢失材料计数");
        await save("workbench-collection");
        ShowConnection();await save("workbench-host");HideConnection();
        double width=Width,height=Height;
        foreach(bool big in new[]{false,true})
        {
            options.LargeText=big;
            ApplyTheme();
            foreach(var (w,h) in new[]{(1070,766),(854,550)})
            {
                Width=w;Height=h;
                await save($"workbench-{w}-{(big?"large":"normal")}");
                Check(Stop.IsVisible && Stop.IsEnabled && Stop.ActualWidth>0 && Scroller.ActualWidth>600,"小窗停止入口");
                if(w==854)
                {
                    Check(ShowPlan.IsVisible && Description.Text.Contains("8 / 12") && boardScene!.IsVisible,"小窗缺少进度");
                    Plan_Click(ShowPlan,new RoutedEventArgs());
                    await save("compact-plan-"+(big?"large":"normal"));
                    Check(boardSummary!.IsVisible&&!boardScene!.IsVisible&&Stop.IsVisible,"小窗预算面板不可用");
                    Plan_Click(ShowPlan,new RoutedEventArgs());
                    Navigate("coffee");
                    Check(Stop.IsVisible && ReturnButton.IsVisible,"小窗切页丢失停止或返回按钮");
                    if(big)await save("compact-return");
                    Navigate("home");
                }
            }
            Width=width;Height=height;
        }
        OnProgress("growth",JsonSerializer.SerializeToElement(new{type="progress",run_id=work.RunId,seq=3,
            phase="credited",step="collect_materials",message="正在复查材料数量",materials=inventory}));
        ApplyStartup(StartupInfo.Evaluate(new HostStatus("连接中断","常驻宿主已退出。",CanStart:true),[new(69,3)]));
        work.EndUnexpected("连接中断，已保留最后一次确认的进度。请核对游戏。",true);
        SetBusy(false,false);Navigate("home");ShowConnection();
        Check(work.NeedsReview&&!Stop.IsEnabled && work.Materials.Field("mistletoe").Number("gained")==8,"断线核对");
        await save("workbench-interrupted");
        HideConnection();
        ApplyStartup(correct);
        Check(!work.Active,"重连后自动重跑");
        work.Begin("training","关卡历练",new{category="日常筹备",stage="实战锻炼",target=4,difficulty=3},"开始实战锻炼");
        SetBusy(true,true);Navigate("home");Elapsed.Text="00:12:40";
        JsonElement Batch(int seq,string phase,int n,string message)=>JsonSerializer.SerializeToElement(new{
            type="progress",run_id=work.RunId,seq,phase,training=new{multiplier=2,target=4,rounds=n,copies=n*2,
                price=30,energy_spent=n*60},message});
        OnProgress("training",Batch(1,"settled",1,"已核对第 1 场，已领取 2 份奖励。"));
        OnProgress("training",Batch(2,"battle",1,"第 2 场战斗中，计划领取 2 份奖励。"));
        await save("workbench-battle");
        OnProgress("training",Batch(3,"paid",1,"已扣 60 精力，核对结算中。"));
        Check(work.PendingEnergy==60 && work.Training.Number("energy_spent")==60,"待核对费用");
        await save("workbench-paid");
        var settled=Batch(4,"settled",2,"已确认 4 份奖励，累计消耗 120 精力。");
        OnProgress("training",settled);OnProgress("training",settled);
        Check(work.PendingEnergy==0 && work.Settlements.Count==2 && work.Training.Number("energy_spent")==120,"重复计费");
        work.Accept(JsonSerializer.SerializeToElement(new{type="result",reason="completed",message="已完成 2 场。"}));
        SetBusy(false,false);
        work.Dismiss();
        DismissNotice_Click(DismissNotice,new RoutedEventArgs());
        Navigate("training");
        rewardTarget!.Text="3";
        await save("workbench-settings");
        Navigate("growth");
        ShowGrowth(JsonSerializer.SerializeToElement(new{type="result",mode="inspect",inspection="offline",
            roles=new[]{new{id=1001,name="侦探",level=42,skill_levels=new[]{3,4,4,3,1}},
                        new{id=1501,name="示例角色",level=20,skill_levels=new[]{1,2,2,1,0}}},
            saved=new[]{new[]{1001,50}},saved_skills=new Dictionary<string,string>{{"1001","auto"}},
            message="已读取角色与库存。"}));
        if(worker.Supports("growth"))
        {
            Check(GrowthArguments("plan")["goals"].ToString()=="1001=50","读取已保存目标");
            Check(!executeButton!.IsEnabled,"没有计划可以直接执行");
            ShowGrowth(JsonSerializer.SerializeToElement(new{type="result",mode="plan",approval="fixture",
                goals=new[]{new{name="侦探",level=42,target=50,reachable=43,reason_text="需要突破材料",skills="均衡提升手法"}},
                growth=new{missing="金枝槲寄生 × 4",next="先核对库存，再决定下一步。"},costs="已启用本次上限。",
                message="已生成计划。"}));
            Check(executeButton!.IsEnabled,"计算完成后未开放执行");
            await save("workbench-growth");
            Navigate("settings");await save("preferences");Navigate("growth");
            Check(executeButton!.IsEnabled && GrowthArguments("execute")["approval"].ToString()=="fixture","切页丢失已确认的计划");
            ChangedGoal();
            Check(!executeButton.IsEnabled,"参数变化后确认仍有效");
            options.Gilded=false;ApplyTheme();Navigate("training");
            await save("willow-plain");
            Check(!TitleArt.IsVisible && !WindowTrim.IsVisible,"关闭装饰后仍有金边");
        }
    }

    async Task VerifyMarkers(Func<string,Task> save)
    {
        if(!worker.Supports("markers"))throw new InvalidOperationException("后台未提供地图标注。");
        var original=(options.MarkerCategories,options.MarkerDistrict,options.MarkerZone,options.MarkerCamera,markerFollow,markerPriority);
        options.MarkerCategories=["迷失包裹","思维图钉"];
        options.MarkerDistrict="莫戈街";
        options.MarkerZone="临河区";
        options.MarkerCamera=true;
        markerFollow=true;
        markerPriority="pickups/100/403001";
        Navigate("markers");
        if(markerEntries==null || !markerEntries[markerPriority].Dot.Trackable ||
            markerEntries.Values.Any(p=>p.Dot.Group=="思维图钉" && p.Dot.Trackable))
            throw new InvalidOperationException("地图标注图层错误。");
        if(!Equals(MarkerArgs()["zone"],"临河区"))throw new InvalidOperationException("地图分区未保存。");
        await save("markers-zone");
        work.Begin("markers","地图标注",MarkerArgs(),"正在定位");
        SetBusy(true,true);
        OnProgress("markers",JsonSerializer.SerializeToElement(new{type="progress",task="markers",run_id=work.RunId,
            seq=1,revision=0,phase="marker_pin",target=markerPriority,player=new[]{116192,115371,32435},yaw=37,
            pin=new{name="莫戈街 · 临河区 · 思维图钉 11112401",marker_cm=new[]{135508,33993,32149}},
            total=16,visited=Array.Empty<string>(),hidden=Array.Empty<string>(),message="请手动传送至临河区的思维图钉。"}));
        await save("markers-transfer");
        Navigate("home");
        Navigate("markers");
        if(!work.Active || work.Markers.Text("target")!=markerPriority || work.Markers.Number("total")!=16 ||
            !markerFollow || options.MarkerDistrict!="莫戈街" || options.MarkerZone!="临河区" || !Stop.IsEnabled)
            throw new InvalidOperationException("地图标注切页后丢失跟随状态。");
        OnProgress("markers",JsonSerializer.SerializeToElement(new{type="progress",task="markers",run_id=work.RunId,
            seq=2,revision=0,phase="walking",target=markerPriority,player=new[]{135269,33873,32132},yaw=37,
            moving=true,camera_yaw=48,total=16,visited=Array.Empty<string>(),hidden=Array.Empty<string>(),message="沿线前往目标。"}));
        await save("markers-camera");
        OnProgress("markers",JsonSerializer.SerializeToElement(new{type="progress",task="markers",run_id=work.RunId,
            seq=3,revision=0,phase="checked",target=markerPriority,player=new[]{154001,27134,33516},yaw=10,
            total=16,visited=Array.Empty<string>(),hidden=Array.Empty<string>(),message="已到附近，尚未确认目标消失。"}));
        if(work.Markers.Field("visited").GetArrayLength()!=0 || work.Markers.Text("target")!=markerPriority)
            throw new InvalidOperationException("未确认消失的点位被标成已访问。");
        await save("markers-check");
        work.Accept(JsonSerializer.SerializeToElement(new{type="stopped",message="已停止实时标注。"}));
        SetBusy(false,false);
        work.Dismiss();
        (options.MarkerCategories,options.MarkerDistrict,options.MarkerZone,options.MarkerCamera,markerFollow,markerPriority)=original;
        DismissNotice_Click(DismissNotice,new RoutedEventArgs());
    }

    async Task VerifyAssist(Func<string,Task> save)
    {
        static IEnumerable<CheckBox> Switches(DependencyObject root)
        {
            if(root is CheckBox box)yield return box;
            for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);i++)
                foreach(var item in Switches(VisualTreeHelper.GetChild(root,i)))yield return item;
        }
        static void ToggleOnce(CheckBox box)
        {
            box.IsChecked=box.IsChecked!=true;
            box.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        }
        if(!worker.Supports("assist"))throw new InvalidOperationException("后台未启用实时辅助。");
        var previous=inputs.ToArray();
        options.AssistDodge=options.AssistParry=false;
        Navigate("assist");
        UpdateLayout();
        var switches=Switches(Body).ToDictionary(AutomationProperties.GetName);
        var dodge=switches["自动闪避"];
        var parry=switches["自动弹反"];
        if(switches.Count!=2 || dodge.IsChecked!=false || parry.IsChecked!=false)
            throw new InvalidOperationException("实时辅助开关不符。");
        foreach(var (box,d,p) in new[]{(dodge,true,false),(parry,true,true),(dodge,false,true),(parry,false,false)})
        {
            ToggleOnce(box);
            var args=JsonSerializer.SerializeToElement(AssistArgs());
            if(args.EnumerateObject().Count()!=2 || args.Flag("auto_dodge")!=d || args.Flag("auto_parry")!=p
               || !previous.SequenceEqual(inputs))throw new InvalidOperationException("实时辅助设置串联。");
        }
        ToggleOnce(parry);
        work.Begin("assist","实时防御",AssistArgs(),"正在连接");
        SetBusy(true,true);
        OnProgress("assist",JsonSerializer.SerializeToElement(new{type="progress",run_id=work.RunId,seq=1,task="assist",
            phase="battle",revision=0,auto_dodge=false,auto_parry=true,sent=new{dodge=0,parry=3},message="战斗中，手动出招优先。"}));
        Navigate("home");
        Navigate("assist");
        UpdateLayout();
        switches=Switches(Body).ToDictionary(AutomationProperties.GetName);
        if(switches["自动闪避"].IsChecked!=false || switches["自动弹反"].IsChecked!=true
            || switches.Values.Any(b=>!b.IsEnabled) || work.Assist.Field("sent").Number("parry")!=3)
            throw new InvalidOperationException("恢复实时辅助页面失败。");
        await save("assist-running");
        var width=Width;
        Width=MinWidth;
        await save("assist-compact");
        Width=width;
        work.Accept(JsonSerializer.SerializeToElement(new{type="stopped",message="实时辅助已停止。"}));
        SetBusy(false,false);
        work.Dismiss();
        ToggleOnce(switches["自动弹反"]);
        DismissNotice_Click(DismissNotice,new RoutedEventArgs());
    }
}
