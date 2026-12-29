#pragma once
#include "nav.hpp"

namespace sc {
inline uint8_t gear(double v) {
    return v > run + .1 ? 2 : v > walk + .1 ? 1 : 0;
}
inline double bandSpeed(uint8_t b) {
    return b == 2 ? sprint : (b == 1 ? run : walk);
}
// For a circular fillet, tangent length = R*tan(theta/2) and the deviation
// from the vertex = R*(sec(theta/2)-1). Both must fit. Only a lower travel
// estimate is baked. The whole curve is priced again on the detail floor.
inline Turn turnCost(double angle, double before, double after, double room, double incoming) {
    if (angle < .025)
        return {sprint, 1.e6, 0, 2};
    const double half = std::min(pi - .0001, angle) * .5;
    const double c = std::cos(half), s = std::sin(half);
    const double tangent = std::max(0., std::min(before, after) * .65);
    const double space = std::max(0., room - 15.);
    const double radius = std::min(tangent * c / s, space * c / (1. - c));
    const double possible = omega * radius;
    const uint8_t band = possible >= sprint ? 2 : possible >= run ? 1 : 0;
    const double v = bandSpeed(band);
    const double pivot = std::max(0., angle / omega - radius * angle / v);
    double brake = 0;
    if (incoming > v + 1) {
        const double needed = incoming > run ? (band == 1 ? 160. : 190.) : 55.;
        brake = .05 + std::max(0., needed - before) / incoming;
    }
    return {v, radius, pivot + brake, band};
}
inline double travelTime(double length, double incoming, double bound) {
    if (length <= 0)
        return 0;
    double entering = std::min(175., length * .5), leaving = std::min(160., length - entering);
    return entering / std::max(walk, incoming) + leaving / std::max(walk, bound) +
           (length - entering - leaving) / sprint;
}
inline double cramped(double gap) {
    // Distances start at the eroded surface. Do not inflate the capsule twice.
    return 1.6 * sqr(std::max(0., 1. - gap / 110.)) + .085 * sqr(std::max(0., 1. - gap / 360.));
}
inline double transitionCost(const Travel& arc, double before, double yaw, double gap, double speed) {
    auto t = turnCost(bend(yaw, arc.yaw), before, arc.length, gap, speed);
    return travelTime(arc.length, t.speed, sprint) + t.delay +
           (arc.road + arc.terrain + arc.length * cramped(arc.room)) / sprint;
}
// Quintic Bezier, tangent continuity and zero curvature at the joins. The
// sampled curve is checked again against the actual corridor.
inline P fillet(P a, P vertex, P b, double t) {
    const P control[] = {
        a, lerp(a, vertex, .46), lerp(a, vertex, .84), lerp(b, vertex, .84), lerp(b, vertex, .46), b};
    P c[6];
    std::copy_n(control, 6, c);
    for (int i = 5; i > 0; i--)
        for (int j = 0; j < i; j++)
            c[j] = lerp(c[j], c[j + 1], t);
    return c[0];
}
} // namespace sc
