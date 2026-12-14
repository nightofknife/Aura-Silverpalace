// Minimal signed-by-nobody DLL: proves whether the client lets a foreign module
// load at all. DllMain drops a marker file so "loaded but silent" is visible.
#include <windows.h>

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(module);
        const wchar_t* path = L"C:\\Windows\\Temp\\probe_empty_marker.txt";
        const HANDLE file = CreateFileW(path, GENERIC_WRITE, FILE_SHARE_READ, nullptr,
                                        CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (file != INVALID_HANDLE_VALUE) {
            const char text[] = "DllMain ran\r\n";
            DWORD written = 0;
            WriteFile(file, text, sizeof(text) - 1, &written, nullptr);
            CloseHandle(file);
        }
    }
    return TRUE;
}
