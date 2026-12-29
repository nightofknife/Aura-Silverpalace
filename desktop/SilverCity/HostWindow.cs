using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

namespace Aura.SilverCity;

// Only the main window of an already authenticated AuraHost may be embedded.
// A hidden or child window does not appear in Process.MainWindowHandle.
internal sealed class HostWindow
{
    const string Title="常驻宿主";
    const int StyleIndex=-16, ExStyleIndex=-20;
    const uint Child=0x40000000, Popup=0x80000000, Caption=0x00c00000, ThickFrame=0x40000,
        SystemMenu=0x80000, MinimizeBox=0x20000, MaximizeBox=0x10000, Minimized=0x20000000,
        Maximized=0x01000000, Visible=0x10000000, AppWindow=0x40000;
    const uint NoSize=1, NoMove=2, NoZOrder=4, NoActivate=16, FrameChanged=32, Show=64, Hide=128;

    internal HostIdentity Identity { get; }
    internal nint Handle { get; }
    readonly uint style, extended;
    readonly Placement original;
    public bool Alive => IsCurrent(Identity) && IsOurs(Handle,Identity);
    public bool HasDialog => !IsWindowEnabled(Handle);
    public bool IsVisible => IsWindowVisible(Handle);
    public double PreferredWidth {get;}
    public double PreferredHeight {get;}
    public bool Docked => parent!=0 && GetParent(Handle)==parent;
    nint parent;

    HostWindow(HostIdentity id,nint handle)
    {
        Identity=id;
        Handle=handle;
        style=Style(handle,StyleIndex);
        extended=Style(handle,ExStyleIndex);
        var placement=new Placement { Length=Marshal.SizeOf<Placement>() };
        Ensure(GetWindowPlacement(handle,ref placement));
        original=placement;
        Ensure(GetClientRect(handle,out var client));
        double scale=96.0/Math.Max(96U,GetDpiForWindow(handle));
        bool normal=placement.ShowCmd is not (2 or 3) && client.Right>0 && client.Bottom>0;
        PreferredWidth=(normal?client.Right:placement.Normal.Right-placement.Normal.Left)*scale;
        PreferredHeight=(normal?client.Bottom:placement.Normal.Bottom-placement.Normal.Top)*scale;
    }

    public static HostWindow? Find(HostIdentity id)
    {
        if(!IsCurrent(id))return null;
        nint match=0;
        EnumWindows((window,_)=>{
            if(!IsOurs(window,id) || GetWindow(window,4)!=0 || (Style(window,StyleIndex)&Child)!=0)return true;
            if(match!=0){match=0;return false;}
            match=window;
            return true;
        },0);
        return match!=0 && IsCurrent(id) ? new HostWindow(id,match) : null;
    }

    static bool IsOurs(nint window,HostIdentity id)
    {
        if(GetWindowThreadProcessId(window,out var pid)==0 || pid!=id.Pid)return false;
        var title=new StringBuilder(128);
        GetWindowText(window,title,title.Capacity);
        return title.ToString()==Title;
    }

    static bool IsCurrent(HostIdentity id)
    {
        try
        {
            using var p=Process.GetProcessById(id.Pid);
            return !p.HasExited && p.StartTime.ToUniversalTime().Ticks==id.Started;
        }
        catch(Exception e) when(e is ArgumentException or InvalidOperationException or Win32Exception){return false;}
    }

    public void Park()
    {
        if(!Alive || HasDialog || parent!=0)return;
        ShowWindow(Handle,0);
    }

    public bool Reveal()
    {
        if(!Alive || parent!=0)return false;
        ShowWindowAsync(Handle,9);
        return true;
    }

    public bool Close()
    {
        if(!Alive || HasDialog || parent!=0)return false;
        return PostMessage(Handle,0x0010,0,0); // WM_CLOSE, never terminate the process
    }

    public void Attach(nint viewport)
    {
        if(!Alive || HasDialog || viewport==0 || GetParent(Handle)!=0)
            throw new InvalidOperationException("宿主主窗口尚未就绪，或有待处理的对话框。");
        if(!AreDpiAwarenessContextsEqual(GetWindowDpiAwarenessContext(Handle),GetWindowDpiAwarenessContext(viewport))
            && (!OperatingSystem.IsWindowsVersionAtLeast(10,0,17763) || GetWindowDpiHostingBehavior(viewport)!=1))
            throw new InvalidOperationException("宿主和助手的显示缩放模式不同，请检查兼容性设置。");
        try
        {
            Park();
            // Windows does not change the top-level/child styles for SetParent.
            uint embedded=(style & ~(Popup|Caption|ThickFrame|SystemMenu|MinimizeBox|MaximizeBox|
                Maximized|Minimized|Visible)) | Child;
            SetStyle(StyleIndex,embedded);
            SetStyle(ExStyleIndex,extended & ~AppWindow);
            ChangeParent(viewport);
            parent=viewport;
            double scale=Math.Max(96U,GetDpiForWindow(Handle))/96.0;
            Fit((int)Math.Ceiling(PreferredWidth*scale),(int)Math.Ceiling(PreferredHeight*scale),0,0,true);
        }
        catch
        {
            Detach(false);
            throw;
        }
    }

    public void Fit(int width,int height,int left,int top,bool refresh=false)
    {
        if(!Docked || !IsOurs(Handle,Identity))return;
        Ensure(GetClientRect(parent,out var bounds));
        if(!refresh && (bounds.Right<=0 || bounds.Bottom<=0))return;
        width=Math.Max(width,bounds.Right);
        height=Math.Max(height,bounds.Bottom);
        if(width<=0||height<=0)return;
        Ensure(SetWindowPos(Handle,0,-left,-top,width,height,NoZOrder|NoActivate|Show|
            (refresh?FrameChanged:0)));
    }

    public void Detach(bool visible)
    {
        if(!Alive){parent=0;return;}
        if(parent!=0 && !Docked){parent=0;return;}
        ShowWindow(Handle,0);
        if(parent!=0)ChangeParent(0);
        parent=0;
        SetStyle(StyleIndex,style & ~(Visible|Minimized|Maximized));
        SetStyle(ExStyleIndex,extended);
        var placement=original;
        placement.ShowCmd=0;
        Ensure(SetWindowPlacement(Handle,ref placement));
        Ensure(SetWindowPos(Handle,0,0,0,0,0,NoZOrder|NoActivate|FrameChanged|Hide|NoMove|NoSize));
        if(visible)ShowWindowAsync(Handle,original.ShowCmd is 2 or 3 ? original.ShowCmd : 4);
    }

    void ChangeParent(nint target)
    {
        Marshal.SetLastPInvokeError(0);
        nint old=SetParent(Handle,target);
        int error=Marshal.GetLastPInvokeError();
        if(old==0 && error!=0)throw new Win32Exception(error);
        // When undocking, GetParent may still report the desktop until
        // WS_CHILD is cleared. A null previous parent is valid on attach.
        if(target!=0 && GetParent(Handle)!=target)
            throw new InvalidOperationException("未能将宿主嵌入助手。");
    }

    static uint Style(nint window,int index)=>unchecked((uint)GetWindowLongPtr(window,index));
    void SetStyle(int index,uint value)
    {
        Marshal.SetLastPInvokeError(0);
        var previous=SetWindowLongPtr(Handle,index,unchecked((nint)(int)value));
        if(previous==0 && Marshal.GetLastPInvokeError()!=0)throw new Win32Exception(Marshal.GetLastPInvokeError());
    }
    static void Ensure(bool ok)
    {
        if(!ok)throw new Win32Exception(Marshal.GetLastPInvokeError());
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Rect { public int Left,Top,Right,Bottom; }
    [StructLayout(LayoutKind.Sequential)]
    struct Placement
    {
        public int Length,Flags,ShowCmd,MinX,MinY,MaxX,MaxY;
        public Rect Normal;
    }
    delegate bool WindowCallback(nint hwnd,nint state);
    [DllImport("user32.dll")] static extern bool EnumWindows(WindowCallback callback,nint data);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(nint window,out int pid);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetWindowText(nint window,StringBuilder text,int count);
    [DllImport("user32.dll")] static extern nint GetWindow(nint window,uint command);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(nint window);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(nint window);
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(nint window);
    [DllImport("user32.dll")] static extern nint GetWindowDpiAwarenessContext(nint window);
    [DllImport("user32.dll")] static extern int GetWindowDpiHostingBehavior(nint window);
    [DllImport("user32.dll")] static extern bool AreDpiAwarenessContextsEqual(nint first,nint second);
    [DllImport("user32.dll")] static extern nint GetParent(nint window);
    [DllImport("user32.dll",SetLastError=true)] static extern nint SetParent(nint child,nint parent);
    [DllImport("user32.dll",EntryPoint="GetWindowLongPtrW")] static extern nint GetWindowLongPtr(nint window,int index);
    [DllImport("user32.dll",EntryPoint="SetWindowLongPtrW",SetLastError=true)] static extern nint SetWindowLongPtr(nint window,int index,nint value);
    [DllImport("user32.dll",SetLastError=true)] static extern bool GetClientRect(nint window,out Rect rect);
    [DllImport("user32.dll",SetLastError=true)] static extern bool GetWindowPlacement(nint window,ref Placement placement);
    [DllImport("user32.dll",SetLastError=true)] static extern bool SetWindowPlacement(nint window,ref Placement placement);
    [DllImport("user32.dll",SetLastError=true)] static extern bool SetWindowPos(nint window,nint after,int x,int y,int w,int h,uint flags);
    [DllImport("user32.dll")] static extern bool ShowWindow(nint window,int command);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(nint window,int command);
    [DllImport("user32.dll")] static extern bool PostMessage(nint window,uint msg,nint wParam,nint lParam);
}
