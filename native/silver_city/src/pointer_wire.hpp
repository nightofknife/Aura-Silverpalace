#pragma once
#include "internal.hpp"
#include "aura_pointer_host.h"

namespace asp::wire {
inline constexpr wchar_t property[]=L"Aura.SilverPalace.Pointer.V1";
inline constexpr wchar_t class_prefix[]=L"Aura.SilverPalace.Pointer.Sink.";
inline constexpr ULONG_PTR protocol=0x41535031;
// Private message on the receiver's own HWND_MESSAGE only. Scalar sizes
// and coordinates, no cross-process pointers. Older receivers return zero.
inline constexpr UINT hit_test=WM_APP+0x41d;
inline constexpr uint32_t hit_result=0x41530000u,hit_mask=0xffu;
inline constexpr uint32_t hit_changed=0x41530100u,hit_busy=0x41530200u;
inline constexpr uint32_t hit_error=0x41530300u;
struct Packet {
    GUID id;
    uint32_t kind;
    uint32_t held;
    RECT viewport;
    POINT point;
};
static_assert(sizeof(Packet)==48);

inline bool inside(RECT r,POINT p) {
    return p.x>=0 && p.y>=0 && p.x<r.right-r.left && p.y<r.bottom-r.top;
}
}
