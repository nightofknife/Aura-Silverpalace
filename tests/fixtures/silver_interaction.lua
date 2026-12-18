UE = {EWorldState={EWS_Normal=1}, ESPSpecialMoveUIType={SMUI_RapidAscent=1,SMUI_RapidDescent=2,SMUI_SplineHook=3},
 ESPSpecialMoveInteractingEvent={LogicEvent_RapidAscentValid=10,LogicEvent_RapidDescentValid=15}}
local function zero() return 0,0,0 end
local rm={GetCharacterLocation=function()return 0,0,96 end,GetCurrentCharacterFeetLocation=zero,
 GetCharacterRotation=zero,GetCameraLocationRotation=function() return 0,0,100,0,0,0 end}
h={bCoreTick=true,bHasValidHook=true,bOnSpecialMove=false,SpecialMoveManager={},CurValidHookList={[177]=1},HookStateTable={[177]=2}}
sm={GetCurrentHookID=function()return -1 end}
info={CustomData={UIType=1},WorldLocation={X=74526.13,Y=72937.08,Z=33154.1}}
nav={GetNavPointInfo=function(s,k,p) if k==11 and p==177 then return info end end}
dev={SetupID=70004,InteractingObjectID=241503101,IsCreated=true,LogicEvent=10,ObjectHandle={InteractingObjectInstanceID=344}}
mgr={InteractingObjects={[70004]=dev,[70005]={SetupID=70005,IsCreated=true,LogicEvent=0}}, bSpecialMoveInteractingHidden=false}
sm.SubSystems={SpecialMove_Manager=mgr}
menu={ShowDataList={},HandleMap={},UIActionTable={},SubModuleConfig={ShowState={OutStart=3}}}
alt={bSpecialMoveBlocked=false}
modules={RoleManager=rm,SpecialMove=sm,CommonUISubModule={SubSystems={SpecialMove=h}},
   NavigationSubModule=nav, InteractingObjectSubModule={SubSystems={UIActionSystem=menu,UIHookAction=alt}}}
_SP={ModuleManager={GetSubModule=function(s,k) return modules[k] end},DataManager={DataEnumTypeConfig={NavType={HookPoint=11}}},
    WorldStateSystem={GetCurrentWorldState=function()return 1 end}}
