using System.IO;
using System.Windows;
using System.Windows.Controls;

namespace Aura.SilverCity;

public partial class MainWindow
{
    Action? updateAssist;
    int assistRevision;

    object AssistArgs()=>new {auto_dodge=options.AssistDodge,auto_parry=options.AssistParry};

    static string AssistSelection(bool dodge,bool parry)=>(dodge,parry) switch
    {
        (true,true)=>"闪避与弹反", (true,false)=>"仅闪避", (false,true)=>"仅弹反", _=>"仅观察"
    };

    void ChangeAssist()
    {
        if(work.Active && work.Command=="assist" && !stopping)
        {
            try { worker.UpdateAssist(work.RunId,++assistRevision,AssistArgs()); }
            catch(IOException ex)
            {
                RequestStop();
                Hint.Text=ex.Message+" 未确认新设置，已请求停止。";
            }
        }
        SaveOptions();
        updateAssist?.Invoke();
    }

    void AssistPage()
    {
        PageTitle("战斗辅助","你控制移动、镜头和进攻。脱战后自动等待下一场。");
        var dodge=Toggle("自动闪避","躲避红光。弹反关闭或不可用时，也尝试躲避黄光。",
            options.AssistDodge,v=>{options.AssistDodge=v;ChangeAssist();});
        var parry=Toggle("自动弹反","黄光优先弹反。只开此项时，红光由你处理。",
            options.AssistParry,v=>{options.AssistParry=v;ChangeAssist();});
        var form=Col(SprigHeading("防御动作"),Space(dodge,24),Space(Divider(),12,0,0,12),parry,
            Space(Txt("两项可随时单独切换，设置会保存在本机。",13,muted),24));
        var status=Txt("",21,teal,true);
        var description=Txt("",14,muted);
        var counts=Txt("",14,teal,true);
        var start=Click("开启辅助",async ()=>{
            if(work.Active && work.Command=="assist"){RequestStop();return;}
            if(busy || ExplainInvalidOrder())return;
            assistRevision=0;
            await Run("assist",AssistArgs());
        },true);
        var summary=Col(SprigHeading("辅助状态"),Space(status,15),Space(description,10),
                        Space(counts,14),Space(start,20));
        Add(Split(Panel(form),Panel(summary,Willow.Wash),breakpoint:780));
        Add(Space(Panel(Col(Txt("开始前",16,teal,true),
            Space(Txt("请先关闭游戏内的「进攻辅助」和「辅助化解」。移动和普攻时仍可辅助防御。",14,muted),9),
            Space(Txt("切换窗口不会中断辅助。打开菜单时等待，回到战斗后继续。按 Esc 或点击「停止辅助」可结束。",14,muted),6)),padding:18),16));
        updateAssist=()=>{
            bool active=work.Active && work.Command=="assist";
            var last=work.Assist;
            int? applied=last.Number("revision");
            bool ready=active && applied!=null;
            bool pending=ready && applied!=assistRevision;
            dodge.IsEnabled=parry.IsEnabled=!busy || ready && !stopping;
            start.IsEnabled=!busy || active && !stopping;
            start.Content=active?(stopping?"正在停止":"停止辅助"):"开启辅助";
            string selection=ready?AssistSelection(last.Flag("auto_dodge"),last.Flag("auto_parry"))
                :AssistSelection(options.AssistDodge,options.AssistParry);
            status.Text=active?(stopping?"正在停止":!ready?"正在连接":pending?"正在应用设置":selection)
                :"未开启  ·  "+selection;
            description.Text=active?(pending?"正在等待后台确认开关状态。":work.Message)
                :work.Command=="assist" && work.HasRun?work.Message
                :busy?"当前任务结束后即可开启。":"开启后可以切换页面，辅助会持续运行。";
            var sent=last.Field("sent");
            counts.Text=$"已发送  ·  闪避 {sent.Number("dodge")??0} 次    弹反 {sent.Number("parry")??0} 次";
            counts.Visibility=work.Command=="assist" && work.HasRun?Visibility.Visible:Visibility.Collapsed;
        };
        updateAssist();
    }
}
