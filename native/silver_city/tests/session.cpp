// Exercise sdk.cpp with a scripted camera and a real private message queue.
// These substitutes are linked only into this executable, never into the DLL.
#include "../src/pad_report.hpp"
#include <cstdio>
#include <cstring>
#include <deque>
#include <thread>
#include <stdexcept>
using namespace asp;

namespace {
int checks=0;
#define VERIFY(cond) do {++checks; if (!(cond)) throw std::runtime_error(#cond);} while(false)
std::deque<uint32_t> pages;
std::vector<XINPUT_GAMEPAD> reports;
int invoked=0;
constexpr uint32_t graphics=ASP_PAGE_GRAPHICS,audio=ASP_PAGE_AUDIO,controls=ASP_PAGE_CONTROLS;
struct SimulatedCamera final : Camera {
    void next(const Operation& op,Clock::time_point,Frame& frame) override {
        op.check();
        if (pages.empty()) throw Failure{ASP_TIMEOUT};
        auto& info=frame.info;
        info.width=1280; info.height=720; info.stride=5120;
        info.page=pages.front();
        pages.pop_front();
        frame.pixels.resize(1280*720*4);
        frame.pixels[(24*1280+32)*4+1]=0xea;
        info.time_us+=16667;
        ++info.id;
    }
};
struct SimulatedPad final : Gamepad {
    void press(const Operation&,uint32_t button,AspReceipt& r) override {
        reports.push_back(button_report(button));
        reports.push_back({});
        r.flags|=ASP_SYSTEM_PAD|ASP_SENT|ASP_RELEASED;
    }
    void stick(const Operation&,bool right,int32_t x,int32_t y,uint32_t,AspReceipt& r) override {
        reports.push_back(stick_report(right,x,y));
        reports.push_back({});
        r.flags|=ASP_SYSTEM_PAD|ASP_SENT|ASP_RELEASED;
    }
    AspStatus disconnect() noexcept override {return ASP_OK;}
};
}
namespace asp {
std::unique_ptr<Camera> make_camera(HWND) {return std::make_unique<SimulatedCamera>();}
std::unique_ptr<Gamepad> make_pad(const Operation&,const wchar_t*) {return std::make_unique<SimulatedPad>();}
AspRect button(const Operation&,int32_t,int32_t,const AspRect*,AspReceipt* r,AspSession*) {
    if (r) {++invoked; r->flags|=ASP_SENT;}
    return {1214,196,48,48};
}
}
namespace {
void verify_session(HWND window) {
    AspSession session(Binding{window,GetCurrentProcessId(),GetCurrentThreadId(),
        Handle(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,GetCurrentProcessId())),false,true});
    auto s=&session;
    AspInfo info{};
    AspFrame frame{};
    AspReceipt r{};
    const uint8_t* view=nullptr;
    auto take=[&](int key) {
        MSG msg{};
        VERIFY(PeekMessageW(&msg,window,WM_KEYFIRST,WM_KEYLAST,PM_REMOVE));
        VERIFY(msg.wParam==static_cast<WPARAM>(std::abs(key)));
        VERIFY(msg.message==static_cast<UINT>(key>0 ? WM_KEYDOWN : WM_KEYUP));
    };
    auto empty=[&] {
        MSG msg{};
        VERIFY(!PeekMessageW(&msg,window,WM_KEYFIRST,WM_KEYLAST,PM_REMOVE));
    };

    VERIFY(asp_info(s,&info)==ASP_OK && info.width==1280 && !info.foreground);
    AspPointerInfo pointer{};
    VERIFY(asp_pointer_info(s,&pointer)==ASP_OK && !pointer.receiver_present);
    VERIFY(pointer.mode==ASP_POINTER_WINDOW);
    uint32_t flags=123;
    VERIFY(asp_hit_test(s,640,360,&flags)==ASP_NO_POINTER_HOST && flags==0);
    VERIFY(asp_hit_test(s,1280,0,&flags)==ASP_INVALID_ARGUMENT && !flags);
    VERIFY(asp_hit_test(s,640,360,nullptr)==ASP_INVALID_ARGUMENT);
    VERIFY(asp_click(s,640,360,&r)==ASP_UNVERIFIED && r.flags==(ASP_SENT|ASP_RELEASED|ASP_WINDOW_MESSAGES));
    VERIFY(asp_drag(s,17,35,1200,698,100,&r)==ASP_UNVERIFIED && !(r.flags&ASP_POINTER_HANDLED));
    VERIFY(asp_pointer_mode(s,ASP_POINTER_RECEIVER)==ASP_OK);
    VERIFY(asp_click(s,640,360,&r)==ASP_NO_POINTER_HOST && r.flags==0);
    VERIFY(asp_drag(s,0,0,1279,719,400,&r)==ASP_NO_POINTER_HOST && r.flags==0);
    MSG mouse{};
    VERIFY(!PeekMessageW(&mouse,window,WM_MOUSEFIRST,WM_MOUSELAST,PM_REMOVE));
    AspStatus cross=ASP_OK;
    std::thread other([&] {cross=asp_info(s,&info);});
    other.join();
    VERIFY(cross==ASP_WRONG_THREAD);
    std::vector<uint8_t> bytes(1280*720*4,0x55);
    VERIFY(asp_capture(s,bytes.data(),bytes.size()-1,200,&frame)==ASP_BUFFER_SMALL);
    VERIFY(bytes[0]==0x55 && frame.width==1280 && frame.stride==5120 && !frame.id);
    pages={graphics,graphics};
    VERIFY(asp_capture_view(s,200,&frame,&view)==ASP_OK && view==session.frame.pixels.data());
    VERIFY(frame.id==1 && frame.page==graphics && view[(24*1280+32)*4+1]==0xea);
    VERIFY(asp_capture(s,bytes.data(),bytes.size(),200,&frame)==ASP_OK && frame.id==2);
    VERIFY(std::memcmp(bytes.data(),session.frame.pixels.data(),bytes.size())==0);
    VERIFY(asp_capture_view(s,0,&frame,&view)==ASP_INVALID_ARGUMENT && !view);

    pages={graphics,graphics};
    VERIFY(asp_select_tab(s,graphics,&r)==ASP_OK && r.flags==(ASP_VERIFIED|ASP_ALREADY));
    VERIFY(r.before_frame<r.after_frame);
    pages={graphics,audio};
    VERIFY(asp_select_tab(s,audio,&r)==ASP_WRONG_PAGE && !r.flags);
    pages={ASP_PAGE_QUALITY_MENU};
    VERIFY(asp_select_tab(s,audio,&r)==ASP_WRONG_PAGE && !r.flags);
    empty();
    pages={graphics,graphics,0,audio,audio,0,controls,controls};
    VERIFY(asp_select_tab(s,controls,&r)==ASP_OK && r.flags==(ASP_VERIFIED|ASP_SENT|ASP_RELEASED));
    VERIFY(r.before_page==graphics && r.after_page==controls && pages.empty());
    take('E'); take(-'E'); take('E'); take(-'E');
    pages={audio,audio,0,graphics,0};
    VERIFY(asp_select_tab(s,graphics,&r)==ASP_UNVERIFIED && !(r.flags&ASP_VERIFIED));
    take('Q'); take(-'Q'); empty();
    pages={ASP_PAGE_PROMPT};
    VERIFY(asp_open_settings(s,&r)==ASP_WRONG_PAGE && invoked==0);
    pages={ASP_PAGE_LOGIN,0,graphics,graphics};
    VERIFY(asp_open_settings(s,&r)==ASP_OK && invoked==1 && (r.flags&ASP_VERIFIED));
    AspRect oversized{0,0,1279,720};
    VERIFY(asp_invoke_button(s,&oversized,&r)==ASP_INVALID_ARGUMENT && invoked==1);
    const AspMoveStep good[]{{0,1,10},{1,1,10},{1,0,10}};
    const AspMoveStep bad[]{{0,1,10},{0,2,10}};
    VERIFY(asp_move_path(s,bad,2,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    VERIFY(asp_move_path(s,good,129,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    VERIFY(asp_move_path(s,nullptr,1,&r)==ASP_INVALID_ARGUMENT && !r.flags);
    for (uint32_t p=1;p<=ASP_PAGE_CONTROLS;++p) {
        pages={p};
        VERIFY(asp_move(s,0,1,10,&r)==ASP_WRONG_PAGE && !r.flags);
    }
    empty();
    pages={0,0};
    VERIFY(asp_move_path(s,good,3,&r)==ASP_OK && r.flags==(ASP_SENT|ASP_RELEASED));
    VERIFY(r.before_frame<r.after_frame && !(r.flags&ASP_VERIFIED));
    take('W'); take('D'); take(-'W'); take(-'D'); empty();
    pages={0};
    std::jthread stop([&] {Sleep(80); asp_cancel(s);});
    VERIFY(asp_move(s,-1,-1,1500,&r)==ASP_CANCELLED && r.flags==(ASP_SENT|ASP_RELEASED));
    stop.join();
    take('S'); take('A'); take(-'A'); take(-'S'); empty();
    VERIFY(asp_key(s,'E',5,&r)==ASP_OK);
    take('E'); take(-'E'); empty();
    ShowWindow(window,SW_SHOWMINNOACTIVE);
    VERIFY(IsIconic(window));
    VERIFY(asp_key(s,'Q',5,&r)==ASP_OK && r.flags==(ASP_SENT|ASP_RELEASED));
    take('Q'); take(-'Q'); empty();
    VERIFY(asp_click(s,640,360,&r)==ASP_MINIMIZED && !r.flags);
    VERIFY(IsIconic(window));
    ShowWindow(window,SW_SHOWNOACTIVATE);
    VERIFY(asp_look(s,100,0,50,&r)==ASP_PAD_DISABLED);
    VERIFY(asp_pad_connect(s,L"fixture")==ASP_OK);
    pages={ASP_PAGE_LOGIN};
    VERIFY(asp_look(s,3000,-8000,50,&r)==ASP_WRONG_PAGE && reports.empty());
    pages={0,0,0,0,graphics,audio};
    VERIFY(asp_move_analog(s,10000,-8000,100,&r)==ASP_OK && !(r.flags&ASP_VERIFIED));
    VERIFY(asp_look(s,-16000,13000,100,&r)==ASP_OK && !(r.flags&ASP_VERIFIED));
    VERIFY(asp_pad_button(s,ASP_PAD_RB,&r)==ASP_OK && r.after_page==audio);
    VERIFY(reports.size()==6 && reports[0].sThumbLX==10000 && reports[0].sThumbLY==-8000);
    VERIFY(reports[2].sThumbRX==-16000 && reports[2].sThumbRY==13000);
    VERIFY(reports[4].wButtons==XINPUT_GAMEPAD_RIGHT_SHOULDER);
    XINPUT_GAMEPAD zero{};
    for (int n:{1,3,5}) VERIFY(std::memcmp(&zero,&reports[n],sizeof(zero))==0);
    VERIFY(asp_pad_disconnect(s)==ASP_OK && !s->pad);
    session.target.allowed=false;
    VERIFY(asp_key(s,'A',10,&r)==ASP_ACCESS_DENIED && !r.flags);
    empty();
}
}
int main() {
    HWND window=CreateWindowExW(WS_EX_TOOLWINDOW|WS_EX_NOACTIVATE,L"STATIC",L"asp-fixture",
                  WS_POPUP,-28000,-28000,1280,720,nullptr,nullptr,nullptr,nullptr);
    if (!window) return 2;
    ShowWindow(window,SW_SHOWNOACTIVATE);
    int result=0;
    try {
        verify_session(window);
        std::printf("%d session checks passed\n",checks);
    } catch (const std::exception& e) {
        std::fprintf(stderr,"failed: %s\n",e.what());
        result=1;
    }
    DestroyWindow(window);
    return result;
}
