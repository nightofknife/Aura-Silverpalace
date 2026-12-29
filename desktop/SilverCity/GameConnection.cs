using System.Text.Json;

namespace Aura.SilverCity;

static class JsonFields
{
    public static string Text(this JsonElement item, string key) =>
        item.ValueKind==JsonValueKind.Object && item.TryGetProperty(key, out var v) ? v.ToString() : "";
    public static bool Flag(this JsonElement item, string key) =>
        item.ValueKind==JsonValueKind.Object && item.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.True;
    public static int? Number(this JsonElement item,string key) =>
        item.ValueKind==JsonValueKind.Object && item.TryGetProperty(key,out var v) && v.ValueKind==JsonValueKind.Number
        && v.TryGetInt32(out var number) ? number : null;
    public static JsonElement Field(this JsonElement item,string key) =>
        item.ValueKind==JsonValueKind.Object && item.TryGetProperty(key,out var v) ? v : default;
}

internal sealed record GameConnection(string Pid, string Version, string Reason, bool Ready, string Message)
{
    public bool CanLaunch => !Ready && Pid.Length == 0 && Reason == "target_not_running";
    public bool NeedsAttention => Reason is "target_ambiguous" or "bridge_incompatible"
        or "access_denied" or "bridge_access_denied" or "backend_error";
    public string Caption => Ready ? "已连接" : Reason switch
    {
        "target_not_running" => "等待游戏",
        "target_ambiguous" => "多个客户端",
        "bridge_incompatible" => "版本不兼容",
        "bridge_access_denied" or "access_denied" => "访问被拒绝",
        "backend_error" => "检查失败",
        _ => Pid.Length > 0 ? "等待桥接" : "未连接"
    };
    public string Client => Pid.Length > 0 ? "已发现游戏  ·  PID " + Pid +
        (Version.Length > 0 ? "  ·  版本 " + Version : "") :
        Reason == "target_ambiguous" ? "检测到多个游戏客户端，请只保留一个。" : "尚未发现游戏客户端。";
    public string Bridge => Ready ? "基础桥接已连接。各玩法启动时会单独核对接口。" :
        CanLaunch ? "请在官方启动器中启动游戏，助手会等待已有桥接响应。" :
        Reason == "bridge_not_loaded" ? "尚未检测到游戏端桥接。单独启动游戏不会安装桥接。" : Message;

    public static GameConnection Parse(JsonElement response)
    {
        if (response.Text("type") != "result")
            throw new InvalidOperationException(response.Text("message"));
        var pid = response.Text("pid");
        return new(pid, response.Text("version"), response.Text("reason"),
            response.Flag("connected") && int.TryParse(pid, out int value) && value > 0, response.Text("message"));
    }

    // Only status requests are repeated. Reconnecting never resumes a previous task.
    public static async Task<GameConnection> WaitAsync(
        Func<Task<GameConnection>> read, Action<GameConnection> update, Action? openLauncher,
        CancellationToken cancel, TimeSpan interval)
    {
        while (true)
        {
            cancel.ThrowIfCancellationRequested();
            var state = await read();
            cancel.ThrowIfCancellationRequested();
            update(state);
            if (state.Ready || state.NeedsAttention) return state;
            if (state.CanLaunch) openLauncher?.Invoke();
            openLauncher = null;
            await Task.Delay(interval, cancel);
        }
    }
}
