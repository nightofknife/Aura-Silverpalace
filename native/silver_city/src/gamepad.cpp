#include "pad_report.hpp"
#include <bit>
#include <string_view>

namespace asp {
namespace {
constexpr DWORD success=0x20000000;
constexpr DWORD absent=XUSER_MAX_COUNT;
struct Sample {
    DWORD index=absent;
    XINPUT_GAMEPAD report{};
};
Sample single_slot() {
    Sample result;
    for (DWORD i=0;i<XUSER_MAX_COUNT;i++) {
        XINPUT_STATE state{};
        DWORD rc=XInputGetState(i,&state);
        if (rc==ERROR_DEVICE_NOT_CONNECTED) continue;
        require(rc==ERROR_SUCCESS && result.index==absent,ASP_PAD_CONFLICT);
        result={i,state.Gamepad};
    }
    return result;
}

void settle(const Operation& op,AspReceipt& r,HWND front,const RECT& clip) {
    const auto deadline=Clock::now()+400ms;
    while (Clock::now()<deadline) {
        op.check();
        if (op.target.foreground()) return;
        RECT current{};
        if (front==GetForegroundWindow())
            require(GetClipCursor(&current) && EqualRect(&current,&clip),ASP_WINDOW_CHANGED);
        if (auto held=op.capture_owner()) {
            // There was no capture at entry. Only cancel new capture of this game.
            require(held==op.target.window,ASP_WINDOW_CHANGED);
            op.target.post(WM_CANCELMODE,0,0);
            const auto stop=Clock::now()+150ms;
            for (;;) {
                op.check();
                const auto owner=op.capture_owner();
                if (!owner) break;
                require(owner==held && Clock::now()<stop,ASP_WINDOW_CHANGED);
                Sleep(5);
            }
            r.flags|=ASP_CAPTURE_RELEASED;
            op.wait(std::max(150ms,std::chrono::ceil<std::chrono::milliseconds>(deadline-Clock::now())));
            return;
        }
        Sleep(5);
    }
    op.wait(0ms);
}

class Xbox final : public Gamepad {
    HMODULE library=nullptr;
    void *client=nullptr,*target=nullptr;
    bool connected=false,attached=false;
    DWORD index=absent;
    XINPUT_GAMEPAD center{};
    // ViGEmClient's public x64 ABI takes the 12-byte XUSB report by value.
    void (*free_client)(void*)=nullptr;
    void (*free_target)(void*)=nullptr;
    void (*exit_bus)(void*)=nullptr;
    DWORD (*remove)(void*,void*)=nullptr;
    DWORD (*update)(void*,void*,XINPUT_GAMEPAD)=nullptr;
    template<class T> T get(const char* name) {
        auto address=GetProcAddress(library,name);
        require(address!=nullptr,ASP_PAD_UNAVAILABLE);
        return std::bit_cast<T>(address);
    }
    void verify(XINPUT_GAMEPAD requested) const {
        const auto current=single_slot();
        require(current.index==index && matches_report(current.report,requested,center),ASP_PAD_CONFLICT);
    }
    void send(const Operation& op,XINPUT_GAMEPAD state,uint32_t ms,AspReceipt& r) {
        require(attached && index!=absent,ASP_PAD_DISABLED);
        verify({});
        op.wait(0ms);
        r.flags|=ASP_SYSTEM_PAD;
        HWND front=GetForegroundWindow();
        DWORD owner=0;
        const DWORD thread=GetWindowThreadProcessId(front,&owner);
        const bool notify=thread && owner!=op.target.pid;
        RECT clip{};
        if (notify) {
            require(GetClipCursor(&clip),ASP_WINDOW_CHANGED);
            op.target.post(WM_ACTIVATEAPP,TRUE,thread);
        }
        const auto result=protect([&] {
            if (notify) settle(op,r,front,clip);
            verify({});
            op.wait(0ms);
            r.flags|=ASP_SENT;
            require(update(client,target,state)==success,ASP_RESULT_UNKNOWN);
            const auto first=std::min(55u,ms);
            op.wait(std::chrono::milliseconds(first));
            verify(state);
            op.wait(std::chrono::milliseconds(ms-first));
        });
        // Neither cancellation nor a lost game window may skip neutralization.
        const auto released=protect([&] {
            if (r.flags&ASP_SENT) {
                require(update(client,target,{})==success,ASP_RESULT_UNKNOWN);
                verify({});
                r.flags|=ASP_RELEASED;
                if (result==ASP_OK) op.wait(450ms);
            }
        });
        const auto ended=protect([&] {
            if (!notify) return;
            DWORD pid=0;
            DWORD active=GetWindowThreadProcessId(GetForegroundWindow(),&pid);
            if (pid!=op.target.pid) op.target.post(WM_ACTIVATEAPP,FALSE,active);
        });
        if ((r.flags&ASP_SENT) && !(r.flags&ASP_RELEASED)) {
            disconnect();
            throw Failure{ASP_RESULT_UNKNOWN};
        }
        require(ended==ASP_OK,ASP_RESULT_UNKNOWN);
        require(result==ASP_OK,result);
        require(released==ASP_OK,released);
    }
public:
    void connect(const Operation& op,const wchar_t* path) {
        require(path && *path,ASP_INVALID_ARGUMENT);
        const std::wstring_view file(path);
        require(file.size()>3 && file[1]==L':' && (file[2]==L'\\' || file[2]==L'/') &&
                !_wcsicmp(path+file.find_last_of(L"\\/")+1,L"ViGEmClient.dll"),ASP_INVALID_ARGUMENT);
        const wchar_t drive[]{file[0],L':',L'\\',0};
        require(GetDriveTypeW(drive)==DRIVE_FIXED,ASP_INVALID_ARGUMENT);
        require(single_slot().index==absent,ASP_PAD_CONFLICT);
        library=LoadLibraryExW(path,nullptr,LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR|LOAD_LIBRARY_SEARCH_SYSTEM32);
        require(library!=nullptr,ASP_PAD_UNAVAILABLE);
        free_client=get<decltype(free_client)>("vigem_free");
        free_target=get<decltype(free_target)>("vigem_target_free");
        exit_bus=get<decltype(exit_bus)>("vigem_disconnect");
        remove=get<decltype(remove)>("vigem_target_remove");
        update=get<decltype(update)>("vigem_target_x360_update");
        auto alloc=get<void*(*)()>("vigem_alloc");
        auto attach=get<DWORD(*)(void*)>("vigem_connect");
        auto create=get<void*(*)()>("vigem_target_x360_alloc");
        auto add=get<DWORD(*)(void*,void*)>("vigem_target_add");
        client=alloc();
        require(client && attach(client)==success,ASP_PAD_UNAVAILABLE);
        connected=true;
        target=create();
        require(target && add(client,target)==success,ASP_PAD_UNAVAILABLE);
        attached=true;
        require(update(client,target,{})==success,ASP_PAD_UNAVAILABLE);
        op.wait(2600ms);
        const auto first=single_slot();
        index=first.index;
        require(index!=absent,ASP_PAD_UNAVAILABLE);
        require(neutral_report(first.report),ASP_PAD_CONFLICT);
        center=first.report;
        for (int n=0;n<2;++n) {
            op.wait(40ms);
            verify({});
        }
    }
    void press(const Operation& op,uint32_t key,AspReceipt& r) override {
        send(op,button_report(key),(key==ASP_PAD_LB || key==ASP_PAD_RB) ? 190 : 110,r);
    }
    void stick(const Operation& op,bool right,int32_t x,int32_t y,uint32_t ms,AspReceipt& r) override {
        send(op,stick_report(right,x,y),ms,r);
    }
    AspStatus disconnect() noexcept override {
        bool ok=true;
        if (attached) {
            ok=update(client,target,{})==success;
            ok=(remove(client,target)==success) && ok;
        }
        if (target) free_target(target);
        if (connected) exit_bus(client);
        if (client) free_client(client);
        if (library) FreeLibrary(library);
        if (attached && index!=absent) {
            XINPUT_STATE state{};
            const auto deadline=Clock::now()+2000ms;
            while (XInputGetState(index,&state)!=ERROR_DEVICE_NOT_CONNECTED) {
                if (Clock::now()>=deadline) { ok=false; break; }
                Sleep(30);
            }
        }
        library=nullptr;
        target=client=nullptr;
        attached=connected=false;
        index=absent;
        return ok ? ASP_OK : ASP_RESULT_UNKNOWN;
    }
    ~Xbox() override { disconnect(); }
};
}
std::unique_ptr<Gamepad> make_pad(const Operation& op,const wchar_t* path) {
    auto pad=std::make_unique<Xbox>();
    pad->connect(op,path);
    return pad;
}
}
