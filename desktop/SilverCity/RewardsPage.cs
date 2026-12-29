using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation;

namespace Aura.SilverCity;

public partial class MainWindow
{
    static readonly Dictionary<string,string> RewardTitles = new()
    {
        ["property_income"]="房产投资收益", ["daily"]="日常活跃奖励", ["battle_pass"]="通行证奖励",
        ["income"]="证券和情报收益", ["dispatch"]="领取并续派", ["buy_property"]="购买地产",
        ["mission"]="领取任务活跃度", ["tier"]="领取活跃档位奖励",
        ["events"]="领取纪事经验", ["levels"]="领取等级奖励"
    };
    static readonly Dictionary<string,string> RewardDefaults = new()
    {
        ["group_order"]="property_income,daily,battle_pass",
        ["property_order"]="income,dispatch,buy_property",
        ["daily_order"]="mission,tier", ["battle_pass_order"]="events,levels"
    };
    static string StepOrderKey(string group)=>group=="property_income"?"property_order":group+"_order";

    static string[] RewardKeys(string field,string? saved)
    {
        var defaults=RewardDefaults[field].Split(',');
        var keys=saved?.Split(',');
        return keys!=null && keys.Length==defaults.Length && defaults.ToHashSet().SetEquals(keys)?keys:defaults;
    }

    readonly Dictionary<string,TextBlock> rewardResults = new();
    StackPanel? rewardForm;
    Expander? estateDetails;
    TextBlock? estateList;
    JsonElement rewardSnapshot;

    void ShowRewardResults(JsonElement response)
    {
        if(response.Field("groups").ValueKind!=JsonValueKind.Object)return;
        rewardSnapshot=response;
        var groups=response.Field("groups");
        foreach (var (key,label) in rewardResults)
            label.Text=groups.TryGetProperty(key,out var item)?item.Text("summary"):"未检查";
        if(estateDetails==null || estateList==null)return;
        var purchase=groups.Field("property_income").Field("purchase");
        var properties=purchase.Field("properties");
        estateDetails.Visibility=properties.ValueKind==JsonValueKind.Array?Visibility.Visible:Visibility.Collapsed;
        if(properties.ValueKind!=JsonValueKind.Array)return;
        var receipts=purchase.Field("receipts");
        var bought=receipts.ValueKind==JsonValueKind.Array
            ?receipts.EnumerateArray().Select(r=>r.Number("id")).ToHashSet():new HashSet<int?>();
        estateList.Text=string.Join("\n",properties.EnumerateArray().Select(row=>{
            var state=bought.Contains(row.Number("id"))?"本次购入":row.Text("reason");
            string title=(row.Number("kind")==3?"地标 · ":"")+row.Text("name");
            return $"{title}   {state}   {row.Number("price"):#,0} {row.Text("unit")}";
        }));
    }

    void RewardsPage()
    {
        PageTitle("日常奖励","按从上到下的顺序执行。箭头只调整同一层级，设置自动保存。");
        var enabled=options.RewardEnabled??=new();
        var saved=options.RewardOrder??=new();
        var order=RewardDefaults.Keys.ToDictionary(k=>k,k=>RewardKeys(k,saved.GetValueOrDefault(k)));
        var list=Col();
        var summary=Col();
        var form=rewardForm=Col(SprigHeading("执行顺序"),Space(list,10));
        form.IsEnabled=!running;
        foreach(var field in order.Keys)
            readers[field]=()=>string.Join(",",order[field]);
        foreach(var group in order["group_order"])
        {
            readers[group]=()=>enabled.GetValueOrDefault(group,true);
            foreach(var step in order[StepOrderKey(group)])
                readers[step]=()=>enabled.GetValueOrDefault(group,true) && enabled.GetValueOrDefault(step,true);
        }

        Button MoveButton(string field,int index,int delta)
        {
            var keys=order[field];
            int next=index+delta;
            string label=(delta<0?"上移":"下移")+RewardTitles[keys[index]];
            var b=Bare(delta<0?"↑":"↓",()=>
            {
                if(next<0 || next>=keys.Length)return;
                (keys[next],keys[index])=(keys[index],keys[next]);
                saved[field]=string.Join(",",keys);
                SaveOptions();
                Draw();
            });
            b.IsEnabled=next>=0 && next<keys.Length;
            b.Width=33;
            b.Padding=new Thickness(4,3,4,3);
            b.FontSize=17;
            b.ToolTip=label;
            AutomationProperties.SetName(b,label);
            return b;
        }

        FrameworkElement Entry(string field,int index,StackPanel? children=null)
        {
            string key=order[field][index],title=RewardTitles[key];
            bool active=enabled.GetValueOrDefault(key,true);
            var box=Toggle(title,"",active,v=>
            {
                enabled[key]=v;
                if(children!=null)children.IsEnabled=v;
                SaveOptions();
            });
            box.Content=Txt(title,children==null?14:15,children==null?ink:teal,children!=null);
            if(children!=null)children.IsEnabled=active;
            var arrows=Row(MoveButton(field,index,-1),MoveButton(field,index,1));
            return Pair(box,Space(arrows,left:12));
        }

        void Draw()
        {
            list.Children.Clear();
            summary.Children.Clear();
            summary.Children.Add(SprigHeading("最近检查与执行结果"));
            rewardResults.Clear();
            var groups=order["group_order"];
            for(int i=0;i<groups.Length;i++)
            {
                string group=groups[i],field=StepOrderKey(group);
                var children=Col();
                if(i>0)list.Children.Add(Divider());
                list.Children.Add(Entry("group_order",i,children));
                for(int j=0;j<order[field].Length;j++)children.Children.Add(Entry(field,j));
                list.Children.Add(Space(children,left:25));
                var result=rewardResults[group]=Txt("等待检查",14,teal,true);
                result.TextWrapping=TextWrapping.Wrap;
                summary.Children.Add(Space(Col(Txt(RewardTitles[group],13,muted),Space(result,6)),21));
                if(group=="property_income")
                {
                    estateList=Txt("",13);
                    estateList.TextWrapping=TextWrapping.Wrap;
                    estateList.LineHeight=26;
                    estateDetails=new Expander{Header="地产清单与购置条件",Visibility=Visibility.Collapsed,
                        Content=new ScrollViewer{Content=estateList,MaxHeight=250,VerticalScrollBarVisibility=ScrollBarVisibility.Auto}};
                    summary.Children.Add(Space(estateDetails,12));
                }
            }
            ShowRewardResults(rewardSnapshot);
        }
        Draw();
        var error=Txt("",13,Willow.Wine);
        async Task Start(bool preview)
        {
            var args=ReadParameters();
            if (!order["group_order"].Any(group=>order[StepOrderKey(group)].Any(step=>args[step] is true)))
            {
                error.Text="请至少开启一个大类及其子项。";
                return;
            }
            error.Text="";
            if(ExplainInvalidOrder())return;
            args["preview"]=preview;
            StartupInfo? approval=null;
            if(!preview && args["buy_property"] is true)
            {
                approval=ConfirmTask("将按当前排序，用证券和古董币购买符合条件的地产，包括住宅。每种货币从低价买起，不预留余额。\n\n确定执行所选任务？",
                    "确认购买地产",MessageBoxImage.Warning);
                if(approval==null)return;
            }
            await Run("rewards",args,approved:approval);
        }
        var buttons=Row(Command("只检查",async ()=>await Start(true)),
                        Space(Command("执行所选任务",async ()=>await Start(false),true),left:10));
        form.Children.Add(Space(Info("只检查不会领取或购买。购买地产会使用证券和古董币，领取并续派会沿用原阵容。"),24));
        form.Children.Add(Space(Pair(error,buttons),21));
        Add(Split(Panel(form),Panel(summary,Willow.Wash),breakpoint:852));
    }
}
