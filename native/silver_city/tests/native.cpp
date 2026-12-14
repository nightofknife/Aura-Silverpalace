#include "../src/pad_report.hpp"
#include <wincodec.h>
#include <wrl/client.h>
#include <filesystem>
#include <cstdio>
#include <stdexcept>
#include <string_view>
#include <thread>

using namespace asp;
using Microsoft::WRL::ComPtr;
namespace fs=std::filesystem;

namespace {
int assertions=0;
#define CHECK(expression) do { ++assertions; if (!(expression)) throw std::runtime_error(#expression); } while(false)

uint32_t replay(IWICImagingFactory& wic,const fs::path& path) {
    ComPtr<IWICBitmapDecoder> decoder;
    CHECK(SUCCEEDED(wic.CreateDecoderFromFilename(path.c_str(),nullptr,GENERIC_READ,
                                        WICDecodeMetadataCacheOnDemand,&decoder)));
    ComPtr<IWICBitmapFrameDecode> frame;
    CHECK(SUCCEEDED(decoder->GetFrame(0,&frame)));
    UINT w=0,h=0;
    CHECK(SUCCEEDED(frame->GetSize(&w,&h)));
    CHECK(w==1280 && h==720);
    ComPtr<IWICFormatConverter> bgra;
    CHECK(SUCCEEDED(wic.CreateFormatConverter(&bgra)));
    CHECK(SUCCEEDED(bgra->Initialize(frame.Get(),GUID_WICPixelFormat32bppBGRA,
                        WICBitmapDitherTypeNone,nullptr,0,WICBitmapPaletteTypeCustom)));
    std::vector<uint8_t> bytes(w*h*4);
    CHECK(SUCCEEDED(bgra->CopyPixels(nullptr,w*4,w*h*4,bytes.data())));
    return identify(bytes.data(),w,h,w*4);
}
// Optional private fixtures stay on the test machine. No frames or account data
// are included in the source or release archive.
void samples(const fs::path& folder) {
    struct Case { const char* name; uint32_t page; };
    constexpr Case cases[]{
        {"aura-e2e-end",ASP_PAGE_GRAPHICS},{"typed-restored-key",ASP_PAGE_GRAPHICS},
        {"fg-after",ASP_PAGE_GRAPHICS},{"real-settings",ASP_PAGE_GRAPHICS},
        {"aura-e2e-lastlb",ASP_PAGE_GRAPHICS},{"flow-initial",ASP_PAGE_GRAPHICS},
        {"aura-e2e-lt",ASP_PAGE_AUDIO},{"aura-e2e-rt",ASP_PAGE_AUDIO},
        {"aura-first-keyboard0",ASP_PAGE_AUDIO},{"flow-keyboard-control",ASP_PAGE_AUDIO},
        {"alt-controls",ASP_PAGE_CONTROLS},{"proof-select",ASP_PAGE_QUALITY_MENU},
        {"aura-e2e-select",ASP_PAGE_QUALITY_MENU},{"gear-before",ASP_PAGE_LOGIN},
        {"original-login",ASP_PAGE_LOGIN},{"real-gear",ASP_PAGE_LOGIN},
        {"after-a11y",ASP_PAGE_LOGIN},{"check-prompt",ASP_PAGE_PROMPT},
        {"title-prompt",ASP_PAGE_PROMPT},{"post-prompt",ASP_PAGE_PROMPT}
    };
    ComPtr<IWICImagingFactory> wic;
    CHECK(SUCCEEDED(CoCreateInstance(CLSID_WICImagingFactory,nullptr,CLSCTX_INPROC_SERVER,
                                    IID_PPV_ARGS(&wic))));
    int failed=0;
    for (const auto& c:cases) {
        const auto actual=replay(*wic.Get(),folder/(std::string(c.name)+".png"));
        std::printf("%s expected=%u actual=%u\n",c.name,c.page,actual);
        if (actual!=c.page) ++failed;
    }
    CHECK(failed==0);
}

void primitives() {
    CHECK(asp_abi()==ASP_ABI);
    AspSession* invalid=nullptr;
    CHECK(asp_open(ASP_ABI,GetCurrentProcessId(),&invalid)==ASP_NO_GAME);
    CHECK(!invalid);
    for (auto axis:{-1,0,1}) {
        for (auto y:{-1,0,1}) {
            if (!axis && !y) continue;
            auto keys=movement(axis,y);
            CHECK(keys[0]==static_cast<uint32_t>(y==0 ? 0 : y>0 ? 'W' : 'S'));
            CHECK(keys[1]==static_cast<uint32_t>(axis==0 ? 0 : axis>0 ? 'D' : 'A'));
        }
    }
    CHECK(protect([] {movement(0,0);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([] {movement(-2,0);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([] {movement(0,INT_MAX);})==ASP_INVALID_ARGUMENT);
    CHECK(!allowed_key(VK_LBUTTON) && !allowed_key(VK_LWIN) && !allowed_key(VK_CONTROL));
    CHECK(allowed_key('W') && allowed_key(VK_RIGHT) && allowed_key(VK_ESCAPE));
    const RECT client{-320,63,960,783};
    CHECK(safe_button({1214,196,48,48},client,1238,220));
    CHECK(!safe_button({0,0,1279,720},client,1238,220));
    CHECK(!safe_button({0,0,640,720},client,123,220));
    CHECK(!safe_button({-2,2,20,20},client,2,3));
    CHECK(!safe_button({3,0,INT_MAX,INT_MAX},client,3,5));
    CHECK(!safe_button({30,50,50,60},client,80,63));
    CHECK(!safe_button({30,50,50,60},client,75,110));
    CHECK(!safe_button({30,50,0,60},client,30,60));
    std::vector<uint8_t> pixels(1280*720*4);
    CHECK(identify(nullptr,1280,720,5120)==ASP_PAGE_UNKNOWN);
    CHECK(identify(pixels.data(),1280,720,5119)==ASP_PAGE_UNKNOWN);
    CHECK(identify(pixels.data(),1920,1080,7680)==ASP_PAGE_UNKNOWN);
    for (uint8_t value:std::array<uint8_t,4>{0,90,160,255}) {
        std::fill(pixels.begin(),pixels.end(),value);
        CHECK(identify(pixels.data(),1280,720,5120)==ASP_PAGE_UNKNOWN);
    }
    CHECK(button_report(ASP_PAD_RB).wButtons==XINPUT_GAMEPAD_RIGHT_SHOULDER);
    CHECK(button_report(ASP_PAD_LB).wButtons==XINPUT_GAMEPAD_LEFT_SHOULDER);
    CHECK(button_report(ASP_PAD_LT).bLeftTrigger==255);
    CHECK(button_report(ASP_PAD_RT).bRightTrigger==255);
    CHECK(protect([] {button_report(11);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([] {stick_report(true,-32768,0);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([] {stick_report(true,0,0);})==ASP_INVALID_ARGUMENT);
    auto left=stick_report(false,17383,-13924);
    CHECK(left.sThumbLX==17383 && left.sThumbLY==-13924 && !left.sThumbRX && !left.sThumbRY);
    auto right=stick_report(true,-5690,32767);
    CHECK(right.sThumbRX==-5690 && right.sThumbRY==32767 && !right.sThumbLX && !right.sThumbLY);
    XINPUT_GAMEPAD idle{0,0,0,-3356,-1869,-3255,-848};
    CHECK(neutral_report(idle) && matches_report(idle,{},idle));
    CHECK(!neutral_report(button_report(ASP_PAD_A)) && !neutral_report(button_report(ASP_PAD_LT)));
    CHECK(!neutral_report(stick_report(false,6000,6000)));
    CHECK(!neutral_report(stick_report(true,8000,4000)));
    CHECK(!neutral_report(stick_report(true,-32767,-32767)));
    auto actual=idle;
    actual.wButtons=XINPUT_GAMEPAD_RIGHT_SHOULDER;
    CHECK(matches_report(actual,button_report(ASP_PAD_RB),idle));
    CHECK(!matches_report(actual,button_report(ASP_PAD_LB),idle));
    actual=idle;
    ++actual.sThumbLY;
    CHECK(!matches_report(actual,{},idle));
    CHECK(!matches_report(idle,stick_report(false,3000,0),idle));
    actual=idle;
    actual.sThumbLX=13480;
    CHECK(matches_report(actual,stick_report(false,16000,0),idle));
    CHECK(!matches_report(actual,stick_report(false,-16000,0),idle));
    CHECK(!matches_report(actual,stick_report(false,24000,0),idle));
}

void messages() {
    // Receive actual Windows messages on our own non-activating, offscreen
    // window. The production library never accepts arbitrary HWNDs.
    HWND window=CreateWindowExW(WS_EX_TOOLWINDOW|WS_EX_NOACTIVATE,L"STATIC",L"asp-test",
                              WS_POPUP,-28000,-28000,100,100,nullptr,nullptr,nullptr,nullptr);
    CHECK(window);
    struct Destroy { HWND hwnd; ~Destroy() {DestroyWindow(hwnd);} } guard{window};
    ShowWindow(window,SW_SHOWNOACTIVATE);
    Binding game{window,GetCurrentProcessId(),GetCurrentThreadId(),
                 Handle(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,GetCurrentProcessId())),false,true};
    CHECK(game.alive() && !game.foreground());
    std::atomic_uint64_t cancel=0;
    auto take=[&](UINT msg,WPARAM expected) {
        MSG m{};
        CHECK(PeekMessageW(&m,window,WM_KEYFIRST,WM_KEYLAST,PM_REMOVE));
        CHECK(m.message==msg && m.wParam==expected);
        CHECK((m.lParam&0xc0000000)==(msg==WM_KEYUP ? 0xc0000000 : 0));
        CHECK(LOWORD(m.lParam)==1);
        CHECK(((m.lParam>>16)&255)==MapVirtualKeyW(static_cast<UINT>(expected),MAPVK_VK_TO_VSC));
    };
    for (bool abort:{false,true}) {
        Operation op(game,cancel,Access::window);
        AspReceipt r{};
        std::jthread worker;
        if (abort) worker=std::jthread([&]{Sleep(65); ++cancel;});
        auto result=protect([&] {chord(op,movement(1,1),abort ? 1500 : 10,r);});
        CHECK(result==(abort ? ASP_CANCELLED : ASP_OK));
        CHECK(r.flags==(ASP_SENT|ASP_RELEASED));
        take(WM_KEYDOWN,'W'); take(WM_KEYDOWN,'D'); take(WM_KEYUP,'D'); take(WM_KEYUP,'W');
    }
    {
        Operation strict(game,cancel,Access::controller);
        strict.foreground=window; // emulate another foreground app since entry
        CHECK(protect([&] {strict.check();})==ASP_FOREGROUND);
    }
    Operation op(game,cancel,Access::window);
    op.foreground=window;
    op.clip={1,1,2,2}; // an unrelated application's clip is not a targeted-key condition
    CHECK(protect([&] {op.check();})==ASP_OK);
    AspReceipt r{};
    const KeyStep path[]{{movement(0,1),10},{movement(1,1),10},{movement(1,0),10},
                         {movement(-1,0),10},{movement(-1,0),10}};
    sequence(op,path,r);
    CHECK(r.flags==(ASP_SENT|ASP_RELEASED));
    take(WM_KEYDOWN,'W'); take(WM_KEYDOWN,'D'); take(WM_KEYUP,'W'); take(WM_KEYUP,'D');
    take(WM_KEYDOWN,'A'); take(WM_KEYUP,'A');
    r={};
    const KeyStep too_long[]{{movement(0,1),2000},{movement(1,0),1}};
    const KeyStep bad[]{{movement(1,1),50},{{VK_LWIN,0},10}};
    CHECK(protect([&]{sequence(op,too_long,r);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([&]{sequence(op,bad,r);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([&]{chord(op,movement(1,0),0,r);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([&]{chord(op,movement(1,0),2001,r);})==ASP_INVALID_ARGUMENT);
    CHECK(protect([&]{chord(op,std::array<uint32_t,2>{'W',VK_LBUTTON},100,r);})==ASP_INVALID_ARGUMENT);
    CHECK(!r.flags);
    MSG m{};
    CHECK(!PeekMessageW(&m,window,WM_KEYFIRST,WM_KEYLAST,PM_REMOVE));
    ShowWindow(window,SW_HIDE);
    CHECK(protect([&]{op.check();})==ASP_MINIMIZED);
}
}
int wmain(int argc,wchar_t** argv) {
    try {
        if (argc==3 && std::wstring_view(argv[1])==L"--replay") {
            CHECK(SUCCEEDED(CoInitializeEx(nullptr,COINIT_MULTITHREADED)));
            samples(argv[2]);
            CoUninitialize();
        } else {
            CHECK(argc==1);
            primitives();
            messages();
        }
        std::printf("%d checks passed\n",assertions);
        return 0;
    } catch (const std::exception& e) { std::fprintf(stderr,"failure: %s\n",e.what()); }
      catch (const Failure& e) { std::fprintf(stderr,"native status: %s\n",asp_error(e.status)); }
    return 1;
}
