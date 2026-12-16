#include "motion.h"

#if defined(__wasm__)
extern "C" {
__attribute__((import_module("env"), import_name("sin"))) double sin(double);
__attribute__((import_module("env"), import_name("cos"))) double cos(double);
__attribute__((import_module("env"), import_name("atan2"))) double atan2(double, double);
__attribute__((import_module("env"), import_name("fmod"))) double fmod(double, double);
}
#else
#include <math.h>
#endif

namespace {
constexpr double rad = 0.01745329251994329577;

double mag(double x, double y) {
#if defined(__wasm__)
    return __builtin_sqrt(x * x + y * y);
#else
    return sqrt(x * x + y * y);
#endif
}
double absval(double a) { return a < 0 ? -a : a; }
double limit(double x, double lo, double hi) { return x < lo ? lo : (x > hi ? hi : x); }
double wrap(double a) {
    if (a > 360 || a < -360)
        a = fmod(a, 360);
    return a > 180 ? a - 360 : (a < -180 ? a + 360 : a);
}

// All PC curves used here have unweighted tangents, expressed as dy/dx.
double sample(const SMCurve& c, double x) {
    int n = int(limit(c.count, 0, 8));
    if (!n)
        return 0;
    if (x <= c.keys[0].x)
        return c.keys[0].y;
    for (int i = 1; i < n; ++i) {
        const SMKey& a = c.keys[i - 1];
        const SMKey& b = c.keys[i];
        if (x >= b.x)
            continue;
        double h = b.x - a.x, t = (x - a.x) / h;
        if (a.interp == 0)
            return a.y + t * (b.y - a.y);
        if (a.interp == 1)
            return a.y;
        return a.y + t * t * (3 - 2 * t) * (b.y - a.y) +
               h * t * (1 - t) * ((1 - t) * a.leave - t * b.arrive);
    }
    return c.keys[n - 1].y;
}

void slow_down(const SMConfig& c, const SMGait& g, SMState& s, double dt) {
    double v = mag(s.vx, s.vy);
    if (v == 0)
        return;
    const double mu = g.friction * c.friction_factor;
    const double sub = limit(c.brake_substep, 1. / 75, 1. / 20);
    double remaining = dt, speed = v;
    while (remaining >= 1.e-6 && speed > 0) {
        double h = remaining;
        if (mu > 0 && h > sub)
            h = limit(.5 * remaining, 0, sub);
        speed -= (g.deceleration + mu * speed) * h;
        remaining -= h;
    }
    if (speed <= (g.deceleration > 0 ? 10. : .01))
        speed = 0;
    s.vx *= speed / v;
    s.vy *= speed / v;
}

void move(const SMConfig& c, SMState& s, const SMAction& a, double dt) {
    const SMGait& g = c.modes[int(a.gait)];
    const double vx = s.vx, vy = s.vy, old_speed = mag(vx, vy);
    const double input = mag(a.forward, a.right);
    const double gain = limit((input - c.deadzone) / (1 - c.deadzone), 0, 1);
    const double cap = g.speed * gain;
    double dx = 0, dy = 0;
    if (gain > 0) {
        double cs = cos(s.camera_yaw * rad), sn = sin(s.camera_yaw * rad);
        dx = (a.forward * cs - a.right * sn) / input;
        dy = (a.forward * sn + a.right * cs) / input;
        s.input_yaw = wrap(atan2(dy, dx) / rad);
    }
    s.input_gain = gain;
    // Retain the old direction while braking. A reduced stick deflection or
    // gait can lower the cap without snapping velocity to it in one frame.
    const bool overspeed = old_speed > cap * 1.000001;
    s.brake = old_speed > 0 && (gain == 0 || overspeed);
    if (s.brake) {
        slow_down(c, g, s, dt);
        if (gain > 0 && mag(s.vx, s.vy) < cap && vx * dx + vy * dy > 0) {
            s.vx = cap * vx / old_speed;
            s.vy = cap * vy / old_speed;
        }
    } else if (gain > 0) {
        const double w = limit(g.friction * dt, 0, 1);
        s.vx += (old_speed * dx - s.vx) * w;
        s.vy += (old_speed * dy - s.vy) * w;
    }
    s.turn_rate = 0;
    if (gain > 0) {
        const double reduced = mag(s.vx, s.vy);
        const double max_v = reduced > cap ? reduced : cap;
        s.vx += dx * g.acceleration * gain * dt;
        s.vy += dy * g.acceleration * gain * dt;
        const double speed = mag(s.vx, s.vy);
        if (speed > max_v) {
            s.vx *= max_v / speed;
            s.vy *= max_v / speed;
        }
        const double err = wrap(s.input_yaw - s.character_yaw);
        const double rate =
            (!g.static_rate && g.rotation.count) ? sample(g.rotation, absval(err)) : g.yaw_rate;
        const double turn = limit(err, -rate * dt, rate * dt);
        s.character_yaw = wrap(s.character_yaw + turn);
        s.turn_rate = turn / dt;
    }
    s.speed = mag(s.vx, s.vy);
    s.ax = (s.vx - vx) / dt;
    s.ay = (s.vy - vy) / dt;
    s.x += s.vx * dt;
    s.y += s.vy * dt;
    s.distance += s.speed * dt;
    s.gait = a.gait;
}

// Timers and easing use float precision to preserve the measured activation
// boundary at different tick rates. Pose and accumulated distance stay double.
float interp(float now, float goal, float dt, float rate) {
    float d = goal - now;
    return (rate <= 0 || d * d < 1.e-8f) ? goal : now + d * float(limit(dt * rate, 0, 1));
}
struct AxisState {
    double &idle, &timer, &active, &speed, &delta, &blend, &target;
    void stop() { speed = delta = blend = 0; }
};

void camera_axis(const SMAxis& q, AxisState out, bool changed, float prev_input, float manual,
                 float dt, bool yaw, const SMState& s) {
    if (!q.enabled) {
        out.active = 0;
        out.stop();
        return;
    }
    if (changed)
        out.timer = q.start_active ? q.delay : out.idle;
    out.idle = prev_input > q.threshold ? 0 : float(out.idle) + dt;
    if (manual > q.threshold) {
        out.timer = out.idle = out.active = 0;
    } else if (!changed) {
        if (out.timer >= q.delay)
            out.active = 1;
        else if (!out.active)
            out.timer = float(out.timer) + dt;
    }
    if (!out.active) {
        out.stop();
        return;
    }
    float relative = float(wrap(s.camera_yaw - s.character_yaw));
    // On a horizontal plane the slope is always zero.
    float goal = float(sample(q.target, yaw ? relative : 0));
    out.target = interp(float(out.target), goal, dt, float(q.target_rate));
    float error =
        yaw ? float(wrap(wrap(float(s.character_yaw) + float(out.target)) - float(s.camera_yaw)))
            : float(out.target) - float(s.camera_pitch);
    float multiplier = float(sample(q.multiplier, error));
    if (absval(error) < q.error_epsilon || multiplier == 0 || error == 0) {
        out.stop();
        return;
    }
    float target_speed = float(sample(q.speed, float(s.speed)));
    out.speed = interp(float(out.speed), target_speed, dt,
                       float(target_speed >= out.speed ? q.up_rate : q.down_rate));
    float desired = (error > 0 ? 1.f : -1.f) * float(out.speed) * dt;
    if (out.delta * desired < 0)
        out.blend = 1;
    float step = desired;
    if (out.blend) {
        step = interp(float(out.delta), desired, dt, float(q.change_rate));
        if (absval(step) >= absval(desired * float(q.completion)))
            out.blend = 0;
    }
    float delta = float(limit(step * multiplier, -absval(error), absval(error)));
    out.delta = absval(delta) < q.output_epsilon ? 0 : delta;
}

void integrate(const SMConfig& c, SMState& s, const SMAction& a, double dt) {
    s.camera_yaw = wrap(s.camera_yaw + a.yaw_delta);
    s.camera_pitch = limit(s.camera_pitch + a.pitch_delta, c.pitch_min, c.pitch_max);
    move(c, s, a, dt);
    int mode = a.gait == 2 ? 1 : 0;
    const SMCamera& q = c.cameras[mode];
    bool changed = s.camera_mode != mode;
    if (c.assist) {
        camera_axis(q.yaw,
                    {s.yaw_idle, s.yaw_timer, s.yaw_active, s.yaw_speed, s.yaw_step, s.yaw_blending,
                     s.yaw_target},
                    changed, float(s.look_strength), float(a.look_activity), float(dt), true, s);
        camera_axis(q.pitch,
                    {s.pitch_idle, s.pitch_timer, s.pitch_active, s.pitch_speed, s.pitch_step,
                     s.pitch_blending, s.pitch_target},
                    changed, float(s.look_strength), float(a.look_activity), float(dt), false, s);
        s.camera_yaw = wrap(s.camera_yaw + s.yaw_step);
        s.camera_pitch = limit(s.camera_pitch + s.pitch_step, c.pitch_min, c.pitch_max);
    } else {
        s.yaw_active = s.pitch_active = s.yaw_step = s.pitch_step = 0;
    }
    s.camera_mode = mode;
    s.look_strength = a.look_activity;
    s.time += dt;
    s.frame++;
}

bool valid(const SMAction& a, double dt, int frames) {
    return (a.gait == 0 || a.gait == 1 || a.gait == 2) && frames > 0 && dt >= 1.e-6 && dt <= .25 &&
           absval(a.forward) <= 1 && absval(a.right) <= 1 && absval(a.yaw_delta) <= 3600 &&
           absval(a.pitch_delta) <= 3600 && a.look_activity >= 0 && a.look_activity <= 1.e6;
}
} // namespace

int sm_version() { return 1; }
int sm_size(int i) {
    return i == 0   ? int(sizeof(SMConfig))
           : i == 1 ? int(sizeof(SMState))
           : i == 2 ? int(sizeof(SMAction))
                    : 0;
}
double sm_curve(const SMCurve* c, double x) { return c ? sample(*c, x) : 0; }
int sm_advance(const SMConfig* c, SMState* s, const SMAction* a, double dt, int frames,
               SMState* out) {
    if (!c || !s || !a || !valid(*a, dt, frames))
        return -1;
    for (int i = 0; i < frames; ++i) {
        integrate(*c, *s, *a, dt);
        if (out)
            out[i] = *s;
    }
    return 0;
}
int sm_batch(const SMConfig* c, SMState* s, const SMAction* a, double dt, int frames, int count) {
    if (!c || !s || !a || count <= 0)
        return -1;
    for (int j = 0; j < count; ++j)
        if (!valid(a[j], dt, frames))
            return -1;
    for (int j = 0; j < count; ++j)
        for (int i = 0; i < frames; ++i)
            integrate(*c, s[j], a[j], dt);
    return 0;
}

#if defined(__wasm__)
// Only the browser uses these three statically allocated exchange buffers.
// Native callers always supply their own memory, including the batch path.
static SMConfig config_buffer;
static SMState state_buffer;
static SMAction action_buffer;
SM_API void* sm_buffer(int i) {
    if (i == 0)
        return &config_buffer;
    if (i == 1)
        return &state_buffer;
    return &action_buffer;
}
extern "C" void* memcpy(void* tgt, const void* src, __SIZE_TYPE__ n) {
    auto* to = static_cast<volatile unsigned char*>(tgt);
    auto* from = static_cast<const unsigned char*>(src);
    for (__SIZE_TYPE__ i = 0; i < n; ++i)
        to[i] = from[i];
    return tgt;
}
#endif
