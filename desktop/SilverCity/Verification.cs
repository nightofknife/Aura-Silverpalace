using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace Aura.SilverCity;

public partial class MainWindow
{
    // Runs only on an explicit diagnostic launch. No game requests or input.
    async Task VerifyInterface()
    {
        var output=verify!;
        try
        {
            var report=await worker.Request("check");
            if (report.Text("type")!="result" || worker.Stages.Length!=23)
                throw new InvalidOperationException(report.ToString());
            Hint.Text = report.Text("message");
            SetConnection(false, "离线检查期间不连接游戏。", "离线检查");
            async Task SavePage(string name)
            {
                UpdateLayout();
                await Dispatcher.Yield(DispatcherPriority.Background);
                var visual=(FrameworkElement)Content;
                var image=new RenderTargetBitmap((int)visual.ActualWidth,(int)visual.ActualHeight,96,96,PixelFormats.Pbgra32);
                image.Render(visual);
                var encoder=new PngBitmapEncoder();
                encoder.Frames.Add(BitmapFrame.Create(image));
                using var screen=File.Create(Path.Combine(output,name+".png"));
                encoder.Save(screen);
            }
            var modes=new List<object>();
            object? caseReview=null;
            foreach(var id in menu.Keys)
            {
                int length=id=="coffee"?3:id=="vine"?4:id=="combat"?3:1;
                for(int i=0;i<length;i++)
                {
                    if(id is "coffee" or "vine")selectedMode[id=="coffee"]=i;
                    if(id=="combat")currentFight=i==2;
                    Navigate(id);
                    if (id=="rewards")
                    {
                        var parameters=ReadParameters();
                        if (parameters.Count!=3 || new[]{"daily","battle_pass","property_income"}
                            .Any(key=>parameters.GetValueOrDefault(key) is not true))
                            throw new InvalidOperationException("日常奖励的默认选项不完整。");
                        modes.Add(new {id,i,parameters});
                        SetBusy(true,true);
                        if (rewardForm!.IsEnabled || !Stop.IsEnabled || actions.Any(b=>b.IsEnabled))
                            throw new InvalidOperationException("奖励收取期间表单未锁定。");
                        SetBusy(false,false);
                        ShowRewardResults(JsonSerializer.SerializeToElement(new { groups=new {
                            daily=new {summary="活跃度 20，可领 2 项、1 档"},
                            battle_pass=new {summary="37 级，可领 3 项纪事、0 份奖励"},
                            property_income=new {summary="房产 88952，情报 3576"} }}));
                        if(rewardResults.Values.Any(t=>t.Text.Length==0))
                            throw new InvalidOperationException("奖励检查结果未显示。");
                        await SavePage("rewards-preview-example");
                        foreach(var label in rewardResults.Values) label.Text="";
                    }
                    if(id is "coffee" or "vine")
                    {
                        var parameters=ReadParameters();
                        var confirm=ConfirmText(id,parameters);
                        if((confirm!=null)!=(id=="coffee"&&i==1 || id=="vine"&&i==2))
                            throw new InvalidOperationException("确认消耗逻辑不匹配。");
                        modes.Add(new {id,i,parameters,confirm});
                    }
                    if(id=="combat")
                    {
                        var catalog=worker.Training ?? throw new InvalidOperationException("缺少历练目录");
                        if (i==0)
                        {
                            if (catalog.Categories.Where(p=>p.Key!=TrainingCatalog.CaseReview).Sum(p=>p.Value.Length)!=24 ||
                                catalog.Tiers.Length!=6 ||
                                catalog.Price!=30 || (int)ReadParameters()["target"]!=2)
                                throw new InvalidOperationException("历练目录或默认值错误");
                            var legacy=TrainingCatalog.Parse(JsonSerializer.SerializeToElement(new {
                                categories=catalog.Categories, tiers=catalog.Tiers, price=catalog.Price
                            }));
                            if (legacy.Categories.Values.Sum(v=>v.Length)!=24 ||
                                legacy.RuleFor("手法积累")!=new TrainingRule(30,2,int.MaxValue,1,true))
                                throw new InvalidOperationException("旧版历练目录未按普通关卡处理");
                        }
                        if (i==1)
                        {
                            foreach (var (category,stages) in catalog.Categories)
                            {
                                categoryBox!.SelectedItem=category;
                                foreach (var stage in stages)
                                {
                                    stageBox!.SelectedItem=stage;
                                    var a=ReadParameters();
                                    if (!Equals(a["stage"],stage)||!Equals(a["category"],category))
                                        throw new InvalidOperationException("关卡联动错误");
                                }
                            }
                            categoryBox!.SelectedItem="手法积累";
                            stageBox!.SelectedItem="英雄的道路";
                            difficultyBox!.SelectedIndex=2;
                            var start=actions.Single();
                            foreach (var value in new[]{"","0","-1","1.5","abc","2147483648"})
                            {
                                rewardTarget!.Text=value;
                                SetBusy(true,false);
                                SetBusy(false,false);
                                if(start.IsEnabled)throw new InvalidOperationException("无效份数可以启动");
                            }
                            foreach (var n in new[]{1,2,8,3})
                            {
                                rewardTarget!.Text=n.ToString();
                                var a=ReadParameters();
                                var message=TrainingConfirmation(catalog,a);
                                if (!start.IsEnabled || !message.Contains($"{n*30} 精力") ||
                                    !message.Contains($"预计 {(n+1)/2} 场") ||
                                    message.Contains("×2")!=(n>=2) ||
                                    (n==3 && !message.Contains("最后领取 ×1")))
                                    throw new InvalidOperationException("奖励份数或精力确认错误");
                            }
                            if (catalog.Categories.ContainsKey(TrainingCatalog.CaseReview))
                            {
                                var ordinary=ReadParameters();
                                categoryBox.SelectedItem=TrainingCatalog.CaseReview;
                                if (catalog.RuleFor(TrainingCatalog.CaseReview)!=new TrainingRule(60,1,3,2,false) ||
                                    stageBox.SelectedItem as string!="告别与焚毁" || difficultyBox.SelectedIndex!=1 ||
                                    rewardTarget!.Text!="1" || skillBox!.IsEnabled || skillBox.IsChecked!=false)
                                    throw new InvalidOperationException("重案回顾默认设置或技能限制错误");
                                foreach (int n in new[]{1,2,3})
                                {
                                    rewardTarget.Text=n.ToString();
                                    var a=ReadParameters();
                                    var message=TrainingConfirmation(catalog,a);
                                    if (!start.IsEnabled || (int)a["target"]!=n || (int)a["difficulty"]!=2 ||
                                        a["auto_skill"] is not false || !message.Contains($"预计 {n} 场，每场领取 ×1") ||
                                        !message.Contains($"最多消耗 {n*60} 精力") || message.Contains("×2") ||
                                        !message.Contains("周奖励次数") || !message.Contains("不开启游戏内辅助") ||
                                        new[]{"auto_parry","auto_dodge","auto_ultimate"}.Any(k=>!Equals(a[k],ordinary[k])))
                                        throw new InvalidOperationException("重案回顾场数、费用或战斗开关错误");
                                    if (n==1)
                                    {
                                        caseReview=new {parameters=a,confirm=message};
                                        await SavePage("combat-case-review");
                                    }
                                }
                                rewardTarget.Text="4";
                                SetBusy(true,false);
                                SetBusy(false,false);
                                if (start.IsEnabled) throw new InvalidOperationException("超过每周上限仍能启动");
                                rewardTarget.Text="1";
                                difficultyBox.SelectedIndex=0;
                                if ((int)ReadParameters()["difficulty"]!=1)
                                    throw new InvalidOperationException("重案回顾难度不能切换");
                                categoryBox.SelectedItem=ordinary["category"];
                                var restored=ReadParameters();
                                if (!skillBox.IsEnabled || !start.IsEnabled || ordinary.Any(p=>!Equals(restored[p.Key],p.Value)))
                                    throw new InvalidOperationException("普通历练设置未恢复");
                            }
                            SetBusy(true,true);
                            if (combatForm!.IsEnabled || !Stop.IsEnabled)
                                throw new InvalidOperationException("历练运行时未正确锁定表单");
                            SetBusy(false,false);
                        }
                        var parameters=ReadParameters();
                        string? confirm=currentFight?null:TrainingConfirmation(catalog,parameters);
                        if (currentFight && (parameters.Count!=4 || parameters.ContainsKey("target") ||
                                             skillBox!.IsEnabled==false || parameters["auto_skill"] is not true))
                            throw new InvalidOperationException("当前战斗不能包含付费参数");
                        modes.Add(new {id,i,parameters,confirm});
                    }
                    await SavePage($"{id}-{i}");
                    if(id=="combat" && i==1)
                    {
                        double width=Width;
                        Width=MinWidth;
                        await SavePage("combat-compact");
                        Width=width;
                    }
                }
            }
            File.WriteAllText(Path.Combine(output,"review.json"),JsonSerializer.Serialize(new { report,modes,caseReview }));
            Application.Current.Shutdown(0);
        }
        catch (Exception ex)
        {
            File.WriteAllText(Path.Combine(output,"failure.txt"),ex.ToString());
            Application.Current.Shutdown(1);
        }
    }
}
