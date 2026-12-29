using System.Text.Json;
using Aura.SilverCity;

internal static class WorkbenchTests
{
    sealed class FakeHosts : IHostSystem
    {
        public bool Installed {get;set;}=true;
        public bool Compatible=true, CanClose=true, Ready=true;
        public int Starts,Closes,Reveals;
        public HostIdentity[] Items=[];
        public HostIdentity[] Games=[];
        public HostIdentity[] Find()=>Items;
        public HostIdentity[] Clients()=>Games;
        public bool Approved(HostIdentity host)=>Compatible;
        public bool Initialized(HostIdentity host)=>Ready;
        public HostIdentity Start(){Starts++;Items=[new(45,2)];return Items[0];}
        public bool Reveal(HostIdentity host){Reveals++;return true;}
        public bool Close(HostIdentity host){Closes++;return CanClose;}
    }
    static void Check(bool ok,string name)
    {
        if (!ok) throw new InvalidOperationException(name);
    }
    static void Hosts()
    {
        var test=new FakeHosts();
        var manager=new HostManager(test);
        Check(manager.Inspect().CanStart,"Idle cannot launch");
        Parallel.For(0,8,i=>Check(manager.Inspect(true).Owned,"Duplicate host"));
        Check(test.Starts==1 && manager.Release(true) && test.Closes==1,"Start/stop only once");
        Check(manager.Release(true) && test.Closes==1,"Repeated release");
        test=new(){Items=[new(32,9)]};
        manager=new(test);
        Check(manager.Inspect(true) is {Compatible:true,Owned:false} && test.Starts==0,"Reuse");
        Check(manager.Release(true) && test.Closes==0,"Closed external host");
        test.Items=[new(99,3),new(32,9)];
        Check(!manager.Inspect(true).Compatible && test.Starts==0,"Duplicate");
        test.Compatible=false;test.Items=[new(11,2)];
        Check(!manager.Inspect(true).Compatible && test.Starts==0,"Incompatible");
        test.Items=[];test.Installed=false;
        Check(!manager.Inspect(true).Compatible && test.Starts==0,"Missing host");
        test=new();
        manager=new(test);
        manager.Inspect(true);
        test.Items=[new(45,9)];
        Check(manager.Release(true) && test.Closes==0,"Recycled PID");
        test=new(){CanClose=false};
        manager=new(test);
        manager.Inspect(true);
        Check(!manager.Release(true) && test.Closes==1 && test.Reveals==1,"Refused close");
        test=new();
        manager=new(test);
        manager.Inspect(true);
        Check(manager.Release(false) && test.Closes==0 && test.Reveals==1,"Keep running with a usable host window");
        test=new(){Ready=false};
        manager=new(test);
        var pending=manager.CheckOrder(true);
        Check(pending.Host.Owned && !pending.CanLaunch && !pending.CanStart && !pending.CanRun,"Host window pending");
        test.Ready=true;
        Check(manager.CheckOrder(true).CanLaunch && test.Starts==1,"Wait for host without duplicates");
        test.Ready=false;
        Check(!manager.CheckOrder(true).CanLaunch && test.Starts==1,"Do not trust a stale window");
        test.Ready=true;
        Check(manager.CheckOrder().CanLaunch,"Recover recreated window");
        test=new(){Games=[new(12,1)]};
        manager=new(test);
        var late=manager.CheckOrder(true);
        Check(late.Order==StartOrder.GameFirst && test.Starts==0 && !late.CanRun && !late.CanLaunch &&
            late.Guidance.Contains("退出游戏"),"Never start the host after the client");
        Check(late.Allows("close_game") && !late.Allows("start_game") && !late.Allows("combat"),
            "Permit normal exit when startup order is wrong");
        test.Games=[];
        var waiting=manager.CheckOrder(true);
        Check(waiting.CanLaunch && test.Starts==1,"Launcher unlocked after host");
        Check(waiting.Allows("start_game") && waiting.Allows("close_game") && !waiting.Allows("materials"),
            "Only lifecycle tasks can run without a client");
        test.Games=[new(12,2)];
        Check(!manager.CheckOrder().CanRun,"Ambiguous creation time");
        test.Games=[new(12,3)];
        var authorized=manager.CheckOrder();
        Check(authorized.CanRun && !authorized.CanLaunch && authorized.SameSession(manager.CheckOrder()),"Correct order");
        Check(authorized.Allows("start_game") && authorized.Allows("close_game"),"Resume entry or exit");
        test.Games=[new(12,4)];
        Check(manager.CheckOrder().CanRun && !authorized.SameSession(manager.CheckOrder()),"Approval cannot follow recycled client PID");
        test.Games=[new(12,3)];
        test.Items=[new(46,1)];
        Check(manager.CheckOrder().CanRun && !authorized.SameSession(manager.CheckOrder()),"Approval cannot follow another host");
        test.Items=[new(45,5)];
        Check(manager.CheckOrder().Order==StartOrder.GameFirst,"Restarted host needs game restart");
        test.Games=[new(12,3),new(13,6)];
        Check(manager.CheckOrder().Order==StartOrder.MultipleGames,"Multiple clients");
        foreach(var command in new[]{"start_game","close_game"})
            Check(!manager.CheckOrder().Allows(command) && !new StartupInfo(waiting.Host,StartOrder.Unknown).Allows(command),
                "Ambiguous or unknown client state");
    }

    public static void Run()
    {
        Hosts();
        var s=new WorkbenchSession();
        s.Begin("materials","采集",new {mistletoe=true,mistletoe_count=12},"开始采集");
        string id=s.RunId;
        var event1=JsonSerializer.SerializeToElement(new {type="progress",stage="credited",run_id=id,seq=1,
            materials=new {mistletoe=new {target=12,gained=8,shortage=4}},message="新增 8"});
        Check(s.Accept(event1) && s.Materials.Field("mistletoe").Number("gained")==8,"Material snapshot");
        Check(!s.Accept(event1),"Replayed count");
        s.RequestStop();s.RequestStop();
        Check(s.Active && s.State==RunState.Stopping && s.Recent.Count==3,"Cooperative stop");
        Check(s.Accept(JsonSerializer.SerializeToElement(new {type="stopped",seq=2,run_id=id,message="取消"}))
            && !s.Accept(event1) && s.Materials.Field("mistletoe").Number("shortage")==4,"Cancelled counts");
        s.Begin("training","历练",new {target=4},"启动");
        Check(!s.Accept(event1) && s.Materials.ValueKind==JsonValueKind.Undefined,"Stale message");
        JsonElement Training(int seq,string phase,int rounds,int copies,int spent,int multiplier=2) =>
            JsonSerializer.SerializeToElement(new {type="progress",seq,run_id=s.RunId,phase,
                training=new {rounds,copies,target=4,energy_spent=spent,multiplier,price=30}});
        Check(s.Accept(Training(1,"settled",1,2,60)) && s.Settlements.Count==1,"First batch");
        Check(s.Accept(Training(2,"paid",1,2,60)) && s.PendingEnergy==60 && s.Training.Number("energy_spent")==60,"Unconfirmed charge");
        var paid=Training(3,"settled",2,4,120);
        Check(s.Accept(paid) && !s.Accept(paid) && s.PendingEnergy==0 &&
            s.Settlements.Count==2 && s.Training.Number("energy_spent")==120,"Exactly once");
        Check(s.Accept(JsonSerializer.SerializeToElement(new {type="result",seq=4,run_id=s.RunId,reason="completed"}))
            && !s.Accept(Training(5,"paid",1,2,60)) && s.State==RunState.Complete,"One terminal");
        s.Begin("training","历练",null,"启动");
        s.Accept(Training(1,"paid",0,0,0));
        s.EndUnexpected("断开",false);
        Check(s.NeedsReview && s.PendingEnergy==60 && !s.Active,"No retry on loss");
        s.Begin("training","历练",null,"启动");
        s.Accept(Training(1,"paid",0,0,0));
        s.Accept(JsonSerializer.SerializeToElement(new {type="result",seq=2,run_id=s.RunId,copies=0,rounds=0,
            reason="insufficient_energy"}));
        Check(s.NeedsReview&&s.PendingEnergy==60,"A stale total must not clear a charge");
        s.Begin("growth","角色养成",new {max_energy=90},"启动");
        bool Submit(object item)=>s.Accept(JsonSerializer.SerializeToElement(item));
        Check(!Submit(new{type="progress",run_id=s.RunId,task="coffee",seq=1}),"Ignored another task");
        Submit(new{type="progress",run_id=s.RunId,task="growth",seq=1,phase="supply",step="farm_dungeon_materials"});
        s.Accept(Training(2,"settled",1,1,30,1));
        Check(s.Settlements.Count==1,"Nested training receipt");
        Submit(new{type="progress",run_id=s.RunId,seq=3,step="growth",phase="verified",
            budget=new{energy_spent=30},growth=new{supplies=1}});
        Submit(new{type="progress",run_id=s.RunId,seq=4,step="farm_case_review",phase="supply"});
        Check(s.Settlements.Count==0 && s.Training.ValueKind==JsonValueKind.Undefined &&
            s.Budget.Number("energy_spent")==30 && s.Growth.Number("supplies")==1,"Independent batches, same budget");
        Submit(new{type="error",run_id=s.RunId,seq=5,needs_review=true});
        Check(!s.Active && s.NeedsReview,"Interrupted growth");
        s.Begin("coffee","咖啡工坊",null,"启动");
        Submit(new{type="progress",run_id=s.RunId,seq=1,phase="round",rounds=2,claims=1,stamina_spent=5});
        Submit(new{type="progress",run_id=s.RunId,seq=2,phase="start_round"});
        Check(s.GameRounds==2&&s.GameClaims==1&&s.StaminaSpent==5,"Retain confirmed arcade counters");
        Submit(new{type="result",run_id=s.RunId,seq=3,reason="insufficient_stamina"});
        Check(s.State==RunState.Partial,"Partial arcade job");
        s.Begin("auto_play","自动玩游戏",new {mode="continuous"},"开始");
        Submit(new{type="progress",run_id=s.RunId,seq=1,phase="waiting",step="auto_play",
            energy=15,energy_spent=120,stamina=2,stamina_spent=13,coffee_claims=2,vine_claims=1,purchases=3,
            summary="剩余资源不足一次"});
        Check(s.Active && s.StateText=="等待恢复" && s.AutoPlay.Number("purchases")==3,"Waiting for recovered resources");
        Check(!Submit(new{type="progress",run_id=s.RunId,seq=1,energy_spent=0}),"No replay of daily totals");
        s.RequestStop();
        Submit(new{type="stopped",run_id=s.RunId,seq=2,message="已停止"});
        Check(s.State==RunState.Stopped && s.AutoPlay.Number("energy_spent")==120 &&
            s.AutoSummary=="剩余资源不足一次","Preserve last verified report on stop");
        s.Begin("auto_play","自动玩游戏",new {mode="execute"},"开始");
        Check(s.AutoPlay.ValueKind==JsonValueKind.Undefined && s.AutoSummary=="","No old account data");
        Submit(new{type="result",run_id=s.RunId,seq=1,pending=true,complete=false});
        Check(s.NeedsReview,"Unknown property purchase");
        s.Begin("auto_play","自动玩游戏",new {mode="execute"},"开始");
        Submit(new{type="result",run_id=s.RunId,seq=1,complete=false});
        Check(s.State==RunState.Partial,"Blocked daily goal");
        s.Begin("auto_play","自动玩游戏",new {mode="execute"},"开始");
        Submit(new{type="result",run_id=s.RunId,seq=1,complete=true});
        Check(s.State==RunState.Complete,"No more activities available today");
        s.Begin("vine","红藤秘弈",null,"启动");
        Check(s.GameRounds==null && s.StaminaSpent==null && s.GameClaims==null,"No inherited charges");
    }
}
