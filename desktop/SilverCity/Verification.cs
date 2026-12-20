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
            foreach(var id in menu.Keys)
            {
                int length=id=="coffee"?3:id=="vine"?4:id=="combat"?3:1;
                for(int i=0;i<length;i++)
                {
                    if(id is "coffee" or "vine")selectedMode[id=="coffee"]=i;
                    if(id=="combat")currentFight=i==2;
                    Navigate(id);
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
                            if (catalog.Categories.Values.Sum(v=>v.Length)!=24 || catalog.Tiers.Length!=6 ||
                                catalog.Price!=30 || (int)ReadParameters()["target"]!=2)
                                throw new InvalidOperationException("历练目录或默认值错误");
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
                            SetBusy(true,true);
                            if (combatForm!.IsEnabled || !Stop.IsEnabled)
                                throw new InvalidOperationException("历练运行时未正确锁定表单");
                            SetBusy(false,false);
                        }
                        var parameters=ReadParameters();
                        string? confirm=currentFight?null:TrainingConfirmation(catalog,parameters);
                        if (currentFight && (parameters.Count!=4 || parameters.ContainsKey("target")))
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
            File.WriteAllText(Path.Combine(output,"review.json"),JsonSerializer.Serialize(new { report,modes }));
            Application.Current.Shutdown(0);
        }
        catch (Exception ex)
        {
            File.WriteAllText(Path.Combine(output,"failure.txt"),ex.ToString());
            Application.Current.Shutdown(1);
        }
    }
}
