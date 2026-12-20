using System.Windows;
using System.Windows.Media;

namespace Aura.SilverCity;

// Original vector artwork. No client textures or screenshots are needed.
sealed class Artwork(bool coffee) : FrameworkElement
{
    protected override void OnRender(DrawingContext d)
    {
        base.OnRender(d);
        static Brush B(string s) => new SolidColorBrush((Color)ColorConverter.ConvertFromString("#" + s));
        void Path(string s, string? fill, string? stroke = null, double weight = 1.5) =>
            d.DrawGeometry(fill == null ? null : B(fill), stroke == null ? null : new Pen(B(stroke), weight)
            { LineJoin = PenLineJoin.Round, StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round }, Geometry.Parse(s));
        void Oval(double x, double y, double w, double h, string c) => d.DrawEllipse(B(c), null, new Point(x,y), w,h);
        string bg = coffee ? "F0E4CF" : "DCEBE5";
        string gold = coffee ? "AD7742" : "B28851";
        string ink = coffee ? "744425" : "24564C";
        double scale = Math.Min(RenderSize.Width/300, RenderSize.Height/158);
        d.DrawRectangle(B(bg),null,new Rect(RenderSize));
        d.PushTransform(new TranslateTransform(RenderSize.Width/2-175*scale, RenderSize.Height/2-79*scale));
        d.PushTransform(new ScaleTransform(scale,scale));
        Oval(175,86,78,78,coffee ? "F8F0E1" : "EBF4ED");
        foreach (int side in new []{-1,1})
        {
            d.PushTransform(new ScaleTransform(side,1,175,79));
            Path("M38 125 L58 125 58 65 74 47 90 65 90 111 102 111 M53 125 L96 125 M62 125L62 71 C62 55 86 55 86 71 L86 125 M74 40 L74 23 M68 32 L80 32",null,coffee ? "D7C5A8" : "B7CFC5",1.15);
            Path("M24 102L27 111 36 114 27 117 24 126 21 117 12 114 21 111 Z",gold);
            Path("M103 23 L105 29 111 31 105 33 103 39 101 33 95 31 101 29Z",gold);
            d.Pop();
        }
        if (coffee)
        {
            Oval(177,136,88,9,"E0CEAF");
            Path("M104 108 C86 95 91 68 77 53 Q111 63 114 105 M110 114 Q96 91 57 100 Q78 119 110 114 M101 88 Q94 68 115 54 Q119 74 101 88", "437164");
            Path("M115 121Q101 103 91 76 M114 119Q88 108 76 107",null,"B7CCAB");
            Oval(175,123,94,17,"BF8E52");
            Oval(175,120,94,16,"FFFBF0");
            Oval(175,120,78,11,"D6B789");
            Oval(175,119,74,10,"F6EEDB");
            Path("M226 73C273 48 275 104 223 105L225 96C255 93 258 67 228 82Z","FFFAEA","B9925B",2);
            Path("M112 66 C114 112 142 127 172 127 C210 127 231 106 234 66Z","286257");
            Path("M117 76 Q124 108 147 115 L144 75Z","457F70");
            Path("M119 87 Q170 109 228 87 M122 94 Q170 113 225 94",null,"D6B278",1.7);
            Path("M173 89L176 97 184 101 176 104 173 113 170 104 162 101 170 97Z","F8DE93");
            Oval(173,67,61,16,"D9B469");
            Oval(173,66,59,15,"FFFBF0");
            Oval(173,67,52,12,"75432B");
            Oval(173,68,49,11,"B5713F");
            Path("M149 66 Q139 59 160 64 Q175 54 190 64 Q208 59 202 66 Q195 73 175 76 Q156 71 149 66","FCEDD0");
            Path("M156 65 Q174 77 196 65 M166 63 Q175 68 185 63",null,"BD7F4E",2.6);
            Path("M164 46 C133 26 174 26 157 6 M181 44 C159 25 205 25 183 9 M195 50 C181 40 205 36 198 24",null,"C2A179",2.6);
            foreach(var x in new[]{250,272,288})
            {
                d.PushTransform(new RotateTransform(x==272?32:-32,x,118));
                int y=x==272?109:123;
                Oval(x,y,9,6,ink);
                d.DrawLine(new Pen(B("D49D67"),1.5),new Point(x-7,y),new Point(x+7,y));
                d.Pop();
            }
        }
        else
        {
            Oval(174,139,90,8,"BED6CA");
            Path("M110 113C79 83 100 45 77 31Q118 46 110 113 M99 91 Q87 67 62 69Q78 89 99 91 M229 112 Q238 61 278 59Q269 100 229 112 M249 100Q269 92 296 101Q265 117 249 100","507C69");
            Path("M73 123Q119 131 90 54 M222 124 Q253 109 266 74",null,"275A50",2);
            foreach (var (x,angle,light) in new[]{(142,-18,false),(174,0,false),(202,15,true)})
            {
                d.PushTransform(new TranslateTransform(x,78));
                d.PushTransform(new RotateTransform(angle));
                d.DrawRoundedRectangle(B(light?"FFFAEB":"22534E"),new Pen(B("37635B"),1.5),new Rect(-36,-54,72,108),6,6);
                d.DrawRoundedRectangle(null,new Pen(B("C9A563"),1.2),new Rect(-31,-49,62,98),3,3);
                Path("M-23 -44L-19 -37 -23 -30 -27 -37Z M23 44L19 37 23 30 27 37Z",light?"AB4F44":"F0D398");
                Path("M0 -36 L25 0 0 36 -25 0Z",null,"D5AD69",1.4);
                Path("M0 -27L5 -8 19 0 5 7 0 27 -5 7 -19 0 -5 -8Z",light?"AC4F46":"CAAA62");
                Path("M0 -10L4 0 0 10 -4 0Z","FDE6AD");
                d.Pop();d.Pop();
            }
            Path("M62 126 Q95 93 149 130 T265 112 M101 131 Q97 115 77 115 M233 128 Q258 126 280 103",null,"984941",3);
            Path("M128 124Q125 104 101 99Q105 117 128 124 M238 132Q257 118 275 138Q253 142 238 132 M200 136 Q218 109 235 115Q224 134 200 136","22584D");
            foreach (var (x,y) in new[]{(94,110),(102,117),(92,121),(256,112),(264,121),(256,124)})
            {
                Oval(x,y,5,5,"AA463A"); Oval(x-1,y-2,1.5,1.5,"F9C4A6");
            }
        }
        d.Pop(); d.Pop();
    }
}
