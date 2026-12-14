#pragma once
#include "aura_silver.h"
#include <windows.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <memory>
#include <span>
#include <string>
#include <utility>
#include <vector>

namespace asp {
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;
struct Failure { AspStatus status; };
inline void require(bool condition, AspStatus status) {
    if (!condition) throw Failure{status};
}
inline void checked(HRESULT hr, AspStatus code) {
    require(SUCCEEDED(hr), hr == E_ACCESSDENIED ? ASP_ACCESS_DENIED : code);
}
template<class Fn>
AspStatus protect(Fn&& fn) noexcept {
    try { fn(); return ASP_OK; }
    catch (const Failure& e) { return e.status; }
    catch (...) { return ASP_INTERNAL; }
}
struct Handle {
    HANDLE value = nullptr;
    explicit Handle(HANDLE h = nullptr) : value(h) {}
    ~Handle() { if (value) CloseHandle(value); }
    Handle(Handle&& other) noexcept : value(std::exchange(other.value, nullptr)) {}
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
};
struct PhysicalDpi {
    DPI_AWARENESS_CONTEXT previous = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    ~PhysicalDpi() { if (previous) SetThreadDpiAwarenessContext(previous); }
};
struct Binding {
    HWND window = nullptr;
    DWORD pid = 0, tid = 0;
    Handle process;
    bool elevated = false, allowed = false;
    bool alive() const noexcept;
    bool foreground() const noexcept;
    RECT viewport() const;
    void post(UINT msg, WPARAM wp, LPARAM lp) const;
};
Binding bind_game(uint32_t pid);
Binding bind_receiver(HWND window,uint32_t pid);
HWND pointer_receiver(const Binding& target) noexcept;
enum class Access { observe, window, controller };
struct Operation {
    const Binding& target;
    std::atomic_uint64_t& cancellations;
    const uint64_t ticket;
    const Access access;
    Handle mutex;
    bool locked = false;
    HWND foreground = nullptr;
    RECT client{}, clip{};
    PhysicalDpi dpi;

    Operation(const Binding&, std::atomic_uint64_t&, Access);
    Operation(const Operation&) = delete;
    ~Operation();
    void check() const;
    void wait(std::chrono::milliseconds duration) const;
    HWND capture_owner() const;
};
bool allowed_key(uint32_t key);
void pointer_gesture(const Operation&,uint32_t mode,HWND pinned,POINT from,POINT to,
                     uint32_t travel_ms,AspReceipt&);
uint32_t query_hit(const Operation&,HWND pinned,POINT point);
struct KeyStep {
    std::array<uint32_t,2> keys;
    uint32_t hold_ms;
};
void sequence(const Operation&, std::span<const KeyStep>, AspReceipt&);
void chord(const Operation& op, std::span<const uint32_t> keys, uint32_t ms, AspReceipt& receipt);
std::array<uint32_t,2> movement(int32_t x, int32_t y);
bool safe_button(AspRect box, RECT client, int32_t x, int32_t y);
AspRect button(const Operation&, int32_t x, int32_t y, const AspRect* expected, AspReceipt* receipt,
               AspSession* login_guard = nullptr);
uint32_t identify(const uint8_t* pixels, uint32_t width, uint32_t height, uint32_t stride);
struct Frame {
    AspFrame info{};
    std::vector<uint8_t> pixels;
};
struct Camera {
    virtual ~Camera() = default;
    virtual void next(const Operation& op, Clock::time_point deadline, Frame& out) = 0;
};
std::unique_ptr<Camera> make_camera(HWND window);
struct Gamepad {
    virtual ~Gamepad() = default;
    virtual void press(const Operation&, uint32_t button, AspReceipt&) = 0;
    virtual void stick(const Operation&, bool right, int32_t x, int32_t y, uint32_t ms, AspReceipt&) = 0;
    virtual AspStatus disconnect() noexcept = 0;
};
std::unique_ptr<Gamepad> make_pad(const Operation&, const wchar_t* path);
}

struct AspSession {
    DWORD owner = GetCurrentThreadId();
    asp::Binding target;
    std::atomic_uint64_t cancelled{0};
    std::unique_ptr<asp::Camera> camera;
    std::unique_ptr<asp::Gamepad> pad;
    asp::Frame frame;
    bool busy = false;
    HWND receiver_only = nullptr;
    uint32_t pointer_mode;

    explicit AspSession(asp::Binding binding) : target(std::move(binding)),
        pointer_mode(asp::pointer_receiver(target) ? ASP_POINTER_RECEIVER : ASP_POINTER_WINDOW) {}
    AspFrame next(const asp::Operation& op, asp::Clock::time_point deadline);
};
