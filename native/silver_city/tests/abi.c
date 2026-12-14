#include "aura_silver.h"
#include "aura_pointer_host.h"
#include <stddef.h>
#include <limits.h>
#include <string.h>

_Static_assert(sizeof(AspInfo)==40,"info ABI");
_Static_assert(sizeof(AspFrame)==32 && offsetof(AspFrame,page)==28,"frame ABI");
_Static_assert(sizeof(AspReceipt)==32 && offsetof(AspReceipt,flags)==16,"receipt ABI");
_Static_assert(sizeof(AspRect)==16,"bounds ABI");
_Static_assert(sizeof(AspMoveStep)==12,"motion ABI");
_Static_assert(sizeof(AspPointerInfo)==16,"pointer ABI");
_Static_assert(sizeof(AspPointerEvent)==32,"event ABI");

int main(void) {
    AspSession* s=(AspSession*)(uintptr_t)1;
    AspReceipt r={0};
    AspFrame frame={0};
    if (asp_abi()!=ASP_ABI || asp_open(ASP_ABI+1,0,&s)!=ASP_WRONG_ABI || s!=NULL) return 1;
    if (asp_open(ASP_ABI,0,NULL)!=ASP_INVALID_ARGUMENT) return 2;
    if (asp_capture(NULL,NULL,0,200,&frame)!=ASP_INVALID_ARGUMENT) return 3;
    if (asp_key(NULL,'E',30,&r)!=ASP_INVALID_ARGUMENT || r.flags) return 4;
    if (asp_close(NULL)!=ASP_INVALID_ARGUMENT || asp_cancel(NULL)!=ASP_INVALID_ARGUMENT) return 5;
    if (strcmp(asp_error(INT_MIN),"unknown status")!=0 || strcmp(asp_error(0),"ok")!=0) return 6;
    const uint8_t* view=(const uint8_t*)(uintptr_t)1;
    if (asp_capture_view(NULL,250,&frame,&view)!=ASP_INVALID_ARGUMENT || view) return 7;
    if (asp_move_path(NULL,NULL,0,&r)!=ASP_INVALID_ARGUMENT || r.flags) return 8;
    if (asp_click(NULL,1,2,&r)!=ASP_INVALID_ARGUMENT || r.flags) return 9;
    if (asp_drag(NULL,1,2,3,4,100,&r)!=ASP_INVALID_ARGUMENT || r.flags) return 10;
    if (asp_pointer_host_close(NULL)!=ASP_INVALID_ARGUMENT) return 11;
    if (asp_open_pointer(ASP_ABI+1,0,0,&s)!=ASP_WRONG_ABI || s!=NULL) return 12;
    if (asp_pointer_mode(NULL,ASP_POINTER_WINDOW)!=ASP_INVALID_ARGUMENT) return 13;
    uint32_t hit=0xffu;
    if (asp_hit_test(NULL,15,46,&hit)!=ASP_INVALID_ARGUMENT || hit) return 14;
    if (asp_pointer_host_set_hit_handler(NULL,NULL)!=ASP_INVALID_ARGUMENT) return 15;
    return 0;
}
