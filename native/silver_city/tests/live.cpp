// Manual, reversible test for a running game on the Chinese graphics settings
// page. No global keyboard, mouse or gamepad events. No account interactions.
#include "aura_silver.h"
#include <windows.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cwchar>
#include <future>
#include <string_view>
#include <thread>
#include <vector>
using Clock=std::chrono::steady_clock;
using namespace std::chrono_literals;

namespace {
FILE* log_file=nullptr;
template<class... Args> void log(const char* format,Args... args) {
    std::fprintf(log_file,format,args...);
    std::fputc('\n',log_file);
    std::fflush(log_file);
}
void test(bool ok,const char* message) { if (!ok) throw message; }
void need(AspStatus rc) { if (rc!=ASP_OK) throw rc; }

struct Context {
    AspSession* session=nullptr;
    HWND window=nullptr,foreground=nullptr;
    WINDOWPLACEMENT original{};
    bool restore=false;
    DWORD pid=0,tid=0;
    POINT origin{};
    AspInfo info() const {
        AspInfo i{};
        need(asp_info(session,&i));
        return i;
    }
    void begin(DWORD requested) {
        need(asp_open(ASP_ABI,requested,&session));
        const auto i=info();
        window=reinterpret_cast<HWND>(i.hwnd);
        tid=GetWindowThreadProcessId(window,&pid);
        log("pid=%u elevated=%u input=%u minimized=%u",pid,i.elevated_target,i.input_privilege_ok,i.minimized);
        test(tid && pid==requested && i.pid==requested && i.input_privilege_ok,"target or integrity");
        for (int n=0;n<40;++n) {
            foreground=GetForegroundWindow();
            if (foreground && !IsIconic(foreground) && foreground!=window && !info().foreground) break;
            Sleep(150);
        }
        test(foreground && !IsIconic(foreground) && foreground!=window && !info().foreground,"foreground");
        original.length=sizeof(original);
        test(GetWindowPlacement(window,&original),"placement");
        if (i.minimized) {
            AspFrame frame{};
            test(asp_capture(session,nullptr,0,800,&frame)==ASP_MINIMIZED,"minimized capture guard");
            auto wp=original;
            wp.flags=0;
            wp.showCmd=SW_SHOWNOACTIVATE;
            test(SetWindowPlacement(window,&wp),"background restore");
            restore=true;
            Sleep(1800);
        }
        auto now=info();
        foreground=GetForegroundWindow();
        test(!now.foreground && foreground && !now.minimized &&
             now.width==1280 && now.height==720,"client size or foreground");
        test(!(GetWindowLongPtrW(window,GWL_EXSTYLE)&WS_EX_TOPMOST),"topmost game");
        test(ClientToScreen(window,&origin),"client origin");
    }
    bool close() noexcept {
        bool ok=true;
        if (session) {
            ok=asp_close(session)==ASP_OK;
            session=nullptr;
        }
        DWORD current=0,front=0;
        GetWindowThreadProcessId(GetForegroundWindow(),&front);
        if (restore && GetWindowThreadProcessId(window,&current)==tid && current==pid && front!=pid) {
            auto wp=original;
            wp.showCmd=SW_SHOWMINNOACTIVE;
            if (!SetWindowPlacement(window,&wp)) ok=false;
            Sleep(400);
        }
        if (original.length) {
            WINDOWPLACEMENT final{};
            final.length=sizeof(final);
            const bool bounds=GetWindowPlacement(window,&final) &&
                              EqualRect(&original.rcNormalPosition,&final.rcNormalPosition);
            log("end minimized=%d same_bounds=%d same_foreground=%d",!!IsIconic(window),bounds,
                GetForegroundWindow()==foreground);
            ok=ok && bounds && !!IsIconic(window)==restore && front!=pid;
        }
        return ok;
    }
};

struct Cover {
    std::promise<bool> result;
    std::jthread worker;
    explicit Cover(const Context& c) : worker([this,&c](std::stop_token stop) {
        SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        WNDCLASSW wc{};
        wc.lpszClassName=L"AspManualOcclusion";
        wc.hInstance=GetModuleHandleW(nullptr);
        wc.hbrBackground=reinterpret_cast<HBRUSH>(COLOR_WINDOWFRAME+1);
        wc.lpfnWndProc=DefWindowProcW;
        if (!RegisterClassW(&wc)) {result.set_value(false); return;}
        auto window=CreateWindowExW(WS_EX_NOACTIVATE|WS_EX_TOOLWINDOW,wc.lpszClassName,
            L"Aura background check",WS_POPUP,c.origin.x,c.origin.y,1280,720,nullptr,nullptr,wc.hInstance,nullptr);
        const bool visible=window && SetWindowPos(window,c.foreground,c.origin.x,c.origin.y,1280,720,
                                                  SWP_SHOWWINDOW|SWP_NOACTIVATE);
        if (visible) UpdateWindow(window);
        result.set_value(visible);
        while (visible && !stop.stop_requested()) {
            MSG msg{};
            while (PeekMessageW(&msg,nullptr,0,0,PM_REMOVE)) DispatchMessageW(&msg);
            MsgWaitForMultipleObjects(0,nullptr,FALSE,20,QS_ALLINPUT);
        }
        if (window) DestroyWindow(window);
        UnregisterClassW(wc.lpszClassName,wc.hInstance);
    }) {
        test(result.get_future().get(),"non-activating cover");
        Sleep(350);
    }
};

void covered(const Context& c) {
    int exposed=0;
    for (int x:{2,50,441,501,680,934,1185,1245,1277}) for (int y:{2,43,180,225,250,400,679,716}) {
        auto top=WindowFromPoint({c.origin.x+x,c.origin.y+y});
        if (!top || GetAncestor(top,GA_ROOT)==c.window) ++exposed;
    }
    log("visible_game_points=%d/72",exposed);
    test(!exposed && !c.info().foreground,"coverage");
}

struct Monitor {
    std::atomic_uint32_t samples=0,changed=0,cursor=0,capture=0,other=0,clip_changes=0,no_focus=0;
    std::jthread worker;
    explicit Monitor(const Context& c) {
        CURSORINFO start{};
        start.cbSize=sizeof(start);
        RECT region{};
        test(GetCursorInfo(&start) && GetClipCursor(&region),"initial cursor");
        worker=std::jthread([this,&c,start,region](std::stop_token stop) {
            SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            while (!stop.stop_requested()) {
                CURSORINFO point{};
                point.cbSize=sizeof(point);
                GUITHREADINFO thread{};
                thread.cbSize=sizeof(thread);
                RECT clip{};
                POINT origin{};
                ++samples;
                DWORD active_pid=0;
                HWND active=GetForegroundWindow();
                if (active && active!=c.foreground) ++other;
                if (!active) ++no_focus;
                if (!GetCursorInfo(&point) || !GetClipCursor(&clip) || !GetGUIThreadInfo(c.tid,&thread) ||
                    !ClientToScreen(c.window,&origin) ||
                    origin.x!=c.origin.x || origin.y!=c.origin.y ||
                    (active && GetWindowThreadProcessId(active,&active_pid) && active_pid==c.pid)) {
                    ++changed;
                    asp_cancel(c.session);
                }
                if (!EqualRect(&region,&clip)) ++clip_changes;
                if (thread.hwndCapture) ++capture;
                if (point.ptScreenPos.x!=start.ptScreenPos.x || point.ptScreenPos.y!=start.ptScreenPos.y)
                    ++cursor;
                Sleep(8);
            }
        });
    }
    ~Monitor() {
        worker.request_stop();
        worker.join();
        log("samples=%u game_focus_geometry_or_api_error=%u cursor_change=%u game_capture=%u "
            "foreground_other=%u no_foreground=%u desktop_clip_change=%u",samples.load(),changed.load(),
            cursor.load(),capture.load(),other.load(),no_focus.load(),clip_changes.load());
    }
};

void exercise(const Context& c,const wchar_t* neutral_pad) {
    Cover cover(c);
    Monitor monitor(c);
    covered(c);
    auto s=c.session;
    AspFrame frame{};
    AspReceipt receipt{};
    AspRect rect{};
    std::vector<uint8_t> pixels(1280*720*4);
    std::vector<double> times;
    test(asp_capture(s,pixels.data(),pixels.size()-1,500,&frame)==ASP_BUFFER_SMALL && !frame.id &&
         frame.width==1280 && frame.height==720,"buffer size check");
    for (int k=0;k<=30;k++) {
        auto stamp=frame.time_us;
        auto start=Clock::now();
        need(asp_capture(s,pixels.data(),pixels.size(),3000,&frame));
        double ms=std::chrono::duration<double,std::milli>(Clock::now()-start).count();
        if (k) times.push_back(ms);
        else log("first_ms=%.2f page=%u",ms,frame.page);
        test(frame.time_us>stamp && frame.id==static_cast<uint64_t>(k+1) &&
             frame.width==1280 && frame.height==720 && frame.stride==5120,"fresh frame");
    }
    std::sort(times.begin(),times.end());
    log("fresh=31 warm_p50_ms=%.2f warm_p95_ms=%.2f page=%u",times[14],times[28],frame.page);
    test(frame.page==ASP_PAGE_GRAPHICS && !monitor.changed && !monitor.capture,"stable graphics page");
    const uint8_t* view=nullptr;
    need(asp_capture_view(s,1500,&frame,&view));
    test(view && frame.id==32 && frame.page==ASP_PAGE_GRAPHICS && frame.stride==5120,"frame view");
    const auto rejected=asp_move(s,0,1,100,&receipt);
    log("movement_guard=%d flags=%u",rejected,receipt.flags);
    test(rejected==ASP_WRONG_PAGE && receipt.flags==0,"menu veto");
    const AspMoveStep path[]{{0,1,10},{1,1,10},{1,0,10}};
    test(asp_move_path(s,path,3,&receipt)==ASP_WRONG_PAGE && !receipt.flags,"path veto");
    test(asp_look(s,11000,0,80,&receipt)==ASP_PAD_DISABLED && !receipt.flags,"pad disabled");
    auto button=asp_probe_button(s,501,42,&rect);
    log("audio_button_probe=%d width=%d height=%d",button,rect.width,rect.height);
    auto go=[&](uint32_t page,bool already=false) {
        covered(c);
        test(!monitor.changed && !monitor.capture,"foreground state before input");
        auto status=asp_select_tab(s,page,&receipt);
        log("tab=%u status=%d before=%u/%llu after=%u/%llu flags=%u elapsed_ms=%u",page,status,
            receipt.before_page,receipt.before_frame,receipt.after_page,receipt.after_frame,
            receipt.flags,receipt.elapsed_ms);
        need(status);
        const uint32_t expected=already ? (ASP_ALREADY|ASP_VERIFIED) : (ASP_SENT|ASP_RELEASED|ASP_VERIFIED);
        test(receipt.after_frame>receipt.before_frame && receipt.after_page==page && receipt.flags==expected,
             "tab receipt");
        Sleep(400);
        need(asp_capture(s,nullptr,0,1500,&frame));
        test(frame.page==page && frame.id>receipt.after_frame,"settled page");
    };
    go(ASP_PAGE_GRAPHICS,true);
    go(ASP_PAGE_AUDIO);
    go(ASP_PAGE_CONTROLS);
    go(ASP_PAGE_GRAPHICS);
    covered(c);
    if (neutral_pad) {
        // Connection test only. No buttons, sticks or app activation notifications.
        const auto connection=asp_pad_connect(s,neutral_pad);
        const bool connected=c.info().pad_connected!=0;
        const auto detached=asp_pad_disconnect(s);
        log("neutral_controller=%d connected=%d disconnect=%d",connection,connected,detached);
        need(connection);
        need(detached);
        test(connected && !c.info().pad_connected,"controller lifecycle");
        need(asp_capture_view(s,1500,&frame,&view));
        test(frame.page==ASP_PAGE_GRAPHICS,"unchanged settings");
        covered(c);
    }
    test(!monitor.changed && !monitor.capture,"foreground, clip, mouse capture or placement changed");
}
}
int wmain(int argc,wchar_t** argv) {
    if ((argc!=4 && argc!=6) || std::wstring_view(argv[1])!=L"--verify-graphics") return 2;
    if (argc==6 && std::wstring_view(argv[4])!=L"--neutral-controller") return 2;
    wchar_t* end=nullptr;
    DWORD pid=std::wcstoul(argv[2],&end,10);
    if (!pid || *end || _wfopen_s(&log_file,argv[3],L"wx")) return 2;
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    Sleep(1300);
    Context test_case;
    bool passed=false;
    try {
        test_case.begin(pid);
        exercise(test_case,argc==6 ? argv[5] : nullptr);
        passed=true;
    } catch (const char* why) {log("stopped=%s",why);}
      catch (AspStatus rc) {log("status=%d detail=%s",rc,asp_error(rc));}
      catch (...) {log("unexpected host failure");}
    passed=test_case.close() && passed;
    log("passed=%d",passed);
    std::fclose(log_file);
    return passed ? 0 : 1;
}
