#pragma once
// Native environment shared by on-policy learning, offline evaluation and
// live action ranking. Included by learn.cpp after the legacy ABI.
#include <cstring>

namespace rv {
constexpr int sample_stride = (1 + token_limit) * token_width;
constexpr int event_width = 10;
constexpr int model_size = JointNet::size + strategy_size + Attention::weights;
inline void validate_view(const View& v) {
    const int role = v.level / 100, difficulty = v.level % 100;
    if (role < 1 || role > 6 || difficulty < 1 || difficulty > (role == 1 ? 8 : 3) ||
        v.length != game_data::rooms[difficulty + (role == 1 ? 0 : 5)].rounds || v.index < 1 ||
        v.index > v.length || v.target <= 0 || v.s.jokers.size() > 11 || v.s.hand.size() > 22 ||
        v.seals.size() > 2 || v.s.deck_left < 0 || v.s.deck_left > 256 || v.s.exposed.size() > 256)
        throw std::invalid_argument("bad public state");
    for (auto j : v.s.jokers)
        if (j.id < 1 || j.id > 72 || j.edition < 1 || j.edition > 5)
            throw std::invalid_argument("bad informant");
    for (auto cards : {&v.s.hand, &v.s.exposed})
        for (auto c : *cards)
            if (c.number < 1 || c.number > 14 || c.suit < 1 || c.suit > 4 || c.buff < 0 || c.buff > 8 ||
                c.edition < 0 || c.edition > 5)
                throw std::invalid_argument("bad card");
    for (auto it : v.offers)
        if (it.type) it.price();
    for (auto it : v.seals)
        if (it.type != 3 || it.id < 1 || it.id > 18) throw std::invalid_argument("bad seal");
}

struct Engine {
    JointNet joint;
    const float* strategy = nullptr;
    Attention attention;
    float gain = 1;
    void init(const float* weights, int size, float scale) {
        if (size != model_size || !weights) throw std::invalid_argument("wrong network size");
        joint.init(weights);
        strategy = weights + JointNet::size;
        joint.tactical = tactics(strategy);
        joint.readout = strategy + 552;
        attention.params = scale == 0 ? nullptr : strategy + strategy_size;
        gain = scale;
    }
    void rank(View v, int phase, Decision& d, bool export_all = false,
              const DrawFeatures* draws = nullptr) const {
        if (phase < 0 || phase > cards_phase) throw std::invalid_argument("phase");
        // The table observes no shop refresh cost. Match a live Campaign.
        if (phase >= 2) v.cost = 4;
        if (phase == cards_phase) {
            d.hand(v, joint, export_all, draws, strategy + 590);
        } else {
            std::vector<Option> opts;
            if (phase == 2)
                seals(v, opts);
            else {
                v.total = 0;
                reset_counts(v.s, v.level / 100, v.level);
                v.s.hand.clear();
                v.s.deck_left = 0;
                market(v, opts, phase == 1, true);
            }
            joint.rank(opts, v.level / 100);
            contextualize(v, opts, phase);
            for (auto& o : opts)
                o.z += dot(o.f, strategy);
            d.inventory(v, phase, opts, export_all);
        }
        d.infer(attention, gain);
    }
    void refine(Decision& d, int phase) const {
        d.project_rollouts(strategy + (phase == cards_phase ? 4080 : 4088));
    }
};

inline void apply_inventory(Game& g, Move a) {
    switch (a.op) {
    case PASS:
        break;
    case REFRESH:
        g.refresh();
        break;
    case BUY:
        g.buy(a.slot);
        break;
    case SELL:
        g.sell(a.slot);
        break;
    case SELL_SEAL:
        g.sell_seal(a.slot);
        break;
    case REPLACE:
        g.sell(a.other);
        g.buy(a.slot);
        break;
    case SWAP:
        std::swap(g.s.jokers.at(a.slot), g.s.jokers.at(a.other));
        break;
    case USE:
        g.use(a.slot, a.mask);
        break;
    default:
        throw std::runtime_error("not an inventory action");
    }
}

} // namespace rv
#include "lookahead.hpp"
namespace rv {

inline int soft_sample(Decision& d, std::mt19937& rng, float temp, float& logp) {
    const float mx = d.options[d.best()].logit;
    float probs[max_options], sum = 0;
    for (int i = 0; i < d.count; ++i)
        sum += (probs[i] = std::exp((d.options[i].logit - mx) / temp));
    float u = std::generate_canonical<float, 24>(rng) * sum;
    int i = 0;
    while (i + 1 < d.count && (u -= probs[i]) > 0)
        ++i;
    logp = (d.options[i].logit - mx) / temp - std::log(sum);
    return i;
}

struct Episode {
    const Engine& net;
    int* stats;
    double* scores;
    float* samples;
    int quota;
    int seen = 0;
    bool reorder = true;
    int force_phase = -1, first_choice = -1;
    Search search;
    std::mt19937 choices, reservoir;
    float temperature;
    std::array<double, 25> returns{};
    Episode(const Engine& net, int* stats, double* scores, float* samples, int quota, unsigned seed,
            float temperature)
        : net(net), stats(stats), scores(scores), samples(samples), quota(quota), choices(seed),
          reservoir(seed ^ 0x91974u), temperature(temperature) {}

    void save(const Decision& d, int phase, int round, int choice, float logp, const float* labels) {
        if (!quota || d.count <= 1) return;
        int i = seen++;
        if (i >= quota) i = std::uniform_int_distribution<int>(0, i)(reservoir);
        if (i >= quota) return;
        auto* row = samples + i * sample_stride;
        row[0] = float(d.seq.length);
        row[1] = float(d.seq.first);
        row[2] = float(choice);
        row[3] = float(phase);
        row[4] = float(round);
        row[5] = logp;
        row[6] = d.risk;
        row[7] = d.value;
        row[8] = temperature;
        // Rollout supervision is only part of the training header. None of
        // these labels are copied into the sequence consumed by the model.
        static_assert(14 + max_options + 1 <= token_width);
        if (labels) std::copy_n(labels, max_options + 1, row + 14);
        std::memcpy(row + token_width, d.seq.rows, sizeof(Token) * d.seq.length);
    }

    Alternative decide(Game& g, int phase) {
        Decision d;
        auto v = observe(g);
        const bool forced = first_choice >= 0 && phase == force_phase;
        // A supplied first move exists only in offline counterfactual
        // training. Resolve the exported row, including a low-scoring tail.
        net.rank(v, phase, d, forced);
        float labels[max_options + 1];
        int planned = 0;
        if (!forced && search.enabled()) {
            planned = Lookahead{net, search}.plan(v, phase, d, quota ? labels : nullptr);
            if (planned) {
                int initial = d.best();
                net.refine(d, phase);
                ++stats[13];
                stats[14] += d.best() != initial;
            }
        }
        float logp = 0;
        int i = forced            ? first_choice
                : temperature > 0 ? soft_sample(d, choices, temperature, logp)
                                  : d.best();
        if (i < 0 || i >= d.count + int(d.tail.size())) throw std::invalid_argument("unknown replay action");
        if (forced) first_choice = -1;
        if (!search.enabled() || planned) save(d, phase, g.round_index, i, logp, planned ? labels : nullptr);
        auto picked = i < d.count ? d.options[i] : d.tail[i - d.count];
        if (phase == cards_phase)
            ++stats[picked.move.op == discard_op ? 3 : 2];
        else
            ++stats[4 + picked.move.op];
        return picked;
    }

    void shop(Game& g) {
        for (int k = 0;; ++k) {
            if (k >= 64) throw std::runtime_error("shop action limit");
            Move a = decide(g, 0).move;
            if (a.op == PASS) break;
            apply_inventory(g, a);
        }
        if (reorder && g.s.jokers.size() > 1) apply_inventory(g, decide(g, 1).move);
        g.next_round();
    }
    void run(int level, int seed, const View* root = nullptr) {
        Game g(level, seed);
        if (root) {
            if (level != root->level) throw std::invalid_argument("root level mismatch");
            g.sample_public(root->s, root->index, root->total, root->target, root->seals, root->offers,
                            root->cost, force_phase == 0);
        }
        for (;;) {
            if (g.phase == 1) shop(g);
            const int rid = g.round_index;
            const double target = g.target;
            int actions = 0;
            while (g.phase == 0) {
                if (++actions > 32) throw std::runtime_error("round action limit");
                while (!g.seals.empty() && g.phase == 0) {
                    Move a = decide(g, 2).move;
                    if (a.op == PASS) break;
                    apply_inventory(g, a);
                }
                if (g.phase != 0) break;
                auto a = decide(g, cards_phase);
                double before = g.total;
                g.act(a.hand());
                scores[0] += g.total - before;
                scores[1] = std::max(scores[1], g.total - before);
                scores[2] = g.total;
            }
            bool won = g.phase != 3;
            stats[0] += won;
            stats[1] = g.phase == 2;
            stats[12] = rid;
            returns[rid] = std::log(std::clamp(g.total / target, .05, 10.)) + .14 * g.s.hands;
            if (g.phase != 1) break;
        }
        if (!quota) return;
        stats[13] = std::min(seen, quota);
        stats[14] = seen;
        double norm[26] = {};
        for (int i = stats[12]; i >= 1; --i) {
            norm[i] = 1. + .85 * norm[i + 1];
            if (i < stats[12]) returns[i] += .85 * returns[i + 1];
        }
        for (int i = 0; i < stats[13]; ++i) {
            auto* row = samples + i * sample_stride;
            const int r = int(row[4]);
            row[9] = float(!stats[1]);
            row[10] = float(returns[r] / norm[r]);
            row[11] = float(stats[12] - r);
            row[12] = float(seen) / stats[13];
            row[13] = float(level);
        }
    }
};
} // namespace rv

// All buffers are caller-owned; disjoint output per episode, independent RNG
// streams for action sampling, logging, and environment transitions.
EXPORT int arena_batch(const float* weights, int size, const int* jobs, int count, int threads, int key,
                       float temperature, float gain, int quota, float* samples, int* stats, double* scores,
                       char* error, int reorder, const float* config, const double* data, int length,
                       int phase, int choice) {
    if (count <= 0 || threads < 1 || threads > 64 || quota < 0 || quota > 256 || (quota && !samples) ||
        temperature < 0 || !scores || !stats || !jobs || !error)
        return -1;
    try {
        Engine net;
        net.init(weights, size, gain);
        Search search;
        search.load(config);
        if (search.enabled() && temperature > 0) return -1;
        View root;
        if (data) {
            if (quota || temperature > 0 || (phase != 0 && phase != cards_phase)) return -1;
            root = read_view(data, length);
            validate_view(root);
            if (phase == cards_phase && !root.seals.empty() && choice >= 0) return -1;
        }
        std::vector<std::thread> pool;
        std::mutex lock;
        std::string problem;
        for (int k = 0; k < threads; ++k)
            pool.emplace_back([&, k] {
                for (int i = k; i < count; i += threads) {
                    try {
                        unsigned seed = unsigned(jobs[2 * i + 1]) ^ unsigned(key) * 0xe612448bu;
                        float* block = quota ? samples + size_t(i) * quota * sample_stride : nullptr;
                        Episode episode(net, stats + i * stats_size, scores + 3 * i, block, quota, seed,
                                        temperature);
                        episode.reorder = reorder != 0;
                        episode.search = search;
                        episode.force_phase = data ? phase : -1;
                        episode.first_choice = data ? choice : -1;
                        episode.run(jobs[2 * i], jobs[2 * i + 1], data ? &root : nullptr);
                    } catch (const std::exception& e) {
                        stats[stats_size * i + 15] = 1;
                        std::lock_guard<std::mutex> guard(lock);
                        if (problem.empty())
                            problem = std::to_string(jobs[i * 2]) + ":" + std::to_string(jobs[i * 2 + 1]) +
                                      " " + e.what();
                    }
                }
            });
        for (auto& th : pool)
            th.join();
        if (!problem.empty()) throw std::runtime_error(problem);
        return 0;
    } catch (const std::exception& e) {
        std::snprintf(error, 512, "%s", e.what());
        return -1;
    }
}

EXPORT int arena_draw_features(const double* data, int length, int samples, float* out, int capacity) {
    if (!data || !out || samples < 1 || samples > 512) return -1;
    try {
        const auto v = read_view(data, length);
        validate_view(v);
        auto rows = draw_features(v, samples);
        if (int(rows.size()) > capacity) return -1;
        for (size_t i = 0; i < rows.size(); ++i)
            std::copy_n(rows[i].data(), 10, out + i * 10);
        return int(rows.size());
    } catch (...) {
        return -1;
    }
}

EXPORT int arena_decide(const float* weights, int size, const double* data, int length, int phase, float gain,
                        double* result, int capacity, float* trace, const float* config, float* projection) {
    try {
        if (!result || !data || capacity < max_options) return -1;
        Engine net;
        net.init(weights, size, gain);
        auto v = read_view(data, length);
        validate_view(v);
        Decision d;
        net.rank(v, phase, d, true);
        Search search;
        search.load(config);
        if (search.enabled() && Lookahead{net, search}.plan(v, phase, d)) net.refine(d, phase);
        for (int i = 0; i < d.count; ++i) {
            auto& a = d.options[i];
            if (projection) std::copy_n(a.rollout, 8, projection + 8 * i);
            auto* out = result + i * event_width;
            out[0] = a.move.op;
            out[1] = a.move.slot;
            out[2] = a.move.other;
            out[3] = a.move.mask;
            out[4] = a.logit;
            out[5] = a.points;
            out[6] = a.kind;
            out[7] = a.prior;
            out[8] = d.risk;
            out[9] = d.value;
        }
        if (trace) {
            trace[0] = float(d.seq.length);
            trace[1] = float(d.seq.first);
            std::memcpy(trace + token_width, d.seq.rows, d.seq.length * sizeof(Token));
        }
        // Report the complete first-stage distribution to the UI. Both
        // stages use the same top logit as origin, so relative first-stage
        // scores remain comparable to the refined group.
        int n = d.count;
        const float origin = d.options[d.best()].logit;
        for (const auto& a : d.tail) {
            if (n >= capacity) return -1;
            auto* out = result + (n++) * event_width;
            out[0] = a.move.op;
            out[1] = a.move.slot;
            out[2] = a.move.other;
            out[3] = a.move.mask;
            out[4] = double(origin) + a.prior;
            out[5] = a.points;
            out[6] = a.kind;
            out[7] = a.prior;
            out[8] = d.risk;
            out[9] = d.value;
        }
        return n;
    } catch (...) {
        return -1;
    }
}
