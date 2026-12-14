#pragma once
#include <windows.h>
#include <filesystem>
#include <string>
#include <string_view>
#include <stdexcept>
#include <algorithm>

namespace startup {
namespace fs=std::filesystem;
inline void ensure(bool ok,const char* why) {
    if (!ok) throw std::runtime_error(why);
}
inline std::string enable(const std::string& ini) {
    ensure(ini.find('\0')==ini.npos,"Unsupported binary or UTF-16 Engine.ini");
    const std::string newline=ini.find("\r\n")!=ini.npos ? "\r\n" : "\n";
    const std::string setting="Accessibility.Enable=1"+newline;
    size_t insert=ini.npos;
    bool section=false,enabled=false;
    for (size_t pos=ini.starts_with("\xef\xbb\xbf") ? 3 : 0;pos<ini.size();) {
        auto end=ini.find('\n',pos);
        auto line=ini.substr(pos,end-pos);
        pos=end==ini.npos ? ini.size() : end+1;
        auto trim=[](std::string text) {
            auto start=text.find_first_not_of(" \t\r");
            if (start==text.npos) return std::string();
            return text.substr(start,text.find_last_not_of(" \t\r")-start+1);
        };
        line=trim(line);
        if (line.empty() || line.front()==';' || line.front()=='#') continue;
        for (char& c:line) if (c>='A' && c<='Z') c=static_cast<char>(c-'A'+'a');
        if (line.front()=='[') {
            section=line=="[consolevariables]";
            if (section) {
                ensure(insert==ini.npos,"Duplicate ConsoleVariables sections");
                insert=pos;
            }
            continue;
        }
        const auto equals=line.find('=');
        if (equals!=ini.npos && trim(line.substr(0,equals))=="accessibility.enable") {
            auto value=trim(line.substr(equals+1));
            ensure(section && !enabled && (value=="1" || value=="true"),
                   "Existing Accessibility.Enable requires manual review");
            enabled=true;
        }
    }
    if (enabled) return ini;
    if (insert==ini.npos)
        return ini+(!ini.empty() && ini.back()!='\n' ? newline : "")+"[ConsoleVariables]"+newline+setting;
    return ini.substr(0,insert)+(insert && ini[insert-1]!='\n' ? newline : "")+setting+ini.substr(insert);
}

// Lock the original during each compare-and-write. Never replace an unrelated
// game edit or a pre-existing backup. A crash leaves an explicit recovery file.
class File {
    HANDLE h=INVALID_HANDLE_VALUE;
public:
    File(const fs::path& path,bool write,bool create=false) {
        h=CreateFileW(path.c_str(),GENERIC_READ|(write ? GENERIC_WRITE : 0),FILE_SHARE_READ,nullptr,
                      create ? CREATE_NEW : OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
        ensure(h!=INVALID_HANDLE_VALUE,"Cannot open config or create a fresh backup");
        BY_HANDLE_FILE_INFORMATION meta{};
        if (!GetFileInformationByHandle(h,&meta) || meta.nNumberOfLinks!=1 ||
            meta.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)) {
            CloseHandle(h);
            throw std::runtime_error("Expected a regular config file");
        }
    }
    File(const File&)=delete;
    ~File() {CloseHandle(h);}
    void rewind() {ensure(SetFilePointerEx(h,{},nullptr,FILE_BEGIN),"File seek failed");}
    std::string read() {
        LARGE_INTEGER n{};
        ensure(GetFileSizeEx(h,&n) && n.QuadPart>=0 && n.QuadPart<=4*1024*1024,"Unexpected config size");
        rewind();
        std::string bytes(static_cast<size_t>(n.QuadPart),'\0');
        DWORD got=0;
        ensure(ReadFile(h,bytes.data(),static_cast<DWORD>(bytes.size()),&got,nullptr) && got==bytes.size(),
               "Config read failed");
        return bytes;
    }
    void write(const std::string& bytes) {
        rewind();
        DWORD written=0;
        ensure(WriteFile(h,bytes.data(),static_cast<DWORD>(bytes.size()),&written,nullptr) &&
               written==bytes.size() && SetEndOfFile(h) && FlushFileBuffers(h) && read()==bytes,
               "Config write failed. Check the backup before continuing");
    }
};

struct Config {
    fs::path ini,backup;
    std::string original,updated;
    bool changed=false;
    explicit Config(fs::path path): ini(std::move(path)),backup(ini.wstring()+L".aura-backup") {}
    bool prepare() {
        ensure(!fs::exists(backup),"Existing Engine.ini.aura-backup requires review");
        File current(ini,true);
        original=current.read();
        updated=enable(original);
        if (original==updated) return false;
        File saved(backup,true,true);
        saved.write(original);
        current.write(updated);
        changed=true;
        return true;
    }
    void restore() {
        if (!changed) return;
        File current(ini,true);
        ensure(File(backup,false).read()==original,"Backup changed. Both files preserved");
        const auto now=current.read();
        if (now==updated) current.write(original);
        else ensure(now==original,"Engine.ini changed externally. Original preserved in Engine.ini.aura-backup");
        ensure(DeleteFileW(backup.c_str()),"Original restored. Remove the verified backup manually");
        changed=false;
    }
};
}
