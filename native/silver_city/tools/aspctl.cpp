// Native sample. Only the public SDK headers and import library are required.
#include "aura_silver.h"
#include "aura_pointer_host.h"
#include <windows.h>
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cwchar>
#include <memory>
#include <string_view>
#include <vector>

namespace {
using std::wstring_view;
using Clock=std::chrono::steady_clock;
struct Usage {};
void usage() {
    std::puts(
        "aspctl [--pid PID] [--pad ABSOLUTE-ViGEmClient.dll] [--world-confirmed] COMMAND\n"
        "  info | capture [new.bmp] | benchmark [1..500] | view-benchmark [1..500]\n"
        "  pointer | hit X Y (read only) | click X Y | drag X1 Y1 X2 Y2 DURATION_MS\n"
        "  --require-receiver refuses unverified window messages. --window-messages forces them.\n"
        "  --pid PID --receiver-hwnd HWND binds only a registered host (decimal handles).\n"
        "  Host mode accepts only info, pointer, hit, click and drag. No window fallback.\n"
        "  settings | tab graphics|audio|controls | probe X Y | invoke X Y WIDTH HEIGHT\n"
        "  key VK HOLD_MS | move RIGHT FORWARD HOLD_MS | path X Y MS [X Y MS ...]\n"
        "  button a|b|lb|rb|up|down|left|right|lt|rt | analog X Y HOLD_MS | look X Y HOLD_MS\n"
        "Use decimal VK or one uppercase letter. Movement and look require --world-confirmed.\n"
        "Button, analog and look require --pad and create a system-wide controller.");
}
int number(const wchar_t* text,int low,int high) {
    wchar_t* end=nullptr;
    const auto value=std::wcstoll(text,&end,10);
    if (!*text || *end || value<low || value>high) throw Usage{};
    return static_cast<int>(value);
}
uint64_t window_handle(wstring_view text) {
    if (text.empty() || text.find_first_not_of(L"0123456789")!=wstring_view::npos) throw Usage{};
    uint64_t value=0;
    for (wchar_t digit : text) {
        const auto n=static_cast<unsigned>(digit-L'0');
        if (value>(UINT64_MAX-n)/10) throw Usage{};
        value=value*10+n;
    }
    if (!value) throw Usage{};
    return value;
}
const char* label(uint32_t page) {
    switch (page) {
    case ASP_PAGE_GRAPHICS: return "graphics";
    case ASP_PAGE_AUDIO: return "audio";
    case ASP_PAGE_CONTROLS: return "controls";
    case ASP_PAGE_OTHER_SETTINGS: return "other-settings";
    case ASP_PAGE_LOGIN: return "login";
    case ASP_PAGE_QUALITY_MENU: return "quality-menu";
    case ASP_PAGE_PROMPT: return "prompt";
    default: return "unknown";
    }
}
void check(AspStatus result) { if (result!=ASP_OK) throw result; }
void report(AspStatus result,const AspReceipt& r) {
    std::printf("before=%s/%llu after=%s/%llu elapsed_ms=%u sent=%d released=%d verified=%d "
                "already=%d system_pad=%d capture_released=%d pointer_handled=%d window_messages=%d\n",
                label(r.before_page),r.before_frame,label(r.after_page),r.after_frame,r.elapsed_ms,
                !!(r.flags&ASP_SENT),!!(r.flags&ASP_RELEASED),!!(r.flags&ASP_VERIFIED),
                !!(r.flags&ASP_ALREADY),!!(r.flags&ASP_SYSTEM_PAD),!!(r.flags&ASP_CAPTURE_RELEASED),
                !!(r.flags&ASP_POINTER_HANDLED),!!(r.flags&ASP_WINDOW_MESSAGES));
    check(result);
}
void bitmap(const wchar_t* name,const AspFrame& f,const uint8_t* pixels) {
    BITMAPFILEHEADER file{};
    BITMAPINFOHEADER header{};
    header.biSize=sizeof(header);
    header.biWidth=static_cast<LONG>(f.width);
    header.biHeight=-static_cast<LONG>(f.height);
    header.biPlanes=1;
    header.biBitCount=32;
    header.biSizeImage=f.stride*f.height;
    file.bfType=0x4d42;
    file.bfOffBits=sizeof(file)+sizeof(header);
    file.bfSize=file.bfOffBits+header.biSizeImage;
    FILE* fp=nullptr;
    if (_wfopen_s(&fp,name,L"wbx") || !fp) throw "cannot create bitmap (use a new filename)";
    const bool ok=fwrite(&file,sizeof(file),1,fp)==1 && fwrite(&header,sizeof(header),1,fp)==1 &&
                  fwrite(pixels,header.biSizeImage,1,fp)==1;
    if (fclose(fp) || !ok) throw "could not finish bitmap";
}

struct Command {
    uint32_t pid=0;
    uint64_t receiver_hwnd=0;
    const wchar_t* pad=nullptr;
    bool gameplay=false;
    uint32_t route=0;
    std::vector<const wchar_t*> args;
    Command(int argc,wchar_t** argv) {
        for (int i=1;i<argc;++i) {
            const wstring_view a=argv[i];
            if (a==L"--pid") {
                if (pid || i+1>=argc) throw Usage{};
                pid=number(argv[++i],1,INT_MAX);
            }
            else if (a==L"--receiver-hwnd") {
                if (receiver_hwnd || i+1>=argc) throw Usage{};
                receiver_hwnd=window_handle(argv[++i]);
            }
            else if (a==L"--pad" && i+1<argc) pad=argv[++i];
            else if (a==L"--world-confirmed") gameplay=true;
            else if (a==L"--window-messages" || a==L"--require-receiver") {
                if (route) throw Usage{};
                route=a==L"--window-messages" ? ASP_POINTER_WINDOW : ASP_POINTER_RECEIVER;
            }
            else args.push_back(argv[i]);
        }
        if (args.empty()) args.push_back(L"info");
        if (receiver_hwnd) {
            const wstring_view cmd=args[0];
            const bool gesture=cmd==L"click" || cmd==L"drag";
            if (!pid || pad || gameplay || route==ASP_POINTER_WINDOW ||
                (!gesture && (route || (cmd!=L"info" && cmd!=L"pointer" && cmd!=L"hit"))))
                throw Usage{};
            if (gesture) route=ASP_POINTER_RECEIVER;
        }
    }
    void open(AspSession** output) const {
        // An explicitly named project build must already own the receiver.
        // Never retry a failed bind by looking for a different (shipping) window.
        if (receiver_hwnd) check(asp_open_pointer(ASP_ABI,pid,receiver_hwnd,output));
        else check(asp_open(ASP_ABI,pid,output));
    }
    void run(AspSession* s) const {
        const auto size=args.size();
        const wstring_view command=args[0];
        AspInfo i{};
        check(asp_info(s,&i));
        AspFrame f{};
        AspReceipt r{};
        if (route) {
            if (command!=L"click" && command!=L"drag") throw Usage{};
            check(asp_pointer_mode(s,route));
        }
        if (command==L"info" && size==1) {
            std::printf("abi=%u pid=%u hwnd=%llu client=%ux%u minimized=%u foreground=%u "
                        "elevated=%u input_privilege_ok=%u pad=%u\n",asp_abi(),i.pid,i.hwnd,i.width,
                        i.height,i.minimized,i.foreground,i.elevated_target,i.input_privilege_ok,i.pad_connected);
        } else if (command==L"pointer" && size==1) {
            AspPointerInfo pointer{};
            check(asp_pointer_info(s,&pointer));
            std::printf("client=%ux%u receiver=%u route=%s foreground=%u input_privilege_ok=%u\n",
                        pointer.width,pointer.height,pointer.receiver_present,
                        pointer.mode==ASP_POINTER_RECEIVER ? "receiver" : "window-unverified",
                        i.foreground,i.input_privilege_ok);
        } else if (command==L"hit" && size==3) {
            uint32_t flags=0;
            check(asp_hit_test(s,number(args[1],0,INT_MAX),number(args[2],0,INT_MAX),&flags));
            std::printf("hit_path=%d button=%d checkbox=%d slider=%d captured=%d dragging=%d "
                        "blocked=%d viewport=%d input_sent=0\n",
                        !!(flags&ASP_HIT_PATH),!!(flags&ASP_HIT_BUTTON),!!(flags&ASP_HIT_CHECKBOX),
                        !!(flags&ASP_HIT_SLIDER),!!(flags&ASP_HIT_CAPTURED),!!(flags&ASP_HIT_DRAGGING),
                        !!(flags&ASP_HIT_BLOCKED),!!(flags&ASP_HIT_VIEWPORT));
        } else if (command==L"click" && size==3) {
            report(asp_click(s,number(args[1],0,INT_MAX),number(args[2],0,INT_MAX),&r),r);
        } else if (command==L"drag" && size==6) {
            report(asp_drag(s,number(args[1],0,INT_MAX),number(args[2],0,INT_MAX),
                        number(args[3],0,INT_MAX),number(args[4],0,INT_MAX),number(args[5],16,10000),&r),r);
        } else if (command==L"capture" && size<=2) {
            std::vector<uint8_t> bytes(size==2 ? size_t{i.width}*i.height*4 : 0);
            check(asp_capture(s,bytes.empty()?nullptr:bytes.data(),bytes.size(),3000,&f));
            std::printf("id=%llu qpc_us=%llu client=%ux%u page=%s\n",
                        f.id,f.time_us,f.width,f.height,label(f.page));
            if (size==2) bitmap(args[1],f,bytes.data());
        } else if ((command==L"benchmark" || command==L"view-benchmark") && size<=2) {
            const int count=size==2 ? number(args[1],1,500) : 30;
            const bool view=command==L"view-benchmark";
            std::vector<uint8_t> bytes(view ? 0 : size_t{i.width}*i.height*4);
            std::vector<double> latency;
            for (int n=0;n<=count;++n) {
                const auto start=Clock::now();
                const auto last=f.time_us;
                const uint8_t* pixels=nullptr;
                if (view) check(asp_capture_view(s,3000,&f,&pixels));
                else check(asp_capture(s,bytes.data(),bytes.size(),3000,&f));
                if (view && !pixels) throw "missing view";
                if (f.time_us<=last) throw "stale frame";
                const double ms=std::chrono::duration<double,std::milli>(Clock::now()-start).count();
                if (!n) std::printf("first_ms=%.2f\n",ms);
                else latency.push_back(ms);
            }
            std::sort(latency.begin(),latency.end());
            std::printf("frames=%d p50_ms=%.2f p95_ms=%.2f last_page=%s\n",count,
                        latency[(count-1)/2],latency[(count*95-1)/100],label(f.page));
        } else if (command==L"settings" && size==1) {
            report(asp_open_settings(s,&r),r);
        } else if (command==L"tab" && size==2) {
            wstring_view tab=args[1];
            auto page=tab==L"graphics" ? ASP_PAGE_GRAPHICS : tab==L"audio" ? ASP_PAGE_AUDIO :
                      tab==L"controls" ? ASP_PAGE_CONTROLS : ASP_PAGE_UNKNOWN;
            if (!page) throw Usage{};
            report(asp_select_tab(s,page,&r),r);
        } else if (command==L"probe" && size==3) {
            AspRect box{};
            check(asp_probe_button(s,number(args[1],0,65535),number(args[2],0,65535),&box));
            std::printf("x=%d y=%d width=%d height=%d\n",box.x,box.y,box.width,box.height);
        } else if (command==L"invoke" && size==5) {
            AspRect box{number(args[1],0,65535),number(args[2],0,65535),
                        number(args[3],1,65535),number(args[4],1,65535)};
            report(asp_invoke_button(s,&box,&r),r);
        } else if (command==L"key" && size==3) {
            const wchar_t c=*args[1];
            uint32_t key=(c>=L'A' && c<=L'Z' && !args[1][1]) ? c : number(args[1],1,255);
            report(asp_key(s,key,number(args[2],1,2000),&r),r);
        } else if (command==L"move" && size==4 && gameplay) {
            report(asp_move(s,number(args[1],-1,1),number(args[2],-1,1),number(args[3],1,2000),&r),r);
        } else if (command==L"path" && size>=4 && size<=385 && size%3==1 && gameplay) {
            std::vector<AspMoveStep> steps;
            for (size_t n=1;n<size;n+=3) steps.push_back({number(args[n],-1,1),number(args[n+1],-1,1),
                                              static_cast<uint32_t>(number(args[n+2],1,2000))});
            report(asp_move_path(s,steps.data(),static_cast<uint32_t>(steps.size()),&r),r);
        } else if ((command==L"analog" || command==L"look") && size==4 && gameplay && pad) {
            auto x=number(args[1],-32767,32767),y=number(args[2],-32767,32767);
            auto ms=number(args[3],1,2000);
            if (!x && !y) throw Usage{};
            check(asp_pad_connect(s,pad));
            auto fn=command==L"look" ? asp_look : asp_move_analog;
            report(fn(s,x,y,ms,&r),r);
        } else if (command==L"button" && size==2 && pad) {
            constexpr wstring_view buttons[]{L"a",L"b",L"lb",L"rb",L"up",L"down",L"left",L"right",L"lt",L"rt"};
            const auto it=std::find(std::begin(buttons),std::end(buttons),wstring_view(args[1]));
            if (it==std::end(buttons)) throw Usage{};
            check(asp_pad_connect(s,pad));
            report(asp_pad_button(s,static_cast<uint32_t>(it-buttons)+1,&r),r);
        } else throw Usage{};
    }
};
}

int wmain(int argc,wchar_t** argv) {
    AspSession* s=nullptr;
    int rc=0;
    try {
        const Command command(argc,argv);
        if (wstring_view(command.args[0])==L"--help") {usage(); return 0;}
        command.open(&s);
        command.run(s);
    } catch (AspStatus code) { std::fprintf(stderr,"%d %s\n",code,asp_error(code)); rc=1; }
      catch (Usage) { usage(); rc=2; }
      catch (const char* message) { std::fprintf(stderr,"%s\n",message); rc=1; }
      catch (...) { std::fprintf(stderr,"unexpected host error\n"); rc=1; }
    if (s) {
        const auto close=asp_close(s);
        if (close!=ASP_OK) {std::fprintf(stderr,"close: %s\n",asp_error(close)); rc=1;}
    }
    return rc;
}
