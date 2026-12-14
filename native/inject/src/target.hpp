#pragma once
#include <cstdint>
#include <string>
#include <vector>

namespace aura {

struct TargetInfo {
    uint32_t pid = 0;
    std::wstring image;      // full path when readable
    std::wstring name;       // executable file name
    bool elevated = false;   // token is elevated
    bool accessible = false; // PROCESS_VM_READ|QUERY_INFORMATION opened
    std::wstring note;       // why it is not accessible
};

// Enumerates processes whose name contains the needle (case-insensitive).
std::vector<TargetInfo> FindTargets(const std::wstring& needle);
bool DescribeTarget(uint32_t pid, TargetInfo* out);

}  // namespace aura
