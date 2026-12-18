#pragma once
// Native inference for red_vine/policy.py v3. Only visible cards, public
// inventory and the room targets enter the network. No future draws.
#include "score.hpp"
#include <array>
#include <limits>
#include <stdexcept>
#include <utility>
#if defined(__AVX2__)
#include <immintrin.h>
#endif

namespace rv {
struct PlayNet {
    static constexpr int weight_count = 53 * 64 + 64 + 64 * 32 + 32 + 32 + 1;
    static constexpr unsigned discard_bit = 1u << 30;
    using Values = std::vector<std::pair<unsigned, float>>;

    void load(const float* weights) {
        for (int i = 0; i < weight_count; ++i)
            if (!std::isfinite(weights[i])) throw std::invalid_argument("Non-finite play weights");
        std::copy_n(weights, weight_count, w.data());
    }

    unsigned choose(State& s, int round_id, double total, double target, double next_target) const {
        return evaluate_all(s, round_id, total, target, next_target, nullptr);
    }

    // Optional per-action trace for differential tests. Selection follows
    // Python's itertools.combinations and first-max tie order.
    unsigned evaluate_all(State& s, int round_id, double total, double target, double next_target,
                          Values* trace) const {
        const int n = int(s.hand.size());
        if (n < 1 || n > 30 || s.hands <= 0 || total >= target || target <= 0)
            throw std::invalid_argument("Terminal or invalid observation");
        const bool discard = s.discards > 0 && s.deck_left > 0;
        const bool extra = next_target > 0;
        const auto& masks = subsets(n);
        std::vector<Result> results;
        results.reserve(masks.size());
        double best = -1;
        for (const auto& item : masks) {
            results.emplace_back(score(s, item.mask));
            const auto& r = results.back();
            if (r.supported) best = std::max(best, r.points);
        }
        if (best < 0) throw std::invalid_argument("No supported play");
        bool ids[73] = {};
        double chips = 0, mult = 0, factor = 0;
        for (const auto& j : s.jokers) {
            if (j.id >= 1 && j.id <= 72) ids[j.id] = true;
            chips += j.chips; mult += j.mult; factor += j.factor - 1;
        }
        const bool growth = ids[22] || ids[28] || ids[47] || ids[54] || ids[56] ||
                            ids[61] || ids[62] || ids[71];
        unsigned face_mask = 0;
        for (int i = 0; i < n; ++i) {
            const auto& c = s.hand[i];
            if (ids[31] || (c.number >= 11 && c.number <= 13 && c.buff != 8)) face_mask |= 1u << i;
        }

        // Features 20..52 are shared. Fold all except the three growing
        // attributes into the first layer once per possible round boundary.
        float common[53] = {};
        common[20] = float(std::log1p(target) / 13);
        common[21] = float(s.money / 50.);
        common[22] = float(s.deck_left / 52.);
        common[23] = float(s.jokers.size() / 5.);
        common[27] = float((round_id / 10000) / 6.);
        common[28] = float(best / target);
        common[29] = float(extra);
        for (int i = 4; i <= 12; ++i) common[26+i] = float(s.levels[i] / 5.);
        constexpr int features[] = {18,20,22,23,24,29,31,34,36,42,54,56,62,71};
        for (int i = 0; i < 14; ++i) common[39+i] = float(ids[features[i]]);
        float normal[64] = {}, boundary[64] = {};
        project(normal, common, 20, 53);
        if (extra) {
            common[20] = float(std::log1p(next_target) / 13);
            common[22] = 1;
            common[28] = common[29] = 0;
            project(boundary, common, 20, 53);
        }
        using Held = std::array<float, 15>;
        std::vector<Held> retained(masks.size());
        for (size_t i = 0; i < masks.size(); ++i) {
            if (discard || (results[i].supported && results[i].points + total < target))
                held_features(s, masks[i].mask, retained[i].data());
        }

        // Keep the reduction scalar; np.argmax returns the first equal action.
        volatile float high = -std::numeric_limits<float>::infinity();
        unsigned chosen = 0;
        struct Win { float chips, mult, factor, value; };
        std::vector<Win> cache;
        if (trace) trace->clear();
        for (int drop = 0; drop <= int(discard); ++drop) {
            const int h = s.hands - !drop, d = s.discards - drop;
            for (size_t i = 0; i < masks.size(); ++i) {
                const auto& item = masks[i];
                const auto& r = results[i];
                if (!drop && !r.supported) continue;
                const double points = drop ? 0 : r.points;
                const bool win = points + total >= target;
                const double left = std::max(0., target - total - points) / target;
                const bool more = left > 0 && h > 0 && s.deck_left + n > item.count;
                const float reward = float(std::min(points, target - total) / target +
                                           (win ? 1 + .04 * (s.hands - 1) : 0));
                float scale = more ? float(left + 1 + .04 * (h - 1)) : 0;
                if (extra && (win || more)) scale += .77f;
                float q = reward;
                if (scale > 0) {
                    float c = float(chips / 300), m = float(mult / 100), f = float(factor / 5);
                    if (!drop && growth) {
                        c = float(c + float(r.dc) / 300.);
                        m = float(m + float(r.dm) / 100.);
                        f = float(f + float(r.df) / 5.);
                    }
                    if (drop && ids[22]) c = float(c + 5 * bit_count(face_mask & item.mask) / 300.);
                    if (win && ids[23] && s.discards >= 3) f += .06f;
                    if (win) {
                        // Winning rows lose their hand features and share a
                        // capped reward. Only equal growth triples can tie here.
                        size_t k = 0;
                        while (k < cache.size() && !(cache[k].chips == c && cache[k].mult == m &&
                                                     cache[k].factor == f)) ++k;
                        if (k == cache.size()) {
                            const float v = forward(boundary, nullptr, c, m, f);
                            cache.push_back({c, m, f, v});
                        }
                        q += .985f * scale / cache[k].value;
                    } else {
                        float x[20] = {h / 4.f, d / 4.f, float(left), float(left / std::max(h, 1)),
                                       item.count / 5.f};
                        std::copy_n(retained[i].data(), 15, x + 5);
                        q += .985f * scale / forward(normal, x, c, m, f);
                    }
                }
                const unsigned action = item.mask | (drop ? discard_bit : 0u);
                if (trace) trace->emplace_back(action, q);
                if (q > high) { high = q; chosen = action; }
            }
        }
        return chosen;
    }

private:
    std::array<float, weight_count> w{};
    struct Item { unsigned mask; int count; };

    static std::vector<Item> subsets(int n) {
        std::vector<Item> out;
        out.reserve(n <= 8 ? 218 : 640);
        for (int k = 1; k <= std::min(n, 5); ++k) {
            int a[5] = {0,1,2,3,4};
            for (;;) {
                unsigned mask = 0;
                for (int i = 0; i < k; ++i) mask |= 1u << a[i];
                out.push_back({mask,k});
                int j = k-1;
                while (j >= 0 && a[j] == n-k+j) --j;
                if (j < 0) break;
                ++a[j];
                for (int i = j+1; i < k; ++i) a[i] = a[i-1]+1;
            }
        }
        return out;
    }

    static int bit_count(unsigned x) {
#if defined(_MSC_VER) && defined(__AVX2__)
        return int(__popcnt(x));
#elif defined(__GNUC__)
        return __builtin_popcount(x);
#else
        int n = 0;
        for (; x; x &= x-1) ++n;
        return n;
#endif
    }

    static void held_features(const State& s, unsigned mask, float* v) {
        int freq[15] = {}, suits[4] = {}, max_freq = 0, pairs = 0, count = 0;
        unsigned ranks = 0;
        for (size_t i = 0; i < s.hand.size(); ++i) {
            if ((1u << i) & mask) continue;
            const auto& c = s.hand[i];
            const int rank = c.number == 1 ? 14 : c.number;
            ++count;
            if (c.buff != 8) {
                max_freq = std::max(max_freq, ++freq[rank]);
                pairs += freq[rank] == 2;
                ranks |= 1u << rank;
                if (c.buff == 3) { for (auto& suit : suits) ++suit; }
                else ++suits[c.suit-1];
            }
            v[6] += std::min(rank, 11) / 50.f;
            v[7] += c.number >= 11 && c.number <= 13;
            if (c.buff > 0 && c.buff <= 5) ++v[7+c.buff];
            v[13] += c.buff == 8;
            v[14] += c.edition >= 2;
        }
        ranks |= (ranks >> 13) & 2u;
        int run = 0;
        for (int i = 1; i <= 10; ++i) run = std::max(run, bit_count((ranks >> i) & 31));
        int first = 0, second = 0;
        for (int n : suits) {
            second = std::max(second, std::min(first, n));
            first = std::max(first, n);
        }
        v[0] = count / 10.f; v[1] = max_freq / 4.f; v[2] = pairs / 4.f;
        v[3] = run / 5.f; v[4] = second / 5.f; v[5] = first / 5.f;
    }

    template<int N>
    static void add(float* dest, const float* row, float x) {
#if defined(__AVX2__) && (defined(__FMA__) || defined(_MSC_VER))
        const __m256 t = _mm256_set1_ps(x);
        for (int i = 0; i < N; i += 8)
            _mm256_storeu_ps(dest+i, _mm256_fmadd_ps(t, _mm256_loadu_ps(row+i), _mm256_loadu_ps(dest+i)));
#else
        for (int i = 0; i < N; ++i) dest[i] += row[i] * x;
#endif
    }

    void project(float* dest, const float* x, int lo, int hi) const {
        for (int i = lo; i < hi; ++i)
            if (x[i]) add<64>(dest, w.data()+i*64, x[i]);
    }

    // Return the sigmoid denominator; the caller applies the same order of
    // reward, scale, discount, division and addition as Policy.predict().
    float forward(const float* common, const float* x, float c, float m, float f) const {
        const float* b0 = w.data()+53*64;
        const float* w1 = b0+64;
        const float* b1 = w1+64*32;
        const float* w2 = b1+32;
        float h[64], z[32] = {};
        std::copy_n(common, 64, h);
        if (x) project(h, x, 0, 20);
        if (c) add<64>(h, w.data()+24*64, c);
        if (m) add<64>(h, w.data()+25*64, m);
        if (f) add<64>(h, w.data()+26*64, f);
        for (int i = 0; i < 64; ++i) {
            float y = h[i]+b0[i];
            if (y > 0) add<32>(z, w1+i*32, y);
        }
        float value = 0;
        for (int i = 0; i < 32; ++i) value += std::max(0.f, z[i]+b1[i])*w2[i];
        value += w2[32];
        return 1.f + std::exp(-std::max(-40.f, std::min(40.f, value)));
    }
};
} // namespace rv
