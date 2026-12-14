#include "pointer_wire.hpp"
#include <objbase.h>

namespace asp {
namespace {
constexpr UINT timeout_ms=350;

LRESULT deliver(HWND to,UINT message,WPARAM wp,LPARAM lp) {
    DWORD_PTR result=0;
    SetLastError(ERROR_SUCCESS);
    if (!SendMessageTimeoutW(to,message,wp,lp,SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT,
                             timeout_ms,&result)) {
        throw Failure{GetLastError()==ERROR_ACCESS_DENIED ? ASP_ACCESS_DENIED : ASP_RESULT_UNKNOWN};
    }
    return static_cast<LRESULT>(result);
}

class Stream {
    const Operation& op;
    const bool window;
    const HWND receiver;
    const HWND pinned;
    AspReceipt& receipt;
    GUID id{};
    POINT last{};
    bool pending=false,up_attempted=false;
public:
    Stream(const Operation& operation,uint32_t mode,HWND pin,AspReceipt& result)
        : op(operation),window(mode==ASP_POINTER_WINDOW),
          receiver(pointer_receiver(op.target)),pinned(pin),receipt(result) {
        require(!pinned || pinned==receiver,ASP_TARGET_LOST);
        require(window || receiver,ASP_NO_POINTER_HOST);
        checked(CoCreateGuid(&id),ASP_INTERNAL);
        if (window) receipt.flags|=ASP_WINDOW_MESSAGES;
    }
    void check() const {
        op.check();
        require(IsWindowEnabled(op.target.window),ASP_WINDOW_CHANGED);
        if (pinned || !window) require(pointer_receiver(op.target)==receiver,ASP_TARGET_LOST);
        auto capture=op.capture_owner();
        require(!capture || (window && pending && capture==op.target.window),ASP_WINDOW_CHANGED);
    }
    void until(Clock::time_point deadline) const {
        for (;;) {
            check();
            const auto left=std::chrono::ceil<std::chrono::milliseconds>(deadline-Clock::now());
            if (left<=0ms) return;
            Sleep(static_cast<DWORD>(std::min(12ms,left).count()));
        }
    }
    bool send(uint32_t kind,POINT p,bool held) const {
        if (!op.target.alive()) throw Failure{ASP_TARGET_LOST};
        if (window) {
            const UINT msg=kind==ASP_MOUSE_DOWN ? WM_LBUTTONDOWN :
                           kind==ASP_MOUSE_UP ? WM_LBUTTONUP : WM_MOUSEMOVE;
            deliver(op.target.window,msg,held ? MK_LBUTTON : 0,MAKELPARAM(p.x,p.y));
            return true; // The window procedure returned. No evidence of a widget hit.
        }
        require(pointer_receiver(op.target)==receiver,ASP_TARGET_LOST);
        wire::Packet packet{id,kind,held,op.client,p};
        COPYDATASTRUCT copy{wire::protocol,sizeof(packet),&packet};
        const bool accepted=deliver(receiver,WM_COPYDATA,0,reinterpret_cast<LPARAM>(&copy))==TRUE;
        // The UI thread may observe a move or resize after our last check but
        // before dispatch. Preserve that cause instead of reporting a missed widget.
        if (!accepted && kind!=ASP_MOUSE_CANCEL) check();
        return accepted;
    }
    void move(POINT p) {
        check();
        last=p;
        require(send(ASP_MOUSE_MOVE,p,pending),ASP_POINTER_REJECTED);
    }
    void down(POINT p) {
        check();
        last=p;
        pending=true;
        receipt.flags|=ASP_SENT;
        require(send(ASP_MOUSE_DOWN,p,true),ASP_POINTER_REJECTED);
    }
    void release() {
        check();
        up_attempted=true;
        const bool accepted=send(ASP_MOUSE_UP,last,false);
        pending=false;
        receipt.flags|=ASP_RELEASED;
        require(accepted,ASP_POINTER_REJECTED);
        if (!window) receipt.flags|=ASP_POINTER_HANDLED;
    }
    void clean_up() {
        if (pending) {
            // Use the original window, not the foreground window, even on cancellation.
            if (window) {
                // A previous UP may have executed even when its reply timed out.
                // Cancel only our target's new capture, never replay an uncertain UP.
                protect([&] {
                    if (op.target.alive() && !op.target.foreground() &&
                        op.capture_owner()==op.target.window)
                        deliver(op.target.window,WM_CANCELMODE,0,0);
                });
                require(!up_attempted,ASP_RESULT_UNKNOWN);
                require(send(ASP_MOUSE_UP,last,false),ASP_RESULT_UNKNOWN);
            } else require(send(ASP_MOUSE_CANCEL,last,false),ASP_RESULT_UNKNOWN);
            receipt.flags|=ASP_RELEASED;
            pending=false;
        }
        if (window && (receipt.flags&ASP_SENT) && op.target.alive() && !op.target.foreground() &&
            op.capture_owner()==op.target.window) {
            deliver(op.target.window,WM_CANCELMODE,0,0);
            require(!op.capture_owner(),ASP_RESULT_UNKNOWN);
        }
    }
};
}
uint32_t query_hit(const Operation& op,HWND pinned,POINT point) {
    const auto w=op.client.right-op.client.left,h=op.client.bottom-op.client.top;
    require(wire::inside(op.client,point) && w<=USHRT_MAX && h<=USHRT_MAX,ASP_INVALID_ARGUMENT);
    const auto endpoint=pointer_receiver(op.target);
    require(!pinned || pinned==endpoint,ASP_TARGET_LOST);
    require(endpoint!=nullptr,ASP_NO_POINTER_HOST);
    require(op.target.allowed,ASP_ACCESS_DENIED);
    op.check();
    uint32_t result=0;
    try {
        result=static_cast<uint32_t>(deliver(endpoint,wire::hit_test,
                                             MAKEWPARAM(w,h),MAKELPARAM(point.x,point.y)));
    } catch (const Failure& error) {
        if (error.status==ASP_RESULT_UNKNOWN) throw Failure{ASP_TIMEOUT};
        throw;
    }
    op.check();
    require(pointer_receiver(op.target)==endpoint,ASP_TARGET_LOST);
    require(result!=wire::hit_changed,ASP_WINDOW_CHANGED);
    require(result!=wire::hit_busy,ASP_BUSY);
    require(result!=wire::hit_error,ASP_INTERNAL);
    require((result&~wire::hit_mask)==wire::hit_result,ASP_NO_HIT_TEST);
    return result&wire::hit_mask;
}
void pointer_gesture(const Operation& op,uint32_t mode,HWND pinned,POINT from,POINT to,
                     uint32_t travel_ms,AspReceipt& receipt) {
    require(wire::inside(op.client,from) && wire::inside(op.client,to),ASP_INVALID_ARGUMENT);
    if (mode==ASP_POINTER_WINDOW) {
        // Window mouse messages encode two signed 16-bit coordinates.
        require(std::max({from.x,from.y,to.x,to.y})<=SHRT_MAX,ASP_INVALID_ARGUMENT);
    }
    Stream stream(op,mode,pinned,receipt);
    const auto result=protect([&] {
        stream.move(from);
        stream.until(Clock::now()+22ms);
        stream.down(from);
        if (!travel_ms) {
            stream.until(Clock::now()+65ms);
        } else {
            const auto start=Clock::now();
            const auto duration=std::chrono::milliseconds(travel_ms);
            const auto segments=std::max(2u,(travel_ms+15)/16);
            POINT last=from;
            for (uint32_t i=1;i<=segments;++i) {
                stream.until(start+duration*i/segments);
                // Skip obsolete samples after a delayed OS dispatch, never the endpoint.
                const auto elapsed=std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now()-start);
                i=std::max(i,static_cast<uint32_t>(std::min(duration,elapsed).count()*segments/travel_ms));
                auto at=[&](LONG a,LONG b) {
                    return static_cast<LONG>(std::llround(a+(double(b)-a)*i/segments));
                };
                POINT next{at(from.x,to.x),at(from.y,to.y)};
                if (next.x!=last.x || next.y!=last.y) stream.move(next);
                last=next;
            }
            stream.until(Clock::now()+16ms);
        }
        stream.release();
    });
    const auto cleanup=protect([&] {stream.clean_up();});
    require(cleanup==ASP_OK,ASP_RESULT_UNKNOWN);
    require(result==ASP_OK,result);
    op.wait(0ms);
    require(mode!=ASP_POINTER_WINDOW,ASP_UNVERIFIED);
}
}
