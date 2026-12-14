#include "pointer_wire.hpp"
#include <cstring>
#include <string_view>

using namespace asp;

HWND asp::pointer_receiver(const Binding& target) noexcept {
    HWND endpoint=static_cast<HWND>(GetPropW(target.window,wire::property));
    DWORD owner=0;
    wchar_t name[128]{};
    if (!endpoint || GetWindowThreadProcessId(endpoint,&owner)!=target.tid || owner!=target.pid ||
        !GetClassNameW(endpoint,name,static_cast<int>(std::size(name))) ||
        !std::wstring_view(name).starts_with(wire::class_prefix)) return nullptr;
    return endpoint;
}

struct AspPointerHost {
    HWND window=nullptr,endpoint=nullptr;
    DWORD thread=GetCurrentThreadId();
    HINSTANCE module=nullptr;
    std::wstring class_name;
    AspPointerHandler handler=nullptr;
    AspHitHandler hit_handler=nullptr;
    void* context=nullptr;
    bool held=false,dispatching=false;
    GUID active{};
    AspPointerEvent last{};
    RECT initial{};
    static constexpr UINT_PTR watchdog=1;

    LRESULT hit_test(WPARAM wp,LPARAM lp) noexcept {
        if (!hit_handler) return 0;
        if (dispatching) return wire::hit_busy;
        PhysicalDpi dpi;
        RECT r{};
        const uint32_t w=LOWORD(wp),h=HIWORD(wp);
        const int32_t x=LOWORD(lp),y=HIWORD(lp);
        if (!GetClientRect(window,&r) || IsIconic(window) || !IsWindowVisible(window) ||
            GetPropW(window,wire::property)!=endpoint || r.right!=static_cast<LONG>(w) ||
            r.bottom!=static_cast<LONG>(h) || !wire::inside(r,{x,y})) return wire::hit_changed;
        if (!IsWindowEnabled(window)) return wire::hit_result|ASP_HIT_BLOCKED;
        dispatching=true;
        uint32_t flags=0;
        try { flags=hit_handler(x,y,w,h,context); }
        catch (...) {dispatching=false;return wire::hit_error;}
        dispatching=false;
        if (flags&~wire::hit_mask) return wire::hit_error;
        return wire::hit_result|flags;
    }

    bool valid(const wire::Packet& msg) const {
        PhysicalDpi dpi;
        RECT r{};
        POINT origin{};
        DWORD front=0;
        if (GetWindowThreadProcessId(window,nullptr)!=thread || !IsWindowVisible(window) ||
            !IsWindowEnabled(window) || IsIconic(window) || GetPropW(window,wire::property)!=endpoint ||
            !GetWindowThreadProcessId(GetForegroundWindow(),&front) || front==GetCurrentProcessId() ||
            !GetClientRect(window,&r) || !ClientToScreen(window,&origin)) return false;
        OffsetRect(&r,origin.x,origin.y);
        return EqualRect(&r,&msg.viewport) && (!held || EqualRect(&r,&initial)) && wire::inside(r,msg.point);
    }
    bool emit(const AspPointerEvent& event) noexcept {
        dispatching=true;
        bool accepted=false;
        try { accepted=handler(&event,context)==1; } catch (...) {}
        dispatching=false;
        return accepted;
    }
    void cancel() noexcept {
        if (!held) return;
        KillTimer(endpoint,watchdog);
        held=false;
        last.kind=ASP_MOUSE_CANCEL;
        last.left_down=0;
        last.previous_x=last.x;
        last.previous_y=last.y;
        emit(last);
    }
    bool handle(const wire::Packet& msg) {
        if (dispatching || msg.held>1) return false;
        if (held && !IsEqualGUID(active,msg.id)) return false;
        if (msg.kind==ASP_MOUSE_CANCEL) {
            cancel();
            return true;
        }
        if (!valid(msg)) {cancel(); return false;}
        const bool down=msg.kind==ASP_MOUSE_DOWN,up=msg.kind==ASP_MOUSE_UP;
        if ((!down && !up && msg.kind!=ASP_MOUSE_MOVE) || (down && held) || (up && !held) ||
            msg.held!=static_cast<uint32_t>(down || (!up && held))) return false;
        if (down) {
            active=msg.id;
            initial=msg.viewport;
            held=true;
        }
        AspPointerEvent e{msg.kind,msg.held,msg.point.x,msg.point.y,
            last.width ? last.x : msg.point.x,last.height ? last.y : msg.point.y,
            static_cast<uint32_t>(msg.viewport.right-msg.viewport.left),
            static_cast<uint32_t>(msg.viewport.bottom-msg.viewport.top)};
        last=e;
        if (held && !SetTimer(endpoint,watchdog,1500,nullptr)) {cancel(); return false;}
        const bool ok=emit(e);
        if (!ok) cancel();
        if (up) {
            held=false;
            KillTimer(endpoint,watchdog);
        }
        return ok;
    }
    static LRESULT CALLBACK receive(HWND hwnd,UINT message,WPARAM wp,LPARAM lp) noexcept {
        if (message==WM_NCCREATE) {
            const auto* cs=reinterpret_cast<CREATESTRUCTW*>(lp);
            SetWindowLongPtrW(hwnd,GWLP_USERDATA,reinterpret_cast<LONG_PTR>(cs->lpCreateParams));
        }
        auto* host=reinterpret_cast<AspPointerHost*>(GetWindowLongPtrW(hwnd,GWLP_USERDATA));
        if (host && message==wire::hit_test) return host->hit_test(wp,lp);
        if (!host || host->dispatching) return DefWindowProcW(hwnd,message,wp,lp);
        if (message==WM_COPYDATA) {
            auto* copy=reinterpret_cast<const COPYDATASTRUCT*>(lp);
            if (!copy || copy->dwData!=wire::protocol || copy->cbData!=sizeof(wire::Packet) ||
                !copy->lpData) return FALSE;
            wire::Packet packet{};
            std::memcpy(&packet,copy->lpData,sizeof(packet));
            return host->handle(packet) ? TRUE : FALSE;
        }
        if (message==WM_TIMER && wp==watchdog) {host->cancel();return 0;}
        if (message==WM_DESTROY) host->cancel();
        if (message==WM_NCDESTROY) SetWindowLongPtrW(hwnd,GWLP_USERDATA,0);
        return DefWindowProcW(hwnd,message,wp,lp);
    }

    void create() {
        require(GetWindowThreadProcessId(window,nullptr)==thread && GetAncestor(window,GA_ROOT)==window,
                ASP_WRONG_THREAD);
        require(!GetPropW(window,wire::property),ASP_BUSY);
        require(GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS|GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                    reinterpret_cast<LPCWSTR>(&receive),&module)!=FALSE,ASP_INTERNAL);
        class_name=wire::class_prefix+std::to_wstring(reinterpret_cast<uintptr_t>(window));
        WNDCLASSW wc{};
        wc.lpfnWndProc=receive;
        wc.lpszClassName=class_name.c_str();
        wc.hInstance=module;
        require(RegisterClassW(&wc)!=0,ASP_BUSY);
        endpoint=CreateWindowExW(0,wc.lpszClassName,L"",0,0,0,0,0,HWND_MESSAGE,nullptr,module,this);
        if (!endpoint || !SetPropW(window,wire::property,endpoint)) {
            if (endpoint) DestroyWindow(endpoint);
            UnregisterClassW(wc.lpszClassName,module);
            throw Failure{ASP_INPUT_FAILED};
        }
    }
    void close() {
        require(thread==GetCurrentThreadId(),ASP_WRONG_THREAD);
        require(!dispatching,ASP_BUSY);
        if (GetPropW(window,wire::property)==endpoint) RemovePropW(window,wire::property);
        cancel();
        if (endpoint && IsWindow(endpoint)) require(DestroyWindow(endpoint)!=FALSE,ASP_INTERNAL);
        endpoint=nullptr;
        UnregisterClassW(class_name.c_str(),module);
    }
};

AspStatus asp_pointer_host_open(uint32_t abi,uint64_t hwnd,AspPointerHandler handler,
                                void* context,AspPointerHost** out) {
    if (!out) return ASP_INVALID_ARGUMENT;
    *out=nullptr;
    if (abi!=ASP_ABI) return ASP_WRONG_ABI;
    if (!hwnd || !handler) return ASP_INVALID_ARGUMENT;
    return protect([&] {
        auto host=std::make_unique<AspPointerHost>();
        host->window=reinterpret_cast<HWND>(hwnd);
        host->handler=handler;
        host->context=context;
        host->create();
        *out=host.release();
    });
}

AspStatus asp_pointer_host_close(AspPointerHost* host) {
    if (!host) return ASP_INVALID_ARGUMENT;
    return protect([&] {host->close(); delete host;});
}
AspStatus asp_pointer_host_set_hit_handler(AspPointerHost* host,AspHitHandler handler) {
    if (!host) return ASP_INVALID_ARGUMENT;
    if (host->thread!=GetCurrentThreadId()) return ASP_WRONG_THREAD;
    if (host->dispatching || host->held) return ASP_BUSY;
    host->hit_handler=handler;
    return ASP_OK;
}
