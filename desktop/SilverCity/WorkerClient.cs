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
    bool gameTasks;
    static readonly Encoding Utf8 = new UTF8Encoding(false);
    public Action<string,JsonElement>? Progress;
    public int[] Stages { get; private set; } = [];
    public TrainingCatalog? Training { get; private set; }
    public Action? CatalogReady;
    public bool Ready { get; private set; }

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
        gameTasks=hello.TryGetProperty("capabilities",out var list) &&
                  list.EnumerateArray().Any(v=>v.GetString()=="game_lifecycle");
        Ready = true;
        CatalogReady?.Invoke();
    }

    public async Task<JsonElement> Request(string command, object? args = null, bool confirmed = false,
        StartupInfo? expected=null)
    {
        stopRequested = dispatched = false;
        try
        {
            await ConnectAsync();
            if (stopRequested) throw new OperationCanceledException();
            if(expected!=null && !gameTasks)throw new IOException("当前后台未提供游戏启停任务，请完整更新运行库。");
            process!.StandardInput.WriteLine(JsonSerializer.Serialize(new {command, args = args ?? new { }, confirmed,
                game_pid=expected?.Game?.Pid,host_pid=expected?.Host.Identity?.Pid,
                game_started=expected?.Game?.Started,host_started=expected?.Host.Identity?.Started}));
            dispatched = true;
            while (true)
            {
                var response = await ReadAsync();
                if (response.Text("type") != "progress") return response;
                Progress?.Invoke(command,response);
            }
        }
        catch
        {
            Dispose();
            throw;
        }
        finally { dispatched = false; }
    }

    public void Stop()
    {
        stopRequested = true;
        if (dispatched && process is {HasExited: false})
        {
            try { process.StandardInput.WriteLine("{\"command\":\"stop\"}"); }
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
