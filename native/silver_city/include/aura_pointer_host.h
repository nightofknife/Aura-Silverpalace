#ifndef AURA_POINTER_HOST_H
#define AURA_POINTER_HOST_H
#include "aura_silver.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Opt-in component for an application you build. Register and unregister
   from the HWND's own UI thread. The receiver borrows context until closed.
   Its callback runs on that thread, must not block and must not throw. */
typedef struct AspPointerHost AspPointerHost;
enum {
    ASP_MOUSE_MOVE = 1, ASP_MOUSE_DOWN = 2, ASP_MOUSE_UP = 3, ASP_MOUSE_CANCEL = 4
};
typedef struct AspPointerEvent {
    uint32_t kind, left_down;
    int32_t x, y, previous_x, previous_y;
    uint32_t width, height;
} AspPointerEvent;
/* Return 1 on acceptance, 0 on a miss. CANCEL must clear held state
   without committing a click, even after a resize or loss of focus. */
typedef int32_t (*AspPointerHandler)(const AspPointerEvent* event, void* context);
ASP_API AspStatus asp_pointer_host_open(uint32_t abi, uint64_t hwnd, AspPointerHandler handler,
                                       void* context, AspPointerHost** output);
ASP_API AspStatus asp_pointer_host_close(AspPointerHost*);
/* An optional read-only callback on the same UI thread and context. Return
   ASP_HIT_* flags, or zero on a miss. Never dispatch an event here. */
typedef uint32_t (*AspHitHandler)(int32_t x, int32_t y, uint32_t width, uint32_t height, void* context);
ASP_API AspStatus asp_pointer_host_set_hit_handler(AspPointerHost*, AspHitHandler);

/* For opted-in application builds and integration tests. No change to
   asp_open's shipping game filter. Allows only pointer operations, info,
   cancellation and close. Pins the original receiver for this session. */
ASP_API AspStatus asp_open_pointer(uint32_t abi, uint32_t pid, uint64_t hwnd, AspSession** output);

#ifdef __cplusplus
}
#endif
#endif
