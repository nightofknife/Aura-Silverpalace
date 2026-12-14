#include "internal.hpp"
#include <cwchar>
#include <string_view>

namespace asp {
namespace {
constexpr std::wstring_view game_suffix =
    LR"(\SilverPalace\Binaries\Win64\SilverPalaceClient-Win64-Shipping.exe)";
bool game_window(HWND hwnd, DWORD pid) {
    if (!IsWindowVisible(hwnd) || GetWindow(hwnd, GW_OWNER)) return false;
    wchar_t cls[64]{};
    if (!GetClassNameW(hwnd, cls, 64) || wcscmp(cls, L"UnrealWindow")) return false;
    Handle proc(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    if (!proc.value) return false;
    wchar_t path[32768];
    DWORD n = static_cast<DWORD>(std::size(path));
    return QueryFullProcessImageNameW(proc.value, 0, path, &n) && n >= game_suffix.size() &&
        !_wcsicmp(path + n - game_suffix.size(), game_suffix.data());
}
struct Search { DWORD pid; HWND match; bool ambiguous; };
BOOL CALLBACK search(HWND hwnd, LPARAM context) {
    auto& pick = *reinterpret_cast<Search*>(context);
    DWORD pid = 0;
    if (GetWindowThreadProcessId(hwnd,&pid) && (!pick.pid || pick.pid == pid) && game_window(hwnd,pid)) {
        if (pick.match) { pick.ambiguous = true; return FALSE; }
        pick.match = hwnd;
    }
    return TRUE;
}
DWORD integrity(HANDLE proc) {
    Handle token;
    if (!OpenProcessToken(proc, TOKEN_QUERY, &token.value)) return 0;
    DWORD size = 0;
    alignas(TOKEN_MANDATORY_LABEL) BYTE data[sizeof(TOKEN_MANDATORY_LABEL)+SECURITY_MAX_SID_SIZE]{};
    if (!GetTokenInformation(token.value, TokenIntegrityLevel, data, sizeof(data), &size)) return 0;
    PSID sid = reinterpret_cast<TOKEN_MANDATORY_LABEL*>(data)->Label.Sid;
    if (!IsValidSid(sid) || !*GetSidSubAuthorityCount(sid)) return 0;
    return *GetSidSubAuthority(sid,*GetSidSubAuthorityCount(sid)-1);
}
HWND external_foreground(const Binding& target,Access access,HWND initial=nullptr) {
    const auto limit=Clock::now()+50ms;
    for (;;) {
        HWND active=GetForegroundWindow();
        DWORD pid=0;
        if (active && GetWindowThreadProcessId(active,&pid)) {
            require(pid!=target.pid && (access!=Access::controller || !initial || active==initial),
                    ASP_FOREGROUND);
            return active;
        }
        // During a desktop switch Windows can momentarily have no foreground.
        // Do not post anything until a non-game recipient of focus is known.
        require(access==Access::window && Clock::now()<limit,ASP_FOREGROUND);
        Sleep(3);
    }
}
}

Binding bind_game(uint32_t requested) {
    Search pick{requested,nullptr,false};
    EnumWindows(search,reinterpret_cast<LPARAM>(&pick));
    require(!pick.ambiguous,ASP_AMBIGUOUS);
    require(pick.match!=nullptr,ASP_NO_GAME);
    auto out=bind_receiver(pick.match,requested);
    require(game_window(pick.match,out.pid),ASP_TARGET_LOST);
    return out;
}

Binding bind_receiver(HWND window,uint32_t requested) {
    DWORD pid=0;
    DWORD tid=GetWindowThreadProcessId(window,&pid);
    require(tid && (!requested || requested==pid),ASP_TARGET_LOST);
    Binding out{window,pid,tid,Handle(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,pid))};
    require(out.process.value && out.alive(),ASP_TARGET_LOST);
    DWORD other=integrity(out.process.value),local=integrity(GetCurrentProcess());
    out.elevated = other >= SECURITY_MANDATORY_HIGH_RID;
    out.allowed = other && local && local >= other;
    return out;
}

bool Binding::alive() const noexcept {
    DWORD actual=0, code=0;
    return GetWindowThreadProcessId(window,&actual)==tid && pid==actual &&
        GetExitCodeProcess(process.value,&code) && code==STILL_ACTIVE;
}

bool Binding::foreground() const noexcept {
    DWORD p = 0;
    HWND top = GetForegroundWindow();
    return top && GetWindowThreadProcessId(top,&p) && pid==p;
}

RECT Binding::viewport() const {
    require(alive(),ASP_TARGET_LOST);
    require(IsWindowVisible(window) && !IsIconic(window),ASP_MINIMIZED);
    RECT r{};
    POINT origin{};
    require(GetClientRect(window,&r) && ClientToScreen(window,&origin) &&
            r.right>0 && r.bottom>0,ASP_WINDOW_CHANGED);
    OffsetRect(&r,origin.x,origin.y);
    return r;
}

void Binding::post(UINT msg, WPARAM wp, LPARAM lp) const {
    require(alive(),ASP_TARGET_LOST);
    if (!PostMessageW(window,msg,wp,lp))
        throw Failure{GetLastError()==ERROR_ACCESS_DENIED ? ASP_ACCESS_DENIED : ASP_INPUT_FAILED};
}

Operation::Operation(const Binding& binding, std::atomic_uint64_t& counter, Access mode)
    : target(binding), cancellations(counter), ticket(counter.load()), access(mode) {
    std::wstring name=L"Local\\Aura.SilverCity."+std::to_wstring(target.pid)+L"."+
        std::to_wstring(reinterpret_cast<uintptr_t>(target.window));
    mutex.value=CreateMutexW(nullptr,FALSE,name.c_str());
    require(mutex.value!=nullptr,ASP_BUSY);
    const auto rc=WaitForSingleObject(mutex.value,0);
    require(rc==WAIT_OBJECT_0 || rc==WAIT_ABANDONED,ASP_BUSY);
    locked=true;
    try {
        client=target.viewport();
        if (access!=Access::observe) {
            require(target.allowed,ASP_ACCESS_DENIED);
            foreground=external_foreground(target,access);
            if (access==Access::controller) require(GetClipCursor(&clip),ASP_WINDOW_CHANGED);
            require(!capture_owner(),ASP_WINDOW_CHANGED);
        }
        check();
    } catch (...) {
        ReleaseMutex(mutex.value);
        throw;
    }
}

Operation::~Operation() { if (locked) ReleaseMutex(mutex.value); }

HWND Operation::capture_owner() const {
    GUITHREADINFO info{};
    info.cbSize=sizeof(info);
    require(GetGUIThreadInfo(target.tid,&info),ASP_WINDOW_CHANGED);
    return info.hwndCapture;
}

void Operation::check() const {
    require(ticket==cancellations.load(),ASP_CANCELLED);
    const RECT current=target.viewport();
    require(EqualRect(&client,&current),ASP_WINDOW_CHANGED);
    if (foreground) {
        external_foreground(target,access,foreground);
        require(ticket==cancellations.load(),ASP_CANCELLED);
        // Global cursor clipping may be owned by an unrelated app. Only the
        // controller backend posts activation notifications to the game.
        if (access==Access::controller) {
            RECT now{};
            require(GetClipCursor(&now) && EqualRect(&clip,&now),ASP_WINDOW_CHANGED);
        }
    }
}

void Operation::wait(std::chrono::milliseconds duration) const {
    const auto deadline=Clock::now()+duration;
    for (;;) {
        check();
        require(!foreground || !capture_owner(),ASP_WINDOW_CHANGED);
        const auto left=std::chrono::ceil<std::chrono::milliseconds>(deadline-Clock::now());
        if (left<=0ms) break;
        Sleep(static_cast<DWORD>(std::min(10ms,left).count()));
    }
}

bool allowed_key(uint32_t k) {
    return (k>='0' && k<='9') || (k>='A' && k<='Z') || (k>=VK_LEFT && k<=VK_DOWN)
        || k==VK_ESCAPE || k==VK_SPACE || k==VK_RETURN || k==VK_TAB || k==VK_BACK;
}

std::array<uint32_t,2> movement(int32_t x,int32_t y) {
    require(x>=-1 && x<=1 && y>=-1 && y<=1 && (x||y),ASP_INVALID_ARGUMENT);
    return {static_cast<uint32_t>(y>0?'W':y<0?'S':0),static_cast<uint32_t>(x>0?'D':x<0?'A':0)};
}

void sequence(const Operation& op,std::span<const KeyStep> plan,AspReceipt& receipt) {
    require(!plan.empty() && plan.size()<=128,ASP_INVALID_ARGUMENT);
    std::array<LPARAM,256> flags{};
    uint32_t total=0;
    // Validate the whole plan before posting any key, including later steps.
    for (const auto& step:plan) {
        require(step.hold_ms>=1 && step.hold_ms<=2000-total && step.keys[0]!=step.keys[1],
                ASP_INVALID_ARGUMENT);
        total+=step.hold_ms;
        for (auto key:step.keys) {
            if (!key) continue;
            require(key<flags.size() && allowed_key(key),ASP_INVALID_ARGUMENT);
            const auto scan=MapVirtualKeyW(key,MAPVK_VK_TO_VSC);
            require(scan!=0,ASP_INVALID_ARGUMENT);
            flags[key]=1u | ((scan&0xffu)<<16) | (key>=VK_LEFT && key<=VK_DOWN ? 1u<<24 : 0u);
        }
    }
    std::array<uint32_t,2> held{};
    size_t count=0;
    auto release_except=[&](std::array<uint32_t,2> keep) {
        bool ok=true;
        for (size_t n=count;n>0;--n) {
            auto key=held[n-1];
            if (key==keep[0] || key==keep[1]) continue;
            if (protect([&] {op.target.post(WM_KEYUP,key,flags[key]-(LPARAM{1}<<30));})!=ASP_OK)
                ok=false;
            held[n-1]=held[--count];
        }
        return ok;
    };
    bool released=true;
    const auto sent=protect([&] {
        for (const auto& step:plan) {
            op.wait(0ms);
            released=release_except(step.keys);
            require(released,ASP_RESULT_UNKNOWN);
            for (auto key:step.keys) {
                if (!key || (count && held[0]==key) || (count>1 && held[1]==key)) continue;
                op.wait(0ms);
                op.target.post(WM_KEYDOWN,key,flags[key]);
                held[count++]=key;
                receipt.flags|=ASP_SENT;
            }
            op.wait(std::chrono::milliseconds(step.hold_ms));
        }
    });
    // Still release our own keys if the foreground changes or the call is cancelled.
    require(release_except({}) && released,ASP_RESULT_UNKNOWN);
    if (receipt.flags&ASP_SENT) receipt.flags|=ASP_RELEASED;
    require(sent==ASP_OK,sent);
}
void chord(const Operation& op,std::span<const uint32_t> keys,uint32_t ms,AspReceipt& receipt) {
    require(!keys.empty() && keys.size()<=2,ASP_INVALID_ARGUMENT);
    KeyStep single{{keys[0],keys.size()==2 ? keys[1] : 0},ms};
    sequence(op,{&single,1},receipt);
}

bool safe_button(AspRect box,RECT client,int32_t x,int32_t y) {
    const int64_t w=client.right-client.left, h=client.bottom-client.top;
    const int64_t right=int64_t{box.x}+box.width, bottom=int64_t{box.y}+box.height;
    return box.width>0 && box.height>0 && box.x>=0 && box.y>=0 && right<=w && bottom<=h &&
        2LL*box.width*box.height<w*h && x>=box.x && x<right && y>=box.y && y<bottom;
}
}
