using System.Text.Json;
using Aura.SilverCity;

static GameConnection Status(string? reason, int? pid = null, bool ready = false) =>
    GameConnection.Parse(JsonSerializer.SerializeToElement(new {type="result",reason,pid,
        connected=ready,version="1.0.0.36",message="fixture"}));

static void Assert(bool value, string note)
{
    if (!value) throw new InvalidOperationException(note);
}

var notStarted=Status("target_not_running");
var waiting=Status("bridge_not_loaded",100);
var connected=Status(null,100,true);
Assert(!Status(null,null,true).Ready,"No PID");
Assert(!waiting.Ready && !waiting.CanLaunch,"Running client must not be relaunched");
Assert(!Status(null,100).Ready,"Initializing");
Assert(connected.Client.Contains("100") && connected.Client.Contains("1.0.0.36"),"Client details");
foreach (var reason in new[]{"access_denied","bridge_access_denied","bridge_incompatible","target_ambiguous","backend_error"})
{
    var state = Status(reason);
    Assert(!state.CanLaunch && state.NeedsAttention,reason);
}
async Task Sequence(int expected, params GameConnection[] steps)
{
    var pending=new Queue<GameConnection>(steps);
    int starts=0, reads=0;
    var state=await GameConnection.WaitAsync(()=>Task.FromResult(pending.Dequeue()),_=>reads++,()=>starts++,
        CancellationToken.None,TimeSpan.Zero);
    Assert(starts==expected && reads==steps.Length && state==steps.Last(),"Connection sequence");
}
await Sequence(1,notStarted,notStarted,waiting,connected);
await Sequence(0,connected);
await Sequence(0,waiting,notStarted,Status(null,200,true));
await Sequence(0,Status("target_ambiguous"));
await Sequence(0,Status("bridge_access_denied",100));
using var cts=new CancellationTokenSource();
bool cancelled=false;
try
{
    await GameConnection.WaitAsync(()=>{ cts.Cancel(); return Task.FromResult(notStarted); },
        _=>throw new Exception("stale result"),()=>throw new Exception("unexpected launch"),cts.Token,TimeSpan.Zero);
}
catch (OperationCanceledException) {cancelled=true;}
Assert(cancelled,"Cancellation");
var host = new HostStatus("ready","",new HostIdentity(4,2),Compatible:true);
var waitingForGame = StartupInfo.Evaluate(host,[]);
Assert(waitingForGame.Allows("start_game") && waitingForGame.Allows("close_game"),"No client");
var early = StartupInfo.Evaluate(host,[new(10,1)]);
Assert(!early.Allows("start_game") && early.Allows("close_game"),"Invalid startup order");
var correct = StartupInfo.Evaluate(host,[new(10,3)]);
Assert(correct.Allows("start_game") && correct.Allows("close_game"),"Reuse a running client");
Assert(!correct.SameSession(StartupInfo.Evaluate(host,[new(10,4)])),"Recycled client PID");
var multiple = StartupInfo.Evaluate(host,[new(10,3),new(12,4)]);
Assert(!multiple.Allows("start_game") && !multiple.Allows("close_game"),"Multiple clients");
Assert(!OfficialLauncher.IsOfficial(Environment.ProcessPath!),"Unrelated executable");
if (OfficialLauncher.Locate() is string path)
{
    using var guard = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read);
    Assert(OfficialLauncher.IsOfficial(path),"Registered launcher identity");
    Console.WriteLine($"Recognized {path}");
}
Console.WriteLine("Connection checks passed. No game, launcher or worker was started.");
