using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace Aura.SilverCity;

public partial class MainWindow
{
    // Kept separate from the manual growth editor. An empty list means stockpiling,
    // even when this account has a saved manual growth plan.
    sealed class AutoPlayDraft
    {
        public readonly List<Goal> Roles=[];
        public string Inspection="", Approval="", GrowthGoals="", Notice="", Summary="";
        public string Games="auto", Coffee="0", Vine="0", Reserve="0";
        public string Category="", Stage="", Target="0", MaxEnergy="0";
        public int Difficulty, Multiplier=2, Section;
        public readonly Dictionary<string,bool> Combat=CombatOptions.ToDictionary(o=>o.Key,_=>true);
        public readonly Dictionary<string,string> Materials=MaterialKinds.ToDictionary(m=>m.Key,_=>"0");
        public bool Purchase=true, Pending, CanReconcile;
        public JsonElement Snapshot;

        public void Import(string text)
        {
            var ordered=new Dictionary<Goal,string>();
            foreach(var item in System.Text.RegularExpressions.Regex.Split(text.Trim(),@"[,，\s]+").Where(s=>s!=""))
            {
                var fields=item.Split('=');
                if(fields.Length!=2 || !int.TryParse(fields[0],out var id) ||
                    Roles.Find(r=>r.Id==id) is not Goal role || !ordered.TryAdd(role,fields[1]))
                    throw new ArgumentException("保存的角色与当前账号不符，请重新读取。");
                Whole(fields[1],role.Name+"目标等级",1,80);
            }
            foreach(var g in Roles)
            {
                g.Enabled=ordered.TryGetValue(g,out string? level);
                g.Level=level??g.Current.ToString();
            }
            Roles.RemoveAll(g=>g.Enabled);
            Roles.InsertRange(0,ordered.Keys);
        }

        public Dictionary<string,object> Arguments(string mode)
        {
            var args=new Dictionary<string,object>{{"mode",mode}};
            if(mode=="inspect")return args;
            if(Inspection=="")throw new ArgumentException("请先读取当前账号。");
            args["inspection"]=Inspection;
            if(mode=="reconcile")
            {
                if(!CanReconcile)throw new ArgumentException("请到对应任务核对上次操作。");
                return args;
            }
            if(Pending)throw new ArgumentException("请先核对上次操作。");
            args["goals"]=string.Join(" ",Roles.Where(g=>g.Enabled)
                .Select(g=>$"{g.Id}={Whole(g.Level,g.Name+"目标等级",1,80)}"));
            args["reserve_energy"]=Whole(Reserve,"保留精力",0,9999);
            if((Category=="")!=(Stage=="") || Category==TrainingCatalog.CaseReview)
                throw new ArgumentException("请指定普通历练关卡或选择自动分配。");
            if(Difficulty is <0 or >6 || Multiplier is not (1 or 2))
                throw new ArgumentException("请重新选择历练难度和奖励倍率。");
            args["category"]=Category;
            args["stage"]=Stage;
            args["difficulty"]=Difficulty;
            args["multiplier"]=Multiplier;
            args["target"]=Whole(Target,"目标奖励份数",0,9999);
            args["max_energy"]=Whole(MaxEnergy,"精力上限",0,9999);
            foreach(var (key,enabled) in Combat)args[key]=enabled;
            foreach(var (key,title) in MaterialKinds)args[key]=Whole(Materials[key],title+"新增数量",0,9999);
            args["buy_property"]=Purchase;
            args["games"]=Games;
            args["coffee_min"]=Games is "coffee" or "auto"?Whole(Coffee,"咖啡最低领奖局数",0,100):0;
            args["vine_min"]=Games is "red_vine" or "auto"?Whole(Vine,"红藤最低领奖局数",0,100):0;
            if(mode is "execute" or "continuous")
            {
                if(Approval=="")throw new ArgumentException("请先核对今日计划。");
                args["approval"]=Approval;
            }
            return args;
        }
    }

    static readonly string[] AutoGameKeys=["auto","coffee","red_vine","off"];
    static readonly string[] AutoGameNames=["自动分配","只玩咖啡","只玩红藤","不玩小游戏"];
    AutoPlayDraft autoPlay=new();
    Action? updateAutoPlay;

    void InvalidateAutoPlay()
    {
        if(autoPlay.Inspection=="" && autoPlay.Snapshot.ValueKind==JsonValueKind.Undefined)return;
        autoPlay=new();
        if(page=="auto_play")Navigate("auto_play");
    }

    void AutoPlayError(string message)
    {
        autoPlay.Notice=message;
        autoPlay.Approval="";
        updateAutoPlay?.Invoke();
    }

    void ShowAutoPlay(JsonElement data)
    {
        string mode=data.Text("mode");
        if(data.Text("type")=="result" && mode=="inspect")
        {
            var saved=data.Field("saved");
            var next=new AutoPlayDraft
            {
                Inspection=data.Text("inspection"),GrowthGoals=data.Text("growth_goals"),
                Purchase=saved.Field("buy_property").ValueKind!=JsonValueKind.False,
                Games=saved.Text("games") is {Length:>0} games?games:"auto",
                Category=saved.Text("category"),Stage=saved.Text("stage"),
                Difficulty=saved.Number("difficulty")??0,Multiplier=saved.Number("multiplier")??2,
                Target=(saved.Number("target")??0).ToString(),MaxEnergy=(saved.Number("max_energy")??0).ToString(),
                Coffee=(saved.Number("coffee_min")??0).ToString(),Vine=(saved.Number("vine_min")??0).ToString(),
                Reserve=(saved.Number("reserve_energy")??0).ToString()
            };
            if(!AutoGameKeys.Contains(next.Games) || next.Inspection=="")
                throw new ArgumentException("账号设置读取不完整，请重新读取。");
            foreach(var option in CombatOptions)next.Combat[option.Key]=saved.Field(option.Key).ValueKind!=JsonValueKind.False;
            foreach(var item in MaterialKinds)next.Materials[item.Key]=(saved.Number(item.Key)??0).ToString();
            foreach(var role in data.Field("roles").EnumerateArray())
                next.Roles.Add(new(role.GetProperty("id").GetInt32(),role.Text("name"),role.GetProperty("level").GetInt32(),""));
            next.Import(saved.Text("goals"));
            autoPlay=next;
        }
        else if(mode is "execute" or "continuous" or "reconcile")autoPlay=new();
        autoPlay.Notice=data.Text("message");
        autoPlay.Summary=data.Text("summary");
        autoPlay.Snapshot=data;
        autoPlay.CanReconcile=data.Flag("can_reconcile");
        autoPlay.Pending=autoPlay.CanReconcile || data.Flag("pending") || data.Flag("needs_review");
        if(data.Field("pending_tasks") is {ValueKind:JsonValueKind.Array} other && other.GetArrayLength()>0)
        {
            autoPlay.Pending=true;
            autoPlay.Notice+="\n请在对应任务核对记录后重新读取账号。";
        }
        autoPlay.Approval=data.Text("type")=="result" && mode=="plan"?data.Text("approval"):"";
        if(page=="auto_play")Navigate("auto_play");
    }

    static string TrainingEstimate(JsonElement data)
    {
        if(data.Number("planned_rounds") is not int rounds || data.Number("planned_copies") is not int copies ||
            data.Number("planned_energy") is not int energy)return "";
        var rate=data.Number("planned_multiplier");
        var first=rate is 1 or 2?$" · 首场 ×{rate}":"";
        return $"历练预计 {rounds} 场 · {copies} 份 · {energy} 精力{first}";
    }

    string AutoResourceConfirmation(Dictionary<string,object> args)
    {
        bool continuous=args["mode"] is "continuous";
        string stage=args["stage"] is ""?"按角色需求和库存分配":$"只刷{args["category"]} · {args["stage"]}";
        int difficulty=(int)args["difficulty"];
        string tier=difficulty==0?"最高已解锁难度":worker.Training?.Tiers.ElementAtOrDefault(difficulty-1)??$"难度 {difficulty}";
        var combat=string.Join("、",CombatOptions.Where(o=>args[o.Key] is true).Select(o=>o.Title));
        var materials=string.Join("、",MaterialKinds.Where(m=>(int)args[m.Key]>0).Select(m=>$"{m.Title} ×{args[m.Key]}"));
        string target=args["target"] is 0?"不限奖励份数":$"最多领取 {args["target"]} 份奖励";
        string cap=args["max_energy"] is 0?"使用可用余额":$"最多消耗 {args["max_energy"]} 精力";
        var estimate=TrainingEstimate(autoPlay.Snapshot);
        return $"\n\n普通历练{stage}，{tier}，{(args["multiplier"] is 2?"可领两份时优先双倍":"每场 ×1")}。"+
            $"\n{(combat==""?"战斗辅助全部关闭":"启用"+combat)}。"+
            $"\n{(continuous?"持续托管按游戏日累计，":"本轮")}{target}，{cap}，保留 {args["reserve_energy"]} 精力。"+
            (estimate==""?"":"\n"+estimate+"。")+
            (materials==""?"":$"\n{(continuous?"每日":"本轮")}采集新增目标为{materials}，养成采集计入目标。");
    }

    async Task AutoPlayAction(string mode)
    {
        if(busy||closing||inspecting||ExplainInvalidOrder())return;
        try
        {
            var args=autoPlay.Arguments(mode);
            StartupInfo? authorized=null;
            if(mode is "execute" or "continuous" or "reconcile")
            {
                string prompt;
                if(mode=="reconcile")
                    prompt="请先在游戏内核对上次操作的角色、奖励、库存、扣款和产权。解除待核对标记不会撤销操作。确认已经核对？";
                else
                {
                    var targets=string.Join("、",autoPlay.Roles.Where(g=>g.Enabled).Select(g=>$"{g.Name} Lv.{g.Level}"));
                    prompt=(targets==""?"未指定角色，只备料，不升级角色。":
                        "优先培养 "+targets+"。允许消耗材料和盎司，自动采集、狩猎、加工和突破。")+
                        AutoResourceConfirmation(args)+
                        "\n\n领取每日奖励、房产收益并按原阵容续派。"+
                        (autoPlay.Purchase?"\n购地已开启，可用完全部证券和古董币，包含托管期间新增的余额。":"\n不购买地产。")+
                        (autoPlay.Games=="off"?"\n不使用空闲行程。":
                            $"\n{AutoGameNames[Array.IndexOf(AutoGameKeys,autoPlay.Games)]}，尽量用完空闲行程。每日最低领奖目标为咖啡 {args["coffee_min"]} 局、红藤 {args["vine_min"]} 局。")+
                        (mode=="continuous"?"\n\n持续托管将在游戏和助手在线时使用新恢复的资源，跨日继续，直至停止或连接变化。":"\n\n本轮完成后停止。");
                }
                authorized=ConfirmTask(prompt,mode switch {"reconcile"=>"人工核对","continuous"=>"确认持续托管",_=>"确认执行一轮"},
                    MessageBoxImage.Warning);
                if(authorized==null)return;
            }
            autoPlay.Approval="";
            if(mode=="inspect")InvalidateAutoPlay();
            if(mode is "execute" or "continuous" or "reconcile")autoPlay.Inspection="";
            await Run("auto_play",args,approved:authorized);
        }
        catch(ArgumentException ex){AutoPlayError(ex.Message);}
    }

    static StackPanel AutoLabel(string name,Control control)
    {
        if(AutomationProperties.GetName(control)=="")AutomationProperties.SetName(control,name);
        return Col(Txt(name,13,muted),Space(control,5));
    }

    FrameworkElement AutoTrainingForm(AutoPlayDraft draft,TextBox target,TextBox maxEnergy,Action changed)
    {
        var catalog=worker.Training;
        if(catalog==null)return Info("读取账号后可设置关卡历练。");
        var categories=catalog.Categories.Keys.Where(k=>k!=TrainingCatalog.CaseReview).Prepend("").ToArray();
        var category=new ComboBox{ItemsSource=categories.Select(k=>k==""?"自动分配":k).ToArray(),
            SelectedIndex=Array.IndexOf(categories,draft.Category)};
        var stage=new ComboBox();
        void UpdateStages()
        {
            if(draft.Category=="")
            {
                stage.ItemsSource=new[]{"按角色需求和库存"};
                stage.SelectedIndex=0;
                stage.IsEnabled=false;
            }
            else
            {
                stage.ItemsSource=catalog.Categories.GetValueOrDefault(draft.Category);
                stage.SelectedItem=draft.Stage;
                stage.IsEnabled=true;
            }
        }
        UpdateStages();
        category.SelectionChanged+=(_,_)=>{
            if(category.SelectedIndex<0)return;
            draft.Category=categories[category.SelectedIndex];
            draft.Stage=draft.Category==""?"":catalog.Categories[draft.Category][0];
            UpdateStages();
            changed();
        };
        stage.SelectionChanged+=(_,_)=>{
            if(draft.Category=="" || stage.SelectedItem is not string name)return;
            draft.Stage=name;changed();
        };
        var difficulty=new ComboBox{ItemsSource=catalog.Tiers.Prepend("最高已解锁难度").ToArray(),SelectedIndex=draft.Difficulty};
        difficulty.SelectionChanged+=(_,_)=>{draft.Difficulty=difficulty.SelectedIndex;changed();};
        var multiplier=new ComboBox{ItemsSource=new[]{"每场 ×1","优先 ×2，余一份领 ×1"},SelectedIndex=draft.Multiplier-1};
        multiplier.SelectionChanged+=(_,_)=>{draft.Multiplier=multiplier.SelectedIndex+1;changed();};
        var switches=new UniformGrid{Columns=2};
        foreach(var (key,title,note) in CombatOptions)
        {
            var box=new CheckBox{IsChecked=draft.Combat[key],Content=title,ToolTip=note};
            AutomationProperties.SetName(box,title);
            box.Click+=(_,_)=>{draft.Combat[key]=box.IsChecked==true;changed();};
            switches.Children.Add(Space(box,12));
        }
        return Col(Space(Two(AutoLabel("历练分类",category),AutoLabel("历练关卡",stage)),16),
            Space(Txt("自动分配会优先补足角色所需资源。指定后只刷所选关卡。",13,muted),9),
            Space(Two(AutoLabel("难度",difficulty),AutoLabel("奖励倍率",multiplier)),16),
            Space(Two(AutoLabel("目标奖励份数",target),AutoLabel("精力上限",maxEnergy)),16),
            Space(Txt($"每份消耗 {catalog.Price} 精力。份数填 0 刷到精力不足，上限填 0 使用扣除保留精力后的余额。",13,muted),9),
            Space(Txt("执行一轮单独计算上限，持续托管按游戏日累计。",13,muted),6),
            Space(Divider(),12),Space(SectionHeading("战斗设置"),7),switches);
    }

    void AutoPlayPage()
    {
        PageTitle("自动玩游戏","角色留空时只备料，不升级。默认按角色需求和库存分配精力，也可指定关卡和采集目标。");
        var draft=autoPlay;
        var read=Command("读取账号",async()=>await AutoPlayAction("inspect"),true);
        var general=Col();
        var form=Col(general);
        var roles=Col();
        var notice=Txt("",13,muted);
        var summary=Txt("",14,ink);
        var estimate=Txt("",14,teal,true);
        var plan=Command("查看计划",async()=>await AutoPlayAction("plan"));
        var save=Command("保存设置",async()=>await AutoPlayAction("save"));
        var once=Command("执行一轮",async()=>await AutoPlayAction("execute"),true);
        var watch=Command("持续托管",async()=>await AutoPlayAction("continuous"));
        var review=Command("我已核对，解除暂停",async()=>await AutoPlayAction("reconcile"));
        var count=Txt("",13,muted);
        var clear=Bare("清空目标",()=>Load(""));
        var import=Bare("导入角色养成",()=>Load(draft.GrowthGoals));
        import.IsEnabled=draft.GrowthGoals.Length>0;
        import.ToolTip="只导入本账号已保存的角色顺序和目标等级，不导入技能。";
        updateAutoPlay=()=>{
            bool supported=!worker.Ready || worker.Supports("auto_play") && worker.Supports("run_id");
            bool editable=!busy && supported && draft.Inspection!="";
            read.IsEnabled=!busy&&supported;
            form.IsEnabled=plan.IsEnabled=save.IsEnabled=editable&&!draft.Pending;
            review.Visibility=draft.CanReconcile && draft.Inspection!=""?Visibility.Visible:Visibility.Collapsed;
            review.IsEnabled=editable&&draft.CanReconcile;
            once.IsEnabled=watch.IsEnabled=editable&&!draft.Pending&&draft.Approval!="";
            estimate.Text=draft.Approval!=""?TrainingEstimate(draft.Snapshot):"";
            estimate.Visibility=estimate.Text==""?Visibility.Collapsed:Visibility.Visible;
            notice.Text=supported?draft.Notice:"当前后台未提供自动玩游戏，请更新运行库。";
            notice.Foreground=ColorOf(draft.Pending?Willow.Wine:muted);
            summary.Text=draft.Summary!=""?draft.Summary:draft.Pending?"核对后请重新读取账号。":draft.Inspection==""?
                "进入大世界后点击「读取账号」，查看可用资源和上次保存的目标。":"查看计划后可选择执行一轮或持续托管。";
            int n=draft.Roles.Count(g=>g.Enabled);
            count.Text=n==0?"只备料":$"已选 {n} 人";
            clear.IsEnabled=n>0;
        };
        void Changed()
        {
            draft.Approval=draft.Summary="";
            draft.Notice="设置已更改，请重新查看计划。";
            updateAutoPlay?.Invoke();
        }
        void Load(string text)
        {
            try{draft.Import(text);Changed();RefreshRoles();}
            catch(ArgumentException ex){AutoPlayError(ex.Message);}
        }
        TextBox Edit(string name,string value,int length,Action<string> set)
        {
            var box=new TextBox{Text=value,MaxLength=length,Padding=new(8,4,8,4)};
            AutomationProperties.SetName(box,name);
            box.GotKeyboardFocus+=(_,_)=>box.SelectAll();
            box.TextChanged+=(_,_)=>{set(box.Text);Changed();};
            return box;
        }
        void RefreshRoles(Goal? moved=null)
        {
            roles.Children.Clear();
            foreach(var role in draft.Roles)
            {
                var toggle=new CheckBox{IsChecked=role.Enabled,Content=$"{role.Name}  ·  Lv.{role.Current}"};
                var level=Edit(role.Name+"目标等级",role.Level,2,v=>role.Level=v);
                level.Width=64;
                level.IsEnabled=role.Enabled;
                toggle.Click+=(_,_)=>{role.Enabled=level.IsEnabled=toggle.IsChecked==true;Changed();};
                Button Move(int delta)
                {
                    int i=draft.Roles.IndexOf(role),j=i+delta;
                    var button=Bare(delta<0?"↑":"↓",()=>{
                        draft.Roles.RemoveAt(i);draft.Roles.Insert(j,role);
                        Changed();RefreshRoles(role);
                    });
                    button.IsEnabled=j>=0&&j<draft.Roles.Count;
                    AutomationProperties.SetName(button,(delta<0?"上移":"下移")+role.Name);
                    return button;
                }
                var row=Space(Pair(toggle,Row(Space(level,right:8),Move(-1),Move(1))),6,0,8);
                roles.Children.Add(row);
                if(role==moved)row.Loaded+=(_,_)=>row.BringIntoView();
            }
        }
        RefreshRoles();
        var body=Col(Pair(SectionHeading("任务设置"),read));
        if(draft.Roles.Count==0)
            general.Children.Add(Space(Info("读取账号后可指定角色。空目标不会继承「角色养成」的计划。"),14));
        else
        {
            general.Children.Add(Space(Pair(count,Row(import,clear)),8));
            general.Children.Add(Txt("勾选角色并填写目标等级，用 ↑ ↓ 调整培养顺序。",13,muted));
            general.Children.Add(new ScrollViewer{Content=roles,MaxHeight=216,VerticalScrollBarVisibility=ScrollBarVisibility.Auto});
        }
        var reserve=Edit("保留精力",draft.Reserve,4,v=>draft.Reserve=v);
        var coffee=Edit("咖啡每日最低领奖局数",draft.Coffee,3,v=>draft.Coffee=v);
        var vine=Edit("红藤每日最低领奖局数",draft.Vine,3,v=>draft.Vine=v);
        var games=new ComboBox{ItemsSource=AutoGameNames,SelectedIndex=Array.IndexOf(AutoGameKeys,draft.Games)};
        AutomationProperties.SetName(games,"空闲行程分配");
        void SetGames()
        {
            coffee.IsEnabled=draft.Games is "auto" or "coffee";
            vine.IsEnabled=draft.Games is "auto" or "red_vine";
        }
        SetGames();
        games.SelectionChanged+=(_,_)=>{
            if(games.SelectedIndex<0)return;
            draft.Games=AutoGameKeys[games.SelectedIndex];
            SetGames();Changed();
        };
        general.Children.Add(Space(Divider(),10));
        general.Children.Add(Space(SectionHeading("每日资源"),7));
        general.Children.Add(Space(Two(AutoLabel("保留精力",reserve),AutoLabel("空闲行程分配",games)),14));
        general.Children.Add(Space(Two(AutoLabel("咖啡最低领奖局数",coffee),AutoLabel("红藤最低领奖局数",vine)),12));
        general.Children.Add(Space(Txt("最低局数填 0 也会分配剩余行程。要保留全部行程，请选「不玩小游戏」。",13,muted),9));
        general.Children.Add(Space(Toggle("自动购置地产","尽早买齐可购地产和住宅，可能用完全部证券和古董币。",draft.Purchase,
            value=>{draft.Purchase=value;Changed();}),16));

        form.Children.Add(AutoTrainingForm(draft,Edit("目标奖励份数",draft.Target,4,v=>draft.Target=v),
            Edit("精力上限",draft.MaxEnergy,4,v=>draft.MaxEnergy=v),Changed));
        var gather=Col(Space(SectionHeading("指定采集数量"),18),
            Space(Txt("填写需要新增的数量。填 0 跳过该项，角色养成仍可按需补料。",13,muted),8));
        StackPanel Material((string Key,string Title) item)=>AutoLabel(item.Title,
            Edit(item.Title,draft.Materials[item.Key],4,v=>draft.Materials[item.Key]=v));
        foreach(var pair in MaterialKinds.Chunk(2))
            gather.Children.Add(Space(Two(Material(pair[0]),pair.Length>1?Material(pair[1]):new Border()),16));
        gather.Children.Add(Space(Info("执行一轮只计算本轮新增量，持续托管按游戏日累计。养成过程中采集的同种材料也计入目标。"),20));
        form.Children.Add(gather);

        var tabs=new UniformGrid{Columns=form.Children.Count};
        void SelectSection(int index)
        {
            draft.Section=index;
            for(int i=0;i<tabs.Children.Count;i++)
            {
                form.Children[i].Visibility=i==index?Visibility.Visible:Visibility.Collapsed;
                var tab=(Button)tabs.Children[i];
                tab.Background=ColorOf(i==index?teal:Willow.Paper);
                tab.Foreground=ColorOf(i==index?Willow.Warm:ink);
            }
        }
        foreach(string name in new[]{"角色与日常","关卡历练","材料采集"})
        {
            int i=tabs.Children.Count;
            var tab=Click(name,()=>SelectSection(i));
            tab.Padding=new Thickness(4,8,4,8);
            tabs.Children.Add(tab);
        }
        SelectSection(draft.Section);
        body.Children.Add(Space(tabs,14));
        body.Children.Add(form);
        var right=Col(SectionHeading("今日计划"),Space(Two(AutoBalance(draft.Snapshot,"energy","精力"),
            AutoBalance(draft.Snapshot,"stamina","空闲行程")),17),Space(estimate,12),Space(Two(plan,save),15),Space(notice,12),
            Space(review,10),Space(once,8),Space(watch,8),
            Space(Txt("持续托管需保持游戏与助手在线。等待恢复时仍可按 Esc 或点击停止任务。",13,muted),12),
            Space(Divider(),10),Space(summary,9));
        if(work is {Active:true,Command:"auto_play"})
        {
            right=Col(SectionHeading("正在运行"),Space(Info("当前显示已确认的设置。停止任务并重新读取账号后可修改。"),14),
                Space(Click("查看托管进度",()=>Navigate("home"),true),18));
        }
        else if(draft.Approval!="" || draft.Pending)
        {
            // In a narrow window the plan is stacked below the editor.
            right.Loaded+=(_,_)=>{if(Body.ActualWidth<860)plan.BringIntoView();};
        }
        Add(Split(Panel(body),Panel(right),350,860));
        updateAutoPlay();
    }

    static FrameworkElement AutoBalance(JsonElement snapshot,string key,string label)=>
        Col(Txt(label,13,muted),Space(Txt(snapshot.Number(key)?.ToString()??"待检查",22,teal,true),3));

    void AutoPlayDashboard()
    {
        var data=work.AutoPlay;
        string mode=work.Arguments.Text("mode")=="continuous"?"持续托管":"执行一轮";
        string amount(string key)=>data.Number(key)?.ToString("N0")??"—";
        fullDescription=mode+"  ·  "+(work.Active?"按实际奖励和库存变化重新规划":"已保留最后一次核实的收支");
        compactProgress=$"{mode}  ·  精力 {amount("energy")}  ·  空闲行程 {amount("stamina")}";
        PageTitle(work.Title,fullDescription);
        string title=work.Phase=="waiting"?"本轮小结":!work.Active?"托管结果":
            work.Step=="auto_play"?"当前安排":StepName(work.Step);
        var detail=Col(SectionHeading(title),Space(Txt(work.Message,15,ink,true),14));
        string summary=work.AutoSummary;
        if(data.Number("training_rounds") is int rounds && data.Number("training_copies") is int copies &&
            data.Number("run_energy_spent") is int spent)
        {
            string header=$"本次历练 {rounds} 场 {copies} 份 · 已用 {spent} 精力";
            // The text-only summary can already contain this exact receipt.
            if(summary.StartsWith(header+"\n",StringComparison.Ordinal))summary=summary[(header.Length+1)..];
            detail.Children.Add(Space(Txt(header,14,teal,true),12));
        }
        if(work.NeedsReview)
            detail.Children.Add(Space(Info("请在游戏中核对消耗、奖励和产权，再返回任务设置读取账号。"),14));
        if(summary.Length>0)
        {
            detail.Children.Add(Space(Divider(),14));
            detail.Children.Add(Space(Txt(summary),10));
        }
        boardStage!.Content=Panel(detail);
        boardEvents!.Content=RecentEvents();
        var plan=Col(Pair(SectionHeading("今日收支"),Bare("查看设置  ›",()=>Navigate("auto_play"))),
            Space(Two(AutoBalance(data,"energy","剩余精力"),AutoBalance(data,"stamina","剩余行程")),19),
            CaptionValue("消耗精力",amount("energy_spent")),CaptionValue("消耗空闲行程",amount("stamina_spent")),
            Space(Divider(),15),CaptionValue("咖啡领奖局数",amount("coffee_claims")),
            CaptionValue("红藤领奖局数",amount("vine_claims")),CaptionValue("红藤奖励份数",amount("vine_copies")),
            CaptionValue("新购地产",amount("purchases")),
            CaptionValue("购地支出 · 证券",amount("securities_spent")),CaptionValue("购地支出 · 古董币",amount("coins_spent")),
            Space(Divider(),15),CaptionValue("保留精力",work.Arguments.Text("reserve_energy")),
            CaptionValue(mode=="持续托管"?"每日精力上限":"本轮精力上限",
                work.Arguments.Number("max_energy") is >0?work.Arguments.Text("max_energy"):"按可用余额"),
            CaptionValue(mode=="持续托管"?"每日奖励份数上限":"本轮奖励份数上限",
                work.Arguments.Number("target") is >0?work.Arguments.Text("target"):"按可用精力"),
            CaptionValue("购地",work.Arguments.Flag("buy_property")?"自动购置":"关闭"));
        var gathered=string.Join("、",MaterialKinds.Where(m=>data.Number("collected_"+m.Key)>0)
            .Select(m=>$"{m.Title} ×{amount("collected_"+m.Key)}"));
        if(gathered!="")plan.Children.Add(Space(Txt("今日已采集 "+gathered,13,teal,true),14));
        plan.Children.Add(Space(Txt("只统计助手已核对的记录。余额以最近一次读取为准。",13,muted),16));
        boardSummary!.Content=Panel(plan);
        UpdateChrome();
    }
}
