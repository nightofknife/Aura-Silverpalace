// Differential-test executable only. Weights and observations arrive on
// stdin. Output one line per observation: best mask, then mask/Q pairs.
#include "play.hpp"
#include <iomanip>
#include <iostream>

int main(int argc, char**) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    std::cout << std::setprecision(9);
    rv::PlayNet net;
    std::array<float, rv::PlayNet::weight_count> weights;
    for (auto& x : weights) if (!(std::cin >> x)) return 2;
    net.load(weights.data());
    if (argc == 2 && !(std::cin >> net.margin >> net.final_margin)) return 7;
    if (argc == 2) {
        float enabled;
        if (!(std::cin >> enabled)) return 7;
        net.preserve_chance = enabled != 0;
        for (auto& x:net.residual) if (!(std::cin >> x)) return 7;
    }
    int rid, n, m;
    double total, goal, next;
    while (std::cin >> rid) {
        rv::State s;
        std::cin >> total >> goal >> next >> n >> m >> s.hands >> s.discards >> s.money
                 >> s.deck_left >> s.marked_played >> s.previous_kind;
        if (!std::cin || n < 1 || n > 30 || m < 0 || m > 32) return 3;
        for (auto& v : s.levels) std::cin >> v;
        for (auto& v : s.played) std::cin >> v;
        for (auto& v : s.deck_counts) std::cin >> v;
        s.hand.resize(n);
        s.jokers.resize(m);
        for (auto& c : s.hand)
            std::cin >> c.number >> c.suit >> c.buff >> c.edition >> c.seal >> c.buff_value >> c.extra;
        for (auto& j : s.jokers)
            std::cin >> j.id >> j.edition >> j.chips >> j.mult >> j.factor;
        if (!std::cin) return 4;
        rv::PlayNet::Values values;
        const unsigned best = net.evaluate_all(s, rid, total, goal, next, &values);
        if (best != net.choose(s, rid, total, goal, next)) return 6;
        std::cout << best;
        for (const auto& row : values) std::cout << ' ' << row.first << ' ' << row.second;
        std::cout << '\n';
    }
    return std::cin.eof() ? 0 : 5;
}
