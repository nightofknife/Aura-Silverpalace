using System.Globalization;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace Aura.SilverCity;

public partial class MainWindow
{
    sealed class Goal(int id,string name,int current,string skills)
    {
        public readonly int Id=id;
        public readonly string Name=name, Skills=skills;
        public readonly int Current=current;
        public string Level=current.ToString(), TargetSkills="";
        public bool Enabled;
    }

    readonly List<Goal> goals=[];
    readonly Dictionary<string,string> limits=new()
    {
        ["max_energy"]="0",["reserve_energy"]="0",["max_reviews"]="0",
        ["max_hunts"]="12",["max_coins"]="0",["max_stamina"]="0"
    };
    bool supply,claimFirst,growthPending;
    string coinSource="auto",inspection="",approval="",growthNotice="";
    JsonElement growthPlan;
    Button? planButton,saveButton,executeButton,previewButton,reconcileButton;
    TextBlock? growthText;
    StackPanel? growthSummary;
    StackPanel? growthEditor;

    void InvalidateGrowth()
    {
        if(inspection.Length==0 && goals.Count==0 && !growthPending)return;
        inspection=approval="";
        growthPending=false;
        goals.Clear();
        growthPlan=default;
        ResetLimits();
        growthNotice="";
        if(page=="growth"&&verify==null && !running)Navigate("growth");
    }

    void ResetLimits()
    {
        supply=claimFirst=false;
        coinSource="auto";
        foreach(string key in limits.Keys)limits[key]=key=="max_hunts"?"12":"0";
    }

    void ChangedGoal()
    {
        approval="";
        growthPlan=default;
        growthNotice="参数已更改，请重新计算计划。";
        UpdateGrowthControls();
        FillGrowthSummary();
    }

    void UpdateGrowthControls()
    {
        if(page!="growth"||growthEditor==null)return;
        bool editable=!busy && inspection.Length>0;
        growthEditor.IsEnabled=editable;
        if(growthPending && inspection.Length==0 && growthNotice.Length==0)
            growthNotice="请重新读取角色，检查上一次任务的结果。";
        bool allowed=editable && goals.Any(g=>g.Enabled);
        planButton!.IsEnabled=allowed;
        saveButton!.IsEnabled=allowed&&!growthPending;
        previewButton!.IsEnabled=executeButton!.IsEnabled=allowed&&!growthPending && approval.Length>0;
        reconcileButton!.IsEnabled=editable&&growthPending;
        reconcileButton.Visibility=growthPending?Visibility.Visible:Visibility.Collapsed;
        growthText!.Text=growthNotice;
        growthText.Foreground=ColorOf(growthPending?Willow.Wine:muted);
    }

    void GrowthError(string message)
    {
        growthNotice=message;
        approval="";
        UpdateGrowthControls();
    }

    static string SkillText(JsonElement value)=>value.ValueKind==JsonValueKind.Array
        ?string.Join("/",value.EnumerateArray().Select(i=>i.ToString())):value.ToString();

    void ShowGrowth(JsonElement data)
    {
        if(data.Text("type")=="progress")return;
        string mode=data.Text("mode");
        growthNotice=data.Text("message");
        if(data.Text("type")!="result")
        {
            approval="";
            if(data.Flag("needs_review"))growthPending=true;
            UpdateGrowthControls();
            return;
        }
        if(mode is "save" or "execute")
        {
            var chosen=goals.Where(g=>g.Enabled).ToArray();
            if(chosen.Length>0 && verify==null)
            {
                options.LastGoal=string.Join("  ·  ",chosen.Take(3).Select(g=>$"{g.Name} Lv.{g.Level}"))+
                    (chosen.Length>3?$" 等 {chosen.Length} 名角色":"");
                SaveOptions();
            }
        }
        if(mode=="inspect")
        {
            bool same=data.Flag("same_account") && goals.Count>0;
            var old=goals.ToDictionary(g=>g.Id);
            var previous=goals.Select(g=>g.Id).ToList();
            inspection=data.Text("inspection");
            approval="";growthPlan=default;
            growthPending=data.Flag("pending");
            if(!same)ResetLimits();
            goals.Clear();
            var saved=data.Field("saved");
            var targets=new Dictionary<int,int>();
            if(saved.ValueKind==JsonValueKind.Array)
                foreach(var goal in saved.EnumerateArray())targets[goal[0].GetInt32()]=goal[1].GetInt32();
            var priority=same?previous:targets.Keys.ToList();
            foreach(var row in data.Field("roles").EnumerateArray())
            {
                if(row.Number("id") is not int id || row.Number("level") is not int level)continue;
                var role=new Goal(id,row.Text("name"),level,SkillText(row.Field("skill_levels")));
                if(same && old.TryGetValue(id,out var existing))
                {
                    role.Level=existing.Level;
                    role.TargetSkills=existing.TargetSkills;
                    role.Enabled=existing.Enabled;
                }
                else if(targets.TryGetValue(id,out int target))
                {
                    role.Enabled=true;role.Level=target.ToString();
                    role.TargetSkills=SkillText(data.Field("saved_skills").Field(id.ToString()));
                }
                goals.Add(role);
            }
            goals.Sort((a,b)=>{
                int Rank(Goal x)=>priority.IndexOf(x.Id) is int i && i>=0 ? i : int.MaxValue;
                int order=Rank(a).CompareTo(Rank(b));
                return order!=0?order:a.Id.CompareTo(b.Id);
            });
        }
        else if(mode=="reconcile" || mode=="execute")
        {
            ResetLimits();
            growthPending=data.Flag("pending");
            inspection=approval="";
            growthPlan=default;
            goals.Clear();
        }
        else
        {
            growthPlan=data;
            approval=data.Text("approval");
        }
        if(page=="growth")Navigate("growth");
    }

    static int Whole(string value,string label,int min=0,int max=int.MaxValue)
    {
        if(int.TryParse(value.Trim(),NumberStyles.None,CultureInfo.InvariantCulture,out int n)&&n>=min&&n<=max)return n;
        throw new ArgumentException(max==int.MaxValue?$"{label}应为不小于 {min} 的整数。":$"{label}须为 {min} 到 {max} 之间的整数。");
    }

    Dictionary<string,object> GrowthArguments(string mode)
    {
        var a=new Dictionary<string,object>{{"mode",mode}};
        if(mode=="inspect")return a;
        if(inspection.Length==0)throw new ArgumentException("请先读取角色与库存。");
        a["inspection"]=inspection;
        if(mode=="reconcile")return a;
        var chosen=goals.Where(g=>g.Enabled).ToList();
        if(chosen.Count==0)throw new ArgumentException("请勾选至少一名角色。");
        a["goals"]=string.Join(" ",chosen.Select(g=>$"{g.Id}={Whole(g.Level,g.Name+"目标等级",1)}"));
        a["skills"]=string.Join(" ",chosen.Where(g=>g.TargetSkills.Trim()!="").Select(g=>{
            string text=g.TargetSkills.Trim();
            if(!System.Text.RegularExpressions.Regex.IsMatch(text,@"^(auto|[1-9]|10|(?:(?:[1-9]|10)/){4}[01])$"))
                throw new ArgumentException(g.Name+"的技能目标无效。");
            return $"{g.Id}={text}";
        }));
        foreach(var (key,text) in limits)
        {
            bool off=!supply && key is "max_energy" or "reserve_energy" or "max_reviews" or "max_hunts";
            a[key]=off?0:Whole(text,LimitName(key),0,key=="max_reviews"?3:key=="max_hunts"?145:int.MaxValue);
        }
        a["auto_supply"]=supply;
        a["claim_rewards"]=supply&&claimFirst;
        a["coin_source"]=coinSource;
        if(mode is "execute" or "preview")
        {
            if(approval.Length==0)throw new ArgumentException("请先计算计划。");
            a["approval"]=approval;
        }
        return a;
    }

    static string LimitName(string key)=>key switch {
        "max_energy"=>"精力上限","reserve_energy"=>"保留精力","max_reviews"=>"重案周次数",
        "max_hunts"=>"狩猎组数","max_coins"=>"古董币上限",_=>"补币行程"
    };

    async Task GrowthAction(string mode)
    {
        if(busy||closing||inspecting||ExplainInvalidOrder())return;
        try
        {
            var args=GrowthArguments(mode);
            StartupInfo? authorized=null;
            bool confirm=mode is "execute" or "reconcile";
            if(confirm)
            {
                string prompt=mode=="reconcile"?
                    "请先在游戏内核对角色、背包、精力和所有结算。本操作将解除本账号的养成暂停标记，即使无法自动匹配结果也会清除。不会清除商店和加工的独立记录。\n\n确认已核对？":
                    string.Join("\n",goals.Where(g=>g.Enabled).Select(g=>$"{g.Name}  Lv.{g.Current} → {g.Level}  技能 {(g.TargetSkills==""?"不变":g.TargetSkills)}"))+
                    $"\n\n本次将实际使用库存材料和盎司，{(supply?"允许自动采集、狩猎和加工":"不自动采集与加工")}。" +
                    $"\n精力最多 {args["max_energy"]}，保留 {args["reserve_energy"]}，重案最多 {args["max_reviews"]} 次，狩猎最多 {args["max_hunts"]} 组。" +
                    $"\n古董币最多 {args["max_coins"]}，补币行程最多 {args["max_stamina"]}（{SourceName(coinSource)}）。"+
                    (supply&&claimFirst?"\n允许先领取免费奖励及原阵容续派。":"")+"\n\n确认执行此计划？";
                authorized=ConfirmTask(prompt,mode=="execute"?"确认本次养成与消耗":"人工核对",MessageBoxImage.Warning);
                if(authorized==null)return;
            }
            if(mode=="execute")approval="";
            await Run("growth",args,approved:authorized);
        }
        catch(ArgumentException e){GrowthError(e.Message);}
    }

    static string SourceName(string source)=>source switch {"coffee"=>"咖啡工坊","red_vine"=>"红藤秘弈",_=>"自动选择"};

    void FillGrowthSummary()
    {
        if(page!="growth"||growthSummary==null)return;
        var s=growthSummary;
        s.Children.Clear();
        s.Children.Add(SectionHeading("计划预估"));
        if(growthPlan.ValueKind!=JsonValueKind.Object)
        {
            s.Children.Add(Space(Txt("先读取当前角色，按优先级勾选目标。计算计划只查询与分配现有库存。",14,muted),15));
        }
        else
        {
            if(growthPlan.Field("goals") is {ValueKind:JsonValueKind.Array} rows)
                foreach(var r in rows.EnumerateArray())
                {
                    s.Children.Add(Space(Txt($"{r.Text("name")}   Lv.{r.Number("level")} → {r.Number("target")}",15,teal,true),15));
                    s.Children.Add(Space(Txt($"库存可达 Lv.{r.Number("reachable")} · {r.Text("reason_text")}",13,muted),4));
                    if(r.Text("skills") is {Length:>0} skills)s.Children.Add(Space(Txt(skills,13,muted),3));
                }
            s.Children.Add(Space(Divider(),13));
            s.Children.Add(Space(Txt("材料缺口",15,ink,true),5));
            s.Children.Add(Space(Txt(growthPlan.Field("growth").Text("missing"),14,muted),7));
            s.Children.Add(Space(Info(growthPlan.Field("growth").Text("next")),15));
            if(growthPlan.Text("costs") is {Length:>0} costs)s.Children.Add(Space(Txt(costs,13,muted),13));
        }
        s.Children.Add(Space(growthText!,17));
        s.Children.Add(Space(planButton!,18));
        s.Children.Add(Space(saveButton!,8));
        s.Children.Add(Space(previewButton!,8));
        s.Children.Add(Space(executeButton!,8));
        s.Children.Add(Space(reconcileButton!,8));
    }

    void GrowthPage()
    {
        PageTitle("角色养成","按顺序分配库存。预算仅本次有效，先计算计划再确认执行。");
        var refresh=Command("读取角色与库存",async()=>await GrowthAction("inspect"),true);
        var editor=growthEditor=Col();
        growthText=Txt(growthNotice,13,muted);
        growthSummary=Col();
        planButton=Command("计算计划",async()=>await GrowthAction("plan"));
        saveButton=Command("保存目标",async()=>await GrowthAction("save"));
        previewButton=Command("在游戏内预览首步",async()=>await GrowthAction("preview"));
        executeButton=Command("核对并执行",async()=>await GrowthAction("execute"),true);
        reconcileButton=Command("我已核对，解除养成暂停",async()=>await GrowthAction("reconcile"));
        var roles=Col();
        if(worker.Ready&&!worker.Supports("growth"))
        {
            refresh.IsEnabled=false;
            roles.Children.Add(Info("此版本的后台没有养成服务，请更新配套运行库。"));
        }
        else if(goals.Count==0)roles.Children.Add(Info("请先进入大世界。读取后可排列角色优先级、修改目标等级及技能。"));
        static TextBox Editor(string text,string label,Action<string> changed,int length=10)
        {
            var box=new TextBox{Text=text,MaxLength=length,Padding=new(8,4,8,4)};
            AutomationProperties.SetName(box,label);
            box.TextChanged+=(_,_)=>changed(box.Text);
            box.GotKeyboardFocus+=(_,_)=>box.SelectAll();
            return box;
        }
        foreach(var g in goals)
        {
            var check=new CheckBox{IsChecked=g.Enabled,Content=$"{g.Name}  ·  Lv.{g.Current}"};
            var level=Editor(g.Level,g.Name+"目标等级",v=>{g.Level=v;ChangedGoal();});
            var skills=Editor(g.TargetSkills,g.Name+"技能目标",v=>{g.TargetSkills=v;ChangedGoal();},18);
            level.Width=72;
            level.IsEnabled=skills.IsEnabled=g.Enabled;
            check.Click+=(_,_)=>{g.Enabled=level.IsEnabled=skills.IsEnabled=check.IsChecked==true;ChangedGoal();};
            Button Move(int n)
            {
                var b=Bare(n<0?"↑":"↓",()=>{
                    int index=goals.IndexOf(g);
                    if(index+n<0||index+n>=goals.Count)return;
                    goals.RemoveAt(index);goals.Insert(index+n,g);
                    ChangedGoal();Navigate("growth");
                });
                AutomationProperties.SetName(b,(n<0?"上移":"下移")+g.Name);
                b.IsEnabled=goals.IndexOf(g)+n>=0&&goals.IndexOf(g)+n<goals.Count;
                return b;
            }
            var left=Col(check,Space(Txt(g.Skills==""?"":$"基础技能 {g.Skills}",12,muted),4));
            var edits=Row(Space(level,right:9),skills);
            skills.Width=133;
            roles.Children.Add(Space(Pair(left,Row(edits,Move(-1),Move(1))),14));
        }
        var top=Col(Pair(SectionHeading("角色与优先级"),refresh),
            Space(Txt("右侧依次为目标等级与技能目标。技能留空保持不变，auto 均衡提升，也可填 5 或 4/5/5/4/1。",13,muted),11));
        if(goals.Count==0)top.Children.Add(Space(roles,16));
        else
        {
            var scroll=new ScrollViewer{Content=roles,MaxHeight=254,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
            editor.Children.Add(scroll);
        }
        editor.Children.Add(Space(Divider(),13));
        editor.Children.Add(Space(SectionHeading("本次授权"),7));
        var group=Col();
        editor.Children.Add(Space(Toggle("允许自动补料","可采集、狩猎、合成与转化。有精力预算时可历练。",supply,
            v=>{supply=v;group.IsEnabled=v;ChangedGoal();}),10));
        group.IsEnabled=supply;
        var grid=new UniformGrid{Columns=2};
        var purchases=new UniformGrid{Columns=2};
        foreach(string key in limits.Keys)
        {
            string caption=LimitName(key);
            var field=Editor(limits[key],caption,v=>{limits[key]=v;ChangedGoal();});
            (key is "max_coins" or "max_stamina"?purchases:grid).Children.Add(
                Space(Col(Txt(caption,13,muted),Space(field,6)),12,0,12));
        }
        group.Children.Add(grid);
        group.Children.Add(Space(Toggle("缺料时先领取免费奖励","含地产、派遣续派、活跃度及通行证。",claimFirst,
            v=>{claimFirst=v;ChangedGoal();}),12));
        editor.Children.Add(group);
        editor.Children.Add(Space(SectionHeading("商店与补币"),20));
        editor.Children.Add(Space(Txt("预算为 0 时禁用。购买与补币单独授权。",13,muted),6));
        editor.Children.Add(purchases);
        string[] src=["auto","coffee","red_vine"];
        var source=new ComboBox{ItemsSource=src.Select(SourceName).ToArray(),SelectedIndex=Array.IndexOf(src,coinSource)};
        source.SelectionChanged+=(_,_)=>{if(source.SelectedIndex>=0){coinSource=src[source.SelectedIndex];ChangedGoal();}};
        AutomationProperties.SetName(source,"补币来源");
        editor.Children.Add(Space(Pair(Txt("补币来源"),source),12));
        top.Children.Add(editor);
        Add(Split(Panel(top),Panel(growthSummary),336,865));
        FillGrowthSummary();
        UpdateGrowthControls();
    }
}
