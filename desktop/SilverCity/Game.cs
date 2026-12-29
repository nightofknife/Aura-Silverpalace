using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation;

namespace Aura.SilverCity;

public partial class MainWindow
{
    readonly Dictionary<bool,int> selectedMode = new() {{true,0},{false,0}};
    readonly Dictionary<string,string> inputs = new();
    readonly Dictionary<string,Func<object>> readers = new();
    static readonly string[] CoffeeModes = ["自动打关","自动刷任务","峰值营业刷分"];
    static readonly string[] VineModes = ["通关模式","单局模式","领奖模式","继续存档"];
    static readonly string[] Stages = ["第 1 关    入门指南","第 2 关    小杯、中杯、大杯？","第 3 关    奶与咖的交织",
        "第 4 关    苦中亦有甜","第 5 关    大胆的新尝试","第 6 关    一点小小的挑战","第 7 关    理论与实践"];

    Action? updateGameEstimate;

    void Game(bool coffee)
    {
        PageTitle(coffee ? "咖啡工坊" : "红藤秘弈",coffee ?
            "从大世界或选关页启动，结束后返回大世界。" :
            "从大世界或活动页启动，结束后返回大世界。");
        var titles=coffee?CoffeeModes:VineModes;
        var mode=selectedMode[coffee];
        var tabs = new Grid();
        var tabButtons = new List<Button>();
        var form=Col();
        var hint=Txt("",13,muted);
        var overview=Col();
        var error=Txt("",13,"#A03F32");
        var start=Command("开始任务",async ()=>
        {
            error.Text="";
            if(ExplainInvalidOrder())return;
            try
            {
                var args = ReadParameters();
                var command = coffee ? "coffee" : mode==3 ? "resume":"vine";
                string? cost=ConfirmText(command,args);
                var approval=cost==null?null:ConfirmTask(cost+"\n\n确定开始本次任务？","确认消耗空闲行程");
                if(cost==null || approval!=null)await Run(command,args,approved:approval);
            }
            catch (ArgumentException ex) {error.Text=ex.Message;}
        },true);
        for(int i=0;i<titles.Length;i++)
        {
            int index=i;
            var tab=Click(titles[index],()=>{mode=selectedMode[coffee]=index;Draw();});
            tab.Padding=new Thickness(4,10,4,10);
            tabs.ColumnDefinitions.Add(new());
            Grid.SetColumn(tab,i);
            tabs.Children.Add(Space(tab,right:i==titles.Length-1?0:8));
            tabButtons.Add(tab);
        }
        Add(tabs);
        var instructions=Info((coffee?"刷任务会在每次开始前核对费用，无法确认结算时停止。":
            "自动续打只处理本次任务中已确认的失败局。已有存档请使用「继续存档」。")+
            "请让游戏窗口保持失焦且未最小化。");
        var body=Col(form,Space(error,4),Space(instructions,22));
        var estimate=new DockPanel{MinHeight=305};
        DockPanel.SetDock(start,Dock.Bottom);
        estimate.Children.Add(Space(start,20));
        estimate.Children.Add(Col(SprigHeading("本次安排"),Space(overview,21),Space(hint,20)));
        Add(Space(Split(Panel(body),Panel(estimate,Willow.Wash),breakpoint:848),16));
        Draw();
        void RefreshEstimate()
        {
            overview.Children.Clear();
            error.Text="";
            start.IsEnabled=!busy;
            try
            {
                var a=ReadParameters();
                int times=a.TryGetValue("times",out var n)?(int)n:0;
                bool peak=coffee && mode==2;
                string count=times==0?"不限次数":$"{times} 次";
                bool paid=ConfirmText(coffee?"coffee":"vine",a)!=null;
                string amount=!paid?"跳过奖励":peak?"最多 100 点":coffee?"按实际费用":
                    times==0?$"每次 {5*(int)a["copies"]} 点":$"最多 {(long)times*5*(int)a["copies"]} 点";
                overview.Children.Add(Txt(amount,amount.Length>10?19:25,teal,true));
                overview.Children.Add(CaptionValue("空闲行程",paid?"领奖时消耗":"不消耗"));
                if(a.TryGetValue("stage",out var stage))overview.Children.Add(CaptionValue("关卡",stage.ToString()!));
                if(a.ContainsKey("times"))overview.Children.Add(CaptionValue("计划领取",count));
                if(a.TryGetValue("copies",out var copies))overview.Children.Add(CaptionValue("每次领取",copies+" 份"));
                if(peak)overview.Children.Add(CaptionValue("本局目标",a["metric"]+"  "+a["target"]));
                if(!coffee && mode!=3)overview.Children.Add(CaptionValue("自动续打",a["auto_retry"] is true?"开启":"关闭"));
                if(!coffee && mode==3)overview.Children.Add(CaptionValue("继续存档","一局"));
                hint.Text=paid?times==0&&!peak?"持续进行，直到行程不足或手动停止。开始前会再次确认。":
                    "开始前将再次核对本次消耗。":"本次任务不领取额外奖励。";
            }
            catch(ArgumentException e)
            {
                error.Text=e.Message;hint.Text="请检查任务参数。";start.IsEnabled=false;
            }
        }
        void Draw()
        {
            readers.Clear();
            form.Children.Clear();
            error.Text="";
            for (int i=0;i<titles.Length;i++)
            {
                bool chosen=i==mode;
                tabButtons[i].Foreground=ColorOf(chosen?teal:muted);
                tabButtons[i].Background=ColorOf(chosen?Willow.Selected:Willow.Paper);
                tabButtons[i].BorderBrush=ColorOf(chosen?Willow.Gold:Willow.Rule);
                tabButtons[i].FontWeight=chosen?FontWeights.Bold:FontWeights.Normal;
            }
            string summary=coffee?mode switch {
                0=>"逐关检查已解锁的日常营业，只补打未满三星的关卡。",
                1=>"重复指定关卡，成功领取奖励计一次，行程不足时停止。",
                _=>"按单局成功单量或经营评分冲刺。达到目标后主动结束并按选择结算。"
            }:mode switch {
                0=>"按关卡编号挑战已解锁且尚未通过的关卡，跳过竞秘奖励。",
                1=>"挑战指定关卡，可以重复已通过的关卡。结算时跳过奖励。",
                2=>"打满指定关卡后按份数领奖。未打满的对局不扣费，也不占领奖次数。",
                _=>"从大世界、活动页或存档对应的选关页继续一局，跳过奖励。没有存档时停止。"
            };
            form.Children.Add(SprigHeading(titles[mode]));
            form.Children.Add(Space(Txt(summary,14,muted),8,0,0,19));
            bool spend = coffee ? mode==1 : mode==2;
            start.Content = !coffee && mode==3 ? "继续存档" : "开始任务";
            updateGameEstimate=RefreshEstimate;
            if(!coffee && mode==3){RefreshEstimate();return;}
            readers["mode"]=()=>titles[mode];
            string storeKey(string key)=>$"{coffee}-{mode}-{key}";
            void Field(string name,FrameworkElement editor,string tip)
            {
                var label=Txt(name,14,ink,true);label.Width=101;
                editor.Width=198;
                AutomationProperties.SetName(editor,name);
                var detail=Space(Txt(tip,13,muted),left:16);
                var row=new DockPanel();
                row.Children.Add(label);row.Children.Add(editor);row.Children.Add(detail);
                form.Children.Add(Space(row,5,0,0,8));
            }
            ComboBox Choose(string key,string title,string[] values,string tip,Func<int,object>? convert=null)
            {
                var c = new ComboBox { ItemsSource=values };
                int index=inputs.TryGetValue(storeKey(key),out var old)?Array.IndexOf(values,old):0;
                c.SelectedIndex=Math.Max(0,index);
                c.SelectionChanged+=(_,_)=>{if(c.SelectedIndex>=0)inputs[storeKey(key)]=values[c.SelectedIndex];RefreshEstimate();};
                readers[key]=()=>convert==null ? values[c.SelectedIndex]:convert(c.SelectedIndex);
                Field(title,c,tip);
                return c;
            }
            void Number(string key,string title,int initial,int min,int max,string tip)
            {
                var t=new TextBox {Text=inputs.GetValueOrDefault(storeKey(key),initial.ToString())};
                t.TextChanged+=(_,_)=>{inputs[storeKey(key)]=t.Text;RefreshEstimate();};
                readers[key]=()=>
                {
                    if(!int.TryParse(t.Text.Trim(),out int value)||value<min||value>max)
                    {
                        throw new ArgumentException(max==int.MaxValue?$"{title}须为不小于 {min} 的整数。":$"{title}须为 {min} 至 {max} 之间的整数。");
                    }
                    return value;
                };
                Field(title,t,tip);
            }
            if(coffee && mode==1)
                Choose("stage","营业关卡",Stages,"按选关页实际费用结算。",i=>i+1);
            if(!coffee && mode!=0)
            {
                var ids=worker.Stages.Length>0?worker.Stages:Enumerable.Range(101,8).Concat(
                    Enumerable.Range(2,5).SelectMany(i=>Enumerable.Range(i*100+1,3))).ToArray();
                Choose("stage","挑战关卡",ids.Select(x=>x.ToString()).ToArray(),"仅挑战已解锁关卡。",i=>ids[i]);
            }
            if(spend)Number("times","领奖次数",1,0,int.MaxValue,"填 0 持续运行，直到行程不足或手动停止。");
            if(coffee && mode==2)
            {
                Choose("metric","目标类型",["单量","分数"],"以本局成绩为准，不跨局累加。");
                Number("target","目标值",100,1,int.MaxValue,"目标过低可能导致营业失败。");
                Choose("settlement","达标结算",["退出","领取"],"领取时按页面满选份数结算。");
            }
            if(!coffee)
            {
                if(spend)Number("copies","每局份数",1,1,100,"每份消耗 5 点空闲行程。");
                var check=Toggle("自动续打","未打满时从本关第一轮重开，不限重试次数。",
                    inputs.GetValueOrDefault(storeKey("auto_retry"))=="True",v=>{
                        inputs[storeKey("auto_retry")]=v.ToString();RefreshEstimate();
                    });
                readers["auto_retry"]=()=>check.IsChecked==true;
                form.Children.Add(Space(check,11,0,0,5));
            }
            RefreshEstimate();
        }
    }

    Dictionary<string,object> ReadParameters()=>readers.ToDictionary(pair=>pair.Key,pair=>pair.Value());

    static string? ConfirmText(string command, Dictionary<string,object> a)
    {
        if (!a.TryGetValue("mode",out var mode)) return null;
        if (Equals(mode,"峰值营业刷分") && Equals(a["settlement"],"领取"))
            return $"峰值营业按{a["metric"]}达到 {a["target"]} 后按满选份数领取，最多消耗 100 点空闲行程。";
        if (!Equals(mode,"领奖模式")&&!Equals(mode,"自动刷任务")) return null;
        int times=(int)a["times"];
        string count=times==0?"不限局数，直到行程不足或手动停止":$"领取 {times} 次";
        if (command=="coffee") return $"咖啡工坊第 {a["stage"]} 关，{count}。每次按关卡实际费用扣除空闲行程。";
        int cost=5*(int)a["copies"];
        return $"红藤秘弈第 {a["stage"]} 关，{count}。每次领取 {a["copies"]} 份，消耗 {cost} 点空闲行程。"+
            (times==0?"":$"合计最多 {(long)cost*times} 点。");
    }
}
