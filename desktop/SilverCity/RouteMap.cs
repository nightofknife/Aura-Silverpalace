using System.Globalization;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Media;

namespace Aura.SilverCity;

internal sealed record RoadLayer(string Revision,Point[][] Roads,Dictionary<int,(int Item,Point At)> Anchors)
{
    static readonly Lazy<RoadLayer?> cache=new(Load);
    public static RoadLayer? World=>cache.Value;

    static RoadLayer? Load()
    {
        string file=Path.Combine(AppContext.BaseDirectory,"地图","主城路网.json");
        try
        {
            if(!File.Exists(file))return null;
            using var doc=JsonDocument.Parse(File.ReadAllBytes(file));
            var root=doc.RootElement;
            if(root.Text("map_id")!="SP_OW_Main"||root.Text("revision").Length!=64)return null;
            var roads=Lines(root.Field("roads"));
            var anchors=new Dictionary<int,(int,Point)>();
            foreach(var a in root.GetProperty("points").EnumerateArray())
                anchors.Add(a[0].GetInt32(),(a[1].GetInt32(),new(a[2].GetDouble(),a[3].GetDouble())));
            return new(root.Text("revision"),roads,anchors);
        }
        catch(Exception e) when(e is JsonException or IOException or InvalidOperationException or
          ArgumentException or KeyNotFoundException or IndexOutOfRangeException or FormatException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    public static Point? Coordinate(JsonElement pair) =>
        pair.ValueKind==JsonValueKind.Array && pair.GetArrayLength()>=2 &&
        pair[0].ValueKind==JsonValueKind.Number && pair[1].ValueKind==JsonValueKind.Number &&
        pair[0].TryGetDouble(out double x) && pair[1].TryGetDouble(out double y) &&
        Math.Abs(x)<1e8 && Math.Abs(y)<1e8 ? new Point(x,y) : null;

    public static Point[][] Lines(JsonElement rows)
    {
        if(rows.ValueKind!=JsonValueKind.Array)return [];
        var lines=new List<Point[]>();
        foreach(var row in rows.EnumerateArray())
        {
            if(row.ValueKind!=JsonValueKind.Array || row.GetArrayLength()<2)continue;
            var points=new List<Point>();
            foreach(var point in row.EnumerateArray())
            {
                if(Coordinate(point) is not Point p){points.Clear();break;}
                points.Add(p);
            }
            if(points.Count>1)lines.Add(points.ToArray());
        }
        return lines.ToArray();
    }
}

// The only live coordinates are the public navigation events from this request.
// Plan geometry, background traffic lanes and sampled trails are separate layers.
internal sealed class RouteMap : FrameworkElement
{
    readonly List<Point> trail=[];
    Point[][] path=[];
    Point? player,goal;
    int? epoch,point;
    bool matching;
    double scale=1;
    RoadLayer? layer;
    readonly Brush ink=Willow.Brush(Willow.Green),paper=Willow.Brush(Willow.Paper),ochre=Willow.Brush(Willow.Brown);
    readonly Pen roadEdge=new(Willow.Brush("#B2B59F"),8), road=new(Willow.Brush("#EBE9D8"),5.5);
    readonly Pen grid=new(Willow.Brush("#CFD0BB"),.8);
    readonly Pen route=new(Willow.Brush("#2B4C32"),3){DashStyle=new DashStyle([2,2],0),DashCap=PenLineCap.Round};
    readonly Pen history=new(Willow.Brush("#805E32"),2.3);
    readonly Pen border=new(Willow.Brush(Willow.Warm),2);
    readonly Brush land=Willow.Brush("#DBDDC9");
    StreamGeometry? streets;
    Point center;
    Size lastSize;
    double units;
    public string Caption {get;private set;}="等待定位";

    public void Update(JsonElement map)
    {
        if(map.ValueKind!=JsonValueKind.Object)
        {
            Reset();
            return;
        }
        layer=RoadLayer.World;
        bool ok=layer!=null && map.Text("map_id")=="SP_OW_Main" && layer.Revision==map.Text("revision");
        int? id=map.Number("point"), next=map.Number("epoch");
        if(next!=epoch || point!=id || matching!=ok)
        {
            trail.Clear();streets=null;scale=1;
        }
        matching=ok; epoch=next;point=id;
        path=ok?RoadLayer.Lines(map.Field("path")):[];
        goal=ok && id is int key && layer!.Anchors.TryGetValue(key,out var hit)?hit.At:null;
        player=RoadLayer.Coordinate(map.Field("player"));
        if(player is Point here)
        {
            if(trail.Count>0 && (here-trail[^1]).Length>5000)trail.Clear();
            if(trail.Count==0 || (here-trail[^1]).Length>20)trail.Add(here);
            if(trail.Count>256)trail.RemoveAt(0);
        }
        Caption=!matching?"路网版本不匹配，已隐藏路线与点位":player is Point cur && goal is Point to ? $"距目标约 {(to-cur).Length/100:0.#} 米（平面直线）"
            : goal!=null?"等待角色位置":player!=null?"当前角色位置":"等待定位";
        InvalidateVisual();
    }

    public void Reset()
    {
        point=epoch=null;player=goal=null;
        matching=false;streets=null;path=[];trail.Clear();scale=1;
        Caption="等待定位";
        InvalidateVisual();
    }

    public void Zoom(double amount)
    {
        scale=amount==0?1:Math.Clamp(scale*amount,.25,8);
        streets=null;
        InvalidateVisual();
    }

    Point Project(Point p)=>new(ActualWidth/2+(p.X-center.X)*units,ActualHeight/2-(p.Y-center.Y)*units);

    StreamGeometry GeometryFor(IEnumerable<IEnumerable<Point>> rows)
    {
        var geometry=new StreamGeometry();
        using(var shape=geometry.Open())
        {
            foreach(var line in rows)
            {
                bool first=true;
                foreach(var p in line)
                {
                    if(first){shape.BeginFigure(Project(p),false,false);first=false;}
                    else shape.LineTo(Project(p),true,true);
                }
            }
        }
        geometry.Freeze();
        return geometry;
    }

    void Label(DrawingContext d,string text,Point position,bool centered=false)
    {
        var t=new FormattedText(text,CultureInfo.CurrentCulture,FlowDirection.LeftToRight,
            new Typeface("Microsoft YaHei UI"),14,ink,VisualTreeHelper.GetDpi(this).PixelsPerDip);
        double x=Math.Clamp(position.X-t.Width/2,10,Math.Max(10,ActualWidth-t.Width-32));
        double y=Math.Clamp(position.Y-(centered?0:42),16,Math.Max(16,ActualHeight-65));
        d.DrawRoundedRectangle(paper,Willow.Edge,new Rect(x-7,y-4,t.Width+14,t.Height+8),3,3);
        d.DrawText(t,new Point(x,y));
    }

    protected override void OnRender(DrawingContext d)
    {
        var size=RenderSize;
        if(size.Width<80 || size.Height<80)return;
        d.PushClip(new RectangleGeometry(new Rect(size)));
        d.DrawRectangle(land,null,new Rect(size));
        for(double x=0;x<size.Width;x+=40)d.DrawLine(grid,new(x,0),new(x,size.Height));
        for(double y=0;y<size.Height;y+=40)d.DrawLine(grid,new(0,y),new(size.Width,y));
        if(player==null && goal==null)
        {
            Label(d,matching||point==null?"等待可用的采集点位与角色位置":"路网不可用，请检查配套地图",new(size.Width/2,size.Height/2),true);
            d.Pop();return;
        }
        var a=player??goal!.Value;
        var b=goal??a;
        var bounds=new Rect(a,b);
        foreach(var leg in path)foreach(var p in leg)bounds.Union(p);
        double desired=Math.Min((size.Width-135)/Math.Max(16000,bounds.Width),(size.Height-140)/Math.Max(9400,bounds.Height))*scale;
        if(streets==null || size!=lastSize || Math.Abs(desired-units)>units*.12 ||
            Math.Abs(Project(a).X-size.Width/2)>size.Width*.42 || Math.Abs(Project(a).Y-size.Height/2)>size.Height*.38)
        {
            units=Math.Max(desired,.00001);lastSize=size;
            center=scale>1?a:new(bounds.X+bounds.Width/2,bounds.Y+bounds.Height/2);
            streets=GeometryFor(matching?layer!.Roads:[]);
        }
        d.DrawGeometry(null,roadEdge,streets);
        d.DrawGeometry(null,road,streets);
        if(matching && point is int id && layer!.Anchors.TryGetValue(id,out var goalEntry))
        {
            var outline=new Pen(Willow.Brush("#627258"),1.5);
            foreach(var anchor in layer.Anchors.Values)
                if(anchor.Item==goalEntry.Item && anchor.At!=b)
                    d.DrawEllipse(paper,outline,Project(anchor.At),3.2,3.2);
        }
        if(path.Length>0)d.DrawGeometry(null,route,GeometryFor(path));
        if(trail.Count>1)d.DrawGeometry(null,history,GeometryFor([trail]));
        if(goal is Point dest)
        {
            var g=Project(dest);
            d.DrawEllipse(ink,border,g,10,10);
            d.DrawRectangle(paper,null,new Rect(g.X-3,g.Y-3,6,6));
            if(g.X>=68&&g.X<=size.Width-68&&g.Y>109&&g.Y<=size.Height-55)Label(d,"目标采集点",g);
        }
        if(player is Point feet)
        {
            var at=Project(feet);
            d.DrawEllipse(ochre,border,at,11,11);
            d.DrawEllipse(paper,null,at,3.6,3.6);
        }
        d.Pop();
    }
}
