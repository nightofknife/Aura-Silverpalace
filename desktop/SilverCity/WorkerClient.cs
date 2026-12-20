using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace Aura.SilverCity;

sealed record TrainingCatalog(Dictionary<string,string[]> Categories, string[] Tiers, int Price);

sealed class WorkerClient : IDisposable
{
    Process? process;
    Task<string>? errors;
    bool stopRequested;
    bool dispatched;
    static readonly Encoding Utf8 = new UTF8Encoding(false);
    public Action<string>? Progress;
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
        var catalog = hello.GetProperty("training").Deserialize<TrainingCatalog>(
            new JsonSerializerOptions { PropertyNameCaseInsensitive=true });
        if (catalog is not {Price: > 0, Tiers.Length: > 0, Categories.Count: > 0}
            || catalog.Categories.Any(pair => pair.Value.Length==0))
            throw new IOException("后台历练关卡目录不完整，请重新解压助手。");
        Training = catalog;
        Ready = true;
        CatalogReady?.Invoke();
    }

    public async Task<JsonElement> Request(string command, object? args = null, bool confirmed = false)
    {
        stopRequested = dispatched = false;
        try
        {
            await ConnectAsync();
            if (stopRequested) throw new OperationCanceledException();
            process!.StandardInput.WriteLine(JsonSerializer.Serialize(new {command, args = args ?? new { }, confirmed}));
            dispatched = true;
            while (true)
            {
                var response = await ReadAsync();
                if (response.Text("type") != "progress") return response;
                Progress?.Invoke(response.Text("message"));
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
