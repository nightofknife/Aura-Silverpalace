#pragma once
#include "aura_pointer_host.h"

// The mapping and the dispatch preconditions are shared with the native tests.
// No lookups or writes to the platform cursor.
namespace AuraPointerPolicy
{
    inline double PixelCenter(int32_t Pixel, uint32_t Extent, double Min, double Max)
    {
        return Min + (static_cast<double>(Pixel) + 0.5) * (Max - Min) / Extent;
    }

    enum class PathChoice { Reject, Hit, CapturedSlider };

    inline PathChoice Choose(uint32_t Kind, bool Held, bool Ours, bool VirtualUser,
                             uint32_t Hit, bool SliderCaptor)
    {
        if (!VirtualUser || (Hit & ASP_HIT_BLOCKED)) return PathChoice::Reject;
        if (!Ours && (Hit & (ASP_HIT_CAPTURED | ASP_HIT_DRAGGING))) return PathChoice::Reject;
        if (Kind == ASP_MOUSE_DOWN) {
            if (!Held || Ours) return PathChoice::Reject;
        } else if (Kind == ASP_MOUSE_MOVE) {
            if (Held != Ours) return PathChoice::Reject;
        } else if (Kind == ASP_MOUSE_UP) {
            if (Held || !Ours) return PathChoice::Reject;
        } else {
            return PathChoice::Reject;
        }
        if (Hit & ASP_HIT_PATH) return PathChoice::Hit;
        // Only continue a captured slider over empty space. Do not manufacture
        // a hit on a button that the pointer has already left.
        if (Ours && SliderCaptor && (Hit & ASP_HIT_CAPTURED) && !(Hit & ASP_HIT_DRAGGING))
            return PathChoice::CapturedSlider;
        return PathChoice::Reject;
    }
}
