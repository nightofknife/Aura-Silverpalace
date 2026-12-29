using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace Aura.SilverCity;

sealed record TrainingRule(int Price, int Multiplier, int Limit, int Difficulty, bool AutoSkill);

sealed record TrainingCatalog(Dictionary<string,string[]> Categories, string[] Tiers, int Price,
    Dictionary<string,TrainingRule>? Rules=null)
{
    public const string CaseReview="重案回顾";

    public TrainingRule RuleFor(string category) =>
        Rules?.GetValueOrDefault(category) ?? new(Price,2,int.MaxValue,1,true);

    public static TrainingCatalog Parse(JsonElement value)
    {
        var catalog=value.Deserialize<TrainingCatalog>(new JsonSerializerOptions { PropertyNameCaseInsensitive=true });
        if (catalog is not {Price: > 0, Tiers.Length: > 0, Categories.Count: > 0}
            || catalog.Categories.Any(pair=>pair.Value is not {Length: > 0})
            || catalog.Rules?.Any(pair=>!catalog.Categories.ContainsKey(pair.Key)
                || pair.Value is not {Price: > 0, Multiplier: 1, Limit: > 0, Difficulty: > 0}
                || pair.Value.Difficulty>catalog.Tiers.Length)==true)
            throw new IOException("后台历练关卡目录不完整，请重新解压助手。");
        // Older workers omit rules. Never price a weekly challenge as a regular stage.
        if (catalog.Rules?.ContainsKey(CaseReview)!=true)
            catalog.Categories.Remove(CaseReview);
        if (catalog.Categories.Count==0)
            throw new IOException("缺少可用的历练关卡及奖励规则。");
        return catalog;
    }
}

sealed class WorkerClient : IDisposable
{
    Process? process;
    Task<string>? errors;
    bool stopRequested;
    bool dispatched;
    bool pending;
    string? requestId;
    HashSet<string> capabilities=[];
    static readonly Encoding Utf8 = new UTF8Encoding(false);
    public Action<string,JsonElement>? Progress;
    public int[] Stages { get; private set; } = [];
    public TrainingCatalog? Training { get; private set; }
    public Action? CatalogReady;
    public bool Ready { get; private set; }
    public bool Supports(string capability)=>Ready&&capabilities.Contains(capability);

    async Task<JsonElement> ReadAsync()
    {
        var line = await process!.StandardOutput.ReadLineAsync();
        if (line is null)
        {
            var error = await errors!;
            throw new IOException("后台程序已退出，请完整解压助手。 " +
                (error.Length > 0 ? error.Trim().Split('\n').LastOrDefault(s => !s.Contains("PYI-")) : ""));
        }
        return JsonSerializer.Deserialize<JsonElement>(line);
    }

    async Task ConnectAsync()
    {
        if (Ready && process is { HasExited: false }) return;
        Dispose();
        var start = new ProcessStartInfo(Path.Combine(AppContext.BaseDirectory, "运行库", "SilverWorker.exe"), "--serve")
        {
            WorkingDirectory = AppContext.BaseDirectory,
            UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardInputEncoding = Utf8, StandardOutputEncoding = Utf8, StandardErrorEncoding = Utf8
        };
        process = Process.Start(start) ?? throw new IOException("无法启动后台程序。");
        errors = process.StandardError.ReadToEndAsync();
        var hello = await ReadAsync().WaitAsync(TimeSpan.FromSeconds(45));
        if (hello.Text("type") != "ready") throw new IOException("后台程序版本不匹配。");
        Stages = hello.GetProperty("stages").Deserialize<int[]>()!;
        Training = TrainingCatalog.Parse(hello.GetProperty("training"));
        capabilities=hello.Field("capabilities") is {ValueKind:JsonValueKind.Array} list
            ? list.EnumerateArray().Select(v=>v.ToString()).ToHashSet() : [];
        Ready = true;
        CatalogReady?.Invoke();
    }

    public Task Initialize()=>ConnectAsync();

    public async Task<JsonElement> Request(string command, object? args = null, bool confirmed = false,
        string? runId = null, StartupInfo? expected = null)
    {
        if(pending)throw new InvalidOperationException("已有后台请求正在处理。");
        pending=true;
        stopRequested = dispatched = false;
        try
        {
            await ConnectAsync();
            if (stopRequested) throw new OperationCanceledException();
            if (command=="growth"&&!Supports("growth"))throw new IOException("当前后台未提供养成任务，请完整更新运行库。");
            if (command=="auto_play" && (!Supports(command) || !Supports("run_id")))
                throw new IOException("当前后台未提供自动玩游戏，请完整更新运行库。");
            if (command=="assist" && (!Supports(command) || !Supports("run_id")))
                throw new IOException("当前后台不支持实时辅助，请完整更新运行库。");
            if (command=="markers" && (!Supports(command) || !Supports("run_id")))
                throw new IOException("当前后台不支持地图标注，请完整更新运行库。");
            if (command is "start_game" or "close_game" && !Supports("game_lifecycle"))
                throw new IOException("当前后台未提供游戏启停任务，请完整更新运行库。");
            requestId=Supports("run_id") ? runId??Guid.NewGuid().ToString("N") : null;
            long seq=0;
            process!.StandardInput.WriteLine(JsonSerializer.Serialize(new {command, args = args ?? new { }, confirmed,
                run_id=requestId,game_pid=expected?.Game?.Pid,host_pid=expected?.Host.Identity?.Pid,
                game_started=expected?.Game?.Started,host_started=expected?.Host.Identity?.Started}));
            dispatched = true;
            while (true)
            {
                var response = await ReadAsync();
                if(requestId!=null)
                {
                    if(response.Text("run_id")!=requestId)throw new IOException("后台返回的任务编号不一致。");
                    if(response.Field("seq") is not {ValueKind:JsonValueKind.Number} n || !n.TryGetInt64(out var next))
                        throw new IOException("后台事件缺少序号。");
                    if(next<=seq)continue;
                    seq=next;
                }
                if(response.Text("type") is not ("result" or "error" or "stopped" or "busy" or "progress"))
                    throw new IOException("无法识别后台事件。");
                if (response.Text("type") != "progress") return response;
                Progress?.Invoke(command,response);
            }
        }
        catch
        {
            Dispose();
            throw;
        }
        finally { dispatched = pending = false; requestId=null; }
    }

    public void UpdateAssist(string runId,int revision,object args)=>UpdateSettings("assist_update",runId,revision,args);
    public void UpdateMarkers(string runId,int revision,object args)=>UpdateSettings("markers_update",runId,revision,args);

    void UpdateSettings(string command,string runId,int revision,object args)
    {
        if (!dispatched || stopRequested || requestId!=runId || process is not {HasExited:false})
            throw new IOException("实时辅助连接已变化。");
        process.StandardInput.WriteLine(JsonSerializer.Serialize(new {command,run_id=runId,revision,args}));
    }

    public void Stop()
    {
        stopRequested = true;
        if (dispatched && process is {HasExited: false})
        {
            try { process.StandardInput.WriteLine(JsonSerializer.Serialize(new {command="stop",run_id=requestId})); }
            catch (IOException) { /* The pending read will report the disconnect. */ }
        }
    }

    public void Dispose()
    {
        Ready = false;
        if (process == null) return;
        try { process.StandardInput.Close(); } catch (IOException) { }
        process.Dispose();
        process = null;
    }
}
