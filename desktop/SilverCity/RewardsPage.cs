using System.Text.Json;
using System.Windows.Controls;

namespace Aura.SilverCity;

public partial class MainWindow
{
    readonly Dictionary<string,bool> rewardOptions = new();
    readonly Dictionary<string,TextBlock> rewardResults = new();
    StackPanel? rewardForm;
    JsonElement rewardSnapshot;

    void ShowRewardResults(JsonElement response)
    {
        if(response.Field("groups").ValueKind!=JsonValueKind.Object)return;
        rewardSnapshot=response;
        var groups=response.Field("groups");
        foreach (var (key,label) in rewardResults)
            label.Text=groups.TryGetProperty(key,out var item)?item.Text("summary"):"未检查";
    }

    void RewardsPage()
    {
        PageTitle("日常奖励","从大世界启动，保持游戏失焦且未最小化。");
        var form=rewardForm=Col(SprigHeading("收取范围"));
        var summary=Col(SprigHeading("最近检查与收取"));
        form.IsEnabled=!running;
        foreach (var (key,title,note) in new[] {
            ("daily","日常活跃奖励","先领取城中漫游已完成事项的活跃度，再领取达标的奖励。"),
            ("battle_pass","通行证奖励","先收取侦探行令纪事经验，再领已解锁的等级奖励。不会购买等级。"),
            ("property_income","房产投资收益","收取房产证券和情报收益（冷却 5 分钟），另领到期派遣收益并按原阵容续派。")})
        {
            var box=Toggle(title,note,rewardOptions.GetValueOrDefault(key,true),v=>rewardOptions[key]=v);
            readers[key]=()=>box.IsChecked==true;
            var result=rewardResults[key]=Txt("等待检查",14,teal,true);
            summary.Children.Add(Space(Col(Txt(title,13,muted),Space(result,6)),21));
            form.Children.Add(Space(box,22,0,0,5));
        }
        ShowRewardResults(rewardSnapshot);
        var error=Txt("",13,Willow.Wine);
        async Task Start(bool preview)
        {
            var args=ReadParameters();
            if (!args.Values.Any(v=>v is true))
            {
                error.Text="请至少选择一类奖励。";
                return;
            }
            error.Text="";
            if(ExplainInvalidOrder())return;
            args["preview"]=preview;
            await Run("rewards",args);
        }
        var buttons=Row(Command("只检查",async ()=>await Start(true)),
                        Space(Command("领取所选奖励",async ()=>await Start(false),true),left:10));
        form.Children.Add(Space(Info("只检查会读取当前可领状态，不打开游戏菜单。领取时遇到未识别的弹窗会停止。"),24));
        form.Children.Add(Space(Pair(error,buttons),21));
        Add(Split(Panel(form),Panel(summary,Willow.Wash),breakpoint:852));
    }
}
