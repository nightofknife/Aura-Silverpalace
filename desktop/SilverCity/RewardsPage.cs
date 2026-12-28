using System.Text.Json;
using System.Windows.Controls;

namespace Aura.SilverCity;

public partial class MainWindow
{
    readonly Dictionary<string,bool> rewardOptions = new();
    readonly Dictionary<string,TextBlock> rewardResults = new();
    StackPanel? rewardForm;

    void ShowRewardResults(JsonElement response)
    {
        if (!response.TryGetProperty("groups",out var groups)) return;
        foreach (var (key,label) in rewardResults)
            if (groups.TryGetProperty(key,out var item)) label.Text=item.Text("summary");
    }

    void RewardsPage()
    {
        PageTitle("日常奖励收取","从大世界启动。请让游戏窗口保持失焦且未最小化。");
        var form=rewardForm=Col(Txt("选择要收取的奖励",17,ink,true));
        form.IsEnabled=!running;
        foreach (var (key,title,note) in new[] {
            ("daily","日常活跃奖励","先领取城中漫游已完成事项的活跃度，再领取达标的奖励。"),
            ("battle_pass","通行证奖励","先收取侦探行令纪事经验，再领已解锁的等级奖励。不会购买等级。"),
            ("property_income","房产投资收益","收取房产证券和情报收益（冷却 5 分钟），另领到期派遣收益并按原阵容续派。")})
        {
            var box=new CheckBox {Content=title,IsChecked=rewardOptions.GetValueOrDefault(key,true)};
            box.Click+=(_,_)=>rewardOptions[key]=box.IsChecked==true;
            readers[key]=()=>box.IsChecked==true;
            var result=rewardResults[key]=Txt("",13,teal,true);
            form.Children.Add(Space(Pair(box,result),21));
            form.Children.Add(Space(Txt(note,13,muted),6,24));
        }
        var error=Txt("",13,"#A03F32");
        async Task Start(bool preview)
        {
            var args=ReadParameters();
            if (!args.Values.Any(v=>v is true))
            {
                error.Text="请至少选择一类奖励。";
                return;
            }
            error.Text="";
            foreach(var label in rewardResults.Values) label.Text="";
            args["preview"]=preview;
            await Run("rewards",args);
        }
        var buttons=Row(Command("只检查",async ()=>await Start(true)),
                        Space(Command("领取所选奖励",async ()=>await Start(false),true),left:10));
        form.Children.Add(Space(Pair(error,buttons),24));
        Add(Panel(form,padding:24));
        Add(Space(Txt("只检查会读取当前可领状态，不打开游戏菜单。遇到未识别的弹窗时会停止。",13,muted),16));
    }
}
