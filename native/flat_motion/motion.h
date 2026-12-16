#pragma once

// A plain data ABI shared by Python, native programs and the offline WebAssembly viewer.
// Numeric values are little-endian binary64. No ownership, allocation or global clock.
#if defined(__wasm__)
#define SM_API extern "C" __attribute__((visibility("default")))
#elif defined(_WIN32)
#define SM_API extern "C" __declspec(dllexport)
#else
#define SM_API extern "C" __attribute__((visibility("default")))
#endif

struct SMKey {
    double x, y, arrive, leave, interp;
};
struct SMCurve {
    double count;
    SMKey keys[8];
};
struct SMGait {
    double speed, acceleration, deceleration, friction, yaw_rate, static_rate;
    SMCurve rotation;
};
struct SMAxis {
    double enabled, start_active, threshold, delay, target_rate, up_rate, down_rate;
    double change_rate, completion, error_epsilon, output_epsilon;
    SMCurve target, speed, multiplier;
};
struct SMCamera {
    SMAxis yaw, pitch;
};
struct SMConfig {
    double friction_factor, brake_substep, deadzone, pitch_min, pitch_max, assist;
    SMGait modes[3];     // walk, run, sprint
    SMCamera cameras[2]; // locomotion, sprint
};
struct SMAction {
    double forward, right, yaw_delta, pitch_delta, look_activity, gait;
};
struct SMState {
    double time, frame, x, y, z, vx, vy, ax, ay, speed, distance;
    double character_yaw, camera_yaw, camera_pitch, input_yaw, input_gain, gait;
    double turn_rate, brake, camera_mode, look_strength;
    double yaw_idle, yaw_timer, yaw_active, yaw_speed, yaw_step, yaw_blending, yaw_target;
    double pitch_idle, pitch_timer, pitch_active, pitch_speed, pitch_step, pitch_blending,
        pitch_target;
};

// The caller must zero-initialize state, seed poses and set gait/camera_mode.
// sm_advance applies a constant action for N frames. Angular inputs are per frame.
// Optional output has space for N states. No simulated wall-clock dependencies.
SM_API int sm_version();
SM_API int sm_size(int which);
SM_API int sm_advance(const SMConfig*, SMState*, const SMAction*, double dt, int frames,
                      SMState* output);
SM_API int sm_batch(const SMConfig*, SMState*, const SMAction*, double dt, int frames, int count);
SM_API double sm_curve(const SMCurve*, double x);
