using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;

namespace Aura.SilverCity;

// Keep the native viewport in the main visual tree for the whole session.
// Page navigation and the drawer only change its visibility.
public sealed class HostSurface : Grid
{
    readonly Viewport viewport;
    readonly ScrollBar horizontal=new(){Orientation=Orientation.Horizontal,SmallChange=32};
    readonly ScrollBar vertical=new(){Orientation=Orientation.Vertical,SmallChange=32};
    HostWindow? window;
    bool owned, pending;
    internal bool Embedded => window?.Docked==true;
    internal HostWindow? Window => window;
    internal string? Problem {get; private set;}
    internal double NaturalWidth => window?.PreferredWidth ?? 780;
    internal event Action? Changed;
    internal event Action? ScrollChanged;
    internal bool CanScroll=>vertical.Maximum>.5;
    internal bool AtEnd=>CanScroll && vertical.Value>=vertical.Maximum-.5;

    internal void Jump()
    {
        bool end=AtEnd;
        horizontal.Value=end?0:horizontal.Maximum;
        vertical.Value=end?0:vertical.Maximum;
    }

    public HostSurface()
    {
        RowDefinitions.Add(new());
        RowDefinitions.Add(new(){Height=GridLength.Auto});
        ColumnDefinitions.Add(new());
        ColumnDefinitions.Add(new(){Width=GridLength.Auto});
        SetRow(horizontal,1);
        SetColumn(vertical,1);
        horizontal.Visibility=vertical.Visibility=Visibility.Collapsed;
        viewport=new Viewport(this);
        Children.Add(viewport);
        Children.Add(horizontal);
        Children.Add(vertical);
        horizontal.ValueChanged+=(_,_)=>QueueLayout();
        vertical.ValueChanged+=(_,_)=>{QueueLayout();ScrollChanged?.Invoke();};
        viewport.SizeChanged+=(_,_)=>QueueLayout();
        SizeChanged+=(_,_)=>QueueLayout();
        IsVisibleChanged+=(_,_)=>QueueLayout();
    }

    internal void Sync(HostStatus host)
    {
        try
        {
            if(!host.Compatible || host.Identity is not { } id)
            {
                Release(false);
                return;
            }
            if(window?.Identity==id && window.Alive && window.Docked)return;
            if(window!=null && (window.Identity!=id || !window.Alive))Release(false);
            window??=HostWindow.Find(id);
            owned=host.Owned;
            if(window==null)throw new InvalidOperationException("暂无可用的宿主窗口。");
            if(window.HasDialog)throw new InvalidOperationException("宿主有待处理的对话框，请先处理提示。");
            if(viewport.Handle==0)
            {
                window.Park();
                return;
            }
            if(!window.Docked)window.Attach(viewport.Handle);
            Problem=null;
            horizontal.Value=vertical.Value=0;
            QueueLayout();
        }
        catch(Exception e) when(e is InvalidOperationException or Win32Exception)
        {
            Fallback(e.Message);
        }
        Changed?.Invoke();
    }

    internal void Release(bool closeOwned)
    {
        window?.Detach(!owned || !closeOwned);
        window=null;
        Problem=null;
    }

    void Fallback(string error)
    {
        Problem="宿主面板暂不可用。"+error;
        if(window==null)return;
        try{if(window.Docked)window.Detach(true);else window.Reveal();}
        catch(Exception e) when(e is InvalidOperationException or Win32Exception)
        {
            Problem+=" 请先处理宿主提示后重新检查。";
        }
        if(!window.Docked)window=null;
    }

    void QueueLayout()
    {
        if(pending || !IsVisible || window==null)return;
        pending=true;
        Dispatcher.BeginInvoke(DispatcherPriority.Loaded,()=>{
            pending=false;
            if(!IsVisible || window==null || !window.Docked)return;
            try
            {
                // Native children cannot be clipped by a WPF ScrollViewer. Move
                // the complete surface inside its own clipped Win32 viewport.
                // Leave room for the host's status header and fixed input controls.
                double w=window.PreferredWidth,h=Math.Max(window.PreferredHeight,692);
                bool showV=h>ActualHeight+.5;
                bool showH=w>ActualWidth-(showV?SystemParameters.VerticalScrollBarWidth:0)+.5;
                showV|=h>ActualHeight-(showH?SystemParameters.HorizontalScrollBarHeight:0)+.5;
                showH|=w>ActualWidth-(showV?SystemParameters.VerticalScrollBarWidth:0)+.5;
                horizontal.Visibility=showH?Visibility.Visible:Visibility.Collapsed;
                vertical.Visibility=showV?Visibility.Visible:Visibility.Collapsed;
                ResizeBar(horizontal,w,viewport.ActualWidth);
                ResizeBar(vertical,h,viewport.ActualHeight);
                ScrollChanged?.Invoke();
                var dpi=VisualTreeHelper.GetDpi(viewport);
                window.Fit((int)Math.Ceiling(w*dpi.DpiScaleX),(int)Math.Ceiling(h*dpi.DpiScaleY),
                    (int)Math.Round(horizontal.Value*dpi.DpiScaleX),(int)Math.Round(vertical.Value*dpi.DpiScaleY));
            }
            catch(Win32Exception ex)
            {
                Fallback(ex.Message);
                Changed?.Invoke();
            }
        });
    }

    static void ResizeBar(ScrollBar bar,double content,double available)
    {
        bar.ViewportSize=bar.LargeChange=Math.Max(0,available);
        bar.Maximum=Math.Max(0,content-available);
    }

    sealed class Viewport(HostSurface owner) : HwndHost
    {
        protected override HandleRef BuildWindowCore(HandleRef parent)
        {
            const uint child=0x40000000,clipChildren=0x02000000,clipSiblings=0x04000000;
            // AuraHost and the WPF shell can use different versions of
            // per-monitor DPI. Limit mixed hosting to this one viewport.
            int prior=OperatingSystem.IsWindowsVersionAtLeast(10,0,17763)?SetThreadDpiHostingBehavior(1):-1;
            try
            {
                nint handle=CreateWindowEx(0,"STATIC","",child|clipChildren|clipSiblings,
                    0,0,1,1,parent.Handle,0,0,0);
                if(handle==0)throw new Win32Exception(Marshal.GetLastPInvokeError());
                return new HandleRef(this,handle);
            }
            finally{if(prior>=0)SetThreadDpiHostingBehavior(prior);}
        }
        protected override void OnWindowPositionChanged(Rect bounds)
        {
            base.OnWindowPositionChanged(bounds);
            owner.QueueLayout();
        }
        protected override void DestroyWindowCore(HandleRef hwnd)
        {
            try{owner.Release(false);}
            finally{DestroyWindow(hwnd.Handle);}
        }

        [DllImport("user32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
        static extern nint CreateWindowEx(uint ex,string cls,string title,uint style,int x,int y,
            int w,int h,nint parent,nint menu,nint instance,nint param);
        [DllImport("user32.dll")] static extern bool DestroyWindow(nint window);
        [DllImport("user32.dll")] static extern int SetThreadDpiHostingBehavior(int behavior);
    }
}
