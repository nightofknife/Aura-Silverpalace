#pragma once
#include "attention.hpp"
#include "strategy.hpp"
#include "play.hpp"
#include "redraw.hpp"

namespace rv {
constexpr int cards_phase = 3;
constexpr int play_op = 8, discard_op = 9;
inline int sku(Item x) {
    return !x.type ? 0 : x.id + (x.type == 1 ? 0 : x.type == 2 ? 72 : 81);
}

inline double following(const View& v, int ahead = 1) {
    const auto& room = game_data::rooms[v.level % 100 + (v.level / 100 == 1 ? 0 : 5)];
    return v.index + ahead > room.rounds ? 0 : room.targets[v.index + ahead - 1];
}

inline void describe_state(Sequence& seq, const View& v, int phase) {
    const State& s = v.s;
    const int role = v.level / 100;
    Token& cls = seq.add(1 + phase, 120 + role);
    auto* x = cls.x;
    x[0] = v.index / 24.f;
    x[1] = (v.length - v.index) / 24.f;
    x[2] = float(std::log1p(v.target) / 13.);
    x[3] = float(v.total / v.target);
    x[4] = s.hands * .25f;
    x[5] = s.discards * .25f;
    x[6] = std::min(40, s.money) / 25.f;
    x[7] = float(std::log1p(s.money) * .25);
    x[8] = v.limit * .2f;
    x[9] = float(s.jokers.size() * .2);
    x[10] = float(v.seals.size() * .5);
    x[11] = std::min(10, v.cost - 4) * .25f;
    x[12] = std::min(80, s.deck_left) / 52.f;
    x[13] = float(v.index == v.length);
    for (int j = 0; j < 3; ++j) {
        double t = following(v, j == 2 ? v.length - v.index : j + 1);
        x[14 + j] = float(std::log1p(t / v.target) * .5);
    }
    for (int j = 0; j < 9; ++j) {
        x[17 + j] = s.levels[4 + j] * .25f;
        x[26 + j] = s.deck_counts[j] / (j ? 10.f : 52.f);
    }
    State tmp = s;
    reset_counts(tmp, role, v.level);
    auto sample = profile(tmp, role);
    const auto meta = situation(v, sample);
    std::copy_n(meta.data() + 1, 3, x + 35);
    x[38] = float(std::log1p(std::exp(sample.mean) / v.target) * .5);
    x[39] = float(*std::max_element(sample.logpoints, sample.logpoints + 9) / 13.);
    x[40] = float(*std::min_element(sample.logpoints, sample.logpoints + 9) / 13.);
    x[41] = float(std::clamp(sample.chips * .05, -2., 2.));
    x[42] = float(std::clamp(sample.mult * .1, -2., 2.));
    x[43] = float(std::clamp(sample.factor * .3, -2., 2.));

    for (int i = 0; i < int(s.jokers.size()); ++i) {
        auto j = s.jokers[i];
        auto& t = seq.add(5, j.id);
        t.x[0] = i * .2f;
        t.x[1] = float(j.eternal);
        t.x[2] = float(j.chips / 300);
        t.x[3] = float(j.mult / 100);
        t.x[4] = float((j.factor - 1) * .25);
        t.x[5 + j.edition] = 1;
        t.x[11] = (int(s.jokers.size()) - i - 1) * .2f;
    }
    for (auto seal : v.seals)
        seq.add(6, sku(seal));
    if (phase == 0)
        for (auto item : v.offers)
            if (item.type) {
                auto& t = seq.add(7, sku(item));
                t.x[0] = item.price() * .2f;
                t.x[1] = float(item.eternal);
                t.x[2] = float(item.price() <= s.money);
                t.x[3 + item.type] = 1;
                t.x[7 + item.edition] = 1;
            }
    if (phase >= 2)
        for (int i = 0; i < int(s.hand.size()); ++i) {
            auto c = s.hand[i];
            auto& t = seq.add(8, 100 + c.number);
            t.x[0] = i * .1f;
            t.x[1] = score_detail::high(c) / 14.f;
            t.x[2 + c.suit] = 1;
            t.x[7 + c.buff] = 1;
            t.x[16 + c.edition] = 1;
            t.x[22] = float(c.extra / 50.);
        }
}

inline void describe_mask(Token& t, const State& s, unsigned mask) {
    int freq[15] = {}, suits[5] = {}, big = 0, flush = 0, stones = 0;
    for (int j = 0; j < int(s.hand.size()); ++j) {
        const auto c = s.hand[j];
        if (mask & (1u << j)) {
            if (j < 12) t.x[16 + j] = 1;
            t.x[28] += score_detail::high(c) * .02f;
            t.x[29] += float(c.buff != 0) * .3f;
            t.x[30] += float(c.edition > 1) * .3f;
            t.x[31] += float(c.buff == 8) * .5f;
            t.x[32] += float(c.number >= 11 && c.number <= 13) * .3f;
        } else if (c.buff == 8)
            ++stones;
        else {
            big = std::max(big, ++freq[c.number]);
            flush = std::max(flush, ++suits[c.suit]);
        }
    }
    t.x[33] = big * .25f;
    t.x[34] = flush * .2f;
    t.x[35] = stones * .5f;
    t.x[36] = score_detail::rv_pop(mask) * .2f;
}

inline void describe_option(Token& t, const View& v, const Option& o) {
    const auto m = o.move;
    if (m.op == PASS) return;
    if (m.op == USE) {
        t.id = float(sku(v.seals[m.slot]));
        describe_mask(t, v.s, m.mask);
        return;
    }
    if (m.op == BUY || m.op == REPLACE) {
        auto item = v.offers[m.slot];
        t.id = float(sku(item));
        t.x[18 + item.edition] = 1;
        t.x[24 + item.type] = 1;
        t.x[28] = item.price() * .2f;
        t.x[29] = float(item.eternal);
    } else if (m.op == REFRESH)
        t.x[28] = v.cost * .2f;
    else if (m.op == SELL_SEAL)
        t.id = float(sku(v.seals[m.slot]));
    if (m.op == SWAP) t.id = float(v.s.jokers[m.slot].id);
    if (m.op == REPLACE || m.op == SELL || m.op == SWAP) {
        const int i = m.op == SELL ? m.slot : m.other;
        auto j = v.s.jokers[i];
        t.other = float(j.id);
        t.x[30] = float(j.chips / 300.);
        t.x[31] = float(j.mult / 100.);
        t.x[32] = float((j.factor - 1) / 4.);
        t.x[33 + j.edition] = 1;
        t.x[39] = i * .2f;
    }
    for (auto e : o.f) {
        if (e.key < 18)
            t.x[e.key] = std::clamp(e.x, -4.f, 4.f);
        else if (e.key >= 180 && e.key <= 183)
            t.x[40 + e.key - 180] = e.x;
    }
}

struct Alternative {
    Move move;
    float prior = 0, logit = 0;
    double points = 0;
    int kind = 0;
    float rollout[8]{};
    unsigned hand() const { return unsigned(move.mask) | (move.op == discard_op ? PlayNet::discard_bit : 0); }
};

// Every legal action receives a score from the same first stage. Attention
// refines the highest-scoring actions regardless of move type or round.
struct Decision {
    Sequence seq;
    Alternative options[max_options];
    int count = 0;
    std::vector<Alternative> tail;
    template <class Value> std::vector<int> shortlist(int n, Value value, bool export_all) {
        std::vector<int> ids(n);
        std::iota(ids.begin(), ids.end(), 0);
        if (n > max_options) {
            std::partial_sort(ids.begin(), ids.begin() + max_options, ids.end(), [&](int i, int j) {
                return value(i) == value(j) ? i < j : value(i) > value(j);
            });
            if (!export_all) ids.resize(max_options);
            std::sort(ids.begin(), ids.begin() + max_options);
        }
        return ids;
    }
    float risk = 0, value = 0;
    int best() const {
        int b = 0;
        for (int i = 1; i < count; ++i)
            if (options[i].logit > options[b].logit) b = i;
        return b;
    }
    void infer(const Attention& net, float gain) {
        float output[max_options] = {};
        if (net.params) net.predict(seq, output, risk, value);
        for (int i = 0; i < count; ++i) {
            options[i].logit = options[i].prior + gain * output[i];
            if (!std::isfinite(options[i].logit)) throw std::runtime_error("Non-finite decision");
        }
    }
    void project_rollouts(const float* weights) {
        for (int i = 0; i < count; ++i) {
            auto& a = options[i];
            for (int j = 0; j < 8; ++j)
                a.logit += a.rollout[j] * weights[j];
            if (!std::isfinite(a.logit)) throw std::runtime_error("Non-finite rollout projection");
        }
    }
    void inventory(const View& v, int phase, const std::vector<Option>& opts, bool export_all) {
        describe_state(seq, v, phase);
        seq.first = seq.length;
        float high = opts[0].z;
        for (const auto& o : opts)
            high = std::max(high, o.z);
        auto ids = shortlist(int(opts.size()), [&](int i) { return opts[i].z; }, export_all);
        for (int i : ids) {
            const auto& o = opts[i];
            if (count == max_options) {
                tail.push_back({o.move, o.z - high, o.z - high});
                continue;
            }
            auto& t = seq.add(10 + o.move.op);
            describe_option(t, v, o);
            t.prior = o.z - high;
            t.x[15] += std::max(-2.f, t.prior * .2f);
            options[count++] = {o.move, t.prior, t.prior};
        }
    }

    void hand(View& v, const PlayNet& net, bool export_all, const DrawFeatures* draws,
              const float* projection) {
        PlayNet::Values values;
        net.evaluate_all(v.s, v.level * 100 + v.index, v.total, v.target, following(v), &values);
        if (draws)
            for (auto& [bits, q] : values) {
                if (!(bits & PlayNet::discard_bit)) continue;
                const auto& features = draws->at(bits ^ PlayNet::discard_bit);
                for (int j = 0; j < 10; ++j)
                    q += projection[j] * features[j];
            }
        describe_state(seq, v, cards_phase);
        seq.first = seq.length;
        auto& s = v.s;
        const int n = int(values.size());
        float high = values[0].second;
        for (auto x : values)
            high = std::max(high, x.second);
        auto ids = shortlist(n, [&](int i) { return values[i].second; }, export_all);
        for (int i : ids) {
            const auto [bits, q] = values[i];
            bool drop = bool(bits & PlayNet::discard_bit);
            const unsigned mask = bits & ~PlayNet::discard_bit;
            auto r = drop ? Result{} : score(s, mask);
            const float prior = (q - high) * 13.f;
            if (count == max_options) {
                tail.push_back(
                    {{drop ? discard_op : play_op, -1, -1, int(mask)}, prior, prior, r.points, r.kind});
                continue;
            }
            auto& t = seq.add(drop ? 19 : 18, drop ? 0 : 100 + r.kind);
            t.prior = prior;
            t.x[0] = std::clamp(t.prior * .2f, -3.f, 0.f);
            t.x[1] = std::clamp(q * .5f, -3.f, 3.f);
            t.x[2] = float(std::log1p(r.points / v.target));
            t.x[3] = float(v.total + r.points >= v.target);
            t.x[4] = float(std::min(1., r.points / (v.target - v.total)));
            t.x[5] = float(r.dc / 50.);
            t.x[6] = float(r.dm / 10.);
            t.x[7] = float(r.df / .3);
            t.x[8] = float(s.hands == 1);
            t.x[9] = float(!s.discards);
            t.x[10] = float(std::clamp((v.target - v.total - r.points) / v.target, -1., 1.));
            describe_mask(t, s, mask);
            options[count++] = {
                {drop ? discard_op : play_op, -1, -1, int(mask)}, t.prior, t.prior, r.points, r.kind};
        }
    }
};
} // namespace rv
