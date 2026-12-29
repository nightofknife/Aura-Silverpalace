#include "cost.hpp"
#include <iostream>

int main() try {
    using namespace sc;
    auto straight = turnCost(0, 10, 10, 0, run);
    auto open = turnCost(pi / 2, 1200, 1200, 650, sprint);
    auto closed = turnCost(pi / 2, 1200, 1200, 40, sprint);
    auto hairpin = turnCost(pi - .001, 400, 400, 200, sprint);
    ensure(straight.speed == sprint && open.speed == sprint, "open turn should not impose a stop");
    ensure(closed.speed == walk && closed.delay > open.delay, "bottleneck must change cost");
    ensure(hairpin.delay > closed.delay && hairpin.radius < 1., "turn reversal");
    ensure(cramped(0) > cramped(50) && cramped(50) > cramped(300), "width monotonicity");
    const P a{0, 0, 1}, v{1, 0, 1}, b{1, 1, 1};
    P p = fillet(a, v, b, 1.e-5), q = fillet(a, v, b, 1 - 1.e-5);
    ensure(p.x > 0 && p.y < 1.e-11 && 1 - q.x < 1.e-11 && q.y < 1., "curve tangent");
    ensure(std::abs(p.z - 1) < 1.e-8, "curve z");
    Wall wall{0, 0, 100, 0};
    ensure(wall.distance2({-3, 4, 0}) == 25 && wall.distance2({50, 4, 0}) == 16, "wall endpoint");
    std::cout << "core tests passed\n";
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
