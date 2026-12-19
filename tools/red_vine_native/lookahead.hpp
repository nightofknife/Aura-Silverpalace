#pragma once
// Rollout observations for the shared policy, sampled from a public View.
// Each alternative gets the same simulated deals, independent of the real
// environment's seed, draw order and any subsequent UI observations.
namespace rv {
struct Search {
    int hand = 0, shop = 0, width = 4, depth = 1;
    float hand_gate = 0, shop_gate = 0;
    bool enabled() const { return hand || shop; }
    void load(const float* a) {
        if (!a) return;
        hand = int(a[0]);
        shop = int(a[1]);
        width = int(a[2]);
        hand_gate = a[3];
        shop_gate = a[4];
        depth = int(a[5]);
        if (hand < 0 || hand > 512 || shop < 0 || shop > 512 || width < 2 || width > 12 || hand_gate < 0 ||
            hand_gate > 1 || shop_gate < 0 || shop_gate > 1 || depth < 1 || depth > 24)
            throw std::invalid_argument("Invalid rollout budget");
    }
};

inline float sigmoid(float x) {
    return 1.f / (1.f + std::exp(-std::clamp(x, -30.f, 30.f)));
}

struct Lookahead {
    const Engine& net;
    const Search& config;

    // Reuse the dense and sparse first-stage scores for cheap continuations.
    // No additional model checkpoint or hidden state is consulted.
    Move fast_inventory(Game& g, int phase) const {
        auto v = observe(g);
        std::vector<Option> opts;
        if (phase == 2)
            seals(v, opts);
        else
            market(v, opts, phase == 1, true);
        if (opts.size() == 1) return {};
        net.joint.rank(opts, g.role);
        contextualize(v, opts, phase);
        int best = 0;
        for (int i = 0; i < int(opts.size()); ++i) {
            auto& o = opts[i];
            o.z += dot(o.f, net.strategy);
            if (o.z > opts[best].z) best = i;
        }
        return opts[best].move;
    }

    void shop(Game& g, Move m, unsigned draw_key) const {
        for (int step = 0; m.op != PASS && step < 64; ++step) {
            apply_inventory(g, m);
            m = fast_inventory(g, 0);
        }
        if (g.s.jokers.size() > 1) apply_inventory(g, fast_inventory(g, 1));
        // Buying a refresh changes the number of random numbers consumed.
        // Couple subsequent deals again so each choice sees the same draw.
        g.rng.seed(draw_key);
        g.next_round();
    }

    void finish_round(Game& g) const {
        for (int steps = 0; g.phase == 0 && steps < 32; ++steps) {
            while (!g.seals.empty() && g.phase == 0) {
                auto m = fast_inventory(g, 2);
                if (m.op == PASS) break;
                apply_inventory(g, m);
            }
            if (g.phase == 0)
                g.act(net.joint.choose(g.s, g.level * 100 + g.round_index, g.total, g.target, g.next_target));
        }
    }

    using Outcome = std::array<double, 6>;
    Outcome sample(Game& g, int phase, const Alternative& action, unsigned key) const {
        const int depth = phase == 0 ? std::min(config.depth, g.num_rounds - g.round_index + 1) : 1;
        double target = g.target;
        if (phase == 0)
            shop(g, action.move, key);
        else
            g.act(action.hand());
        Outcome o{};
        for (int k = 0; k < depth; ++k) {
            if (k) {
                target = g.target;
                shop(g, fast_inventory(g, 0), key + k * 0x3383ab51u);
            }
            finish_round(g);
            o[2] += std::log1p(g.total / target) / depth;
            o[3] += g.s.hands / (4. * depth);
            if (g.phase == 3 || g.phase == 0) break;
            o[1] += 1. / depth;
            if (g.phase == 2) break;
        }
        o[4] = std::log1p(g.s.money);
        if (g.phase == 2) o[0] = 1.;
        if (g.phase == 1) {
            Decision leaf;
            net.rank(observe(g), 0, leaf);
            o[0] = 1. - sigmoid(leaf.risk);
            o[5] = leaf.value;
        }
        return o;
    }

    int plan(const View& v, int phase, Decision& d, float* supervision = nullptr) const {
        const int samples = phase == 0 ? config.shop : phase == cards_phase ? config.hand : 0;
        if (!samples || d.count < 2 || sigmoid(d.risk) < (phase == 0 ? config.shop_gate : config.hand_gate))
            return 0;
        if (phase == cards_phase &&
            std::any_of(net.strategy + 590, net.strategy + 600, [](float x) { return x != 0; })) {
            const auto draws = draw_features(v, samples);
            if (!draws.empty()) {
                const bool export_all = !d.tail.empty();
                d = Decision{};
                net.rank(v, phase, d, export_all, &draws);
            }
        }
        std::array<int, max_options> order{};
        std::iota(order.begin(), order.begin() + d.count, 0);
        int n = std::min(config.width, d.count);
        std::partial_sort(order.begin(), order.begin() + n, order.begin() + d.count, [&](int i, int j) {
            return d.options[i].logit == d.options[j].logit ? i < j : d.options[i].logit > d.options[j].logit;
        });
        unsigned key = 0xe6591b87u;
        auto mix = [&](unsigned x) { key = (key ^ x) * 16777619u; };
        mix(v.level);
        mix(v.index);
        mix(phase);
        mix(v.s.money);
        mix(phase == 0 ? v.cost : 4);
        if (phase == cards_phase) {
            mix(v.s.hands);
            mix(v.s.discards);
            for (const auto& c : v.s.hand) {
                mix(c.number);
                mix(c.suit);
                mix(c.buff);
            }
        }
        for (auto j : v.s.jokers) {
            mix(j.id);
            mix(j.edition);
        }
        if (phase == 0)
            for (auto x : v.offers)
                mix(sku(x));
        Outcome sums[12]{};
        double squares[12]{};
        for (int j = 0; j < samples; ++j) {
            Game world(v.level, int(key + 0x9e3779b9u * unsigned(j)));
            world.sample_public(v.s, v.index, v.total, v.target, v.seals, v.offers, v.cost, phase == 0);
            Outcome ref{};
            for (int i = 0; i < n; ++i) {
                Game copy = world;
                auto x = sample(copy, phase, d.options[order[i]], key ^ ((j + 1) * 0xc17967afu));
                if (!i) ref = x;
                for (int k = 0; k < int(x.size()); ++k)
                    sums[i][k] += x[k] - ref[k];
                squares[i] += (x[0] - ref[0]) * (x[0] - ref[0]);
            }
        }
        if (supervision) {
            std::fill_n(supervision, max_options, -100.f);
            supervision[max_options] = float(order[0]);
        }
        for (int i = 0; i < n; ++i) {
            auto& a = d.options[order[i]];
            for (int k = 0; k < int(sums[i].size()); ++k)
                a.rollout[k] = float(sums[i][k] / samples);
            double mean = a.rollout[0];
            a.rollout[6] =
                float(std::sqrt(std::max(0., squares[i] / samples - mean * mean) / std::max(1, samples - 1)));
            a.rollout[7] = a.logit - d.options[order[0]].logit;
            if (supervision) supervision[order[i]] = a.rollout[0];
        }
        // No recommendation, winner or logit override comes from sampling.
        return n;
    }
};
} // namespace rv
