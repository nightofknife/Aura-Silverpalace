#pragma once
#include "internal.hpp"
#include <Xinput.h>

namespace asp {
static_assert(sizeof(XINPUT_GAMEPAD)==12);

// Some Windows installations report a calibrated, non-zero center even for
// an all-zero virtual report. Confirm both radial dead zones and all switches.
inline bool neutral_report(const XINPUT_GAMEPAD& state) {
    auto centered=[](int64_t x,int64_t y,int64_t radius) {return x*x+y*y<=radius*radius;};
    return !state.wButtons && !state.bLeftTrigger && !state.bRightTrigger &&
        centered(state.sThumbLX,state.sThumbLY,XINPUT_GAMEPAD_LEFT_THUMB_DEADZONE) &&
        centered(state.sThumbRX,state.sThumbRY,XINPUT_GAMEPAD_RIGHT_THUMB_DEADZONE);
}
inline bool matches_report(const XINPUT_GAMEPAD& actual,const XINPUT_GAMEPAD& request,
                           const XINPUT_GAMEPAD& center) {
    auto axis=[](int seen,int sent,int idle) {
        if (!sent) return seen==idle;
        const auto delta=seen-idle;
        // Check the commanded direction and allow only the observed center
        // offset plus integer rounding. An unchanged axis never counts.
        return delta && ((delta>0)==(sent>0)) && std::abs(seen-sent)<=std::abs(idle)+2;
    };
    return neutral_report(center) && actual.wButtons==request.wButtons &&
        actual.bLeftTrigger==request.bLeftTrigger && actual.bRightTrigger==request.bRightTrigger &&
        axis(actual.sThumbLX,request.sThumbLX,center.sThumbLX) &&
        axis(actual.sThumbLY,request.sThumbLY,center.sThumbLY) &&
        axis(actual.sThumbRX,request.sThumbRX,center.sThumbRX) &&
        axis(actual.sThumbRY,request.sThumbRY,center.sThumbRY);
}
inline XINPUT_GAMEPAD button_report(uint32_t button) {
    XINPUT_GAMEPAD state{};
    switch (button) {
    case ASP_PAD_A: state.wButtons=XINPUT_GAMEPAD_A; break;
    case ASP_PAD_B: state.wButtons=XINPUT_GAMEPAD_B; break;
    case ASP_PAD_LB: state.wButtons=XINPUT_GAMEPAD_LEFT_SHOULDER; break;
    case ASP_PAD_RB: state.wButtons=XINPUT_GAMEPAD_RIGHT_SHOULDER; break;
    case ASP_PAD_UP: state.wButtons=XINPUT_GAMEPAD_DPAD_UP; break;
    case ASP_PAD_DOWN: state.wButtons=XINPUT_GAMEPAD_DPAD_DOWN; break;
    case ASP_PAD_LEFT: state.wButtons=XINPUT_GAMEPAD_DPAD_LEFT; break;
    case ASP_PAD_RIGHT: state.wButtons=XINPUT_GAMEPAD_DPAD_RIGHT; break;
    case ASP_PAD_LT: state.bLeftTrigger=255; break;
    case ASP_PAD_RT: state.bRightTrigger=255; break;
    default: throw Failure{ASP_INVALID_ARGUMENT};
    }
    return state;
}
inline XINPUT_GAMEPAD stick_report(bool right,int32_t x,int32_t y) {
    require(x>=-32767 && x<=32767 && y>=-32767 && y<=32767 && (x||y),ASP_INVALID_ARGUMENT);
    XINPUT_GAMEPAD state{};
    (right ? state.sThumbRX : state.sThumbLX)=static_cast<SHORT>(x);
    (right ? state.sThumbRY : state.sThumbLY)=static_cast<SHORT>(y);
    return state;
}
}
