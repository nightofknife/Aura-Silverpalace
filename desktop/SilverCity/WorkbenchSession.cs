using System.ComponentModel;
using System.Text.Json;

namespace Aura.SilverCity;

internal enum RunState { Idle, Running, Stopping, Stopped, Complete, Partial, Failed, Review }
internal sealed record WorkEvent(DateTime Time, string Phase, string Message);
internal sealed record TrainingRound(int Number, int Multiplier, int Energy);

// UI-thread model, independent of which page is currently mounted. Only the
// active request may advance it. Numbers come from snapshots, never log text.
internal sealed class WorkbenchSession : INotifyPropertyChanged
{
    public event PropertyChangedEventHandler? PropertyChanged;
    public string Command { get; private set; } = "";
    public string Title { get; private set; } = "";
    public string RunId { get; private set; } = "";
    public string Step { get; private set; } = "";
    public string Phase { get; private set; } = "";
    public string Message { get; private set; } = "";
    public RunState State { get; private set; }
    public bool Active => State is RunState.Running or RunState.Stopping;
    public bool HasRun => State!=RunState.Idle;
    public string StateText => State switch
    {
        RunState.Running when Command=="auto_play" && Phase=="waiting" => "等待恢复",
        RunState.Running => Command is "growth" or "auto_play" ? "托管中" : "运行中",
        RunState.Stopping => "正在停止",
        RunState.Stopped => "已停止",
        RunState.Complete => "已完成",
        RunState.Partial => "部分完成",
        RunState.Review => "待核对",
        RunState.Failed => "未完成",
        _ => "空闲"
    };

    public JsonElement Arguments { get; private set; }
    public JsonElement Last { get; private set; }
    public JsonElement Materials { get; private set; }
    public JsonElement Map { get; private set; }
    public JsonElement Markers { get; private set; }
    public JsonElement Training { get; private set; }
    public JsonElement Budget { get; private set; }
    public JsonElement Growth { get; private set; }
    public JsonElement Groups { get; private set; }
    public JsonElement Assist { get; private set; }
    public JsonElement AutoPlay { get; private set; }
    public string AutoSummary { get; private set; } = "";
    public int? PointId { get; private set; }
    public string Material { get; private set; } = "";
    public int PendingEnergy { get; private set; }
    public int? GameRounds {get; private set;}
    public int? GameClaims {get; private set;}
    public int? StaminaSpent {get; private set;}
    public string Change {get; private set;}="";
    public IReadOnlyList<WorkEvent> Recent => recent;
    public IReadOnlyList<TrainingRound> Settlements => rounds;
    public bool NeedsReview => State==RunState.Review;
    public bool HasPendingPayment => PendingEnergy>0;
    readonly List<WorkEvent> recent=[];
    readonly List<TrainingRound> rounds=[];
    long seq;

    public void Dismiss()
    {
        if(Active)return;
        State=RunState.Idle;
        PropertyChanged?.Invoke(this,new(null));
    }

    public void Begin(string command, string name, object? args, string message)
    {
        if (Active) throw new InvalidOperationException("当前任务还未结束。");
        Arguments=JsonSerializer.SerializeToElement(args ?? new {});
        Command=Step=command;
        Title=name;
        RunId=Guid.NewGuid().ToString("N");
        seq=0;
        State=RunState.Running;
        Last=Materials=Map=Training=Budget=Growth=Groups=Assist=Markers=AutoPlay=default;
        AutoSummary="";
        PointId=null;
        Material=Change="";
        GameRounds=GameClaims=StaminaSpent=null;
        PendingEnergy=0;
        recent.Clear();
        rounds.Clear();
        SetEvent("start",message);
    }

    public void RequestStop()
    {
        if (State==RunState.Running)
        {
            State=RunState.Stopping;
            SetEvent("stopping","已请求停止，正在等待任务释放控制权…");
        }
    }

    public bool Accept(JsonElement data)
    {
        if (!Active || data.ValueKind!=JsonValueKind.Object) return false;
        var type=data.Text("type");
        if (type is not ("progress" or "result" or "stopped" or "error" or "busy")) return false;
        if (data.Text("task") is {Length:>0} task && task!=Command)return false;
        if (data.TryGetProperty("run_id",out var id))
        {
            if (id.ToString()!=RunId || !data.TryGetProperty("seq",out var n) ||
                n.ValueKind!=JsonValueKind.Number || !n.TryGetInt64(out long index) || index<=seq) return false;
            seq=index;
        }
        Last=data;
        if(Command=="auto_play")
        {
            // A stop or an uncertain receipt can arrive without a new account snapshot.
            if(data.Number("energy")!=null || data.Number("energy_spent")!=null)AutoPlay=data;
            if(data.Text("summary") is {Length:>0} summary)AutoSummary=summary;
        }
        if(Command=="assist" && data.Number("revision") is int revision && revision>=(Assist.Number("revision")??0))
            Assist=data;
        if(Command=="markers" && data.Number("revision") is int rev && rev>=(Markers.Number("revision")??0))
            Markers=data;
        string step=data.Text("step");
        if (step.Length>0 && step!=Step)
        {
            Step=step;
            Map=default;
            if(step is "materials" or "collect_materials")
            {
                Material="";
                PointId=null;
                Materials=default;
            }
            if(step is "farm_dungeon_materials" or "farm_case_review")
            {
                Training=default;
                rounds.Clear();
            }
        }
        if(Command is "coffee" or "vine" or "resume")
        {
            GameRounds=data.Number("rounds")??GameRounds;
            GameClaims=data.Number("claims")??GameClaims;
            StaminaSpent=data.Number("stamina_spent")??StaminaSpent;
        }
        Change=data.Text("change");
        string phase=data.Text("phase");
        if (phase.Length==0) phase=data.Text("stage");
        if (data.TryGetProperty("materials",out var items) && items.ValueKind==JsonValueKind.Object
            && items.EnumerateObject().Any())
        {
            Materials=items;
            if (data.Text("material_key") is {Length:>0} key) Material=key;
        }
        if (data.TryGetProperty("map",out var map) && map.ValueKind==JsonValueKind.Object) Map=map;
        if (data.Number("point_id") is int point) PointId=point;
        if (data.TryGetProperty("budget",out var budget) && budget.ValueKind==JsonValueKind.Object) Budget=budget;
        if (data.TryGetProperty("growth",out var growth) && growth.ValueKind==JsonValueKind.Object) Growth=growth;
        if (data.TryGetProperty("groups",out var groups) && groups.ValueKind==JsonValueKind.Object) Groups=groups;
        if (data.TryGetProperty("training",out var batch) && batch.ValueKind==JsonValueKind.Object)
        {
            // An error may carry an earlier aggregate without the in-flight multiplier.
            if(batch.Number("multiplier")!=null || !HasPendingPayment)Training=batch;
            var mult=batch.Number("multiplier") ?? 1;
            int charge=mult*(batch.Number("price") ?? 30);
            if (phase=="paid") PendingEnergy=charge;
            if (phase=="settled")
            {
                PendingEnergy=0;
                int number=batch.Number("rounds") ?? 0;
                if (number>(rounds.LastOrDefault()?.Number ?? 0))
                {
                    rounds.Add(new(number,mult,charge));
                    if (rounds.Count>50) rounds.RemoveAt(0);
                }
            }
        }
        if (type!="progress")
        {
            if (Command=="training" && type=="result" && data.Number("copies")!=null)
            {
                if(!HasPendingPayment || data.Number("copies")>Training.Number("copies"))
                {
                    Training=data;
                    PendingEnergy=0;
                }
            }
            string reason=data.Text("reason");
            State=HasPendingPayment || data.Flag("needs_review") || (Command=="auto_play" && data.Flag("pending")) ||
                data.Text("code") is "input_result_unknown" or "progress_unconfirmed" ||
                reason is "progress_unconfirmed" or "return_unconfirmed" ? RunState.Review :
                type=="stopped" ? RunState.Stopped :
                type is "error" or "busy" ? RunState.Failed :
                reason is "unfinished" or "locked" or "lost" or "reward_unavailable" or "cost_changed" or
                    "insufficient_stamina" or "insufficient_energy" or "weekly_limit" ||
                (Command=="materials" && !Arguments.Flag("preview") && !data.Flag("complete")) ||
                (Command is "growth" or "auto_play" && !data.Flag("complete")) ||
                (Command=="combat" && reason!="outside_fight") ? RunState.Partial : RunState.Complete;
        }
        SetEvent(phase.Length==0 ? type : phase,data.Text("message"));
        return true;
    }

    public void EndUnexpected(string message,bool review)
    {
        if (!Active) return;
        State=review || HasPendingPayment ? RunState.Review : RunState.Failed;
        SetEvent("error",message);
    }

    void SetEvent(string phase,string message)
    {
        if (phase!="position")
        {
            Phase=phase;
            if (message.Length>0)
            {
                Message=message;
                if (recent.Count==0 || recent[0].Message!=message)
                {
                    recent.Insert(0,new(DateTime.Now,phase,message));
                    if (recent.Count>3) recent.RemoveAt(3);
                }
            }
        }
        PropertyChanged?.Invoke(this,new(null));
    }
}
