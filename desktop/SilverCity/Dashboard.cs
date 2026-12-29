using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Shapes;

namespace Aura.SilverCity;

public partial class MainWindow
{
    ContentControl? boardStage,boardSummary,boardEvents;
    RouteMap? routeMap;
    Border? mapSurface;
    TextBlock? routeDescription;
    string mapRun="";
    FrameworkElement? boardScene;
    bool planOpen;
    string compactProgress="",fullDescription="";

    void Plan_Click(object sender,RoutedEventArgs e)
    {
        planOpen=!planOpen;
        LayoutDashboard();
        Scroller.ScrollToTop();
    }

    void LayoutDashboard()
    {
        bool slim=boardScene!=null && (isCompact || Body.ActualWidth<862);
        ShowPlan.Visibility=slim?Visibility.Visible:Visibility.Collapsed;
        if(boardScene==null)return;
        ShowPlan.Content=planOpen?"任务现场":"计划与预算";
        boardScene.Visibility=!slim || !planOpen?Visibility.Visible:Visibility.Collapsed;
        boardSummary!.Visibility=!slim || planOpen?Visibility.Visible:Visibility.Collapsed;
        Description.Text=slim && compactProgress.Length>0 ? compactProgress : fullDescription;
        Description.TextTrimming=TextTrimming.CharacterEllipsis;
        Description.TextWrapping=TextWrapping.NoWrap;
        Description.ToolTip=fullDescription;
        if(mapSurface?.Child is Grid grid)
            grid.Height=slim?Math.Clamp(Scroller.ActualHeight-12,255,435):449;
    }

    void ClearDashboard()
    {
        if(boardStage!=null)boardStage.Content=null;
        boardStage=boardSummary=boardEvents=null;
        boardScene=null;
        planOpen=false;
        Description.TextWrapping=TextWrapping.Wrap;
        Description.ToolTip=null;
    }

    static TextBlock SectionHeading(string name)=>Txt(name,18,teal,true);
    static Border TileIcon(string glyph)=>new() {Width=36,Height=36,Background=ColorOf(Willow.Wash),
        BorderBrush=ColorOf("#C3A866"),BorderThickness=new(1),CornerRadius=new(5),
        Child=new TextBlock {Text=glyph,FontSize=17,FontFamily=new FontFamily("Segoe MDL2 Assets"),
            Foreground=ColorOf(Willow.Brass),HorizontalAlignment=HorizontalAlignment.Center}};

    static FrameworkElement CaptionValue(string title,string value,bool highlight=false) =>
        Space(Pair(Txt(title,13,muted),Txt(value,14,highlight?teal:ink,true)),12);

    static Grid Meter(double fraction,bool gold=false)
    {
        var row=new Grid{Height=6,Background=ColorOf(Willow.Track)};
        var value=Math.Clamp(fraction,0,1);
        row.ColumnDefinitions.Add(new(){Width=new GridLength(value,GridUnitType.Star)});
        row.ColumnDefinitions.Add(new(){Width=new GridLength(1-value,GridUnitType.Star)});
        row.Children.Add(new Border{Background=ColorOf(gold?"#99733A":teal)});
        return row;
    }

    static FrameworkElement Info(string text)=>new Border{Background=ColorOf(Willow.Wash),
        BorderThickness=new(2,0,0,0),BorderBrush=ColorOf(Willow.Gold),Padding=new(13,10,13,10),
        Child=Txt(text,13,ink)};

    void Dashboard()
    {
        if(work.Command=="markers" && work.Active){MarkersPage();return;}
        boardStage=new ContentControl{HorizontalContentAlignment=HorizontalAlignment.Stretch};
        boardSummary=new ContentControl{HorizontalContentAlignment=HorizontalAlignment.Stretch};
        boardEvents=new ContentControl{HorizontalContentAlignment=HorizontalAlignment.Stretch};
        boardScene=Col(boardStage,Space(boardEvents,16));
        Add(Split(boardScene,boardSummary,breakpoint:862));
        RefreshDashboard(false);
    }

    static string StepName(string command)=>command switch
    {
        "start_game"=>"启动游戏","close_game"=>"关闭游戏","auto_play"=>"自动玩游戏",
        "buy_property"=>"购置地产","red_vine"=>"红藤秘弈","stock"=>"资源储备",
        "growth"=>"角色养成","collect_materials" or "materials"=>"采集材料",
        "training" or "farm_dungeon_materials"=>"关卡历练","farm_case_review"=>"重案回顾",
        "coffee"=>"咖啡工坊","vine"=>"红藤秘弈","resume"=>"红藤续局","combat"=>"当前战斗",
        "markers"=>"地图标注",
        "rewards" or "daily_rewards"=>"日常奖励","hunt_materials"=>"狩猎材料","assist"=>"战斗辅助",
        "synthesize_materials"=>"合成材料","convert_materials"=>"转化材料","shop_exchange"=>"购买材料",
        "skill"=>"提升技能","breakthrough"=>"角色突破","upgrade" or "level"=>"提升等级",
        "review"=>"核对养成结果",_=>"执行任务"
    };

    static string PhaseName(string phase)=>phase switch
    {
        "launcher"=>"启动器","window"=>"等待窗口","login"=>"登录","world"=>"大世界","exiting"=>"等待退出",
        "launcher_exit"=>"退出启动器","cleanup"=>"清理残留",
        "assist_config"=>"设置","assist_idle"=>"观察","assist_wait"=>"待战","assist_pause" or "assist_conflict"=>"等待",
        "marker_view"=>"标注","marker_pin"=>"手动传送","marker_pause"=>"等待","marker_blocked"=>"待重试","marker_approach"=>"手动接近",
        "start" or "starting"=>"启动","submitting"=>"执行","checking"=>"检查","walking" or "travel"=>"移动","grabbing" or "credited"=>"采集",
        "checked" or "verified"=>"核对","planning" or "predicting" or "replan"=>"规划","entrance" or "loading"=>"进场",
        "reward" or "claim_confirmed"=>"领奖","paid"=>"已扣费","settled"=>"结算","battle"=>"战斗",
        "retry"=>"续打","opponent"=>"目标","vine_travel" or "vine_landed" or "vine_entered"=>"进场",
        "round"=>"对局","start_round"=>"开局","stopping" or "stopped"=>"停止","result" or "finished"=>"结果",
        "error"=>"异常","supply"=>"补料","upgrade"=>"养成","waiting"=>"等待恢复",_=>"进度"
    };

    void RefreshDashboard(bool position)
    {
        if(boardStage==null || boardSummary==null || boardEvents==null)return;
        if(work.Command=="auto_play")
        {
            if(!position)AutoPlayDashboard();
            return;
        }
        if(position)
        {
            routeMap?.Update(work.Map);
            if(routeDescription!=null&&routeMap!=null)routeDescription.Text=routeMap.Caption;
            return;
        }
        var args=work.Arguments;
        string title=work.Command=="growth"?work.Growth.Text("title"):work.Title;
        if(title.Length==0)title=work.Title;
        string detail=work.Command switch {
            "start_game"=>"从官方启动器进入大世界","close_game"=>"退出客户端和启动器，清理残留进程",
            "growth"=>work.Growth.Text("goal") is {Length:>0} text ? text : "按目标顺序执行 · 每次补料后重新规划",
            "training"=>$"{args.Text("category")}  ·  {args.Text("stage")}  ·  第 {args.Text("difficulty")} 阶",
            "combat"=>"接管当前一场，结束后不领奖",
            "assist"=>"只辅助防御，脱战后等待下一场",
            "materials"=>"按背包新增数量核对，路线随现场情况更新",
            "markers"=>"主城点位与路线指引",
            "rewards"=>"按已确认的领取记录更新",
            _=>args.Text("mode")
        };
        fullDescription=detail;
        PageTitle(title,detail);
        bool gathering=work.Step is "materials" or "collect_materials";
        bool training=work.Step is "training" or "farm_dungeon_materials" or "farm_case_review";
        if(gathering)
        {
            if(mapRun!=work.RunId||mapSurface==null)
            {
                mapRun=work.RunId;
                mapSurface=MapPanel();
            }
            routeMap!.Update(work.Map);
            routeDescription!.Text=routeMap.Caption;
            if(boardStage.Content!=mapSurface)boardStage.Content=mapSurface;
        }
        else if(training)boardStage.Content=TrainingProgress();
        else boardStage.Content=TaskProgress();
        boardEvents.Content=RecentEvents();
        boardSummary.Content=PlanPanel(gathering,training);
        UpdateChrome();
    }

    Border MapPanel()
    {
        var map=routeMap=new RouteMap();
        var grid=new Grid{Height=449,ClipToBounds=true};
        grid.Children.Add(map);
        var stamp=new Border{Background=ColorOf(Willow.Paper),BorderBrush=ColorOf(Willow.Gold),
            BorderThickness=new(1),Padding=new(13,9,13,9),Margin=new(19),
            HorizontalAlignment=HorizontalAlignment.Left,VerticalAlignment=VerticalAlignment.Top,
            Child=Row(Glyph("\uE707"),Space(Txt("主城区  │  采集路线",13,teal,true),left:9))};
        grid.Children.Add(stamp);
        var controls=Col();
        foreach(var (caption,zoom,description) in new[]{("＋",1.25,"放大"),("－",.8,"缩小"),("◎",0.0,"适应路线")})
        {
            var btn=Click(caption,()=>map.Zoom(zoom));
            btn.ToolTip=description;
            btn.Width=btn.Height=36;btn.Padding=new(0);btn.FontSize=17;
            controls.Children.Add(btn);
        }
        controls.VerticalAlignment=VerticalAlignment.Bottom;controls.HorizontalAlignment=HorizontalAlignment.Right;
        grid.Children.Add(Space(controls,right:19,bottom:19));
        routeDescription=Txt("",12,teal,true);
        var legend=new Border{Background=ColorOf(Willow.Paper),BorderBrush=ColorOf(Willow.Gold),
            BorderThickness=new(1),Padding=new(12,8,12,8),Margin=new(20,10,73,18),
            HorizontalAlignment=HorizontalAlignment.Left,VerticalAlignment=VerticalAlignment.Bottom,
            Child=Col(routeDescription,Space(Txt("棕线  已走轨迹    虚线  规划路线    空心点  同类点位",12,muted),4))};
        grid.Children.Add(legend);
        grid.Children.Add(new GoldOverlay{CornerSize=55});
        return new Border{Padding=new(0),Child=grid};
    }

    FrameworkElement RecentEvents()
    {
        var rows=Col(Pair(SectionHeading(work.Active?"实时记录":"本次记录"),Bare("全部记录  ›",()=>Navigate("log"))));
        foreach(var e in work.Recent)
        {
            var when=Txt(e.Time.ToString("HH:mm:ss"),13,muted);
            when.Width=83;when.FontFamily=new FontFamily("Segoe UI");
            var phase=Txt(PhaseName(e.Phase),13,Willow.Brass,true);phase.Width=65;
            var note=Txt(e.Message,13);
            note.TextWrapping=TextWrapping.NoWrap;
            note.TextTrimming=TextTrimming.CharacterEllipsis;note.ToolTip=e.Message;
            var row=new DockPanel();
            row.Children.Add(when);row.Children.Add(phase);row.Children.Add(note);
            rows.Children.Add(Space(row,14));
        }
        if(!work.Active)
        {
            if(work.Command!="auto_play")rows.Children.Add(Space(Info(work.Message),14));
            var again=Bare("返回任务设置  ›",()=>Navigate(Routes[work.Command]));
            var dismiss=Bare("回到工作台",()=>{work.Dismiss();Job.Text=Hint.Text="";Navigate("home");});
            rows.Children.Add(Space(Pair(dismiss,again),8));
        }
        var panel=Panel(rows);panel.MinHeight=185;
        return panel;
    }

    FrameworkElement TrainingProgress()
    {
        var t=work.Training;
        string stage=t.Text("name");
        if(stage=="")stage=work.Arguments.Text("stage");
        int target=t.Number("target")??work.Arguments.Number("target")??0;
        int copies=t.Number("copies")??0;
        string pending=work.HasPendingPayment?$"{work.PendingEnergy} 点待核对":"无";
        var rows=Col(Pair(Txt(stage.Length>0?stage:"历练准备",24,teal,true),Txt(work.StateText,15,Willow.Brass,true)),
            Space(Txt(work.Message,14,muted),8),Space(Divider(),15,0,0,13));
        var summary=new UniformGrid{Columns=3};
        foreach(var (key,value) in new[]{("已领 / 目标",target==0?"待确认":$"{copies} / {target} 份"),
            ("已结算精力",t.Number("energy_spent")?.ToString()??"—"),("已扣待核对",pending)})
            summary.Children.Add(Col(Txt(key,13,muted),Space(Txt(value,17,teal,true),7)));
        rows.Children.Add(summary);
        FrameworkElement TableRow(string n,string qty,string cost,string state,bool active=false)
        {
            var line=new UniformGrid {Columns=4};
            foreach(var label in new[]{n,qty,cost,state})line.Children.Add(Txt(label,13,active?teal:ink,active));
            return new Border{Background=ColorOf(active?Willow.Wash:Willow.Paper),BorderBrush=ColorOf(Willow.Rule),
                BorderThickness=new(0,0,0,1),Child=line,Padding=new(10,10,8,10)};
        }
        rows.Children.Add(Space(TableRow("场次","奖励份数","精力消耗","状态"),22));
        foreach(var r in work.Settlements.TakeLast(3))
            rows.Children.Add(TableRow($"第 {r.Number} 场",$"× {r.Multiplier}",r.Energy.ToString(),"已核对"));
        if((work.Active || work.HasPendingPayment) && work.Phase!="settled" && t.Number("multiplier") is int m)
            rows.Children.Add(TableRow($"第 {(t.Number("rounds")??0)+1} 场",$"× {m}",
                work.HasPendingPayment?$"已扣 {work.PendingEnergy}":$"预计 {m*(t.Number("price")??30)}",
                work.HasPendingPayment?"待核对":PhaseName(work.Phase),true));
        rows.Children.Add(Space(Txt("核对领取结果后计入已结算，结果未知时不会自动重领。",13,muted),21));
        var box=Panel(rows,padding:26);box.MinHeight=449;return box;
    }

    FrameworkElement TaskProgress()
    {
        var detail=Col(SectionHeading(StepName(work.Step)),Space(Txt(work.Message,15,ink,true),14));
        if(work.Command=="growth")
        {
            detail.Children.Add(Space(Divider(),15));
            if(work.Change.Length>0)detail.Children.Add(Space(Info("本次操作 · "+work.Change),15));
            if(work.Growth.Text("last_change") is {Length:>0} change)
                detail.Children.Add(Space(Txt("上次已核对 · "+change,14,teal,true),15));
            detail.Children.Add(CaptionValue("已确认养成步骤",work.Growth.Number("completed")?.ToString()??"等待核对"));
            detail.Children.Add(CaptionValue("本次已完成补料",work.Growth.Number("supplies")?.ToString()??"等待核对"));
            if(work.Growth.Text("missing") is {Length:>0} gap)
                detail.Children.Add(Space(Info(gap),20));
        }
        else if(work.Command=="rewards" && work.Groups.ValueKind==JsonValueKind.Object)
        {
            foreach(var item in work.Groups.EnumerateObject())
                detail.Children.Add(Space(Info(item.Value.Text("summary")),13));
        }
        else if(work.Command is "coffee" or "vine" or "resume")
        {
            detail.Children.Add(Space(Divider(),15));
            detail.Children.Add(CaptionValue("完成局数",work.GameRounds?.ToString()??"待结算"));
            detail.Children.Add(CaptionValue("确认领奖",work.GameClaims?.ToString()??"待结算"));
            detail.Children.Add(CaptionValue("已用空闲行程",work.StaminaSpent?.ToString()??"待结算"));
        }
        if(work.NeedsReview)detail.Children.Add(Space(Info("请先核对游戏内的库存与结算记录，再决定下一步。"),18));
        var box=Panel(detail,padding:26);box.MinHeight=370;return box;
    }

    FrameworkElement PlanPanel(bool gather,bool training)
    {
        string source=StepName(work.Step),metric=PhaseName(work.Phase),detail="",name=work.Title;
        bool arcade=work.Command is "coffee" or "vine" or "resume";
        int amount=0,total=0;
        if(gather && work.Materials.ValueKind==JsonValueKind.Object)
        {
            var rows=work.Materials;
            var key=work.Material;
            if(rows.Field(key).ValueKind!=JsonValueKind.Object)key=rows.EnumerateObject().First().Name;
            name=MaterialKinds.FirstOrDefault(m=>m.Key==key).Title??key;
            var item=rows.Field(key);
            amount=item.Number("gained")??0;
            total=item.Number("target")??0;
            metric=total>0?$"{amount} / {total}":$"+{amount}";
            detail=total>0?$"还差 {item.Number("shortage")} 个":$"清采 · 剩余 {item.Number("remaining")} 处";
        }
        if(training)
        {
            name=work.Training.Text("name");
            if(name=="")name=work.Arguments.Text("stage");
            if(name=="")name="正在核对关卡";
            total=work.Training.Number("target")??work.Arguments.Number("target")??0;
            amount=work.Training.Number("copies")??0;
            if(total>0){metric=$"{amount} / {total}";detail="已领奖励";}
        }
        if(gather && work.Materials.ValueKind!=JsonValueKind.Object)
        {
            name="正在核对背包";metric="等待库存";
        }
        if(work.Command=="growth"&&!gather&&!training)
        {
            name=work.Growth.Text("title") is {Length:>0} goal?goal:"正在加载角色";
            metric=work.Growth.Number("completed") is int n?$"已核对 {n} 步":"等待核对";
            detail=work.Growth.Number("supplies") is int m?$"补料 {m} 次":"";
        }
        if(arcade)
        {
            name=work.Command=="resume"?"继续存档":work.Arguments.Text("mode");
            bool paid=name is "自动刷任务" or "领奖模式" || work.Arguments.Text("settlement")=="领取";
            int? goal=work.Arguments.Number("times");
            if(paid)
            {
                total=goal??1;amount=work.GameClaims??0;
                detail=total>0?"确认领奖":"不限次数";
                metric=total>0?$"{amount} / {total}":$"已领 {amount} 次";
            }
            else
            {
                metric="跳过奖励";detail=work.GameRounds is int countDone?$"已完成 {countDone} 局":"";
            }
        }
        if(work.Command=="markers" && work.Markers.Field("visited") is {ValueKind:JsonValueKind.Array} visited)
        {
            amount=visited.GetArrayLength();
            total=work.Markers.Number("total")??0;
            metric=$"{amount} / {total}";detail="已确认访问";
        }
        if(work.Command=="combat"){name="接管本场";metric="不领奖";detail="限时 5 分钟";}
        if(work.Command=="assist")
        {
            var sent=work.Assist.Field("sent");
            name=work.Assist.Number("revision")==null?"等待确认":
                AssistSelection(work.Assist.Flag("auto_dodge"),work.Assist.Flag("auto_parry"));
            metric=$"闪避 {sent.Number("dodge")??0} 次";
            detail=$"弹反 {sent.Number("parry")??0} 次";
        }
        var rewardSteps=new List<(string Group,string Key)>();
        if(work.Command=="rewards")
        {
            foreach(var group in RewardKeys("group_order",work.Arguments.Text("group_order")))
            {
                if(!work.Arguments.Flag(group))continue;
                var field=StepOrderKey(group);
                foreach(var key in RewardKeys(field,work.Arguments.Text(field)))
                    if(work.Arguments.Flag(key))rewardSteps.Add((group,key));
            }
            name=rewardSteps.Any(s=>s.Key=="buy_property")?"奖励与地产购买":"检查与领取";
            metric=$"{rewardSteps.Select(s=>s.Group).Distinct().Count()} 类 · {rewardSteps.Count} 项";
        }
        compactProgress=$"{name}  ·  {metric}"+(detail.Length>0?"  ·  "+detail:"");
        var count=Txt(metric,metric.Length>12?17:25,teal,true);
        count.FontFamily=new FontFamily("Segoe UI, Microsoft YaHei UI");
        var cap=Col(Pair(Txt(source,14,Willow.Brass,true),Txt(work.StateText,13,muted)),
            Space(Txt(name,22,teal,true),13),Space(Pair(count,Txt(detail,13,muted)),12));
        if(total>0)cap.Children.Add(Space(Meter((double)amount/total),14));
        var top=new Border{Background=ColorOf(Willow.Wash),Child=cap,Padding=new(23,18,23,18),MinHeight=164};
        var plan=Col(Pair(SectionHeading("执行计划"),Bare("查看设置  ›",()=>Navigate(Routes[work.Command]))));
        void Step(string caption,string value,bool active=false)
        {
            var dot=Txt(active?"◆":"◇",15,active?teal:Willow.Brass);
            var label=Space(Txt(caption,13,active?teal:ink,active),left:8);
            var left=new DockPanel();left.Children.Add(dot);left.Children.Add(label);
            var right=Txt(value,13,active?teal:muted,active);right.MaxWidth=130;
            plan.Children.Add(Space(Pair(left,right),12));
        }
        if(work.Command=="growth")Step("角色与库存","实时核对");
        if(gather && work.Materials.ValueKind==JsonValueKind.Object)
        {
            foreach(var (key,title) in MaterialKinds)
            {
                var item=work.Materials.Field(key);
                if(item.ValueKind!=JsonValueKind.Object)continue;
                int goal=item.Number("target")??0;
                Step(title,goal==0?$"+{item.Number("gained")}  · 清采":$"{item.Number("gained")} / {goal}",title==name);
            }
        }
        else if(rewardSteps.Count>0)
        {
            foreach(var (group,key) in rewardSteps)Step(RewardTitles[key],RewardTitles[group]);
        }
        else Step(source,work.Active?PhaseName(work.Phase):work.StateText,true);
        if(work.Command=="growth")
        {
            Step("升级与复查",work.Active?"按需重算":work.StateText);
            if(work.Growth.Text("next") is {Length:>0} next)plan.Children.Add(Space(Txt(next,13,muted),13));
        }
        plan.Children.Add(Space(Divider(),12,0,0,9));
        if(work.Command=="growth" || training)
        {
            plan.Children.Add(Pair(SectionHeading("本次预算"),Txt("已用 / 上限",12,muted)));
            int spent=work.Budget.Number("energy_spent")??work.Training.Number("energy_spent")??0;
            long limit=work.Arguments.Number("max_energy")??
                ((long)total*(worker.Training?.RuleFor(work.Arguments.Text("category")).Price??30));
            plan.Children.Add(CaptionValue("精力",$"{spent} / {limit}",true));
            if(limit>0)plan.Children.Add(Space(Meter((double)spent/limit,true),10));
            if(work.HasPendingPayment)plan.Children.Add(Space(Txt($"另有 {work.PendingEnergy} 精力已扣，待核对",13,Willow.Wine),7));
            if(work.Command=="growth")
            {
                plan.Children.Add(Space(Txt($"至少保留 {work.Arguments.Number("reserve_energy")??0} 精力",13,muted),9));
                foreach(var (label,k,actual) in new[]{("古董币","max_coins","coins_spent"),("空闲行程","max_stamina","stamina_spent"),
                    ("狩猎组数","max_hunts","hunts_completed"),("重案次数","max_reviews","reviews_completed")})
                {
                    int max=work.Arguments.Number(k)??0;
                    Step(label,max==0?"禁用":$"{work.Budget.Number(actual)??0} / {max}");
                }
            }
        }
        else if(arcade)
        {
            plan.Children.Add(SectionHeading("空闲行程"));
            plan.Children.Add(CaptionValue("已确认消耗",work.StaminaSpent?.ToString()??"等待结算",true));
            if(work.Arguments.Number("copies") is int copies && work.Arguments.Number("times") is int times)
            {
                plan.Children.Add(CaptionValue("每次领奖",$"{5*copies} 点"));
                plan.Children.Add(CaptionValue("本次上限",times==0?"不限次数":$"{(long)times*copies*5} 点"));
            }
            else if(work.Arguments.Text("settlement")=="领取")plan.Children.Add(CaptionValue("本次上限","100 点"));
            else if(name=="自动刷任务")plan.Children.Add(CaptionValue("单次费用","按关卡实际费用"));
            else plan.Children.Add(CaptionValue("本次消耗","不消耗"));
        }
        else if(gather)plan.Children.Add(Txt("以背包实际新增数量为准。空心点为同类材料的静态位置，可采状态以游戏本次检查为准。",13,muted));
        else if(work.Command=="assist")plan.Children.Add(Txt("次数按已确认发送并释放的按键统计。实际防御效果以游戏为准。",13,muted));
        else plan.Children.Add(Txt("处理结束后查看本次记录。中断时请核对最后的游戏状态。",13,muted));
        var content=Col(top,Space(Divider(),-9,19,0,8),Space(plan,0,23,23,18));
        var grid=new Grid{Background=ColorOf(Willow.Paper),MinHeight=work.Command=="growth"?650:0};
        grid.Children.Add(content);
        grid.Children.Add(new GoldOverlay());
        return grid;
    }
}
