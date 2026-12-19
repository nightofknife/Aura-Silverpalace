#pragma once
// Score observations for a hypothetical draw. No action is selected here.
#include "market.hpp"
#include "play.hpp"
namespace rv {
struct RedrawTable {
    using Values = std::array<double, 6>;
    int n;
    std::vector<Values> table;
    explicit RedrawTable(int width) : n(width) {
        if (n < 1 || n > 11) throw std::invalid_argument("redraw width");
        table.resize(1u << n);
    }

    // Score each distinct play once. Keep the best points for each subset
    // of original cards and each prefix of the sampled replacement cards.
    void fill(State state, const std::vector<Card>& draw) {
        std::fill(table.begin(), table.end(), Values{});
        --state.discards;
        const int k = int(draw.size());
        if (k > 5 || int(state.hand.size()) != n) throw std::invalid_argument("redraw size");
        state.hand.insert(state.hand.end(), draw.begin(), draw.end());
        std::array<int, 16> order{};
        std::iota(order.begin(), order.end(), 0);
        std::sort(order.begin(), order.begin() + n + k, [&](int a, int b) {
            auto x = state.hand[a], y = state.hand[b];
            if (x.number != y.number) return score_detail::high(x) > score_detail::high(y);
            return x.suit == y.suit ? a < b : x.suit < y.suit;
        });
        const auto cards = state.hand;
        for (int i = 0; i < n + k; ++i)
            state.hand[i] = cards[order[i]];
        for (auto subset : PlayNet::selections(n + k)) {
            unsigned need = 0;
            int prefix = 0;
            for (auto bits = subset.mask; bits; bits &= bits - 1) {
                int i = order[score_detail::rv_low(bits)];
                if (i < n)
                    need |= 1u << i;
                else
                    prefix = std::max(prefix, i - n + 1);
            }
            if (score_detail::rv_pop(need) + prefix > n) continue;
            auto r = score(state, subset.mask);
            if (r.supported) table[need][prefix] = std::max(table[need][prefix], r.points);
        }
        for (int b = 0; b < n; ++b) {
            unsigned stride = 1u << b;
            for (unsigned base = 0; base < table.size(); base += stride * 2)
                for (unsigned off = 0; off < stride; ++off) {
                    const auto& a = table[base + off];
                    auto& v = table[base + off + stride];
                    for (int i = 0; i <= k; ++i)
                        v[i] = std::max(v[i], a[i]);
                }
        }
        for (auto& v : table)
            for (int i = 1; i <= 5; ++i)
                v[i] = std::max(v[i], v[i - 1]);
    }
    double after(unsigned discard) const {
        return table[((1u << n) - 1) ^ discard][score_detail::rv_pop(discard)];
    }
};

using DrawFeatures = std::vector<std::array<float, 10>>;

// Each row summarizes the distribution of available points after exchanging
// a subset. All legal subsets use the same hypothetical draws. Held steel
// and informant 22 depend on discarded cards, so the subset identity used
// above cannot be applied there. Those states still use the full actor.
inline DrawFeatures draw_features(const View& v, int samples) {
    const auto& s = v.s;
    const int n = int(s.hand.size());
    if (!samples || !n || n > 11 || !s.deck_left || !s.discards || s.deck_counts[5] || nheld(s, 22) ||
        std::any_of(s.hand.begin(), s.hand.end(), [](auto c) { return c.buff == 5; }))
        return {};
    unsigned seed = 0x631b30b9u * unsigned(v.level) + unsigned(v.index);
    for (auto c : s.hand)
        seed = (seed * 33u) ^ unsigned(c.number * 10 + c.suit);
    const double left = v.target - v.total;
    if (left <= 0 || s.hands <= 0) throw std::invalid_argument("inactive hand");
    const auto& choices = PlayNet::selections(n);
    RedrawTable table(n);
    std::vector<Card> draw;
    DrawFeatures result(1u << n);
    for (int k = 0; k < samples; ++k) {
        Game world(v.level, int(seed ^ (0x3f3c3abdu * (k + 1))));
        world.sample_public(s, v.index, v.total, v.target, v.seals, v.offers, 4, false, &draw);
        table.fill(s, draw);
        for (auto a : choices) {
            auto& x = result[a.mask];
            const double ratio = table.after(a.mask) / left;
            const double raw = std::log1p(ratio);
            x[0] += float(raw);
            x[1] += float(std::min(1., ratio));
            x[2] += float(ratio >= 1.);
            x[3] += float(std::min(1., ratio * s.hands));
            x[4] += float(ratio * s.hands >= 1.);
            x[5] += float(raw * raw);
        }
    }
    std::array<float, 10> average{};
    for (auto a : choices) {
        auto& x = result[a.mask];
        for (int i = 0; i < 6; ++i)
            x[i] /= samples;
        x[5] = std::sqrt(std::max(0.f, x[5] - x[0] * x[0]));
        x[6] = x[1] / s.hands;
        x[7] = x[2] / s.discards;
        x[8] = x[3] / s.discards;
        x[9] = x[5] / s.hands;
        for (int i = 0; i < 10; ++i)
            average[i] += x[i];
    }
    for (auto a : choices)
        for (int i = 0; i < 10; ++i)
            result[a.mask][i] -= average[i] / float(choices.size());
    return result;
}
} // namespace rv
