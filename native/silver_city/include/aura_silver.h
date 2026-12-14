#ifndef AURA_SILVER_H
#define AURA_SILVER_H

#include <stdint.h>
#include <wchar.h>

#if defined(ASP_BUILD)
#define ASP_API __declspec(dllexport)
#else
#define ASP_API __declspec(dllimport)
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define ASP_ABI 1u
typedef struct AspSession AspSession;
typedef int32_t AspStatus;
enum {
    ASP_OK = 0, ASP_INVALID_ARGUMENT = -1, ASP_WRONG_ABI = -2, ASP_NO_GAME = -3,
    ASP_AMBIGUOUS = -4, ASP_TARGET_LOST = -5, ASP_FOREGROUND = -6, ASP_MINIMIZED = -7,
    ASP_ACCESS_DENIED = -8, ASP_BUSY = -9, ASP_CANCELLED = -10, ASP_WRONG_THREAD = -11,
    ASP_WINDOW_CHANGED = -12, ASP_CAPTURE_FAILED = -13, ASP_TIMEOUT = -14,
    ASP_BUFFER_SMALL = -15, ASP_WRONG_PAGE = -16, ASP_UNVERIFIED = -17,
    ASP_NO_PROVIDER = -18, ASP_NO_BUTTON = -19, ASP_UNSAFE_BUTTON = -20,
    ASP_INPUT_FAILED = -21, ASP_RESULT_UNKNOWN = -22, ASP_PAD_UNAVAILABLE = -23,
    ASP_PAD_CONFLICT = -24, ASP_PAD_DISABLED = -25, ASP_INTERNAL = -26,
    ASP_NO_POINTER_HOST = -27, ASP_POINTER_REJECTED = -28, ASP_POINTER_ONLY = -29,
    ASP_NO_HIT_TEST = -30
};
enum {
    ASP_PAGE_UNKNOWN = 0, ASP_PAGE_GRAPHICS = 1, ASP_PAGE_AUDIO = 2,
    ASP_PAGE_OTHER_SETTINGS = 3, ASP_PAGE_LOGIN = 4, ASP_PAGE_QUALITY_MENU = 5,
    ASP_PAGE_PROMPT = 6, ASP_PAGE_CONTROLS = 7
};
enum {
    ASP_SENT = 1u, ASP_RELEASED = 2u, ASP_VERIFIED = 4u, ASP_ALREADY = 8u,
    ASP_SYSTEM_PAD = 16u, ASP_CAPTURE_RELEASED = 32u,
    ASP_POINTER_HANDLED = 64u, ASP_WINDOW_MESSAGES = 128u
};
enum {
    ASP_PAD_A = 1, ASP_PAD_B, ASP_PAD_LB, ASP_PAD_RB, ASP_PAD_UP, ASP_PAD_DOWN,
    ASP_PAD_LEFT, ASP_PAD_RIGHT, ASP_PAD_LT, ASP_PAD_RT
};
typedef struct AspInfo {
    uint64_t hwnd;
    uint32_t pid, width, height, minimized, foreground, elevated_target, input_privilege_ok, pad_connected;
} AspInfo;
typedef struct AspFrame {
    uint64_t id, time_us;
    uint32_t width, height, stride, page;
} AspFrame;
typedef struct AspReceipt {
    uint64_t before_frame, after_frame;
    uint32_t flags, before_page, after_page, elapsed_ms;
} AspReceipt;
typedef struct AspRect {
    int32_t x, y, width, height;
} AspRect;
typedef struct AspMoveStep {
    int32_t right, forward;
    uint32_t hold_ms;
} AspMoveStep;

/* Caller owns all buffers. Use one thread per session, except asp_cancel.
   No implicit foreground activation, desktop keyboard/mouse input or retries. */
ASP_API uint32_t asp_abi(void);
ASP_API const char* asp_error(AspStatus code);
ASP_API AspStatus asp_open(uint32_t abi, uint32_t pid_or_zero, AspSession** output);
ASP_API AspStatus asp_info(AspSession*, AspInfo*);
ASP_API AspStatus asp_cancel(AspSession*);
ASP_API AspStatus asp_close(AspSession*);

/* One fresh client-area frame. Pixels are top-down BGRA8, with no padding.
   Use (NULL,0) for metadata and page detection only. */
ASP_API AspStatus asp_capture(AspSession*, uint8_t* pixels, uint64_t capacity,
                              uint32_t timeout_ms, AspFrame*);
/* Read-only session buffer. No extra copy. Valid until the next operation
   on this session (asp_cancel is safe). Never free or modify this pointer. */
ASP_API AspStatus asp_capture_view(AspSession*, uint32_t timeout_ms, AspFrame*,
                                   const uint8_t** pixels);
/* Q/E between graphics, audio and controls. Confirm each transition. */
ASP_API AspStatus asp_select_tab(AspSession*, uint32_t page, AspReceipt*);
/* Single-point MSAA only. Supply the same physical client bounds to invoke.
   asp_open_settings additionally checks the login page and destination. */
ASP_API AspStatus asp_probe_button(AspSession*, int32_t x, int32_t y, AspRect*);
ASP_API AspStatus asp_invoke_button(AspSession*, const AspRect* expected, AspReceipt*);
ASP_API AspStatus asp_open_settings(AspSession*, AspReceipt*);

/* Physical client pixels, origin at the top left. No scaling, clamping,
   desktop cursor, focus change, UI automation or implicit second attempt.
   Opening a session selects the application's registered receiver when
   present, or window messages otherwise. The latter return ASP_UNVERIFIED
   after delivery. Require ASP_POINTER_RECEIVER for strict operation.
   ASP_POINTER_HANDLED confirms dispatch, not a game-specific transition. */
enum { ASP_POINTER_RECEIVER = 1, ASP_POINTER_WINDOW = 2 };
typedef struct AspPointerInfo {
    uint32_t mode, receiver_present, width, height;
} AspPointerInfo;
ASP_API AspStatus asp_pointer_info(AspSession*, AspPointerInfo*);
ASP_API AspStatus asp_pointer_mode(AspSession*, uint32_t mode);
/* Read-only, receiver-only hit test. No mouse move or click, including on
   window-message sessions. Flags describe the current path, not a receipt. */
enum {
    ASP_HIT_PATH = 1u, ASP_HIT_BUTTON = 2u, ASP_HIT_CHECKBOX = 4u, ASP_HIT_SLIDER = 8u,
    ASP_HIT_CAPTURED = 16u, ASP_HIT_DRAGGING = 32u, ASP_HIT_BLOCKED = 64u,
    ASP_HIT_VIEWPORT = 128u
};
ASP_API AspStatus asp_hit_test(AspSession*, int32_t x, int32_t y, uint32_t* flags);
ASP_API AspStatus asp_click(AspSession*, int32_t x, int32_t y, AspReceipt*);
/* Drag duration is travel time in ms (16..10000). Both endpoints must be
   inside the same client area and distinct. Always ends with release/cancel. */
ASP_API AspStatus asp_drag(AspSession*, int32_t x1, int32_t y1, int32_t x2, int32_t y2,
                           uint32_t duration_ms, AspReceipt*);

/* Send a bounded, target-only key or a WASD chord. Positive axes mean right
   and forward. No claim of character movement without an in-game observation. */
ASP_API AspStatus asp_key(AspSession*, uint32_t virtual_key, uint32_t hold_ms, AspReceipt*);
ASP_API AspStatus asp_move(AspSession*, int32_t right, int32_t forward,
                           uint32_t hold_ms, AspReceipt*);
/* Keep shared keys down between adjacent steps. Caller confirms gameplay.
   1..128 nonzero directions, 1..2000 ms per step and 2000 ms total. */
ASP_API AspStatus asp_move_path(AspSession*, const AspMoveStep* steps,
                                uint32_t count, AspReceipt*);
/* Explicit opt-in. A virtual controller can affect other applications.
   Supply an absolute path to a trusted ViGEmClient.dll. */
ASP_API AspStatus asp_pad_connect(AspSession*, const wchar_t* client_dll);
ASP_API AspStatus asp_pad_disconnect(AspSession*);
ASP_API AspStatus asp_pad_button(AspSession*, uint32_t button, AspReceipt*);
/* XInput sticks, range -32767..32767. Positive x/y mean right/up. */
ASP_API AspStatus asp_move_analog(AspSession*, int32_t x, int32_t y, uint32_t hold_ms, AspReceipt*);
ASP_API AspStatus asp_look(AspSession*, int32_t x, int32_t y, uint32_t hold_ms, AspReceipt*);

#ifdef __cplusplus
}
#endif
#endif
