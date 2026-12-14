// Pure decisions used by the game module. This test does not emulate Slate.
#include "../ue/AuraPointer/Source/AuraPointer/Private/AuraPointerPolicy.h"
#include <cmath>
#include <cstdio>
using namespace AuraPointerPolicy;
int main() {
    unsigned count=0;
#define EXPECT(cond) do {++count; if (!(cond)) {std::fprintf(stderr,"policy check failed at line %d\n",__LINE__);return 1;}} while (false)
    // Physical viewport pixels are mapped once at their centers into the
    // client rectangle. Include negative monitor origins and scaled geometry.
    EXPECT(PixelCenter(0,1280,28,1308)==28.5);
    EXPECT(PixelCenter(1279,1280,28,1308)==1307.5);
    EXPECT(PixelCenter(640,1280,-1920,-640)==-1279.5);
    EXPECT(PixelCenter(10,1280,10,650)==15.25);
    EXPECT(std::abs(PixelCenter(719,720,56,536)-(536.0-1.0/3.0))<1e-8);
    const auto press=ASP_MOUSE_DOWN,move=ASP_MOUSE_MOVE,lift=ASP_MOUSE_UP;
    constexpr uint32_t path=ASP_HIT_PATH, cap=ASP_HIT_CAPTURED, drop=ASP_HIT_DRAGGING;
    EXPECT(Choose(press,true,false,true,path|ASP_HIT_BUTTON,false)==PathChoice::Hit);
    EXPECT(Choose(press,true,false,true,path|ASP_HIT_CHECKBOX,false)==PathChoice::Hit);
    EXPECT(Choose(press,true,false,true,path|ASP_HIT_SLIDER,false)==PathChoice::Hit);
    EXPECT(Choose(move,false,false,true,path,false)==PathChoice::Hit);
    EXPECT(Choose(move,true,true,true,path|cap,false)==PathChoice::Hit);
    EXPECT(Choose(lift,false,true,true,path|cap,false)==PathChoice::Hit);
    EXPECT(Choose(move,true,true,true,cap,true)==PathChoice::CapturedSlider);
    EXPECT(Choose(lift,false,true,true,cap,true)==PathChoice::CapturedSlider);
    EXPECT(Choose(move,true,true,true,cap,false)==PathChoice::Reject);
    EXPECT(Choose(lift,false,true,true,cap,false)==PathChoice::Reject);
    EXPECT(Choose(move,true,true,true,0,true)==PathChoice::Reject);
    EXPECT(Choose(press,true,false,true,cap,true)==PathChoice::Reject);
    EXPECT(Choose(move,true,true,true,cap|drop,true)==PathChoice::Reject);
    EXPECT(Choose(lift,false,false,true,path,false)==PathChoice::Reject);
    EXPECT(Choose(press,true,true,true,path,false)==PathChoice::Reject);
    EXPECT(Choose(move,true,false,true,path,false)==PathChoice::Reject);
    EXPECT(Choose(lift,true,true,true,path|cap,true)==PathChoice::Reject);
    EXPECT(Choose(ASP_MOUSE_CANCEL,false,true,true,path,false)==PathChoice::Reject);
    for (uint32_t bits=0;bits<256;++bits) {
        EXPECT(Choose(press,true,false,false,bits,true)==PathChoice::Reject);
        EXPECT(Choose(move,true,true,false,bits,true)==PathChoice::Reject);
        EXPECT(Choose(lift,false,true,false,bits,true)==PathChoice::Reject);
        EXPECT(Choose(press,true,false,true,bits|ASP_HIT_BLOCKED,true)==PathChoice::Reject);
        EXPECT(Choose(move,true,true,true,bits|ASP_HIT_BLOCKED,true)==PathChoice::Reject);
        EXPECT(Choose(lift,false,true,true,bits|ASP_HIT_BLOCKED,true)==PathChoice::Reject);
        EXPECT(Choose(press,true,false,true,bits|cap,true)==PathChoice::Reject);
        EXPECT(Choose(press,true,false,true,bits|drop,true)==PathChoice::Reject);
    }
    std::printf("%u mapping and pointer dispatch checks passed\n",count);
    return 0;
}
