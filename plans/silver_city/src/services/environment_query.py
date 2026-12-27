"""Read only movable components which can physically block the local player."""

from __future__ import annotations

from dataclasses import dataclass

ROAD_COMPONENT = "TrafficFlowVehicleCollisionComponent"
TRAM_PREFIXES = ("SM_Railtrain_RailwayBus01_", "SK_Railtrain_RailwayBus01_")
LEGACY_BUDGET = 7000
# Up to 1536 components and 1536 distinct type rows. Each newline expands by
# one byte in the outer JSON string. Leave room for both trailers and JSON.
MAX_REPLY_BUDGET = 60 * 1024


@dataclass(frozen=True)
class NearbyQuery:
    """The search box extends by half_width_cm on either side in world X and Y."""

    half_width_cm: int = 2500
    vehicles_only: bool = False
    height_pad_cm: int = 0
    include_intents: bool = False
    obstacles_only: bool = False
    obstacle_width_cm: int = 0
    reply_budget_bytes: int = LEGACY_BUDGET

    def __post_init__(self):
        limit = 6000 if self.vehicles_only or self.obstacle_width_cm else 5000
        if type(self.half_width_cm) is not int or not 100 <= self.half_width_cm <= limit:
            raise ValueError(f"half_width_cm must be an integer in [100, {limit}].")
        if type(self.vehicles_only) is not bool:
            raise ValueError("vehicles_only must be a boolean.")
        if type(self.obstacles_only) is not bool or self.obstacles_only and self.vehicles_only:
            raise ValueError("Choose only one component filter.")
        if (type(self.obstacle_width_cm) is not int or self.obstacle_width_cm != 0 and
                (self.vehicles_only or self.obstacles_only or not self.include_intents
                 or not 100 <= self.obstacle_width_cm <= min(5000, self.half_width_cm))):
            raise ValueError("The local obstacle range must fit inside the traffic query.")
        if (type(self.include_intents) is not bool or self.include_intents and
                not (self.vehicles_only or self.obstacle_width_cm)):
            raise ValueError("Vehicle state requires a vehicle query.")
        if (type(self.height_pad_cm) is not int or not 0 <= self.height_pad_cm <= 1000
                or self.height_pad_cm and not (self.vehicles_only or self.obstacles_only or self.obstacle_width_cm)):
            raise ValueError("Only filtered queries can extend the vertical search by up to 1000 cm.")
        if type(self.reply_budget_bytes) is not int or not LEGACY_BUDGET <= self.reply_budget_bytes <= MAX_REPLY_BUDGET:
            raise ValueError(f"reply_budget_bytes must be an integer in [{LEGACY_BUDGET}, {MAX_REPLY_BUDGET}].")

    def command(self, timeout_ms=250):
        if type(timeout_ms) is not int or not 100 <= timeout_ms <= 2000:
            raise ValueError("Expected a read timeout of 100–2000 ms.")
        script = _SCRIPT.replace("@R@", str(self.half_width_cm)).replace("@TRAFFIC@", str(self.vehicles_only).lower())
        script = script.replace("@ZPAD@", str(self.height_pad_cm))
        script = script.replace("@NEAR@", str(self.obstacle_width_cm))
        script = script.replace("@OBSTACLES@", str(self.obstacles_only).lower())
        script = script.replace("@INTENTS@", str(self.include_intents).lower())
        packing = (_LEGACY_PACKING if self.reply_budget_bytes == LEGACY_BUDGET else
                   _EXTENDED_PACKING.replace("@BYTES@", str(self.reply_budget_bytes)))
        script = script.replace("@PACK@", packing)
        return f"E {timeout_ms} {' '.join(script.splitlines())}\n".encode("ascii")


# One spatial index lookup at the actual player's height. Only selected bodies
# reach the transform, shape and velocity getters. No handles persist in game.
_SCRIPT = r"""
local R=@R@
local near=@NEAR@
local trafficOnly=@TRAFFIC@
local obstaclesOnly=@OBSTACLES@
local intents=@INTENTS@
local zpad=@ZPAD@
local sp=rawget(_G,'_SP')
if not sp or not UE or not sp.CameraSystem then return 'X|runtime' end
local ctx=sp.CameraSystem.cppCameraSystem
local gs,ks=UE.UGameplayStatics,UE.UKismetSystemLibrary
if not ctx or not gs or not ks then return 'X|scene' end
local function get(fn)
 local ok,v=pcall(fn)
 if ok then return v end
end
local function safe(s)
 if not s or s=='' then return '-' end
 return tostring(s):gsub('[^a-zA-Z0-9_./:%-]','_'):sub(1,100)
end
local function xyz(v)
 if not v then return '-' end
 return string.format('%.2f,%.2f,%.2f',v.X,v.Y,v.Z)
end
local function key(o)
 if not o then return '-' end
 local name=get(function()return ks.GetPathName(o)end)
 if not name or name=='' then return '-' end
 local h=7
 for i=1,#name do h=(h*131+string.byte(name,i))%2147483647 end
 return string.format('%x',h)
end
local function kind(o)
 return safe(get(function()return ks.GetObjectName(o:GetClass())end))
end
local level=gs.GetCurrentLevelName(ctx,true)
if level~='SP_OW_Main' then return 'X|other_level|'..safe(level) end
local me=gs.GetPlayerCharacter(ctx,0)
if not me or me~=gs.GetPlayerPawn(ctx,0) or not me:IsLocallyControlled() or not me:IsPlayerControlled() then return 'X|no_local_player' end
local cap=me.CapsuleComponent
if not cap then return 'X|no_capsule' end
local t=gs.GetTimeSeconds(ctx)
local paused=gs.IsGamePaused(ctx)
if paused then return 'X|paused' end
local center=cap:K2_GetComponentLocation()
local yaw=me:K2_GetActorRotation().Yaw
local half,rad=cap:GetScaledCapsuleHalfHeight(),cap:GetScaledCapsuleRadius()
local meType=cap:GetCollisionObjectType()
if not (rad>0 and rad<=half and half<=500) then return 'X|capsule_dimensions' end
local V=UE.FVector
local feet=center-V(0,0,half)
local profile=cap:GetCollisionProfileName()
local mode=cap:GetCollisionEnabled()
if mode~=1 and mode~=3 and mode~=5 then return 'X|player_collision' end
local function roleFeet()
 local mm=rawget(sp,'ModuleManager')
 if not mm then return end
 local rm=get(function()return mm:GetSubModule('RoleManager')end)
 if not rm then rm=mm:GetOtherSubModule('RoleManager') end
 local x,y,z=rm:GetCurrentCharacterFeetLocation()
 if type(x)=='number' and type(y)=='number' and type(z)=='number' then return V(x,y,z) end
end
local anchor=get(roleFeet)
local Q=UE.EObjectTypeQuery
local types,valid=UE.TArray(Q),{}
for i=1,32 do
 local q=get(function()return Q['ObjectTypeQuery'..i]end)
 if type(q)=='number' and q>=0 and q<32 then valid[q]=true end
end
local typeList={}
for k=0,31 do
 if valid[k] then types:Add(k) typeList[#typeList+1]=k end
end
if not (valid[Q.Pawn] and valid[Q.WorldStatic] and valid[Q.WorldDynamic]) then return 'X|object_types' end
local ignored=UE.TArray(UE.AActor)
ignored:Add(me)
local output=UE.TArray(UE.UPrimitiveComponent)
local any=ks.BoxOverlapComponents(ctx,center,V(R,R,half+zpad),types,UE.UPrimitiveComponent.StaticClass(),ignored,output)
local n=output:Length()
if type(any)~='boolean' or any~=(n>0) then return 'X|overlap' end
local movable=UE.EComponentMobility.Movable
local function rotation(v)
 return string.format('%.2f,%.2f,%.2f',v.Pitch,v.Yaw,v.Roll)
end
local lines={table.concat({near>0 and 'N5' or obstaclesOnly and 'N3O' or intents and 'N4V' or zpad>0 and 'N3V' or trafficOnly and 'N2V' or 'N2',safe(level),string.format('%.6f',t),key(me),xyz(feet),xyz(anchor),
 xyz(me:GetVelocity()),string.format('%.2f',yaw),rad,half,meType,safe(profile),mode,
 R,table.concat(typeList,','),n},'|')}
if zpad>0 or intents or obstaclesOnly then lines[1]=lines[1]..'|'..zpad end
if near>0 then lines[1]=lines[1]..'|'..near end
local function meshShapes(c)
 local setup=c.StaticMesh.BodySetup
 if setup.CollisionTraceFlag==3 then return end
 local scale=c:K2_GetComponentScale()
 if scale.X<=0 or math.abs(scale.X-scale.Y)>0.0001 or math.abs(scale.X-scale.Z)>0.0001 then return end
 local agg=setup.AggGeom
 local boxes,caps,spheres,hulls=agg.BoxElems,agg.SphylElems,agg.SphereElems,agg.ConvexElems
 if agg.TaperedCapsuleElems:Length()>0 or
  boxes:Length()+caps:Length()+spheres:Length()+hulls:Length()>64 then return end
 local parts={'G,'..scale.X}
 local function enabled(e)
  local mode=e.CollisionEnabled
  if mode==0 or mode==2 or mode==4 then return false end
  if mode==1 or mode==3 or mode==5 then return true end
  error('unknown collision state')
 end
 for i=1,boxes:Length()do
  local e=boxes:Get(i)
  if enabled(e)then
   parts[#parts+1]=table.concat({'B',xyz(e.Center),rotation(e.Rotation),e.X,e.Y,e.Z},',')
  end
 end
 for i=1,caps:Length()do
  local e=caps:Get(i)
  if enabled(e)then
   parts[#parts+1]=table.concat({'C',xyz(e.Center),rotation(e.Rotation),e.Radius,e.Length},',')
  end
 end
 for i=1,spheres:Length()do
  local e=spheres:Get(i)
  if enabled(e)then parts[#parts+1]='S,'..xyz(e.Center)..','..e.Radius end
 end
 for i=1,hulls:Length()do
  local e=hulls:Get(i)
  if enabled(e)then
   local tr=e.Transform
   local s,q=tr.Scale3D,tr.Rotation
   if math.abs(q.W)<0.999999 or s.X<=0 or s.Y<=0 or s.Z<=0 then return end
   local b=e.ElemBox
   if hulls:Length()>8 then
    local l,h,t=b.Min,b.Max,tr.Translation
    parts[#parts+1]=string.format('h,%d,%d,%d,%d,%d,%d',
     math.floor(10*(l.X*s.X+t.X)),math.floor(10*(l.Y*s.Y+t.Y)),math.floor(10*(l.Z*s.Z+t.Z)),
     math.ceil(10*(h.X*s.X+t.X)),math.ceil(10*(h.Y*s.Y+t.Y)),math.ceil(10*(h.Z*s.Z+t.Z)))
   else
    parts[#parts+1]=table.concat({'H',xyz(b.Min),xyz(b.Max),xyz(tr.Translation),xyz(s)},',')
   end
  end
 end
 if #parts>1 then return table.concat(parts,';') end
end
local function trafficBox(c)
 local size=c.CollisionExtent
 local s=c:K2_GetComponentScale()
 if size.X>0 and size.Y>0 and size.Z>0 and s.X==1 and s.Y==1 and s.Z==1 then
  return 'V,'..xyz(size)
 end
end
local function boneCapsules(c,p)
 local km=UE.UKismetMathLibrary
 local asset=get(function()return c:GetPhysicsAsset()end) or c.SkeletalMesh.PhysicsAsset
 local bodies=asset.SkeletalBodySetups
 if not km or bodies:Length()>32 then return end
 local parts={'G,1'}
 for i=1,bodies:Length()do
  local b=bodies:Get(i)
  local mode=b.DefaultInstance.CollisionEnabled
  if mode==1 or mode==3 or mode==5 then
   local agg=b.AggGeom
   if agg.BoxElems:Length()+agg.SphereElems:Length()+agg.ConvexElems:Length()+agg.TaperedCapsuleElems:Length()>0
    or agg.SphylElems:Length()~=1 then return end
   local e=agg.SphylElems:Get(1)
   local m=e.CollisionEnabled
   if m==1 or m==3 or m==5 then
    local bone=b.BoneName
    if not c:DoesSocketExist(bone) then return end
    local tr=c:GetSocketTransform(bone,0)
    local s=tr.Scale3D
    if s.X<=0 or math.abs(s.X-s.Y)>0.0001 or math.abs(s.X-s.Z)>0.0001 then return end
    local o=km.TransformLocation(tr,e.Center)
    local u=km.TransformDirection(tr,km.GetUpVector(e.Rotation))
    local r=e.Radius*s.X
    local shaft=e.Length*s.X/2
    if math.abs(o.Z-center.Z)<=half+zpad+r+shaft*math.abs(u.Z)+0.2 then
     parts[#parts+1]=string.format('P,%d,%.0f,%.0f,%.0f,%.0f,%.0f,%.0f,%.0f,%.0f',
      i,(o.X-p.X)*10,(o.Y-p.Y)*10,(o.Z-p.Z)*10,u.X*1000,u.Y*1000,u.Z*1000,math.ceil(10*r),math.ceil(10*(r+shaft)))
    end
   elseif m~=0 and m~=2 and m~=4 then return end
  elseif mode~=0 and mode~=2 and mode~=4 then return end
 end
 if #parts>1 then return table.concat(parts,';') end
end
local function shape(c,kind,p)
 if kind=='@ROAD@' then
  local box=get(function()return trafficBox(c)end)
  if box then return box end
 end
 if c:IsA(UE.UBoxComponent.StaticClass()) then return 'B,'..xyz(c:GetScaledBoxExtent()) end
 if c:IsA(UE.UCapsuleComponent.StaticClass()) then
  return 'C,'..c:GetScaledCapsuleRadius()..','..c:GetScaledCapsuleHalfHeight()
 end
 if c:IsA(UE.USphereComponent.StaticClass()) then return 'S,'..c:GetScaledSphereRadius() end
 if kind=='StaticMeshComponent' then
  local bodies=get(function()return meshShapes(c)end)
  if bodies then return bodies end
 elseif kind=='SkeletalMeshComponent' then
  local bodies=get(function()return boneCapsules(c,p)end)
  if bodies then return bodies end
 end
 local o,e=ks.GetComponentBounds(c)
 return 'A,'..xyz(o)..','..xyz(e)
end
local function assetName(c,typ)
 if typ=='StaticMeshComponent' then
  return ks.GetObjectName(c.StaticMesh)
 elseif typ=='SkeletalMeshComponent' then
  local asset=get(function()return c:GetSkeletalMeshAsset()end) or c.SkeletalMesh
  if asset then return ks.GetObjectName(asset) end
 end
end
local reverse={}
local road=false
local function read(c)
 local response=c:GetCollisionResponseToChannel(meType)
 if response==0 or response==1 then return 'ignored' end
 if response~=2 then return 'failed' end
 local ch=c:GetCollisionObjectType()
 if reverse[ch]==nil then reverse[ch]=cap:GetCollisionResponseToChannel(ch) end
 if reverse[ch]==0 or reverse[ch]==1 then return 'ignored' end
 if reverse[ch]~=2 then return 'failed' end
 local mode=c:GetCollisionEnabled()
 if mode==0 or mode==2 or mode==4 then return 'ignored' end
 if mode~=1 and mode~=3 and mode~=5 then return 'failed' end
 local mobility=c.Mobility
 if type(mobility)~='number' or type(movable)~='number' then return 'failed' end
 if mobility==0 or mobility==1 then return 'fixed' end
 if mobility~=movable then return 'failed' end
 local owner=c:GetOwner()
 if owner==me or c==cap then return 'self' end
 local typ=kind(c)
 if typ=='@ROAD@' then road=true end
 local asset=safe(get(function()return assetName(c,typ)end))
 local vehicle=false
 if trafficOnly or obstaclesOnly or near>0 then
  if typ=='-' or ((typ=='StaticMeshComponent' or typ=='SkeletalMeshComponent') and asset=='-') then
   return 'failed'
  end
  vehicle=typ=='@ROAD@' or asset:find('@TRAM_STATIC@',1,true)==1 or asset:find('@TRAM_SKELETAL@',1,true)==1
  if near>0 then
   if not vehicle then
    local origin,e=ks.GetComponentBounds(c)
    if math.abs(origin.X-center.X)>near+e.X or math.abs(origin.Y-center.Y)>near+e.Y
     or math.abs(origin.Z-center.Z)>half+math.min(zpad,320)+e.Z then return 'other' end
   end
  elseif trafficOnly~=vehicle then return 'other' end
 end
 local id,actor=key(c),key(owner)
 if id=='-' or actor=='-' then return 'failed' end
 local p=c:K2_GetComponentLocation()
 local rot=c:K2_GetComponentRotation()
 local vel=get(function()return c:GetComponentVelocity()end)
 local spec=table.concat({'T',kind(owner),typ,safe(c:GetCollisionProfileName()),ch,mode,mobility,response,reverse[ch],asset},'|')
 local row=table.concat({actor,id,xyz(p),rotation(rot),xyz(vel),shape(c,typ,p)},'|')
 local dx,dy=p.X-center.X,p.Y-center.Y
 return {dx*dx+dy*dy,spec,row,vehicle}
end
local counts={ignored=0,fixed=0,failed=0,self=0,duplicates=0,other=0}
local seen={}
local function unique(c)
 if seen[c] then return 'duplicates' end
 seen[c]=true
 return read(c)
end
local found={}
local inspected=math.min(intents and 1536 or 384,n)
for i=1,inspected do
 local ok,row=pcall(function()return unique(output:Get(i))end)
 if not ok then counts.failed=counts.failed+1
 elseif type(row)=='table' then found[#found+1]=row
 else counts[row]=counts[row]+1 end
end
if #found>1 then
 table.sort(found,function(a,b)
  if a[4]~=b[4] then return a[4] end
  return a[1]<b[1] or (a[1]==b[1] and a[3]<b[3])
 end)
end
local function movements()
 local cls=UE.UTrafficFlowManager.StaticClass()
 local manager=sp.GetSPGameSystem(cls)
 if not manager or not manager:IsA(cls) or not manager:GetIsSystemActive() then return end
 local cars=manager.Vehicles
 local size=cars:Length()
 if size<1 or size>60 then return end
 local rows={}
 for i=1,size do
  local v=cars:Get(i)
  local d=v.DrivingStatus
  rows[i]=string.format('%d,%.3f,%.3f,%.3f,%d,%d,%d,%d,%d',i,v.DistanceAlongLane,v.Speed,v.TargetSpeed,v.MovementIndex,v.ReservationState,d.MotionStatus,d.TurnStatus,v.VehicleConfigID)
 end
 return table.concat(rows,';')
end
local data=intents and road and get(movements) or nil
@PACK@
local totals={'Z',sent,counts.ignored,counts.fixed,counts.self,counts.failed,n-inspected+#found-sent,counts.duplicates}
if trafficOnly or obstaclesOnly or near>0 then totals[#totals+1]=counts.other end
lines[#lines+1]=table.concat(totals,'|')
return table.concat(lines,'\n')
""".replace("@ROAD@", ROAD_COMPONENT).replace("@TRAM_STATIC@", TRAM_PREFIXES[0]).replace("@TRAM_SKELETAL@", TRAM_PREFIXES[1])

# Keep the original query byte-for-byte for smaller readers and comparisons.
_LEGACY_PACKING = r"""local used,classes,sent,kinds=#lines[1]+1,0,0,{}
for _,pair in ipairs(found)do
 local spec=pair[2]
 local index=kinds[spec]
 local row='C|'..(index or classes+1)..'|'..pair[3]
 local reserve=near>0 and not pair[4] and data and #data+3 or 0
 if used+#row+1+(index and 0 or #spec+1)+reserve>7000 then break end
 if not index then
  classes=classes+1
  kinds[spec]=classes
  used=used+#spec+1
  lines[#lines+1]=spec
 end
 used=used+#row+1
 sent=sent+1
 lines[#lines+1]=row
end
if intents then
 if data and used+#data+3>7000 then data='full' end
 lines[#lines+1]='I|'..(data or (road and 'unavailable' or 'empty'))
end"""

# Keep the same priority order. Once the first row does not fit, count bytes
# for the remaining inspected components without issuing any additional reads.
# B1 reports the body size including line feeds, excluding B and Z themselves.
_EXTENDED_PACKING = r"""local budget=@BYTES@
local used,classes,sent,kinds=#lines[1]+1,0,0,{}
local tail=intents and (data or (road and 'unavailable' or 'empty')) or nil
local intentBytes=tail and #tail+3 or 0
local needed=used+intentBytes
local full=false
for _,pair in ipairs(found)do
 local spec=pair[2]
 local index=kinds[spec]
 local row='C|'..(index or classes+1)..'|'..pair[3]
 local bytes=#row+1+(index and 0 or #spec+1)
 needed=needed+bytes
 if not index then
  classes=classes+1
  kinds[spec]=classes
 end
 local reserve=data and (near==0 or pair[4]) and 7 or intentBytes
 if used+bytes+reserve>budget then full=true end
 if not full then
  if not index then lines[#lines+1]=spec end
  lines[#lines+1]=row
  used=used+bytes
  sent=sent+1
 end
end
if tail then
 lines[#lines+1]='I|'..(used+intentBytes>budget and 'full' or tail)
end
lines[#lines+1]=table.concat({'B1',budget,n-inspected,#found-sent,needed},'|')"""
