// Line-oriented test adapter for comparing the offline C++ and Python engines.
#include "score.hpp"
#include <iomanip>
#include <iostream>

int main() {
    using namespace rv;
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    std::cout << std::setprecision(17);
    int seed, n, m;
    unsigned mask;
    while (std::cin >> seed >> mask >> n >> m) {
        if (n < 0 || n > 32 || m < 0 || m > 64) return 2;
        State s;
        s.hand.resize(n);
        s.jokers.resize(m);
        for (Card& c : s.hand)
            std::cin >> c.number >> c.suit >> c.buff >> c.edition >> c.seal >> c.buff_value >> c.extra;
        for (Joker& j : s.jokers)
            std::cin >> j.id >> j.edition >> j.chips >> j.mult >> j.factor >> j.eternal;
        for (int i = 4; i <= 12; ++i) std::cin >> s.levels[i];
        for (int i = 4; i <= 12; ++i) std::cin >> s.played[i];
        for (int& x : s.deck_counts) std::cin >> x;
        if (!(std::cin >> s.hands >> s.discards >> s.money >> s.deck_left >> s.marked_played >> s.previous_kind))
            return 3;

        std::mt19937 gen(seed);
        Result o = score(s, mask, seed < 0 ? nullptr : &gen);
        std::cout << o.supported << ' ' << o.kind << ' ' << o.points << ' '
                  << o.dc << ' ' << o.dm << ' ' << o.df;
        for (const Card& c : s.hand)
            std::cout << ' ' << c.number << ' ' << c.suit << ' ' << c.buff << ' ' << c.edition
                      << ' ' << c.seal << ' ' << c.buff_value << ' ' << c.extra;
        for (const Joker& j : s.jokers)
            std::cout << ' ' << j.id << ' ' << j.edition << ' ' << j.chips << ' ' << j.mult
                      << ' ' << j.factor << ' ' << j.eternal;
        for (int i = 4; i <= 12; ++i) std::cout << ' ' << s.levels[i];
        for (int i = 4; i <= 12; ++i) std::cout << ' ' << s.played[i];
        for (int x : s.deck_counts) std::cout << ' ' << x;
        std::cout << ' ' << s.hands << ' ' << s.discards << ' ' << s.money
                  << ' ' << s.deck_left << ' ' << s.marked_played << ' ' << s.previous_kind << '\n';
    }
    return 0;
}
