using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace Aura.SilverCity;

public partial class MainWindow
{
    bool currentFight, confirmingTraining;
    Action? updateCombatEstimate;
    FrameworkElement? combatForm;
    TextBox? rewardTarget;
    ComboBox? categoryBox, stageBox, difficultyBox;

    static string RewardPlan(int target)
    {
        int pairs=target/2;
        if (pairs==0) return "1 场，领取 ×1";
        if (target%2==0) return $"{pairs} 场，每场领取 ×2";
        return $"{pairs+1} 场，先领 {pairs} 次 ×2，最后领取 ×1";
    }

    static string TrainingConfirmation(TrainingCatalog catalog, Dictionary<string,object> args)
    {
        var target=(int)args["target"];
        var tier=catalog.Tiers[(int)args["difficulty"]-1];
        return $"{args["category"]}  ·  {args["stage"]} · {tier}\n\n"
            + $"目标 {target} 份奖励，预计 {RewardPlan(target)}。\n"
            + $"每份 {catalog.Price} 精力，最多消耗 {(long)catalog.Price*target} 精力。\n"
            + "只够一份时领取 ×1，精力不足时停止，不自动补充。";
    }

    void CombatPage()
    {
        PageTitle("自动战斗","保持游戏窗口失焦且未最小化。请先关闭游戏内的进攻辅助和辅助化解。");
        var catalog=worker.Training;
        if (catalog==null)
        {
            Add(Panel(Pair(Txt(busy?"正在加载历练关卡…":"请先检查后台程序是否可用。"),
                Command("重新检测",async ()=>await Run("status")))));
            return;
        }
        readers.Clear();
        var content=Col();
        content.IsEnabled=!running;
        combatForm=content;
        Add(content);

        Button Tab(string text,bool solo)
        {
            var tab=Click(text,()=>{
                if (currentFight==solo) return;
                currentFight=solo;
                Navigate("combat");
            });
            if (currentFight==solo)
            {
                tab.Foreground=ColorOf(teal);
                tab.Background=ColorOf("#DEEFE9");
                tab.BorderBrush=ColorOf("#5C9A8D");
                tab.FontWeight=FontWeights.Bold;
            }
            tab.Padding=new Thickness(10);
            return tab;
        }
        content.Children.Add(Two(Tab("关卡历练",false),Tab("当前战斗",true)));
        var section=Col(Txt(currentFight?"接手当前战斗":"历练设置",18,ink,true),
            Space(Txt(currentFight?"先进入战斗再启动。使用当前角色，脱战或达到 5 分钟时停止。":
                "从大世界出发，自动传送、寻路、战斗和领奖。未解锁所选难度时停止。",13,muted),6,0,0,18));
        var start=Command(currentFight?"开始战斗":"开始历练",async ()=>{
            var args=ReadParameters();
            if (currentFight)
            {
                await Run("combat",args);
                return;
            }
            string cost=TrainingConfirmation(catalog,args);
            confirmingTraining=true;
            try
            {
                if (MessageBox.Show(this,cost+"\n\n确定开始历练？","确认精力消耗",MessageBoxButton.YesNo,
                        MessageBoxImage.Question,MessageBoxResult.No)!=MessageBoxResult.Yes) return;
            }
            finally { confirmingTraining=false; }
            await Run("training",args,confirmed:true);
        },true);
        if (!currentFight)
            AddTrainingControls(section,catalog,start);

        section.Children.Add(Space(new Border {Height=1,Background=ColorOf("#DFE8E5")},currentFight?0:19,0,0,17));
        section.Children.Add(Txt("战斗动作",15,ink,true));
        var switches=new UniformGrid {Rows=1,Columns=4};
        foreach (var (key,title) in new[] {("auto_parry","自动格挡"),("auto_dodge","自动闪避"),
                                           ("auto_skill","技能 E"),("auto_ultimate","绝技 Q")})
        {
            var box=new CheckBox {Content=title, IsChecked=inputs.GetValueOrDefault(key)!="False"};
            box.Click+=(_,_)=>inputs[key]=box.IsChecked.ToString()!;
            readers[key]=()=>box.IsChecked==true;
            switches.Children.Add(box);
        }
        section.Children.Add(Space(switches,12));
        section.Children.Add(Space(Txt("黄光优先格挡，无法格挡时闪避。红光只闪避。E 与 Q 共用 5 秒间隔。",13,muted),10));
        var note=Txt(currentFight?"仅操作本场战斗，不进本、不领奖。":"精力只够一份时领取 ×1，不足一份时停止。",13,muted);
        section.Children.Add(Space(Pair(Space(note,right:12),start),22));
        content.Children.Add(Space(Panel(section,padding:23),16));
    }

    void AddTrainingControls(StackPanel form, TrainingCatalog catalog, Button start)
    {
        var categories=catalog.Categories.Keys.ToArray();
        var category=categoryBox=new ComboBox {ItemsSource=categories};
        var stage=stageBox=new ComboBox();
        var level=difficultyBox=new ComboBox {ItemsSource=catalog.Tiers};
        category.SelectedIndex=Math.Max(0,Array.IndexOf(categories,inputs.GetValueOrDefault("category")));
        level.SelectedIndex=Math.Max(0,Array.IndexOf(catalog.Tiers,inputs.GetValueOrDefault("tier")));
        string Category()=>(string)category.SelectedItem;
        void LoadStages()
        {
            string name=inputs["category"]=Category();
            var choices=catalog.Categories[name];
            int index=Array.IndexOf(choices,inputs.GetValueOrDefault("stage-"+name));
            stage.ItemsSource=choices;
            stage.SelectedIndex=Math.Max(0,index);
        }
        LoadStages();
        category.SelectionChanged+=(_,_)=>{if(category.SelectedIndex>=0)LoadStages();};
        level.SelectionChanged+=(_,_)=>{if(level.SelectedIndex>=0) inputs["tier"]=(string)level.SelectedItem;};
        stage.SelectionChanged+=(_,_)=>{if(stage.SelectedIndex>=0) inputs["stage-"+Category()]=(string)stage.SelectedItem;};
        readers["category"]=()=>Category();
        readers["stage"]=()=>(string)stage.SelectedItem;
        readers["difficulty"]=()=>level.SelectedIndex+1;
        var selectors=new Grid();
        void Field(string label,ComboBox editor,double weight,int margin)
        {
            AutomationProperties.SetName(editor,label);
            var cell=Space(Col(Txt(label,13,ink,true),Space(editor,7)),right:margin);
            Grid.SetColumn(cell,selectors.ColumnDefinitions.Count);
            selectors.ColumnDefinitions.Add(new(){Width=new GridLength(weight,GridUnitType.Star)});
            selectors.Children.Add(cell);
        }
        Field("分类",category,1,16);
        Field("关卡",stage,1.25,16);
        Field("难度",level,.75,0);
        form.Children.Add(selectors);

        var amount=rewardTarget=new TextBox {Text=inputs.GetValueOrDefault("rewardTarget","2"), Width=78,
            TextAlignment=TextAlignment.Center,FontSize=16,MaxLength=10};
        AutomationProperties.SetName(amount,"目标奖励份数");
        bool Read(out int value) => int.TryParse(amount.Text.Trim(),out value) && value>0;
        readers["target"]=()=>Read(out int n)?n:throw new ArgumentException("请输入正整数份数。");
        Button Step(int delta)
        {
            var b=Click(delta<0?"−":"+",()=>{
                int next=Read(out var n)?(int)Math.Clamp((long)n+delta,1,int.MaxValue):1;
                amount.Text=next.ToString();
            });
            b.Width=b.Height=36;
            b.Padding=new Thickness(0);
            b.FontSize=19;
            AutomationProperties.SetName(b,delta<0?"减少一份":"增加一份");
            return b;
        }
        var minus=Step(-1);
        var plus=Step(1);
        var quantity=Col(Txt("目标奖励份数",13,ink,true),Space(Row(minus,Space(amount,left:6,right:6),plus),7));
        var energy=Txt("",16,teal,true);
        var plan=Txt("",13,muted);
        var estimate=Panel(Col(energy,Space(plan,4)),"#EDF6F2",13);
        var quantityRow=new DockPanel();
        quantityRow.Children.Add(Space(quantity,right:22));
        quantityRow.Children.Add(estimate);
        form.Children.Add(Space(quantityRow,18));
        void UpdateEstimate()
        {
            inputs["rewardTarget"]=amount.Text;
            bool valid=Read(out int n);
            minus.IsEnabled=!valid || n>1;
            plus.IsEnabled=!valid || n<int.MaxValue;
            start.IsEnabled=!busy && valid;
            amount.BorderBrush=ColorOf(valid?"#C4D5D0":"#A03F32");
            energy.Foreground=ColorOf(valid?teal:"#A03F32");
            energy.Text=valid?$"预计消耗 {(long)n*catalog.Price} 精力":"请输入大于 0 的整数";
            plan.Text=valid?$"共 {RewardPlan(n)}":$"每份消耗 {catalog.Price} 精力，优先领取 ×2。";
        }
        amount.TextChanged+=(_,_)=>UpdateEstimate();
        updateCombatEstimate=UpdateEstimate;
        UpdateEstimate();
    }
}
