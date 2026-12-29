using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Aura.SilverCity;

// Native counterparts of the four original vector masters in
// docs/pre-design/desktop-workbench. No browser, fonts or network for ornaments.
internal static class Willow
{
    internal const string Paper="#F3F1E7", Base="#E6E5D9", Menu="#ECEBDF", Rail="#CFD4BF",
        Ink="#30372F", Muted="#535C50", Green="#344F3C", Brass="#71522F", Brown="#644829",
        Wash="#DCE3D1", Selected="#CFDBC1", Rule="#D1D1C0", Track="#BABFAE", Warm="#F5EFDA",
        Wine="#843C36", Gold="#AD8948";
    public static readonly FontFamily Serif=new("Noto Serif SC, STSong, SimSun, Microsoft YaHei UI");
    public static Brush Brush(string hex)
    {
        var b=new SolidColorBrush((Color)ColorConverter.ConvertFromString(hex));
        b.Freeze();
        return b;
    }
    static readonly Brush Metal=new LinearGradientBrush(new GradientStopCollection{
        new((Color)ColorConverter.ConvertFromString("#876027"),0),
        new((Color)ColorConverter.ConvertFromString("#BD934B"),.31),
        new((Color)ColorConverter.ConvertFromString("#9C7232"),.54),
        new((Color)ColorConverter.ConvertFromString("#C6A65A"),.80),
        new((Color)ColorConverter.ConvertFromString("#895F23"),1)},new(0,0),new(1,.7));
    static readonly Brush Deep=Brush("#976D2F");
    internal static readonly Pen Edge=new(Brush(Gold),1);
    internal static readonly Pen Hairline=new(Brush("#70BD9949"),1);
    static readonly Pen Line=new(Deep,1.05){StartLineCap=PenLineCap.Round,EndLineCap=PenLineCap.Round,LineJoin=PenLineJoin.Round};
    static readonly Geometry Blade=Geometry.Parse("M0 0Q7 -10 22 -8Q14 -7 10 -3Q6 0 0 0ZM2 -1Q7 -5 15 -7Q8 -6 2 -1Z");
    static readonly Geometry Star=Geometry.Parse("M-4 0Q-.5 -.5 0 -5Q.5 -.5 4 0Q.5 .5 0 5Q-.5 .5 -4 0Z");
    static readonly DrawingImage Corner=Art(69,69,CornerArt);
    public static DrawingImage Crest {get;}=Art(353,48,CrestArt);
    public static DrawingImage Divider {get;}=Art(149,18,DividerArt);
    public static DrawingImage Sprig {get;}=Art(87,18,SprigArt);

    static DrawingImage Art(int width,int height,Action<DrawingContext> render)
    {
        var group=new DrawingGroup();
        using(var d=group.Open())
        {
            d.DrawRectangle(Brushes.Transparent,null,new Rect(0,0,width,height));
            render(d);
        }
        var image=new DrawingImage(group);
        image.Freeze();
        return image;
    }

    static void Leaf(DrawingContext d,double x,double y,double angle,double sx,double sy)
    {
        var m=Matrix.Identity;
        m.Scale(sx,sy); m.Rotate(angle); m.Translate(x,y);
        d.PushTransform(new MatrixTransform(m));
        d.DrawGeometry(Metal,null,Blade);
        d.Pop();
    }

    static void Gem(DrawingContext d,double x,double y,double width,double height)
    {
        d.PushTransform(new MatrixTransform(width,0,0,height,x,y));
        d.DrawGeometry(Deep,null,Star);
        d.Pop();
    }

    static void Flower(DrawingContext d,double x,double y,double scale)
    {
        d.PushTransform(new MatrixTransform(scale,0,0,scale,x,y));
        var petal=Geometry.Parse("M0 -1C-2 -5 -4 -6 0 -12C4 -6 2 -5 0 -1Z");
        var pen=new Pen(Deep,.85);
        for(int i=0;i<8;i++)
        {
            d.PushTransform(new RotateTransform(i*45));
            d.DrawGeometry(Brush("#ECD396"),pen,petal);
            d.DrawLine(pen,new(0,-3),new(0,-7));
            d.Pop();
        }
        d.DrawEllipse(Brush("#F8ECD1"),pen,new(),3.2,3.2);
        d.DrawEllipse(Deep,null,new(),1.45,1.45);
        d.Pop();
    }

    static void CornerArt(DrawingContext d)
    {
        foreach(var m in new[]{Matrix.Identity,new Matrix(0,1,1,0,0,0)})
        {
            d.PushTransform(new MatrixTransform(m));
            d.DrawGeometry(null,Line,Geometry.Parse("M4 2H61 M2 2C7 5 10 11 19 10C24 9 24 3.8 20.5 4C17 4 17.3 7 19 7 M17 11C25 10 29 2 39 6Q44 9 50 7"));
            Leaf(d,22,12,7,.82,.79);Leaf(d,37,10,12,.81,.74);
            Gem(d,62,2,1.15,.4);
            d.DrawEllipse(Deep,null,new(31,6.4),1.1,1.1);
            d.DrawEllipse(Deep,null,new(14.3,5.7),1,1);
            d.Pop();
        }
        d.DrawGeometry(null,Line,Geometry.Parse("M2 2L11 11 M2 12V2H12"));
        Flower(d,12.6,12.6,.6);
        Gem(d,19,19,.5,.5);
    }

    static void CrestArt(DrawingContext d)
    {
        d.PushTransform(new TranslateTransform(176.5,24));
        foreach(int sign in new[]{1,-1})
        {
            d.PushTransform(new ScaleTransform(sign,1));
            d.DrawGeometry(null,Line,Geometry.Parse("M12 0C23 -3 26 -15 42 -13C54 -11 54 4 45 4C37 4 38 -6 43 -5Q46 -5 46 -2 M13 0C31 1 26 13 40 13C55 13 56 -7 76 -5C88 -4 84 9 78 7Q74 6 76 2 M41 13C67 14 60 -11 96 -2Q103 0 111 0H155"));
            d.DrawGeometry(Metal,null,Geometry.Parse("M53 1C61 -5 65 -11 63 -15Q59 -11 55 -10Q51 -8 53 1Z M25 -10Q30 -14 33 -21Q24 -20 25 -10ZM26 11Q24 18 33 20Q29 13 26 11Z M106 3L142 1.8L115 4Z"));
            Leaf(d,7,-7,-20,.94,.94);Leaf(d,7,7,20,.94,-.94);
            Leaf(d,19,-.4,8,.81,.81);Leaf(d,19,1,-5,.79,-.79);
            Leaf(d,50,12,3,.93,-.85);Leaf(d,63,-8,12,.99,.99);
            Leaf(d,86,1,-4,.83,-.83);Leaf(d,92,-5,10,.8,.8);
            Gem(d,162,0,1.5,.8);
            foreach(Point p in new Point[]{new(172,0),new(56,-16),new(44,9),new(69,7)})
                d.DrawEllipse(Deep,null,p,1.2,1.2);
            d.Pop();
        }
        Flower(d,0,0,1.12);
        d.DrawGeometry(null,Line,Geometry.Parse("M-4 -13L0 -21L4 -13 M-4 13L0 21L4 13"));
        d.Pop();
    }

    static void DividerArt(DrawingContext d)
    {
        d.PushTransform(new TranslateTransform(74.5,9));
        foreach(int sign in new[]{1,-1})
        {
            d.PushTransform(new ScaleTransform(sign,1));
            d.DrawGeometry(null,Line,Geometry.Parse("M3 0Q13 -7 17 -1Q21 5 30 0Q35 -3 43 0H67"));
            Leaf(d,4,1,39,.63,.63);Leaf(d,17,-2,6,.63,.63);Leaf(d,26,3,-20,.77,-.74);
            Gem(d,71,0,.9,.48);
            d.Pop();
        }
        Flower(d,0,0,.56);
        d.Pop();
    }

    static void SprigArt(DrawingContext d)
    {
        d.DrawGeometry(null,Line,Geometry.Parse("M1 10H40C54 10 56 2 63 5Q66 6 65 9Q63 12 61 9 M5 13Q35 14 45 10"));
        Leaf(d,33,9,5,.81,.81);Leaf(d,44,11,-7,.86,-.86);Leaf(d,64,12,-3,.9,.9);
        Gem(d,71,4,.6,.6);
    }

    internal static void Frame(DrawingContext d,Size size,double corner,bool outer)
    {
        double w=size.Width,h=size.Height;
        if (w<16 || h<16) return;
        d.DrawRectangle(null,Edge,new Rect(.5,.5,w-1,h-1));
        if (corner<=0) return;
        d.DrawRoundedRectangle(null,outer?Edge:Hairline,new Rect(4.5,4.5,w-9,h-9),outer?0:7,outer?0:7);
        double n=Math.Min(corner,Math.Min(w,h)/2);
        foreach (int x in new[]{1,-1})
        foreach (int y in new[]{1,-1})
        {
            d.PushTransform(new MatrixTransform(x,0,0,y,x==1?0:w,y==1?0:h));
            d.DrawImage(Corner,new Rect(0,0,n,n));
            d.Pop();
        }
    }
}

public sealed class GoldOverlay : FrameworkElement
{
    public double CornerSize {get;set;}=52;
    public bool Outer {get;set;}
    public GoldOverlay(){IsHitTestVisible=false;Focusable=false;}
    protected override void OnRender(DrawingContext d) =>
        Willow.Frame(d,RenderSize,MainWindow.Gilded?CornerSize:0,Outer);
}

internal sealed class WillowPanel : Border
{
    protected override void OnRender(DrawingContext d)
    {
        base.OnRender(d);
        if(MainWindow.Gilded) Willow.Frame(d,RenderSize,Padding.Left>=20?52:30,false);
    }
}
