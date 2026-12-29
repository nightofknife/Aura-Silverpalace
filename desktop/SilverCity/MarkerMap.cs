using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace Aura.SilverCity;

internal sealed record MarkerDot(string Id,string Name,string Group,Point XY,double Z,bool Trackable=true);

// World positions are centimetres. Browsing uses +Y up, tracking may turn the camera forward to the top.
// The control reports a preference only. Even clicking the current target cannot mark it visited.
internal sealed class MarkerMap : FrameworkElement
{
    static readonly StreamGeometry[] Roads=(RoadLayer.World?.Roads??[]).Select(lane=>Lines([lane])).ToArray();
    static readonly Rect Extent=Roads.Aggregate(Rect.Empty,(area,lane)=>Rect.Union(area,lane.Bounds));
    static readonly BitmapImage? Terrain=ReadTerrain();
    static readonly Brush Land=Willow.Brush(Terrain==null?"#DBDFCF":"#C0CCBF"), Paper=Willow.Brush(Willow.Paper),
        Road=Willow.Brush("#F1EFDF"), Curb=Willow.Brush("#B6BCA8"), Ink=Willow.Brush(Willow.Green),
        Water=Willow.Brush("#295E7C"), Wine=Willow.Brush(Willow.Wine), Muted=Willow.Brush("#737F71"),
        Brass=Willow.Brush("#986521"), Violet=Willow.Brush("#655482"), Jade=Willow.Brush("#29725A"),
        ZoneBg=Willow.Brush("#CCF3F1E7"), ZoneText=Willow.Brush("#535F4F");
    static readonly Pen Rim=new(Paper,1.3), GridPen=new(Willow.Brush("#39909881"),.65),
        Tick=new(Muted,1.5), Ring=new(Wine,2), Ruler=new(Ink,1.4);
    static readonly Geometry Arrow=Geometry.Parse("M15,0 -9,-9 -5,0 -9,9Z");
    static readonly Geometry North=Geometry.Parse("M0,-19 -4,-10 4,-10Z");
    static readonly Geometry Diamond=Geometry.Parse("M0,-9 9,0 0,9 -9,0Z");
    static readonly Geometry Pin=Geometry.Parse("M0,0 C-3,-4 -11,-12 -11,-18 A11,11 0 1 1 11,-18 C11,-12 3,-4 0,0Z");
    static readonly Typeface Face=new("Microsoft YaHei UI");

    IReadOnlyList<MarkerDot> dots=[];
    IReadOnlySet<string> visited=new HashSet<string>(), hidden=new HashSet<string>();
    bool hideVisited,following,dragging,browsing;
    string? target,pressed,zone;
    string pinName="";
    Point? player,pin,pan;
    Point center,dragOrigin,dragCenter;
    Rect? region;
    Matrix projection=Matrix.Identity,inverse=Matrix.Identity;
    double mapAngle,panAngle,panUnits;
    long movingUntil;
    MarkerDot? hover;
    double? yaw,cameraYaw;
    double zoom=1,units=.001;
    StreamGeometry route=Lines([]);
    readonly List<(Point XY,string Name)> devices=[];
    readonly List<Rect> tags=[];
    RenderTargetBitmap? overview;
    (Point,double,double,Size,double) overviewView;
    bool Tracking=>following && !browsing && pan==null;
    bool ShowNorth=>mapAngle!=0 || Tracking && cameraYaw!=null && pin==null;
    public Action<string>? PointClicked;
    public IReadOnlyDictionary<string,Point> Zones {get;init;}=new Dictionary<string,Point>();

    static BitmapImage? ReadTerrain()
    {
        try
        {
            using var stream=File.OpenRead(Path.Combine(AppContext.BaseDirectory,"地图","主城地形.png"));
            var image=new BitmapImage();
            image.BeginInit();
            image.CacheOption=BitmapCacheOption.OnLoad;
            image.StreamSource=stream;
            image.EndInit();
            image.Freeze();
            return image;
        }
        catch(Exception e) when(e is IOException or UnauthorizedAccessException or NotSupportedException or FileFormatException)
        {
            return null;
        }
    }

    public void ShowPoints(IReadOnlyList<MarkerDot> points,IReadOnlySet<string> visited,
        IReadOnlySet<string> hidden,bool hideVisited)
    {
        if(points!=dots || this.hideVisited!=hideVisited || !this.visited.SetEquals(visited) || !this.hidden.SetEquals(hidden))
            overview=null;
        dots=points;
        this.visited=visited;
        this.hidden=hidden;
        this.hideVisited=hideVisited;
        InvalidateVisual();
    }

    public void Track(Point? player,double? yaw,string? target,Point[][] path,Point? pin,string pinName,bool follow,
        IReadOnlyList<string>? devices=null,double? cameraYaw=null,bool moving=false,bool rotate=true)
    {
        if(follow!=following || pin!=this.pin)Zoom(0);
        if(!follow || player==null || pin!=null)movingUntil=0;
        else if(moving)movingUntil=Environment.TickCount64+3000;
        this.player=player;
        this.yaw=yaw;
        this.cameraYaw=rotate && cameraYaw is double a && double.IsFinite(a)?a:null;
        this.target=target;
        this.pin=pin;
        this.pinName=pinName;
        following=follow;
        route=Lines(path);
        this.devices.Clear();
        if(devices!=null)
            for(int i=0;i<Math.Min(devices.Count,path.Length);i++)
                if(path[i].Length>0 && !string.IsNullOrWhiteSpace(devices[i]))
                    this.devices.Add((path[i][^1],devices[i]));
        InvalidateVisual();
    }

    public void Zoom(double factor)
    {
        if(factor==0){zoom=1;pan=null;browsing=false;overview=null;}
        else zoom=Math.Clamp(zoom*factor,.25,64);
        InvalidateVisual();
    }

    public void Browse(Rect? bounds,string? zone=null)
    {
        region=bounds is {IsEmpty:false}?bounds:null;
        this.zone=zone;
        Zoom(0);
        browsing=following;
    }

    static StreamGeometry Lines(Point[][] paths)
    {
        var geometry=new StreamGeometry();
        using(var shape=geometry.Open())
            foreach(var line in paths)
            {
                if(line.Length<2)continue;
                // Never draw a line connecting separate walking legs across a transfer.
                shape.BeginFigure(line[0],false,false);
                for(int i=1;i<line.Length;i++)shape.LineTo(line[i],true,true);
            }
        geometry.Freeze();
        return geometry;
    }

    Point Project(Point p)=>projection.Transform(p);
    bool Done(MarkerDot dot)=>visited.Contains(dot.Id)||hidden.Contains(dot.Id);

    void Frame(MarkerDot? goal)
    {
        mapAngle=0;
        if(pan is Point manual)
        {
            center=manual;
            mapAngle=panAngle;
            units=zoom*panUnits;
        }
        else if(Tracking && pin==null && player is Point here)
        {
            center=here;
            if(cameraYaw is double angle)mapAngle=angle-90;
            // Hold the close view through brief stops and change direction without zoom flicker.
            units=zoom*ActualWidth/(Environment.TickCount64<movingUntil ? 12000 : 30000);
        }
        else
        {
            Rect bounds=region??Extent;
            if(Tracking && pin is Point transfer)
            {
                bounds=new Rect(transfer,goal?.XY??transfer);
                if(player is Point origin)bounds.Union(origin);
                if(!route.IsEmpty())bounds.Union(route.Bounds);
            }
            else if(region==null)foreach(var dot in dots)bounds.Union(dot.XY);
            if(bounds.IsEmpty)bounds=new Rect(32000,6000,173000,131000);
            center=Tracking && zoom>1 && pin is Point focus ? focus :
                new Point(bounds.X+bounds.Width/2,bounds.Y+bounds.Height/2);
            double min=Tracking && pin!=null ? 22000 : 5000;
            units=zoom*Math.Min((ActualWidth-64)/Math.Max(min,bounds.Width),(ActualHeight-104)/Math.Max(min,bounds.Height));
        }
        projection=Matrix.Identity;
        projection.Translate(-center.X,-center.Y);
        projection.Scale(units,-units);
        projection.Rotate(mapAngle);
        projection.Translate(ActualWidth/2,ActualHeight/2);
        inverse=projection;
        inverse.Invert();
    }

    MarkerDot? Hit(Point at)
    {
        MarkerDot? nearest=null;
        double radius=100;
        foreach(var dot in dots)
        {
            if(hideVisited&&Done(dot))continue;
            double d=(Project(dot.XY)-at).LengthSquared;
            if(d>radius)continue;
            radius=d;
            nearest=dot;
        }
        return nearest;
    }

    protected override void OnMouseWheel(MouseWheelEventArgs e)
    {
        e.Handled=true;
        if(dragging)return;
        double before=zoom;
        Zoom(Math.Pow(1.24,e.Delta/120.0));
        if(!Tracking)
        {
            // Keep the point under the cursor still while browsing.
            var offset=e.GetPosition(this)-new Point(ActualWidth/2,ActualHeight/2);
            panAngle=mapAngle;
            panUnits=units/before;
            pan=center+inverse.Transform(offset)*(1-before/zoom);
        }
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        dragOrigin=e.GetPosition(this);
        dragCenter=center;
        pressed=Hit(dragOrigin)?.Id;
        dragging=false;
        e.Handled=CaptureMouse();
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        var at=e.GetPosition(this);
        if(IsMouseCaptured && e.LeftButton==MouseButtonState.Pressed)
        {
            var delta=at-dragOrigin;
            if(!dragging && delta.Length<4)return;
            if(!dragging)
            {
                panAngle=mapAngle;
                panUnits=units/zoom;
                dragging=true;
            }
            pan=dragCenter-inverse.Transform(delta);
            Cursor=Cursors.SizeAll;
            InvalidateVisual();
        }
        else if(hover!=Hit(at))InvalidateVisual();
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        if(!IsMouseCaptured)return;
        var dot=dragging?null:Hit(e.GetPosition(this));
        ReleaseMouseCapture();
        if(dot is {Trackable:true} && pressed==dot.Id && !Done(dot))PointClicked?.Invoke(dot.Id);
        e.Handled=true;
    }

    protected override void OnLostMouseCapture(MouseEventArgs e){dragging=false;InvalidateVisual();}
    protected override void OnMouseLeave(MouseEventArgs e)=>InvalidateVisual();

    void Label(DrawingContext d,string text,Point anchor,Brush? fill=null,double lift=43,bool below=false)
    {
        var line=new FormattedText(text,CultureInfo.CurrentCulture,FlowDirection.LeftToRight,
            Face,12.5,fill==null?Ink:Paper,VisualTreeHelper.GetDpi(this).PixelsPerDip)
            { MaxTextWidth=ActualWidth-44, MaxLineCount=1, Trimming=TextTrimming.CharacterEllipsis };
        double x=Math.Clamp(anchor.X-line.Width/2,16,Math.Max(16,ActualWidth-line.Width-16));
        double[] positions=below?[16,-lift,46,-lift-30]:[-lift,16,-lift-30,46];
        foreach(double offset in positions)
        {
            double y=anchor.Y+offset;
            var rect=new Rect(x-8,y-4,line.Width+16,line.Height+8);
            if(rect.Top<5 || rect.Bottom>ActualHeight-5 || tags.Any(t=>t.IntersectsWith(rect)))continue;
            tags.Add(rect);
            d.DrawRoundedRectangle(fill??Paper,fill==null?Willow.Edge:Rim,rect,4,4);
            d.DrawText(line,new(x,y));
            break;
        }
    }

    Pen Stroke(Brush color,double size)=>new(color,size/units)
        {LineJoin=PenLineJoin.Round,StartLineCap=PenLineCap.Round,EndLineCap=PenLineCap.Round};

    void MapLayer(DrawingContext d)
    {
        d.DrawRectangle(Land,null,new Rect(RenderSize));
        d.PushTransform(new MatrixTransform(projection));
        if(Terrain!=null)
        {
            // The raster starts at the northwest corner, while world +Y points north.
            d.PushTransform(new ScaleTransform(1,-1));
            d.PushOpacity(.76);
            d.DrawImage(Terrain,new Rect(24500,-140000,184000,144000));
            d.Pop();
            d.Pop();
        }
        // A 1 / 2 / 5 scale keeps the bar legible at every zoom.
        double metres=80/(units*100),power=Math.Pow(10,Math.Floor(Math.Log10(metres)));
        double step=power*(metres/power>=5?5:metres/power>=2?2:1),cell=step*units*100;
        var view=new MatrixTransform(inverse).TransformBounds(Rect.Inflate(new Rect(RenderSize),10,10));
        double spacing=step*100;
        var grid=Stroke(GridPen.Brush,GridPen.Thickness);
        for(double x=Math.Floor(view.Left/spacing)*spacing;x<view.Right;x+=spacing)
            d.DrawLine(grid,new(x,view.Top),new(x,view.Bottom));
        for(double y=Math.Floor(view.Top/spacing)*spacing;y<view.Bottom;y+=spacing)
            d.DrawLine(grid,new(view.Left,y),new(view.Right,y));
        double width=Math.Clamp(260*units,1.4,9);
        // A close-up at walking speed usually covers only a handful of the city's streets.
        var outer=Stroke(Curb,width+1.5);
        var inner=Stroke(Road,width);
        foreach(var lane in Roads)if(view.IntersectsWith(lane.Bounds))d.DrawGeometry(null,outer,lane);
        foreach(var lane in Roads)if(view.IntersectsWith(lane.Bounds))d.DrawGeometry(null,inner,lane);
        d.Pop();
        double radius=Math.Clamp(units*550, dots.Count>500?2.2:3.6, 5.3);
        var labels=new List<Rect>();
        var visible=new List<Point>();
        foreach(var dot in dots)
        {
            if(hideVisited && Done(dot))continue;
            var p=Project(dot.XY);
            if(p.X< -6 || p.Y< -6 || p.X>ActualWidth+6 || p.Y>ActualHeight+6)continue;
            visible.Add(p);
            DrawDot(d,dot,p,radius);
        }
        foreach(var (zone,xy) in Zones)
        {
            if(region is Rect district && (!following || browsing) &&
                (string.IsNullOrEmpty(this.zone)?!district.Contains(xy):zone!=this.zone))continue;
            var at=Project(xy);
            if(at.X<26 || at.Y<16 || at.X>ActualWidth-26 || at.Y>ActualHeight-16)continue;
            var text=new FormattedText(zone,CultureInfo.CurrentCulture,FlowDirection.LeftToRight,Face,
                units>.006?14:12,ZoneText,VisualTreeHelper.GetDpi(this).PixelsPerDip);
            // Displace a district name slightly, or omit it in a crowd rather than obscure a marker.
            foreach(var (dx,dy) in new[]{(0,0),(0,17),(0,-17),(-16,0),(16,0),(-14,-16),(14,-16),(-14,16),(14,16)})
            {
                var bounds=new Rect(at.X+dx-text.Width/2-4,at.Y+dy-text.Height/2-1,text.Width+8,text.Height+2);
                var clear=Rect.Inflate(bounds,radius,radius);
                if(!new Rect(RenderSize).Contains(clear) || labels.Any(r=>r.IntersectsWith(clear)) ||
                   visible.Any(clear.Contains))continue;
                labels.Add(bounds);
                d.DrawRoundedRectangle(ZoneBg,null,bounds,3,3);
                d.DrawText(text,new(bounds.X+4,bounds.Y+1));
                break;
            }
        }
        double yBar=ActualHeight-18;
        d.DrawRoundedRectangle(Paper,null,new Rect(13,yBar-25,cell+16,34),3,3);
        var t=new FormattedText($"{step:0.##} 米",CultureInfo.CurrentCulture,FlowDirection.LeftToRight,
            Face,11,Ink,VisualTreeHelper.GetDpi(this).PixelsPerDip);
        d.DrawText(t,new(21+(cell-t.Width)/2,yBar-22));
        d.DrawLine(Ruler,new(21,yBar),new(21+cell,yBar));
        foreach(double x in new[]{21,21+cell})d.DrawLine(Ruler,new(x,yBar-4),new(x,yBar));
    }

    void DrawDot(DrawingContext d,MarkerDot dot,Point p,double radius)
    {
        if(Done(dot))
        {
            d.DrawEllipse(Paper,Tick,p,radius,radius);
            if(radius>=4)
            {
                d.DrawLine(Tick,p+new Vector(-2.6,0),p+new Vector(-.6,2));
                d.DrawLine(Tick,p+new Vector(-.6,2),p+new Vector(2.6,-2));
            }
            return;
        }
        var group=dot.Group;
        if(group.Contains('箱') || group.Contains("包裹") || group.Contains("邮筒"))
        {
            var rect=new Rect(p.X-radius,p.Y-radius,2*radius,2*radius);
            d.DrawRectangle(Paper,null,Rect.Inflate(rect,.65,.65));
            d.DrawRectangle(group.Contains("邮筒")?Water:group.Contains("宝箱")?Brass:Wine,null,rect);
        }
        else
        {
            d.DrawEllipse(Paper,null,p,radius+.65,radius+.65);
            d.DrawEllipse(group switch {
                "短效电激核心" or "观察点" or "坊间流言"=>Violet,
                "可回收白砂" or "思维图钉"=>Water,"小罐螺"=>Brass,_=>Jade},null,p,radius,radius);
        }
    }

    void Bearing(DrawingContext d,Point offscreen,Brush color,string name)
    {
        if(!Tracking)return;
        var middle=new Point(ActualWidth/2,ActualHeight/2);
        var delta=offscreen-middle;
        var edge=middle+delta*Math.Min((middle.X-20)/Math.Abs(delta.X),(middle.Y-20)/Math.Abs(delta.Y));
        if(edge.X<120 && edge.Y>ActualHeight-60)edge.Y=ActualHeight-60;
        if(ShowNorth && edge.X>ActualWidth-65 && edge.Y<65)edge.Y=65;
        d.PushTransform(new TranslateTransform(edge.X,edge.Y));
        d.PushTransform(new RotateTransform(Math.Atan2(delta.Y,delta.X)*180/Math.PI));
        d.DrawGeometry(color,Rim,Arrow);
        d.Pop();
        d.Pop();
        if(hover==null)Label(d,name,edge,color);
    }

    // Browsing the entire city can display several thousand markers. Keep that layer
    // across live position updates. A moving close-up renders just the visible streets.
    void DrawMap(DrawingContext d)
    {
        double dpi=VisualTreeHelper.GetDpi(this).PixelsPerDip;
        if(dragging || (Tracking && player!=null && pin==null) || ActualWidth*ActualHeight*dpi*dpi>8_000_000)
        {
            MapLayer(d);
            return;
        }
        var view=(center,units,mapAngle,RenderSize,dpi);
        if(overview==null || overviewView!=view)
        {
            var visual=new DrawingVisual();
            using(var layer=visual.RenderOpen())MapLayer(layer);
            overview=new RenderTargetBitmap((int)Math.Ceiling(ActualWidth*dpi),(int)Math.Ceiling(ActualHeight*dpi),
                96*dpi,96*dpi,PixelFormats.Pbgra32);
            overview.Render(visual);
            overview.Freeze();
            overviewView=view;
        }
        d.DrawImage(overview,new Rect(RenderSize));
    }

    protected override void OnRender(DrawingContext d)
    {
        if(ActualWidth<120||ActualHeight<136)return;
        var area=new Rect(RenderSize);
        d.PushClip(new RectangleGeometry(area));
        tags.Clear();
        var goal=string.IsNullOrEmpty(target)?null:dots.FirstOrDefault(dot=>dot.Id==target&&!Done(dot));
        Frame(goal);
        if(ShowNorth)tags.Add(new Rect(ActualWidth-50,8,42,42));
        tags.Add(new Rect(10,ActualHeight-44,100,38));
        DrawMap(d);
        d.PushTransform(new MatrixTransform(projection));
        d.DrawGeometry(null,Stroke(Paper,6.2),route);
        d.DrawGeometry(null,Stroke(Jade,3.4),route);
        d.Pop();
        hover=!dragging && IsMouseOver ? Hit(Mouse.GetPosition(this)):null;
        if(!dragging)Cursor=hover is {Trackable:true}&&!Done(hover)?Cursors.Hand:Cursors.Arrow;
        foreach(var (xy,_) in devices)
        {
            var at=Project(xy);
            if(!area.Contains(at))continue;
            d.PushTransform(new TranslateTransform(at.X,at.Y));
            d.DrawGeometry(Violet,Rim,Diamond);
            d.DrawEllipse(Paper,null,new(),2,2);
            d.Pop();
            tags.Add(new Rect(at.X-9,at.Y-9,18,18));
        }
        if(goal!=null)
        {
            var at=Project(goal.XY);
            d.DrawEllipse(Paper,Ring,at,9,9);
            d.DrawEllipse(Wine,null,at,5,5);
            tags.Add(new Rect(at.X-10,at.Y-10,20,20));
            if(hover==null && pin==null && area.Contains(at))Label(d,goal.Name,at,Wine);
            if(pin==null && !area.Contains(at))Bearing(d,at,Wine,"目标方位");
        }
        if(player is Point feet)
        {
            var at=Project(feet);
            tags.Add(new Rect(at.X-13,at.Y-13,26,26));
            d.PushTransform(new TranslateTransform(at.X,at.Y));
            if(yaw is double angle && double.IsFinite(angle))
            {
                d.PushTransform(new RotateTransform(mapAngle-angle));
                d.DrawGeometry(Ink,new Pen(Paper,2){LineJoin=PenLineJoin.Round},Arrow);
                d.Pop();
            }
            else d.DrawEllipse(Ink,Rim,new(),8,8);
            d.Pop();
        }
        if(pin is Point transfer)
        {
            var at=Project(transfer);
            d.PushTransform(new TranslateTransform(at.X,at.Y));
            d.DrawGeometry(Water,Rim,Pin);
            d.DrawEllipse(Paper,null,new(0,-18),4,4);
            d.Pop();
            if(hover==null && area.Contains(at))Label(d,"请传送至 "+pinName,at,Water,56);
            if(!area.Contains(at))Bearing(d,at,Water,"图钉方位");
        }
        if(hover!=null)
        {
            var at=Project(hover.XY);
            d.DrawEllipse(null,Ruler,at,10,10);
            var status=visited.Contains(hover.Id)?"已访问":hidden.Contains(hover.Id)?"已完成":
                hover.Trackable?"点击优先前往":"仅标注";
            var distance=player is Point p?$"  ·  {(p-hover.XY).Length/100:0.#} 米":"";
            Label(d,$"{hover.Name}{distance}  ·  {status}",at);
        }
        if(pin==null)
            foreach(var (xy,name) in devices)
            {
                var at=Project(xy);
                if(area.Contains(at))Label(d,name,at,Violet,below:goal!=null && (at-Project(goal.XY)).Length<100);
            }
        if(ShowNorth)
        {
            d.PushTransform(new TranslateTransform(ActualWidth-29,29));
            d.DrawEllipse(Paper,Willow.Edge,new(),20,20);
            d.PushTransform(new RotateTransform(mapAngle));
            d.DrawGeometry(Wine,null,North);
            d.Pop();
            var mark=new FormattedText("北",CultureInfo.CurrentCulture,FlowDirection.LeftToRight,Face,12,
                Ink,VisualTreeHelper.GetDpi(this).PixelsPerDip);
            d.DrawText(mark,new(-mark.Width/2,-mark.Height/2));
            d.Pop();
        }
        if(Roads.Length==0)Label(d,"路网不可用，请检查配套地图",new(ActualWidth/2,6));
        d.Pop();
    }
}
