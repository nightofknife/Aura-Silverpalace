#pragma once
#include <string>

namespace aura {

// The loader must run elevated: the client is started by the launcher with an
// elevated token, and a medium-integrity process cannot open it for reading.
bool IsElevated();
bool EnableDebugPrivilege(std::wstring* error);

}  // namespace aura
