#include "internal.hpp"
#include "aura_pointer_host.h"
#include <roapi.h>
#include <cstring>

using namespace asp;

AspFrame AspSession::next(const Operation& op,Clock::time_point deadline) {
    try {
        if (!camera) camera=make_camera(target.window);
        camera->next(op,deadline,frame);
        return frame.info;
    } catch (const Failure& ex) {
        if (ex.status!=ASP_CANCELLED && ex.status!=ASP_FOREGROUND) camera.reset();
        throw;
    } catch (...) {
        camera.reset();
        throw Failure{ASP_CAPTURE_FAILED};
    }
}

namespace {
struct Use {
    AspSession* session;
    explicit Use(AspSession* s,bool pointer_allowed=false): session(s) {
        require(s,ASP_INVALID_ARGUMENT);
        require(s->owner==GetCurrentThreadId(),ASP_WRONG_THREAD);
        require(!s->busy,ASP_BUSY);
        if (s->receiver_only) {
            require(pointer_allowed,ASP_POINTER_ONLY);
            require(s->target.alive() && pointer_receiver(s->target)==s->receiver_only,ASP_TARGET_LOST);
        }
        s->busy=true;
    }
    ~Use() { session->busy=false; }
};
template<class Fn>
AspStatus action(AspSession* s,AspReceipt* r,Fn&& fn,Access mode=Access::window,
                 bool pointer_allowed=false) noexcept {
    if (!r) return ASP_INVALID_ARGUMENT;
    *r={};
    const auto start=Clock::now();
    const auto result=protect([&] {
        Use guard(s,pointer_allowed);
        Operation op(s->target,s->cancelled,mode);
        fn(op);
        op.wait(0ms);
    });
    r->elapsed_ms=static_cast<uint32_t>(std::chrono::duration_cast<std::chrono::milliseconds>(
                                       Clock::now()-start).count());
    return result;
}

void create_session(Binding target,HWND receiver,AspSession** out) {
    auto session=std::make_unique<AspSession>(std::move(target));
    session->receiver_only=receiver;
    auto hr=RoInitialize(RO_INIT_MULTITHREADED);
    if (hr==RPC_E_CHANGED_MODE) hr=RoInitialize(RO_INIT_SINGLETHREADED);
    checked(hr,ASP_INTERNAL);
    *out=session.release();
}

void before(AspSession& s,const Operation& op,AspReceipt& r) {
    const auto frame=s.next(op,Clock::now()+2500ms);
    r.before_frame=frame.id;
    r.before_page=frame.page;
}
int tab_index(uint32_t page) {
    switch (page) {
    case ASP_PAGE_GRAPHICS: return 0;
    case ASP_PAGE_AUDIO: return 1;
    case ASP_PAGE_CONTROLS: return 2;
    default: return -1;
    }
}
constexpr uint32_t tabs[]{ASP_PAGE_GRAPHICS,ASP_PAGE_AUDIO,ASP_PAGE_CONTROLS};

// Verify two consecutive, fresh observations. An intermediate tab or a
// transition animation is never an acknowledgement of the final target.
void confirm(AspSession& s,const Operation& op,AspReceipt& r,uint32_t expected) {
    const auto deadline=Clock::now()+2500ms;
    uint32_t previous=ASP_PAGE_UNKNOWN;
    while (Clock::now()<deadline) {
        op.wait(0ms);
        AspFrame f{};
        try { f=s.next(op,deadline); }
        catch (const Failure& e) {
            if (e.status==ASP_TIMEOUT) break;
            throw;
        }
        r.after_frame=f.id;
        r.after_page=f.page;
        if (f.page==previous && (expected ? f.page==expected : tab_index(f.page)>=0)) return;
        previous=f.page;
        op.wait(20ms);
    }
    throw Failure{ASP_UNVERIFIED};
}

void check_scene(AspSession& s,const Operation& op,AspReceipt& r) {
    before(s,op,r);
    // The caller knows whether gameplay is active. Only veto recognized UI,
    // unsupported layouts and blank captures. Unknown does not prove gameplay.
    const auto& f=s.frame;
    require(f.info.width==1280 && f.info.height==720 && r.before_page==ASP_PAGE_UNKNOWN,
            ASP_WRONG_PAGE);
    int darkest=255,lightest=0;
    for (unsigned y=24;y<720;y+=36)
        for (unsigned x=32;x<1280;x+=48) {
            int value=f.pixels[y*f.info.stride+x*4+1];
            darkest=std::min(darkest,value);
            lightest=std::max(lightest,value);
        }
    require(lightest-darkest>=32,ASP_WRONG_PAGE);
}
void check_after(AspSession& s,const Operation& op,AspReceipt& r) {
    const auto f=s.next(op,Clock::now()+1200ms);
    r.after_frame=f.id;
    r.after_page=f.page;
}
AspStatus analog(AspSession* s,int32_t x,int32_t y,uint32_t ms,bool right,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        require(x>=-32767 && x<=32767 && y>=-32767 && y<=32767 && (x||y) &&
                ms>=1 && ms<=2000,ASP_INVALID_ARGUMENT);
        require(s->pad!=nullptr,ASP_PAD_DISABLED);
        check_scene(*s,op,*r);
        s->pad->stick(op,right,x,y,ms,*r);
        check_after(*s,op,*r);
    },Access::controller);
}
}

uint32_t asp_abi(void) { return ASP_ABI; }
const char* asp_error(AspStatus code) {
    static constexpr const char* messages[]{
        "ok", "invalid argument", "incompatible ABI", "game window not found",
        "multiple game windows", "bound game exited or changed", "foreground changed or game in front",
        "game minimized or hidden", "insufficient input privilege", "target or session busy",
        "cancelled", "wrong session thread", "viewport or mouse state changed", "WGC unavailable",
        "operation timed out", "pixel buffer too small", "unsupported page or layout",
        "game effect unverified", "Slate accessibility unavailable", "no actionable button",
        "button hidden, ambiguous or moved", "could not send input", "outcome uncertain, inspect before retry",
        "ViGEm unavailable", "XInput device or state conflict", "gamepad not enabled", "internal error",
        "application has no coordinate receiver", "point or gesture not accepted", "pointer-only session",
        "receiver does not offer a read-only hit test"
    };
    static_assert(std::size(messages)==1-ASP_NO_HIT_TEST);
    return code<=0 && code>=ASP_NO_HIT_TEST ? messages[-code] : "unknown status";
}

AspStatus asp_open(uint32_t abi,uint32_t pid,AspSession** out) {
    if (!out) return ASP_INVALID_ARGUMENT;
    *out=nullptr;
    if (abi!=ASP_ABI) return ASP_WRONG_ABI;
    return protect([&] {create_session(bind_game(pid),nullptr,out);});
}
AspStatus asp_open_pointer(uint32_t abi,uint32_t pid,uint64_t hwnd,AspSession** out) {
    if (!out) return ASP_INVALID_ARGUMENT;
    *out=nullptr;
    if (abi!=ASP_ABI) return ASP_WRONG_ABI;
    if (!pid || !hwnd) return ASP_INVALID_ARGUMENT;
    return protect([&] {
        auto binding=bind_receiver(reinterpret_cast<HWND>(hwnd),pid);
        const auto endpoint=pointer_receiver(binding);
        require(endpoint!=nullptr,ASP_NO_POINTER_HOST);
        create_session(std::move(binding),endpoint,out);
    });
}
AspStatus asp_info(AspSession* s,AspInfo* out) {
    if (!out) return ASP_INVALID_ARGUMENT;
    *out={};
    return protect([&] {
        Use guard(s,true);
        PhysicalDpi dpi;
        const auto& game=s->target;
        require(game.alive(),ASP_TARGET_LOST);
        bool minimized=IsIconic(game.window) || !IsWindowVisible(game.window);
        RECT box=minimized ? RECT{} : game.viewport();
        *out={reinterpret_cast<uintptr_t>(game.window),game.pid,static_cast<uint32_t>(box.right-box.left),
              static_cast<uint32_t>(box.bottom-box.top),minimized,game.foreground(),game.elevated,
              game.allowed,s->pad!=nullptr};
    });
}
AspStatus asp_pointer_info(AspSession* s,AspPointerInfo* out) {
    if (!out) return ASP_INVALID_ARGUMENT;
    *out={};
    return protect([&] {
        Use guard(s,true);
        PhysicalDpi dpi;
        const auto rect=s->target.viewport();
        *out={s->pointer_mode,pointer_receiver(s->target)!=nullptr,
              static_cast<uint32_t>(rect.right-rect.left),static_cast<uint32_t>(rect.bottom-rect.top)};
    });
}
AspStatus asp_pointer_mode(AspSession* s,uint32_t mode) {
    return protect([&] {
        Use guard(s,true);
        require(mode==ASP_POINTER_RECEIVER || mode==ASP_POINTER_WINDOW,ASP_INVALID_ARGUMENT);
        s->pointer_mode=mode;
    });
}
AspStatus asp_hit_test(AspSession* s,int32_t x,int32_t y,uint32_t* flags) {
    if (!flags) return ASP_INVALID_ARGUMENT;
    *flags=0;
    return protect([&] {
        Use guard(s,true);
        Operation op(s->target,s->cancelled,Access::observe);
        *flags=query_hit(op,s->receiver_only,{x,y});
    });
}
AspStatus asp_click(AspSession* s,int32_t x,int32_t y,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        pointer_gesture(op,s->pointer_mode,s->receiver_only,{x,y},{x,y},0,*r);
    },Access::window,true);
}
AspStatus asp_drag(AspSession* s,int32_t x1,int32_t y1,int32_t x2,int32_t y2,uint32_t ms,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        require(ms>=16 && ms<=10000 && (x1!=x2 || y1!=y2),ASP_INVALID_ARGUMENT);
        pointer_gesture(op,s->pointer_mode,s->receiver_only,{x1,y1},{x2,y2},ms,*r);
    },Access::window,true);
}
AspStatus asp_cancel(AspSession* s) {
    if (!s) return ASP_INVALID_ARGUMENT;
    ++s->cancelled;
    return ASP_OK;
}
AspStatus asp_close(AspSession* s) {
    if (!s) return ASP_INVALID_ARGUMENT;
    if (s->owner!=GetCurrentThreadId()) return ASP_WRONG_THREAD;
    if (s->busy) return ASP_BUSY;
    s->busy=true;
    const auto rc=s->pad ? s->pad->disconnect() : ASP_OK;
    delete s;
    RoUninitialize();
    return rc;
}
AspStatus asp_capture(AspSession* s,uint8_t* pixels,uint64_t capacity,uint32_t ms,AspFrame* info) {
    if (!info) return ASP_INVALID_ARGUMENT;
    *info={};
    return protect([&] {
        Use guard(s);
        require(ms>=1 && ms<=5000 && (pixels || !capacity),ASP_INVALID_ARGUMENT);
        Operation op(s->target,s->cancelled,Access::observe);
        const uint64_t w=op.client.right-op.client.left,h=op.client.bottom-op.client.top;
        if (pixels && capacity<w*h*4) {
            info->width=static_cast<uint32_t>(w);
            info->stride=info->width*4;
            info->height=static_cast<uint32_t>(h);
            throw Failure{ASP_BUFFER_SMALL};
        }
        *info=s->next(op,Clock::now()+std::chrono::milliseconds(ms));
        if (pixels) std::memcpy(pixels,s->frame.pixels.data(),s->frame.pixels.size());
    });
}
AspStatus asp_capture_view(AspSession* s,uint32_t ms,AspFrame* info,const uint8_t** pixels) {
    if (!pixels) return ASP_INVALID_ARGUMENT;
    *pixels=nullptr;
    const auto rc=asp_capture(s,nullptr,0,ms,info);
    if (rc==ASP_OK) *pixels=s->frame.pixels.data();
    return rc;
}
AspStatus asp_select_tab(AspSession* s,uint32_t page,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        const int goal=tab_index(page);
        require(goal>=0,ASP_INVALID_ARGUMENT);
        before(*s,op,*r);
        int current=tab_index(r->before_page);
        require(current>=0,ASP_WRONG_PAGE);
        const auto stable=s->next(op,Clock::now()+1200ms);
        require(stable.page==r->before_page,ASP_WRONG_PAGE);
        if (current==goal) {
            r->flags=ASP_ALREADY|ASP_VERIFIED;
            r->after_frame=stable.id;
            r->after_page=page;
            return;
        }
        while (current!=goal) {
            const int step=goal>current ? 1 : -1;
            const uint32_t key=step>0 ? 'E' : 'Q';
            r->flags&=~ASP_RELEASED;
            chord(op,{&key,1},85,*r);
            current+=step;
            confirm(*s,op,*r,tabs[current]);
        }
        r->flags|=ASP_VERIFIED;
    });
}
AspStatus asp_probe_button(AspSession* s,int32_t x,int32_t y,AspRect* out) {
    if (!out) return ASP_INVALID_ARGUMENT;
    *out={};
    return protect([&] {
        Use guard(s);
        Operation op(s->target,s->cancelled,Access::observe);
        *out=button(op,x,y,nullptr,nullptr);
    });
}
AspStatus asp_invoke_button(AspSession* s,const AspRect* expected,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        require(expected && safe_button(*expected,op.client,expected->x,expected->y),ASP_INVALID_ARGUMENT);
        const AspRect box=*expected;
        button(op,box.x+box.width/2,box.y+box.height/2,&box,r);
    });
}
AspStatus asp_open_settings(AspSession* s,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        before(*s,op,*r);
        if (tab_index(r->before_page)>=0) {
            confirm(*s,op,*r,r->before_page);
            r->flags=ASP_ALREADY|ASP_VERIFIED;
            return;
        }
        require(r->before_page==ASP_PAGE_LOGIN,ASP_WRONG_PAGE);
        button(op,1238,220,nullptr,r,s);
        confirm(*s,op,*r,0);
        r->flags|=ASP_VERIFIED;
    });
}
AspStatus asp_key(AspSession* s,uint32_t key,uint32_t ms,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {chord(op,{&key,1},ms,*r);});
}
AspStatus asp_move(AspSession* s,int32_t x,int32_t y,uint32_t ms,AspReceipt* r) {
    const AspMoveStep step{x,y,ms};
    return asp_move_path(s,&step,1,r);
}
AspStatus asp_move_path(AspSession* s,const AspMoveStep* steps,uint32_t count,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        require(steps && count>=1 && count<=128,ASP_INVALID_ARGUMENT);
        std::array<KeyStep,128> plan{};
        uint32_t total=0;
        for (uint32_t i=0;i<count;++i) {
            const auto step=steps[i];
            require(step.hold_ms>=1 && step.hold_ms<=2000-total,ASP_INVALID_ARGUMENT);
            plan[i]={movement(step.right,step.forward),step.hold_ms};
            total+=step.hold_ms;
        }
        check_scene(*s,op,*r);
        sequence(op,{plan.data(),count},*r);
        check_after(*s,op,*r);
    });
}
AspStatus asp_pad_connect(AspSession* s,const wchar_t* path) {
    return protect([&] {
        Use guard(s);
        require(!s->pad,ASP_BUSY);
        Operation op(s->target,s->cancelled,Access::controller);
        s->pad=make_pad(op,path);
    });
}
AspStatus asp_pad_disconnect(AspSession* s) {
    return protect([&] {
        Use guard(s);
        if (s->pad) {
            auto pad=std::move(s->pad);
            const auto rc=pad->disconnect();
            require(rc==ASP_OK,rc);
        }
    });
}
AspStatus asp_pad_button(AspSession* s,uint32_t key,AspReceipt* r) {
    return action(s,r,[&](const Operation& op) {
        require(key>=ASP_PAD_A && key<=ASP_PAD_RT,ASP_INVALID_ARGUMENT);
        require(s->pad!=nullptr,ASP_PAD_DISABLED);
        before(*s,op,*r);
        s->pad->press(op,key,*r);
        check_after(*s,op,*r);
    },Access::controller);
}
AspStatus asp_move_analog(AspSession* s,int32_t x,int32_t y,uint32_t ms,AspReceipt* r) {
    return analog(s,x,y,ms,false,r);
}
AspStatus asp_look(AspSession* s,int32_t x,int32_t y,uint32_t ms,AspReceipt* r) {
    return analog(s,x,y,ms,true,r);
}
