// Optional manual driver test on a private window. Does not bind to, activate
// or post to a game, and does not create a non-neutral controller report.
#include "../src/pad_report.hpp"
#include <cstdio>
#include <cstring>
#include <thread>
#include <string_view>
using namespace asp;

namespace {
bool clear() {
    for (DWORD i=0;i<XUSER_MAX_COUNT;++i) {
        XINPUT_STATE s{};
        if (XInputGetState(i,&s)!=ERROR_DEVICE_NOT_CONNECTED) return false;
    }
    return true;
}
struct Observations {
    DWORD slot=XUSER_MAX_COUNT;
    DWORD failures=0, samples=0, nonzero=0, multiple=0, unsafe=0;
    XINPUT_GAMEPAD last{};
    void observe(std::stop_token stop) {
        while (!stop.stop_requested()) {
            for (DWORD i=0;i<XUSER_MAX_COUNT;++i) {
                XINPUT_STATE s{};
                const auto rc=XInputGetState(i,&s);
                if (rc==ERROR_DEVICE_NOT_CONNECTED) continue;
                if (rc!=ERROR_SUCCESS) {++failures; continue;}
                if (slot!=XUSER_MAX_COUNT && slot!=i) {++multiple; continue;}
                slot=i;
                last=s.Gamepad;
                ++samples;
                if (!neutral_report(last)) ++unsafe;
                const XINPUT_GAMEPAD neutral{};
                if (std::memcmp(&last,&neutral,sizeof(last))) ++nonzero;
            }
            Sleep(10);
        }
    }
};
}
int wmain(int argc,wchar_t** argv) {
    if (argc!=3 || std::wstring_view(argv[1])!=L"--neutral-controller") return 2;
    if (!clear()) {std::puts("XInput already occupied. No changes."); return 3;}
    HWND w=CreateWindowExW(WS_EX_TOOLWINDOW|WS_EX_NOACTIVATE,L"STATIC",L"asp-neutral",
                         WS_POPUP,-28000,-28000,100,100,nullptr,nullptr,nullptr,nullptr);
    if (!w) return 2;
    ShowWindow(w,SW_SHOWNOACTIVATE);
    Binding self{w,GetCurrentProcessId(),GetCurrentThreadId(),
                 Handle(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,GetCurrentProcessId())),false,true};
    std::atomic_uint64_t cancel=0;
    Observations observations;
    std::jthread observer([&](std::stop_token stop) {observations.observe(stop);});
    const auto result=protect([&] {
        Operation op(self,cancel,Access::controller);
        auto pad=make_pad(op,argv[2]);
        op.wait(100ms);
        auto rc=pad->disconnect();
        require(rc==ASP_OK,rc);
    });
    observer.request_stop();
    observer.join();
    DestroyWindow(w);
    const auto& o=observations;
    const auto& g=o.last;
    std::printf("status=%d slot=%lu observed=%lu nonzero=%lu unsafe=%lu multiple=%lu errors=%lu\n",result,o.slot,
                o.samples,o.nonzero,o.unsafe,o.multiple,o.failures);
    if (o.samples && !o.multiple)
        std::printf("neutral report buttons=%hu triggers=%u,%u sticks=%hd,%hd,%hd,%hd\n",
            g.wButtons,g.bLeftTrigger,g.bRightTrigger,g.sThumbLX,g.sThumbLY,g.sThumbRX,g.sThumbRY);
    auto deadline=Clock::now()+2000ms;
    while (!clear() && Clock::now()<deadline) Sleep(50);
    const bool detached=clear();
    std::printf("all_slots_free=%d\n",detached);
    return result==ASP_OK && detached && o.samples && !o.multiple && !o.failures && !o.unsafe ? 0 : 1;
}
