// Two processes, two separate inputs. Both test windows stay off-screen
// and inactive. No game, accessibility provider or physical controller.
#include "aura_pointer_host.h"
#include <windows.h>
#include <windowsx.h>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>
using namespace std::chrono_literals;

namespace {
int checks=0;
#define CHECK(value) do { ++checks; if (!(value)) throw std::runtime_error(#value); } while (false)
constexpr UINT move_test_window=WM_APP+1, reset_test=WM_APP+2,close_host=WM_APP+3,stall_once=WM_APP+4;
constexpr UINT enable_hits=WM_APP+5;
struct Shared {
    uint64_t window;
    LONG ready,count,held,probes;
    int clicks,slider,commits,cancelled,wrong_thread,pressed_target;
    AspPointerEvent events[1024];
};
struct Receiver {
    Shared* data;
    DWORD owner=GetCurrentThreadId();
    AspPointerHost* host=nullptr;
    bool simulate_stall=false;
    static uint32_t probe(int32_t x,int32_t y,uint32_t w,uint32_t h,void* context) {
        auto* self=static_cast<Receiver*>(context);
        if (GetCurrentThreadId()!=self->owner || w!=640 || h!=360) return 0x100u;
        InterlockedIncrement(&self->data->probes);
        if (x>=100 && x<141 && y>=40 && y<81) return ASP_HIT_PATH|ASP_HIT_BUTTON;
        if (x>=150 && x<=610 && y>=190 && y<=240) return ASP_HIT_PATH|ASP_HIT_SLIDER;
        if (x==140 && y==210) return ASP_HIT_PATH|ASP_HIT_CHECKBOX;
        if (x==639 && y==359) return ASP_HIT_BLOCKED;
        if (x==0 && y==0) return ASP_HIT_PATH|ASP_HIT_VIEWPORT;
        if (x==10 && y==11) return 0x100u;
        return 0;
    }
    static int32_t pointer(const AspPointerEvent* event,void* context) {
        auto* self=static_cast<Receiver*>(context);
        auto& state=*self->data;
        auto e=*event;
        if (self->owner!=GetCurrentThreadId()) ++state.wrong_thread;
        const bool over_button=e.x>=100 && e.x<141 && e.y>=40 && e.y<81;
        const bool over_slider=e.x>=150 && e.x<=610 && e.y>=190 && e.y<=240;
        const bool edge=(e.x==0 && e.y==0) || (e.x==639 && e.y==359);
        if (state.count>=static_cast<LONG>(std::size(state.events))) return 0;
        state.events[state.count]=e;
        InterlockedIncrement(&state.count);
        if (e.kind==ASP_MOUSE_CANCEL) {
            ++state.cancelled;
            state.pressed_target=0;
            InterlockedExchange(&state.held,0);
            return 1;
        }
        if (e.kind==ASP_MOUSE_DOWN) {
            if (!over_button && !over_slider && !edge) return 0;
            state.pressed_target=over_button ? 1 : over_slider ? 2 : 3;
            InterlockedExchange(&state.held,1);
            if (self->simulate_stall) {
                self->simulate_stall=false;
                Sleep(900);
            }
        }
        if (e.kind==ASP_MOUSE_UP) {
            if (state.pressed_target==1 && over_button) ++state.clicks;
            if (state.pressed_target==2) ++state.commits;
            state.pressed_target=0;
            InterlockedExchange(&state.held,0);
        }
        if (e.kind==ASP_MOUSE_MOVE && e.left_down && state.pressed_target==2)
            state.slider=std::clamp(e.x,150,610);
        return 1;
    }
    static LRESULT CALLBACK route(HWND hwnd,UINT msg,WPARAM wp,LPARAM lp) {
        if (msg==WM_NCCREATE) SetWindowLongPtrW(hwnd,GWLP_USERDATA,
            reinterpret_cast<LONG_PTR>(reinterpret_cast<CREATESTRUCTW*>(lp)->lpCreateParams));
        auto* self=reinterpret_cast<Receiver*>(GetWindowLongPtrW(hwnd,GWLP_USERDATA));
        if (self) {
            auto& s=*self->data;
            if (msg==WM_MOUSEMOVE || msg==WM_LBUTTONDOWN || msg==WM_LBUTTONUP) {
                AspPointerEvent e{};
                e.kind=msg==WM_MOUSEMOVE ? ASP_MOUSE_MOVE : msg==WM_LBUTTONDOWN ? ASP_MOUSE_DOWN : ASP_MOUSE_UP;
                e.left_down=(wp&MK_LBUTTON)!=0;
                e.x=GET_X_LPARAM(lp); e.y=GET_Y_LPARAM(lp);
                e.width=640; e.height=360;
                return pointer(&e,self);
            }
            if (msg==move_test_window) {
                SetWindowPos(hwnd,nullptr,wp ? -22000 : -24000,-24000,640,360,
                             SWP_NOZORDER|SWP_NOACTIVATE);
                return 1;
            }
            if (msg==reset_test) { s.count=0;return 1; }
            if (msg==stall_once) { self->simulate_stall=true;return 1; }
            if (msg==enable_hits) return asp_pointer_host_set_hit_handler(self->host,wp ? probe : nullptr)==ASP_OK;
            if (msg==close_host && self->host) {
                const auto rc=asp_pointer_host_close(self->host);
                if (rc==ASP_OK) self->host=nullptr;
                return rc==ASP_OK;
            }
            if (msg==WM_CLOSE) {
                if (self->host) asp_pointer_host_close(self->host);
                DestroyWindow(hwnd);
                PostQuitMessage(0);
                return 0;
            }
        }
        return DefWindowProcW(hwnd,msg,wp,lp);
    }
    int run() {
        WNDCLASSW wc{};
        wc.lpfnWndProc=route;
        wc.lpszClassName=L"AspPointerSample";
        wc.hInstance=GetModuleHandleW(nullptr);
        CHECK(RegisterClassW(&wc));
        auto window=CreateWindowExW(WS_EX_TOOLWINDOW|WS_EX_NOACTIVATE,wc.lpszClassName,L"Aura pointer sample",
            WS_POPUP,-24000,-24000,640,360,nullptr,nullptr,wc.hInstance,this);
        CHECK(window);
        ShowWindow(window,SW_SHOWNOACTIVATE);
        auto cover=CreateWindowExW(WS_EX_TOOLWINDOW|WS_EX_NOACTIVATE,L"STATIC",L"",
            WS_POPUP,-24000,-24000,640,360,nullptr,nullptr,wc.hInstance,nullptr);
        CHECK(cover && SetWindowPos(cover,HWND_TOP,-24000,-24000,640,360,SWP_SHOWWINDOW|SWP_NOACTIVATE));
        auto key=reinterpret_cast<uint64_t>(window);
        CHECK(asp_pointer_host_open(ASP_ABI,key,pointer,this,&host)==ASP_OK);
        AspPointerHost* duplicate=nullptr;
        CHECK(asp_pointer_host_open(ASP_ABI,key,pointer,this,&duplicate)==ASP_BUSY && !duplicate);
        data->window=key;
        InterlockedExchange(&data->ready,1);
        // Do not leave the fixture running if the controller exits unexpectedly.
        SetTimer(window,5,20000,nullptr);
        MSG msg{};
        while (GetMessageW(&msg,nullptr,0,0)>0) {
            if (msg.hwnd==window && msg.message==WM_TIMER) SendMessageW(window,WM_CLOSE,0,0);
            else DispatchMessageW(&msg);
        }
        DestroyWindow(cover);
        return 0;
    }
};

struct Child {
    HANDLE process=nullptr;
    HWND window=nullptr;
    AspSession* session=nullptr;
    ~Child() {
        if (session) asp_close(session);
        if (window) PostMessageW(window,WM_CLOSE,0,0);
        if (process) { WaitForSingleObject(process,2500); CloseHandle(process); }
    }
};
void verify(Shared& s,const wchar_t* binary,const std::wstring& mapping) {
    Child child;
    std::wstring cmd=std::wstring(L"\"")+binary+L"\" --receiver "+mapping;
    STARTUPINFOW start{};
    start.cb=sizeof(start);
    PROCESS_INFORMATION proc{};
    CHECK(CreateProcessW(binary,cmd.data(),nullptr,nullptr,FALSE,CREATE_NO_WINDOW,nullptr,nullptr,&start,&proc));
    child.process=proc.hProcess;
    CloseHandle(proc.hThread);
    for (int i=0;i<500 && !InterlockedCompareExchange(&s.ready,0,0);++i) {
        CHECK(WaitForSingleObject(proc.hProcess,10)==WAIT_TIMEOUT);
    }
    CHECK(s.ready);
    auto hwnd=child.window=reinterpret_cast<HWND>(s.window);
    auto pid=proc.dwProcessId;
    AspSession* ignored=nullptr;
    CHECK(asp_open(ASP_ABI,pid,&ignored)==ASP_NO_GAME && !ignored);
    CHECK(asp_open_pointer(ASP_ABI,GetCurrentProcessId(),s.window,&ignored)==ASP_TARGET_LOST && !ignored);
    CHECK(asp_open_pointer(ASP_ABI,pid,s.window,&child.session)==ASP_OK);
    auto session=child.session;
    AspPointerInfo p{};
    AspReceipt r{};
    CHECK(asp_pointer_info(session,&p)==ASP_OK && p.receiver_present && p.mode==ASP_POINTER_RECEIVER);
    CHECK(p.width==640 && p.height==360);
    CHECK(asp_pointer_mode(session,0)==ASP_INVALID_ARGUMENT);
    uint32_t hit=0xffu;
    CHECK(asp_hit_test(session,120,60,&hit)==ASP_NO_HIT_TEST && !hit);
    CHECK(SendMessageW(hwnd,enable_hits,1,0));
    CHECK(asp_hit_test(session,120,60,&hit)==ASP_OK && hit==(ASP_HIT_PATH|ASP_HIT_BUTTON));
    CHECK(asp_hit_test(session,140,210,&hit)==ASP_OK && hit==(ASP_HIT_PATH|ASP_HIT_CHECKBOX));
    CHECK(asp_hit_test(session,150,225,&hit)==ASP_OK && hit==(ASP_HIT_PATH|ASP_HIT_SLIDER));
    CHECK(asp_hit_test(session,0,0,&hit)==ASP_OK && hit==(ASP_HIT_PATH|ASP_HIT_VIEWPORT));
    CHECK(asp_hit_test(session,639,359,&hit)==ASP_OK && hit==ASP_HIT_BLOCKED);
    CHECK(asp_hit_test(session,400,40,&hit)==ASP_OK && !hit);
    CHECK(asp_hit_test(session,640,360,&hit)==ASP_INVALID_ARGUMENT && !hit);
    CHECK(asp_hit_test(session,10,11,&hit)==ASP_INTERNAL && !hit);
    CHECK(s.probes==7 && !s.count && !s.held && !s.clicks && !s.commits);
    std::printf("read-only hit tests=%ld pointer events=%ld\n",s.probes,s.count);
    CHECK(asp_key(session,'E',80,&r)==ASP_POINTER_ONLY && !r.flags);
    CHECK(asp_click(session,-1,0,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    CHECK(asp_click(session,640,35,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    CHECK(asp_drag(session,180,210,230,360,120,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    CHECK(asp_drag(session,180,210,180,210,120,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    CHECK(asp_drag(session,180,210,300,210,0,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    CHECK(asp_drag(session,180,210,300,210,10001,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    CHECK(!s.count);
    auto reset=[&] {CHECK(SendMessageW(hwnd,reset_test,0,0));};
    const uint32_t accepted=ASP_SENT|ASP_RELEASED|ASP_POINTER_HANDLED;
    CHECK(asp_click(session,120,60,&r)==ASP_OK && r.flags==accepted);
    CHECK(s.count==3 && s.clicks==1 && !s.held);
    CHECK(s.events[0].kind==ASP_MOUSE_MOVE && s.events[0].left_down==0);
    CHECK(s.events[1].kind==ASP_MOUSE_DOWN && s.events[1].left_down==1);
    CHECK(s.events[2].kind==ASP_MOUSE_UP && s.events[2].left_down==0);
    std::printf("virtual button 120,60 -> %d click, held=%ld\n",s.clicks,s.held);
    reset();
    CHECK(asp_click(session,400,40,&r)==ASP_POINTER_REJECTED && !(r.flags&ASP_POINTER_HANDLED));
    CHECK(!s.held && s.clicks==1 && s.events[s.count-1].kind==ASP_MOUSE_CANCEL);
    CHECK(asp_click(session,0,0,&r)==ASP_OK);
    CHECK(asp_click(session,639,359,&r)==ASP_OK);
    reset();
    CHECK(SendMessageW(hwnd,stall_once,0,0));
    const auto cancels=s.cancelled;
    auto timed=asp_click(session,120,60,&r);
    CHECK(timed==ASP_RESULT_UNKNOWN && !(r.flags&ASP_POINTER_HANDLED));
    for (unsigned n=0;n<350 && InterlockedCompareExchange(&s.held,0,0);++n) Sleep(10);
    CHECK(!s.held && s.clicks==1 && s.cancelled==cancels+1);
    CHECK(s.count==3 && s.events[2].kind==ASP_MOUSE_CANCEL);
    std::printf("timeout=%d cancelled without click, held=%ld\n",timed,s.held);

    auto drag=[&](int x1,int x2,bool receiver) {
        reset();
        const auto old=s.commits;
        const auto result=asp_drag(session,x1,212,x2,236,220,&r);
        CHECK(result==(receiver ? ASP_OK : ASP_UNVERIFIED));
        CHECK(r.flags==(receiver ? accepted : static_cast<uint32_t>(ASP_SENT|ASP_RELEASED|ASP_WINDOW_MESSAGES)));
        CHECK(s.count>=5 && !s.held && s.slider==x2 && s.commits==old+1);
        CHECK(s.events[0].x==x1 && s.events[0].y==212 && !s.events[0].left_down);
        CHECK(s.events[1].kind==ASP_MOUSE_DOWN && s.events[1].x==x1);
        for (int n=2;n<s.count-1;++n) {
            const auto& prev=s.events[n-1];
            const auto& e=s.events[n];
            CHECK(e.kind==ASP_MOUSE_MOVE && e.left_down && e.y>=prev.y && e.y<=236);
            CHECK(x1<x2 ? (e.x>=prev.x && e.x<=x2) : (e.x<=prev.x && e.x>=x2));
            if (receiver) CHECK(e.previous_x==prev.x && e.previous_y==prev.y);
        }
        auto& up=s.events[s.count-1];
        CHECK(up.kind==ASP_MOUSE_UP && !up.left_down && up.x==x2 && up.y==236);
        CHECK(r.elapsed_ms>=220);
        std::printf("%s drag %d,212 -> %d,236 events=%ld slider=%d elapsed=%u held=%ld\n",
            receiver ? "virtual" : "window",x1,x2,s.count,s.slider,r.elapsed_ms,s.held);
    };
    drag(188,573,true);
    drag(542,194,true);

    auto wait_down=[&] {
        for (int i=0;i<250;++i) {
            if (InterlockedCompareExchange(&s.held,0,0)) return true;
            Sleep(4);
        }
        return false;
    };
    for (bool change:{false,true}) {
        reset();
        const int old=s.commits;
        std::jthread interrupt([&] {
            if (!wait_down()) return;
            Sleep(55);
            if (change) SendMessageW(hwnd,move_test_window,1,0);
            else asp_cancel(session);
        });
        auto result=asp_drag(session,168,210,590,220,1000,&r);
        interrupt.join();
        if (result!=(change ? ASP_WINDOW_CHANGED : ASP_CANCELLED))
            std::fprintf(stderr,"interrupted by %s returned %d flags=%u held=%ld cancels=%d\n",
                         change ? "move" : "cancel",result,r.flags,s.held,s.cancelled);
        CHECK(result==(change ? ASP_WINDOW_CHANGED : ASP_CANCELLED));
        CHECK(r.flags==(ASP_SENT|ASP_RELEASED) && !s.held && s.commits==old);
        CHECK(s.events[s.count-1].kind==ASP_MOUSE_CANCEL);
        CHECK(SendMessageW(hwnd,move_test_window,0,0));
        std::printf("virtual stop=%d events=%ld no commit, held=%ld\n",result,s.count,s.held);
    }
    CHECK(asp_pointer_mode(session,ASP_POINTER_WINDOW)==ASP_OK);
    reset();
    CHECK(asp_hit_test(session,120,60,&hit)==ASP_OK && hit==(ASP_HIT_PATH|ASP_HIT_BUTTON));
    CHECK(SendMessageW(hwnd,enable_hits,0,0));
    CHECK(asp_hit_test(session,120,60,&hit)==ASP_NO_HIT_TEST && !hit && !s.count);
    CHECK(asp_click(session,120,60,&r)==ASP_UNVERIFIED);
    CHECK(s.clicks==2 && !s.held && s.count==3 && !(r.flags&ASP_POINTER_HANDLED));
    drag(410,158,false);
    reset();
    std::jthread cancel_window([&] {
        if (wait_down()) asp_cancel(session);
    });
    const auto stopped=asp_drag(session,175,220,520,220,850,&r);
    cancel_window.join();
    CHECK(stopped==ASP_CANCELLED && (r.flags&ASP_RELEASED) && !(r.flags&ASP_POINTER_HANDLED));
    CHECK(!s.held && s.events[s.count-1].kind==ASP_MOUSE_UP);
    CHECK(s.wrong_thread==0);
    CHECK(SendMessageW(hwnd,close_host,0,0));
    CHECK(asp_click(session,120,60,&r)==ASP_TARGET_LOST && !r.flags && s.clicks==2);
    CHECK(asp_open_pointer(ASP_ABI,pid,s.window,&ignored)==ASP_NO_POINTER_HOST && !ignored);
}
}
int wmain(int argc,wchar_t** argv) {
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    const bool child=argc==3 && std::wstring(argv[1])==L"--receiver";
    const std::wstring name=child ? std::wstring(argv[2]) :
        L"Local\\AuraPointerTest."+std::to_wstring(GetCurrentProcessId())+L"."+std::to_wstring(GetTickCount64());
    if (!name.starts_with(L"Local\\AuraPointerTest.")) return 2;
    HANDLE mapping=child ? OpenFileMappingW(FILE_MAP_ALL_ACCESS,FALSE,name.c_str()) :
        CreateFileMappingW(INVALID_HANDLE_VALUE,nullptr,PAGE_READWRITE,0,sizeof(Shared),name.c_str());
    if (!mapping) return 2;
    auto* s=static_cast<Shared*>(MapViewOfFile(mapping,FILE_MAP_ALL_ACCESS,0,0,sizeof(Shared)));
    if (!s) {CloseHandle(mapping);return 2;}
    int result=0;
    try {
        if (child) result=Receiver{s}.run();
        else {
            wchar_t path[32768]{};
            CHECK(GetModuleFileNameW(nullptr,path,32768));
            verify(*s,path,name);
            std::printf("%d cross-process checks passed\n",checks);
        }
    } catch (const std::exception& e) {
        std::fprintf(stderr,"pointer test failure: %s\n",e.what());
        result=1;
    }
    UnmapViewOfFile(s);
    CloseHandle(mapping);
    return result;
}
