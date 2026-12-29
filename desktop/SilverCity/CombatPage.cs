using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace Aura.SilverCity;

public partial class MainWindow
{
    bool currentFight;
    Action? updateCombatEstimate;
    FrameworkElement? combatForm;
    TextBox? rewardTarget;
    ComboBox? categoryBox, stageBox, difficultyBox;
    CheckBox? skillBox;
    static readonly (string Key,string Title,string Note)[] CombatOptions=[
        ("auto_parry","自动格挡","黄光攻击优先尝试格挡"),
        ("auto_dodge","自动闪避","躲避红光攻击和无法格挡的黄光攻击"),
        ("auto_skill","使用技能 E","技能可用时允许释放"),
        ("auto_ultimate","使用绝技 Q","绝技可用时允许释放")];

    static string RewardPlan(int target,TrainingRule rule)
    {
        if (rule.Multiplier==1) return $"{target} 场，每场领取 ×1";
        int pairs=target/2;
        if (pairs==0) return "1 场，领取 ×1";
        if (target%2==0) return $"{pairs} 场，每场领取 ×2";
        return $"{pairs+1} 场，先领 {pairs} 次 ×2，最后领取 ×1";
    }

    static string TrainingConfirmation(TrainingCatalog catalog, Dictionary<string,object> args)
    {
        var target=(int)args["target"];
        var tier=catalog.Tiers[(int)args["difficulty"]-1];
        var rule=catalog.RuleFor((string)args["category"]);
        if (target<1 || target>rule.Limit) throw new ArgumentException("目标奖励份数超出范围。");
        var limits=rule.Multiplier==1
            ? $"每周最多领取 {rule.Limit} 份。周奖励次数或精力不足时停止，不自动补充。\n"
              + "仅使用普攻和已勾选的绝技 Q，不使用技能 E，不开启游戏内辅助。"
            : "只够一份时领取 ×1，精力不足时停止，不自动补充。";
        return $"{args["category"]}  ·  {args["stage"]} · {tier}\n\n"
            + $"目标 {target} 份奖励，预计 {RewardPlan(target,rule)}。\n"
            + $"每份 {rule.Price} 精力，最多消耗 {(long)rule.Price*target} 精力。\n" + limits;
    }

    void CombatPage()
    {
        PageTitle(currentFight?"当前战斗":"关卡历练",currentFight?"只接管当前一场战斗":"设置本次任务，开始前核对消耗");
        var catalog=worker.Training;
        if (catalog==null)
        {
            Add(Panel(Pair(Txt(busy?"正在加载历练关卡…":"请先检查后台程序是否可用。"),
                Command("重新检测",async ()=>await Run("status")))));
            return;
        }
        readers.Clear();
        var section=Col(SprigHeading(currentFight?"战斗设置":"任务设置"));
        var estimate=Col(SprigHeading(currentFight?"接管范围":"执行预估"));
        var estimatePanel=new DockPanel();
        var start=Command(currentFight?"开始战斗":"核对并开始",async ()=>{
            if(ExplainInvalidOrder())return;
            var args=ReadParameters();
            if (currentFight)
            {
                await Run("combat",args);
                return;
            }
            string cost=TrainingConfirmation(catalog,args);
            var approval=ConfirmTask(cost+"\n\n确定开始历练？","确认精力消耗");
            if(approval!=null)await Run("training",args,approved:approval);
        },true);
        DockPanel.SetDock(start,Dock.Bottom);
        estimatePanel.Children.Add(Space(start,24));
        estimatePanel.Children.Add(estimate);
        bool allowSkill=true;
        var switches=Col();
        foreach(var (key,title,note) in CombatOptions)
        {
            var box=Toggle(title,note,inputs.GetValueOrDefault(key)!="False",v=>inputs[key]=v.ToString());
            if(key=="auto_skill")skillBox=box;
            readers[key]=()=>box.IsChecked==true && (key!="auto_skill" || allowSkill);
            if(switches.Children.Count>0)switches.Children.Add(new Border{Height=1,Background=ColorOf(Willow.Rule)});
            switches.Children.Add(Space(box,8,0,0,8));
        }
        var limitsNote=Txt("",14,muted);
        var actionsNote=Txt("技能 E 与绝技 Q 共用 5 秒间隔。",13,muted);
        if (!currentFight)
        {
            AddTrainingControls(section,estimate,catalog,start,rule=>{
                // The weekly restriction never overwrites the saved combat preference.
                allowSkill=rule.AutoSkill;
                skillBox!.IsEnabled=allowSkill;
                skillBox.IsChecked=allowSkill && inputs.GetValueOrDefault("auto_skill")!="False";
                actionsNote.Text=allowSkill?"技能 E 与绝技 Q 共用 5 秒间隔。":"重案回顾仅使用普攻和已勾选的绝技 Q，技能 E 已禁用。";
                limitsNote.Text=rule.Multiplier==1
                    ? $"每周最多领取 {rule.Limit} 份。周奖励次数或精力不足时停止。"
                    : "按奖励份数计费。优先双倍领取，只够一份时单领。精力不足时停止。";
            });
            section.Children.Add(Space(Divider(),11,0,0,8));
            section.Children.Add(SectionHeading("战斗选项"));
        }
        else
        {
            estimate.Children.Add(Space(Txt("仅限本场",27,teal,true),24));
            estimate.Children.Add(CaptionValue("操作角色","当前角色"));
            estimate.Children.Add(CaptionValue("最长持续","5 分钟"));
            estimate.Children.Add(CaptionValue("自动领奖","关闭"));
            limitsNote.Text="进入战斗后再开始。脱战或达到时间上限时停止，不会进入下一场。";
        }
        estimate.Children.Add(Space(limitsNote,21));
        section.Children.Add(Space(switches,5));
        section.Children.Add(Space(actionsNote,4));
        section.Children.Add(Space(Info((currentFight?"":"从大世界出发，自动传送、寻路、战斗和领奖。未解锁时停止，不自动降阶或补充精力。")+
            "请关闭游戏内的进攻辅助和辅助化解。前后台均可运行，无法确认战斗状态时停止。"),12));
        combatForm=Split(Panel(section,padding:25),Panel(estimatePanel,Willow.Wash),breakpoint:862);
        combatForm.IsEnabled=!running;
        Add(combatForm);
    }

    void AddTrainingControls(StackPanel form,StackPanel estimate,TrainingCatalog catalog,Button start,Action<TrainingRule> applyRule)
    {
        var categories=catalog.Categories.Keys.ToArray();
        var category=categoryBox=new ComboBox {ItemsSource=categories};
        var stage=stageBox=new ComboBox();
        var level=difficultyBox=new ComboBox {ItemsSource=catalog.Tiers};
        category.SelectedIndex=Math.Max(0,Array.IndexOf(categories,inputs.GetValueOrDefault("category")));
        string Category()=>(string)category.SelectedItem;
        var rule=catalog.RuleFor(Category());
        string Setting(string key)=>rule.Multiplier==1?key+"-"+Category():key;
        readers["category"]=()=>Category();
        readers["stage"]=()=>(string)stage.SelectedItem;
        readers["difficulty"]=()=>level.SelectedIndex+1;
        FrameworkElement Field(string label,ComboBox editor)
        {
            AutomationProperties.SetName(editor,label);
            editor.MinHeight=39;
            return Col(Txt(label,13,ink,true),Space(editor,7));
        }
        form.Children.Add(Space(Two(Field("分类",category),Field("关卡",stage)),16));

        var amount=rewardTarget=new TextBox {MinWidth=70,MinHeight=39,
            TextAlignment=TextAlignment.Center,FontSize=16,MaxLength=10};
        AutomationProperties.SetName(amount,"目标奖励份数");
        bool Read(out int value) => int.TryParse(amount.Text.Trim(),out value) && value>0 && value<=rule.Limit;
        string Invalid()=>rule.Multiplier==1?$"请输入 1 到 {rule.Limit} 之间的整数":"请输入大于 0 的整数";
        readers["target"]=()=>Read(out int n)?n:throw new ArgumentException(Invalid());
        Button Step(int delta)
        {
            var b=Click(delta<0?"−":"+",()=>{
                int next=int.TryParse(amount.Text.Trim(),out var n)?(int)Math.Clamp((long)n+delta,1,rule.Limit):1;
                amount.Text=next.ToString();
            });
            b.Width=b.Height=39;
            b.Padding=new Thickness(0);
            b.FontSize=19;
            AutomationProperties.SetName(b,delta<0?"减少一份":"增加一份");
            return b;
        }
        var minus=Step(-1);
        var plus=Step(1);
        var counter=new DockPanel();
        DockPanel.SetDock(plus,Dock.Right);
        counter.Children.Add(minus);counter.Children.Add(plus);counter.Children.Add(Space(amount,left:6,right:6));
        var quantity=Col(Txt("目标奖励份数",13,ink,true),Space(counter,7));
        form.Children.Add(Space(Two(Field("难度",level),quantity),13));
        var energy=Txt("",30,teal,true);
        var selection=Txt("",14,muted);
        estimate.Children.Add(Space(energy,23));
        estimate.Children.Add(Space(selection,7,0,0,20));
        TextBlock Value(string label)
        {
            var t=Txt("",14,ink,true);
            t.MaxWidth=174;
            var line=new Border{Child=Pair(Txt(label,14,muted),t),Padding=new(0,11,0,11),
                BorderBrush=ColorOf(Willow.Rule),BorderThickness=new(0,1,0,0)};
            estimate.Children.Add(line);
            return t;
        }
        var times=Value("预计场次");
        var copies=Value("奖励份数");
        var order=Value("领取顺序");
        var price=Value("单份费用");
        void UpdateSelection()=>selection.Text=$"{stage.SelectedItem}  ·  {level.SelectedItem}";
        void UpdateEstimate()
        {
            inputs[Setting("rewardTarget")]=amount.Text;
            bool valid=Read(out int n);
            minus.IsEnabled=!valid || n>1;
            plus.IsEnabled=n<rule.Limit;
            start.IsEnabled=!busy && valid;
            amount.BorderBrush=ColorOf(valid?Willow.Rule:Willow.Wine);
            energy.Foreground=ColorOf(valid?teal:Willow.Wine);
            long cost=(long)n*rule.Price;
            energy.FontSize=!valid?16:cost>999999?22:30;
            energy.Text=valid?$"{cost} 精力":Invalid();
            times.Text=valid?$"{((long)n+rule.Multiplier-1)/rule.Multiplier} 场":"—";
            copies.Text=valid?$"{n} 份":"—";
            order.Text=!valid?"—":rule.Multiplier==1||n==1?"每场 ×1":
                n%2==0?"每场 ×2":n==3?"×2、×1":$"×2 共 {n/2} 场，最后 ×1";
            price.Text=$"{rule.Price} 精力";
            UpdateSelection();
        }
        void LoadStages()
        {
            string name=inputs["category"]=Category();
            rule=catalog.RuleFor(name);
            var choices=catalog.Categories[name];
            int index=Array.IndexOf(choices,inputs.GetValueOrDefault("stage-"+name));
            stage.ItemsSource=choices;
            stage.SelectedIndex=Math.Max(0,index);
            int tier=Array.IndexOf(catalog.Tiers,inputs.GetValueOrDefault(Setting("tier")));
            level.SelectedIndex=tier<0?rule.Difficulty-1:tier;
            amount.Text=inputs.GetValueOrDefault(Setting("rewardTarget"),rule.Multiplier.ToString());
            applyRule(rule);
            UpdateEstimate();
        }
        category.SelectionChanged+=(_,_)=>{if(category.SelectedIndex>=0)LoadStages();};
        level.SelectionChanged+=(_,_)=>{if(level.SelectedIndex>=0) inputs[Setting("tier")]=(string)level.SelectedItem;UpdateSelection();};
        stage.SelectionChanged+=(_,_)=>{if(stage.SelectedIndex>=0) inputs["stage-"+Category()]=(string)stage.SelectedItem;UpdateSelection();};
        amount.TextChanged+=(_,_)=>UpdateEstimate();
        updateCombatEstimate=UpdateEstimate;
        LoadStages();
    }
}
