// Optional interactive host for one normal launcher startup. This executable
// never starts, stops or restarts a game, and never controls a launcher.
#include "aura_silver.h"
#include "prepare.hpp"
#include <tlhelp32.h>
#include <cstdio>
#include <chrono>
#include <atomic>
#include <exception>
using namespace startup;
using namespace std::chrono_literals;

namespace {
constexpr auto game=L"SilverPalaceClient-Win64-Shipping.exe";
std::atomic_bool cancelled=false;
HANDLE finished=nullptr;
BOOL WINAPI stop(DWORD code) {
    cancelled=true;
    if (code==CTRL_CLOSE_EVENT || code==CTRL_SHUTDOWN_EVENT || code==CTRL_LOGOFF_EVENT)
        WaitForSingleObject(finished,3000);
    return TRUE;
}
bool running() {
    auto processes=CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS,0);
    ensure(processes!=INVALID_HANDLE_VALUE,"Cannot verify client status");
    PROCESSENTRY32W entry{};
    entry.dwSize=sizeof(entry);
    bool found=false;
    if (Process32FirstW(processes,&entry)) {
        do {
            if (!_wcsicmp(entry.szExeFile,game)) {found=true; break;}
        } while (Process32NextW(processes,&entry));
    }
    const DWORD last=GetLastError();
    CloseHandle(processes);
    ensure(found || last==ERROR_NO_MORE_FILES,"Cannot verify client status");
    return found;
}
bool expected_window(const fs::path& exe) {
    AspSession* session=nullptr;
    if (asp_open(ASP_ABI,0,&session)!=ASP_OK) return false;
    AspInfo info{};
    bool ok=asp_info(session,&info)==ASP_OK;
    asp_close(session);
    if (!ok) return false;
    HANDLE process=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,info.pid);
    if (!process) return false;
    wchar_t image[32768];
    DWORD length=static_cast<DWORD>(std::size(image));
    bool read=QueryFullProcessImageNameW(process,0,image,&length)!=FALSE;
    CloseHandle(process);
    return read && fs::equivalent(exe,image);
}
void wait_for_window(const fs::path& exe) {
    std::puts("Start Silver Palace using the normal launcher. Keep this window open. Ctrl+C cancels.");
    std::fflush(stdout);
    const auto until=std::chrono::steady_clock::now()+180s;
    int stable=0;
    while (!cancelled && std::chrono::steady_clock::now()<until) {
        if (expected_window(exe)) {
            if (++stable>=13) return;
        } else stable=0;
        Sleep(500);
    }
    throw std::runtime_error(cancelled ? "Cancelled" : "Game window did not arrive in time");
}
void run(const fs::path& root,bool apply) {
    const auto base=fs::canonical(root/L"SilverPalace");
    auto exe=base/L"Binaries"/L"Win64"/game;
    ensure(fs::is_regular_file(exe),"Expected the game installation, not the launcher folder");
    Config config(base/L"Saved"/L"Config"/L"WindowsClient"/L"Engine.ini");
    const bool active=running();
    if (!apply) {
        const auto bytes=File(config.ini,false).read();
        std::printf("running=%d configured=%d backup_exists=%d no_writes=1\n",active,
                    bytes==enable(bytes),fs::exists(config.backup));
        return;
    }
    ensure(!active,"Exit the game first. No settings changed");
    ensure(!cancelled,"Cancelled before startup");
    if (!config.prepare()) {
        std::puts("Already enabled. No changes made.");
        return;
    }
    std::exception_ptr reason;
    try {wait_for_window(exe);}
    catch (...) {reason=std::current_exception();}
    config.restore();
    std::puts("Original Engine.ini restored and verified.");
    if (reason) std::rethrow_exception(reason);
}
}
int wmain(int argc,wchar_t** argv) {
    if (argc!=3 || (std::wstring_view(argv[1])!=L"--check" && std::wstring_view(argv[1])!=L"--temporary")) {
        std::puts("asp_prepare --check|--temporary \"D:\\game\\SilverPalaceLauncherCN\\Silver Palace\"");
        return 2;
    }
    finished=CreateEventW(nullptr,TRUE,FALSE,nullptr);
    if (!finished || !SetConsoleCtrlHandler(stop,TRUE)) return 2;
    int code=0;
    try {run(argv[2],std::wstring_view(argv[1])==L"--temporary");}
    catch (const std::exception& e) {std::fprintf(stderr,"%s\n",e.what()); code=1;}
    SetEvent(finished);
    SetConsoleCtrlHandler(stop,FALSE);
    CloseHandle(finished);
    return code;
}
