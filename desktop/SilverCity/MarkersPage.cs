using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace Aura.SilverCity;

internal sealed record MarkerEntry(MarkerDot Dot,string District,string Zone)
{
    public static Dictionary<string,MarkerEntry> Load(Dictionary<string,Point> zones)
    {
        using var doc=JsonDocument.Parse(File.ReadAllBytes(Path.Combine(AppContext.BaseDirectory,"地图","地图标注.json")));
        var root=doc.RootElement;
        if(root.Text("map_id")!="SP_OW_Main" || root.Text("revision")!=RoadLayer.World?.Revision)
            throw new InvalidDataException("路网与图集版本不符。");
        var entries=new Dictionary<string,MarkerEntry>();
        foreach(var area in root.Field("zoneXY").EnumerateObject())
            if(RoadLayer.Coordinate(area.Value) is Point label)zones[area.Name]=label;
        foreach(var p in root.Field("points").EnumerateArray())
        {
            var xyz=p.Field("xyz_cm");
            if(RoadLayer.Coordinate(xyz) is not Point at || xyz.GetArrayLength()!=3 ||
               !xyz[2].TryGetDouble(out double z) || !double.IsFinite(z))
                throw new InvalidDataException("点位坐标无效。");
            var dot=new MarkerDot(p.Text("uid"),p.Text("display_name"),p.Text("category"),at,z,p.Flag("trackable"));
            entries.Add(dot.Id,new(dot,p.Text("district"),p.Text("zone")));
        }
        if(entries.Count==0)throw new InvalidDataException("缺少点位。");
        return entries;
    }
}

public partial class MainWindow
{
    Dictionary<string,MarkerEntry>? markerEntries;
    readonly Dictionary<string,Point> markerZones=[];
    Action? updateMarkers;
    int markerRevision;
    bool markerFollow;
    string markerPriority="";

    Dictionary<string,object> MarkerArgs()=>new()
    {
        ["categories"]=options.MarkerCategories,["district"]=options.MarkerDistrict,["zone"]=options.MarkerZone,
        ["priority"]=markerPriority,["follow"]=markerFollow
    };

    void MarkersPage()
    {
        PageTitle("地图标注","拖动或选择分区可暂停跟随视角。点「复位」回到玩家位置。");
        try { markerEntries??=MarkerEntry.Load(markerZones); }
        catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or JsonException
            or InvalidDataException or ArgumentException or InvalidOperationException)
        {
            Add(Info("未能加载主城地图，请完整更新助手与地图文件。"+ex.Message));
            return;
        }
        var entries=markerEntries;
        var map=new MarkerMap{Height=442,ClipToBounds=true,Zones=markerZones};
        AutomationProperties.SetName(map,"主城点位与引导路线");
        var title=Txt("",18,teal,true);
        var note=Txt("",14,muted);
        var counts=Txt("",13,teal,true);
        var categories=new StackPanel();
        var checks=new Dictionary<string,CheckBox>();
        var totals=new Dictionary<string,TextBlock>();
        var areas=entries.Values.Select(e=>e.District).Distinct().Order().ToArray();
        if(!areas.Contains(options.MarkerDistrict))options.MarkerDistrict="";
        var district=new ComboBox{ItemsSource=new[]{"全部街区"}.Concat(areas),
            SelectedIndex=Array.IndexOf(areas,options.MarkerDistrict)+1};
        AutomationProperties.SetName(district,"筛选街区");
        var zone=new ComboBox();
        AutomationProperties.SetName(zone,"筛选分区");
        bool changingZones=false,browseRequested=false;
        bool InDistrict(MarkerEntry e)=>options.MarkerDistrict=="" || e.District==options.MarkerDistrict;
        void Zones()
        {
            changingZones=true;
            var choices=entries.Values.Where(InDistrict).Select(e=>e.Zone).Distinct().Order().ToArray();
            if(!choices.Contains(options.MarkerZone))options.MarkerZone="";
            zone.ItemsSource=new[]{"全部分区"}.Concat(choices);
            zone.SelectedIndex=Array.IndexOf(choices,options.MarkerZone)+1;
            changingZones=false;
        }
        Zones();
        var regions=Two(district,zone);
        regions.ColumnDefinitions[1].Width=new GridLength(6);
        var groups=entries.Values.GroupBy(e=>e.Dot.Group)
            .OrderByDescending(g=>options.MarkerCategories?.Contains(g.Key)==true)
            .ThenByDescending(g=>g.Key.Contains("宝箱")).ThenBy(g=>g.Key).ToArray();
        var selected=(options.MarkerCategories??[]).Intersect(groups.Select(g=>g.Key)).ToHashSet();
        options.MarkerCategories=selected.ToArray();
        MarkerDot[] shown=[];
        Rect? areaBounds=null;
        void Browse()=>map.Browse(areaBounds,options.MarkerZone.Length>0?options.MarkerZone:null);
        bool Active()=>work.Active && work.Command=="markers";
        void Change(string? defer=null)
        {
            if(Active() && !stopping)
            {
                try
                {
                    var args=MarkerArgs();
                    if(defer!=null)args["defer"]=defer;
                    worker.UpdateMarkers(work.RunId,++markerRevision,args);
                }
                catch(IOException ex){RequestStop();Hint.Text=ex.Message+" 已请求停止标注。";}
            }
            updateMarkers?.Invoke();
        }
        void Filter(bool apply=true,bool areaChanged=false)
        {
            var local=entries.Values.Where(e=>InDistrict(e) && (options.MarkerZone=="" || e.Zone==options.MarkerZone)).ToArray();
            if(areaChanged)
            {
                var bounds=Rect.Empty;
                foreach(var entry in local)bounds.Union(entry.Dot.XY);
                areaBounds=options.MarkerDistrict=="" && options.MarkerZone==""?null:bounds;
                browseRequested=apply;
                Browse();
            }
            shown=local.Where(e=>selected.Contains(e.Dot.Group)).Select(e=>e.Dot).ToArray();
            var numbers=local.GroupBy(e=>e.Dot.Group).ToDictionary(g=>g.Key,g=>g.Count());
            foreach(var (name,box) in checks)
            {
                box.IsChecked=selected.Contains(name);
                totals[name].Text=numbers.GetValueOrDefault(name).ToString();
            }
            if(!shown.Any(p=>p.Id==markerPriority))markerPriority="";
            options.MarkerCategories=selected.ToArray();
            if(apply){SaveOptions();Change();}
        }
        district.SelectionChanged+=(_,_)=>{
            options.MarkerDistrict=district.SelectedIndex>0?(string)district.SelectedItem:"";
            options.MarkerZone="";
            Zones();
            Filter(areaChanged:true);
        };
        zone.SelectionChanged+=(_,_)=>{
            if(changingZones)return;
            options.MarkerZone=zone.SelectedIndex>0?(string)zone.SelectedItem:"";
            Filter(areaChanged:true);
        };
        foreach(bool track in new[]{true,false})
        {
            categories.Children.Add(Space(Txt(track?"可跟随":"仅标注",13,teal,true),track?0:15,bottom:6));
            foreach(var g in groups.Where(g=>g.First().Dot.Trackable==track))
            {
                string name=g.Key;
                var box=checks[name]=new CheckBox{Content=name,MinHeight=29};
                AutomationProperties.SetName(box,name);
                box.Click+=(_,_)=>{if(box.IsChecked==true)selected.Add(name);else selected.Remove(name);Filter();};
                categories.Children.Add(Pair(box,totals[name]=Txt("",13,muted)));
            }
        }
        var list=new ScrollViewer{Content=categories,Height=256,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled,Padding=new Thickness(0,0,9,0)};
        void Recenter(){browseRequested=false;map.Zoom(0);}
        var follow=Toggle("跟随指路","自动切换到下个目标",markerFollow,v=>{markerFollow=v;Recenter();Change();});
        var camera=new CheckBox{Content="跟随镜头",IsChecked=options.MarkerCamera,
            ToolTip="镜头朝向保持向上，移动时自动拉近。关闭后地图保持北向上。"};
        camera.Click+=(_,_)=>{options.MarkerCamera=camera.IsChecked==true;Recenter();SaveOptions();updateMarkers?.Invoke();};
        map.PointClicked=id=>{
            if(stopping || !entries[id].Dot.Trackable || Active() && work.Markers.Number("revision")==null)return;
            markerPriority=id;
            markerFollow=true;
            follow.IsChecked=true;
            Recenter();
            Change();
        };
        var hide=new CheckBox{Content="隐藏已完成",IsChecked=options.HideCompletedMarkers};
        hide.Click+=(_,_)=>{options.HideCompletedMarkers=hide.IsChecked==true;SaveOptions();updateMarkers?.Invoke();};
        var start=Click("开启实时标注",async ()=>{
            if(Active()){RequestStop();return;}
            if(busy || ExplainInvalidOrder())return;
            markerRevision=0;
            await Run("markers",MarkerArgs());
        },true);
        var later=Bare("稍后再去",()=>{
            string id=work.Markers.Text("target");
            if(!Active()||stopping||id=="")return;
            markerPriority="";
            Change(id);
        });
        later.ToolTip="先去其他点，保留这个目标的未完成状态";
        var all=Bare("全选",()=>{selected.UnionWith(checks.Keys);Filter();});
        var none=Bare("清空",()=>{selected.Clear();Filter();});
        var zoom=Row(Bare("−",()=>map.Zoom(1/1.45)),Bare("＋",()=>map.Zoom(1.45)),Bare("复位",Recenter));
        var top=Pair(title,later);
        var footer=Pair(counts,zoom);
        var header=Col(top,Space(note,4));
        header.MinHeight=62;
        var side=Col(start,Space(follow,14),Space(Pair(camera,hide),13),Space(Divider(),10,bottom:7),
            Pair(Txt("标注内容",16,ink,true),Row(all,none)),Space(regions,6),Space(list,12));
        var layout=Split(Panel(Col(header,Space(map,8),Space(footer,6)),padding:14),
                         Panel(side,Willow.Wash,16),right:258,breakpoint:656);
        void SizeMap()
        {
            double height=Math.Clamp(Scroller.ActualHeight-201,220,760);
            map.Height=height;
            list.Height=Math.Max(146,height-150);
        }
        void Resize(object sender,SizeChangedEventArgs e)=>SizeMap();
        layout.Loaded+=(_,_)=>{Scroller.SizeChanged+=Resize;SizeMap();};
        layout.Unloaded+=(_,_)=>Scroller.SizeChanged-=Resize;
        Add(layout);
        Add(Space(Txt("红圈标出目标，绿线指路，紫色菱形标出装置，蓝色图钉提示手动传送。确认目标消失才计入访问。",13,muted),10));
        static HashSet<string> Ids(JsonElement value)=>value.ValueKind==JsonValueKind.Array
            ? value.EnumerateArray().Select(v=>v.ToString()).ToHashSet() : [];
        updateMarkers=()=>{
            bool active=Active(), ready=active && work.Markers.Number("revision")==markerRevision;
            var frame=ready?work.Markers:default;
            bool waiting=active && !ready;
            var visited=Ids(frame.Field("visited"));
            var hidden=Ids(frame.Field("hidden"));
            string target=ready?frame.Text("target"):markerPriority;
            if(visited.Contains(markerPriority)||hidden.Contains(markerPriority))markerPriority="";
            var player=RoadLayer.Coordinate(frame.Field("player"));
            var pin=frame.Field("pin");
            var yaw=frame.Field("yaw");
            var cameraYaw=frame.Field("camera_yaw");
            map.ShowPoints(shown,visited,hidden,options.HideCompletedMarkers);
            map.Track(player,yaw.ValueKind==JsonValueKind.Number?yaw.GetDouble():null,target,
                RoadLayer.Lines(frame.Field("path")),RoadLayer.Coordinate(pin.Field("marker_cm")),
                pin.Text("name"),active && (markerFollow || options.MarkerCamera),
                frame.Field("devices") is {ValueKind:JsonValueKind.Array} devices
                    ? devices.EnumerateArray().Select(v=>v.ToString()).ToArray() : null,
                cameraYaw.ValueKind==JsonValueKind.Number?cameraYaw.GetDouble():null,frame.Flag("moving"),options.MarkerCamera);
            if(browseRequested && !waiting){Browse();browseRequested=false;}
            start.IsEnabled=active?!stopping:!busy;
            start.Content=active?(stopping?"正在停止":"停止标注"):"开启实时标注";
            bool canEdit=!active || !stopping && work.Markers.Number("revision")!=null;
            follow.IsEnabled=categories.IsEnabled=district.IsEnabled=zone.IsEnabled=all.IsEnabled=none.IsEnabled=canEdit;
            int total=frame.Number("total")??shown.Count(p=>p.Trackable);
            int blocked=frame.Number("blocked")??0;
            later.Visibility=ready && target.Length>0 && total-visited.Count>1?Visibility.Visible:Visibility.Collapsed;
            counts.Text=ready?$"已访问 {visited.Count} / {total}    此前已完成 {hidden.Count}"+(blocked>0?$"    暂无路线 {blocked}":"")
                :$"已选 {shown.Length} 处    可跟随 {total} 处";
            title.Text=ready && work.Phase=="finished"?"所选目标已完成":markerFollow?"跟随指路":"主城地图";
            if(entries.TryGetValue(target,out var entry))
            {
                title.Text=entry.Dot.Name+"  ·  "+entry.Zone;
                if(player is Point at && frame.Field("player").GetArrayLength()==3)
                {
                    double dz=(entry.Dot.Z-frame.Field("player")[2].GetDouble())/100;
                    title.Text+=frame.Number("walk_m") is int metres
                        ? (frame.Flag("partial")?$"  ·  可引导约 {metres} 米":
                           pin.ValueKind==JsonValueKind.Object?$"  ·  传送后步行约 {metres} 米":$"  ·  剩余步行约 {metres} 米")
                        : $"  ·  直距 {(entry.Dot.XY-at).Length/100:0.#} 米";
                    if(Math.Abs(dz)>1.5)title.Text+=$"  {(dz>0?"↑":"↓")}{Math.Abs(dz):0.#} 米";
                }
            }
            note.Text=waiting?"正在同步标注…":active?work.Message:
                work.Command=="markers" && work.HasRun?work.Message:"可先浏览地图。进入主城后开启实时标注，读取当前位置和进度。";
        };
        Filter(false,areaChanged:true);
        updateMarkers();
    }
}
