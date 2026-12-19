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
    // Zero for historical runs. The unified model also values uncapped
    // finishing points, with a separate coefficient on the last round.
    float margin = 0, final_margin = 0;
    std::array<float,6> residual{};
    // Optional shared V3 feature block. The pointer is owned by the caller
    // for the duration of the arena call, like the sparse inventory rows.
    const float* tactical = nullptr;
    const float* readout = nullptr;
    bool preserve_chance = false;
    static constexpr int weight_count = 53 * 64 + 64 + 64 * 32 + 32 + 32 + 1;
    static constexpr unsigned discard_bit = 1u << 30;
    using Values = std::vector<std::pair<unsigned, float>>;
    struct Item { unsigned mask; int count; };

    // A hand's legal masks depend on its size alone. Do not rebuild all
    // combinations for every hypothetical continuation.
    static const std::vector<Item>& selections(int n) {
        if(n<1 || n>30) throw std::invalid_argument("bad selection width");
        static thread_local std::array<std::vector<Item>,31> memo;
        auto& masks=memo[n];
        if(masks.empty()) masks=subsets(n);
        return masks;
    }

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
                          Values* trace, std::vector<Result>* details=nullptr) const {
        const int n = int(s.hand.size());
        if (n < 1 || n > 30 || s.hands <= 0 || total >= target || target <= 0)
            throw std::invalid_argument("Terminal or invalid observation");
        const bool discard = s.discards > 0 && s.deck_left > 0;
        const bool extra = next_target > 0;
        const auto& masks = selections(n);
        std::vector<Result> results;
        results.reserve(masks.size());
        double best = -1;
        for (const auto& item : masks) {
            results.emplace_back(score(s, item.mask));
            const auto& r = results.back();
            if (r.supported && r.points>best) best=r.points;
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
        unsigned face_mask = 0, royals = 0, marked_mask = 0;
        for (int i = 0; i < n; ++i) {
            const auto& c = s.hand[i];
            if (ids[31] || (c.number >= 11 && c.number <= 13 && c.buff != 8)) face_mask |= 1u << i;
            if (c.buff != 8 && (c.number == 12 || c.number == 13)) royals |= 1u << i;
            if (c.buff != 0) marked_mask |= 1u << i;
        }
        const float need=float(1.-std::min(2.,best*s.hands/(target-total)));
        const float face_growth=float(ids[22] && !(ids[23] && s.discards==3) && extra);
        const bool can_win=best+total>=target;
        const float reserve=float((ids[23] && s.discards==3 && extra) ||
                                  (ids[36] && s.discards==2) || ids[24]);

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

        // A feature of the current public cards: the best score in each
        // remaining subset. No draw order or next action enters this table.
        std::vector<double> retained_score;
        if (readout && n <= 13) {
            const unsigned size=1u<<n;
            retained_score.resize(size);
            for(size_t i=0;i<masks.size();++i)
                if(results[i].supported) retained_score[masks[i].mask]=results[i].points;
            for(unsigned b=1;b<size;b<<=1)
                for(unsigned lo=0;lo<size;lo+=2*b)
                    for(unsigned j=lo;j<lo+b;++j)
                        retained_score[j+b]=std::max(retained_score[j+b],retained_score[j]);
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
                if (win && (extra ? margin : final_margin))
                    q += (extra ? margin : final_margin) * float(std::log1p(points / target));
                if (preserve_chance && !win) {
                    if (drop) {
                        const float pressure = float(std::max(0., 1.-best*s.hands/(target-total)));
                        q += pressure*residual[4] + retained[i][13]*residual[5];
                    } else if (!readout && s.hands==1 && discard) {
                        // Historical v2 benchmark only.
                        q -= 4.f;
                    } else {
                        q += residual[0]*float(points/std::max(1.,best)-1.);
                        q += residual[1]*float(r.dc/50.) + residual[2]*float(r.dm/10.)
                           + residual[3]*float(r.df/.3);
                    }
                }
                if (tactical) {
                    // These features enter before shortlisting. A discard that
                    // grows a persistent informant may otherwise never reach
                    // the attention block. The per-card ranks are public.
                    const auto* a=tactical;
                    if(drop) {
                        auto& held=retained[i];
                        const int faces=bit_count(face_mask & item.mask);
                        const float pressure=std::max(0.f,need);
                        q+=a[0]+a[1]*pressure+a[2]*reserve+a[3]*(s.hands==1)
                           +a[4]*(s.discards>=3)+a[5]*held[1]+a[6]*held[3]+a[7]*held[5]
                           +a[8]*item.count+a[9]*std::max(0.f,pressure-.25f)*item.count;
                        if (face_growth && s.hands>1) {
                            q+=a[10]+a[11]*faces+a[12]*item.count+a[13]*pressure;
                            if (can_win) q+=a[14]*float(std::log1p(best/target));
                        }
                        if(ids[35]) q+=a[15]*bit_count(royals & ~item.mask);
                        if(ids[25] && bit_count(marked_mask & item.mask)>=2) q+=a[16];
                        if(ids[30] || ids[28] || ids[61]) q+=a[17]*held[3];
                        if(ids[19]) q+=a[18]*held[5];
                    } else if(extra && (win || s.hands>1)) {
                        const float growth_bias=a[19]*float(r.dc/50.)+a[20]*float(r.dm/10.);
                        q+=growth_bias*(win?1.f:a[21]);
                        if(!win && s.hands>1 && !can_win)
                            q+=a[22]*float(points/std::max(1.,best)-1.)+a[23]*item.count;
                    }
                }
                if (readout) {
                    // Learned linear projection of the shared value trunk,
                    // observed points, growth and remaining resources. Every
                    // legal play/discard has the same finite-score path.
                    const auto* a=readout;
                    const double gap=target-total;
                    const double held=retained_score.empty()?0.:
                        retained_score[(retained_score.size()-1)^item.mask];
                    const float rel=float(points/std::max(1.,best));
                    const float keep=float(held/std::max(1.,best));
                    const float now=float(std::log1p(points/target));
                    const float next=float(std::log1p(held/target));
                    const float combined=float(std::log1p((points+held)/target));
                    const float covered=float(more && points+held>=gap);
                    const float growth_m=drop?0.f:float(r.dm/10.);
                    const float growth_c=drop?0.f:float(r.dc/50.);
                    const float growth_f=drop?0.f:float(r.df/.1);
                    const float end=float(!extra);
                    const float spare=float(h>0 && !win);
                    const float economy=std::clamp((25.f-s.money)/25.f,0.f,1.f);
                    const float stake=float(can_win);
                    q += a[0]*q + a[1]*drop + a[2]*win + a[3]*now
                        +a[4]*float(!win && !more) + a[5]*rel
                        +a[6]*float(s.hands==1)*rel + a[7]*end*now;
                    q += a[8]*spare*keep + a[9]*spare*next + a[10]*covered
                        +a[11]*covered*end + a[12]*spare*combined*end
                        +a[13]*float(drop)*keep + a[14]*float(drop)*covered
                        +a[15]*float(drop)*covered*end;
                    q += a[16]*growth_m*covered + a[17]*growth_c*covered
                        +a[18]*growth_f*covered + a[19]*economy*covered
                        +a[20]*stake*float(drop) + a[21]*stake*spare
                        +a[22]*float(drop)*item.count*.2f*end + a[23]*drop*end;
                    q += a[24]*float(ids[53] && !drop && r.kind==12)
                        +a[25]*float(ids[53] && !drop && r.kind==12 && s.previous_kind==12)
                        +a[26]*float(ids[55])*win + a[27]*float(ids[42])*spare
                        +a[28]*drop*float(ids[24]) + a[29]*drop*float(ids[36])
                        +a[30]*end*keep*spare + a[31]*stake*end*spare;
                }
                if (trace) trace->emplace_back(action, q);
                if (q > high) { high = q; chosen = action; }
            }
        }
        if (details) *details=std::move(results);
        return chosen;
    }

private:
    std::array<float, weight_count> w{};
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

public:
    // Both dense hand rows and sparse inventory rows enter this same trunk.
    float logit(const float* common, const float* x=nullptr, float c=0, float m=0, float f=0) const {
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
        return value;
    }

private:
    float forward(const float* common, const float* x, float c, float m, float f) const {
        const float value = logit(common, x, c, m, f);
        return 1.f + std::exp(-std::max(-40.f, std::min(40.f, value)));
    }
};
} // namespace rv
