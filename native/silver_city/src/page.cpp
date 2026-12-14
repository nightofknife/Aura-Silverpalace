#include "internal.hpp"

namespace asp {
// Calibrated on 1.0.0.17, 1280x720, Chinese UI. The counters cover only
// fixed icons and labels. Keep dynamic backgrounds and account text out.
uint32_t identify(const uint8_t* pixels, uint32_t width, uint32_t height, uint32_t stride) {
    if (!pixels || width!=1280 || height!=720 || stride<width*4) return ASP_PAGE_UNKNOWN;
    auto lit=[&](int x,int y,int w,int h) {
        int count=0;
        for (int row=y;row<y+h;++row) {
            auto p=pixels+static_cast<size_t>(row)*stride+4*x;
            for (int col=0;col<w;++col,p+=4)
                count+=p[2]>=155 && p[1]>=143 && p[0]>=95;
        }
        return count;
    };
    auto within=[](int value,int anchor,int tolerance) {return std::abs(value-anchor)<=tolerance;};
    if (lit(531,458,215,42)>5300 && within(lit(380,213,52,24),244,70) &&
        lit(410,329,465,48)>600) return ASP_PAGE_PROMPT;
    if (within(lit(1216,200,43,61),258,30) && within(lit(1216,332,43,61),237,30) &&
        within(lit(1222,270,32,53),214,32) && lit(506,310,240,38)>1300)
        return ASP_PAGE_LOGIN;
    const int title=lit(33,27,75,36);
    if (!within(title,375,70)) return ASP_PAGE_UNKNOWN;
    const int graphics=lit(415,16,54,55), audio=lit(475,16,54,55);
    if (within(graphics,430,65) && within(audio,103,28) && within(title,389,20) &&
        within(lit(45,174,70,22),353,35) && within(lit(44,306,70,23),215,30)) {
        // A focused drop-down consumes navigation. Check the overlay and,
        // separately, the still-visible values in the normal settings panel.
        if (within(lit(1049,221,76,19),314,50) && within(lit(1049,271,76,19),294,50) &&
            lit(1049,320,76,19)>200) return ASP_PAGE_QUALITY_MENU;
        if (lit(1049,221,76,19)<40 && lit(1049,271,76,19)<40 &&
            lit(1049,240,76,19)>85 && lit(1044,306,90,18)>120)
            return ASP_PAGE_GRAPHICS;
    }
    if (within(graphics,123,32) && within(audio,386,55) && within(title,348,17) &&
        within(lit(46,239,68,24),314,40) && within(lit(45,136,38,22),181,25) &&
        within(lit(44,306,70,23),344,40)) return ASP_PAGE_AUDIO;
    if (within(graphics,123,32) && within(audio,103,28) && within(title,379,20) &&
        within(lit(535,16,54,55),410,75) && within(lit(45,136,38,22),177,25) &&
        within(lit(32,80,54,20),174,30)) return ASP_PAGE_CONTROLS;
    return ASP_PAGE_OTHER_SETTINGS;
}
}
