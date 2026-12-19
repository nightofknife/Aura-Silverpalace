#pragma once
// Context for the v3 residual policy. Only observations available before acting.
#include "market.hpp"
#include "play.hpp"

namespace rv {
constexpr int strategy_size = 4096;
constexpr int tactical_offset = 3300;
constexpr int tactical_size = 24;
inline const float* tactics(const float* weights) {
    if (!weights) return nullptr;
    auto first = weights + tactical_offset;
    return std::any_of(first, first + tactical_size, [](float x) { return x != 0; }) ? first : nullptr;
}
constexpr int meta_count = 16;
using Meta = std::array<float, meta_count>;

inline double strength(const Profile& p, int role) {
    // Log average of the combinations a normal hand can reasonably form.
    // Use both frequent pairs and the better of the held-out 5-card patterns.
    double simple = std::max(p.logpoints[6], p.logpoints[7]);
    double high = std::max({p.logpoints[2], p.logpoints[3], p.logpoints[4]});
    double flush = (role == 6 ? .75 : role == 5 ? .39 : .18);
    return (1. - flush) * (.25 * high + .60 * simple + .15 * p.logpoints[8]) + flush * p.logpoints[3];
}

inline Meta situation(const View& v, const Profile& p) {
    int role = v.level / 100;
    State round = v.s;
    reset_counts(round, role, v.level);
    int next = v.level % 100 + (role == 1 ? 0 : 5);
    const auto& room = game_data::rooms[next];
    double near = std::max(v.target, double(room.targets[std::min(v.index + 1, v.length - 1)]));
    double future = room.targets[v.length - 1];
    double power = strength(p, role) + std::log(std::max(1, round.hands));
    double gap = power - std::log(std::max(v.target, 1.));
    double ahead = power - std::log(near);
    int owned = int(v.s.jokers.size()), locked = 0;
    for (auto& j : v.s.jokers)
        locked += j.eternal;
    double left = v.length - v.index;
    bool cash = std::any_of(v.seals.begin(), v.seals.end(), [](Item item) { return item.id == 4; });
    return {1.f,
            float(std::clamp(gap, -2., 2.) * .5),
            float(std::clamp(ahead, -2., 2.) * .5),
            float(std::clamp(power - std::log(future), -6., 3.) / 5.),
            float(left / 20.),
            float(left <= 1),
            float(left == 0),
            float(v.index <= 5),
            float(std::min(35, v.s.money) / 30.),
            float(std::clamp((v.s.money - 24) / 25., 0., 2.)),
            float(owned == v.limit),
            float(owned < 2),
            float(locked / 3.),
            float(cash),
            float(std::min(2., (v.cost - 4) * .25)),
            float(v.index >= 12 && gap < .15)};
}

inline int family(const View& v, Move m) {
    switch (m.op) {
    case REFRESH:
        return 0;
    case BUY:
        return v.offers[m.slot].type;
    case REPLACE:
        return 4;
    case SELL:
        return 5;
    case SELL_SEAL:
        return 6;
    case SWAP:
        return 7;
    case USE:
        return 8;
    default:
        return 9;
    }
}

// All inventory candidates pass through the same feature projection.
inline void contextualize(const View& v, std::vector<Option>& opts, int phase) {
    if (opts.size() <= 1) return;
    State round = v.s;
    int role = v.level / 100;
    reset_counts(round, role, v.level);
    const auto old = profile(round, role);
    const bool last_triple = phase == 1 && nheld(round, 42) > 0;
    Profile last_profile;
    if (last_triple) {
        State last = round;
        last.hands = 1;
        last_profile = profile(last, role);
    }
    const Meta meta = situation(v, old);
    const double power = strength(old, role);
    double need = std::clamp(-2. * meta[1] + .2, -1., 1.);
    const double time = meta[4];
    // Joint economy and timing. Only public upgrades enter the proxy for
    // purchased drinks, since some level gains can also come from a play.
    int levels = 0;
    for (int k = 4; k <= 12; ++k)
        levels += std::max(0, round.levels[k] - 1);
    double drinks = std::min(2., levels * .1);
    const double runway = std::min(1., (v.length - v.index) / 5.);
    const double danger = std::clamp(.25 - 2. * meta[1], 0., 1.);
    const auto can_roll = [&](int money) {
        int rolls = 0;
        for (int cost = v.cost; cost < 12 && money >= cost + 6; money -= cost++)
            ++rolls;
        return rolls;
    };
    const int rolls = can_roll(v.s.money);
    const bool has_cash = meta[13] > 0;
    for (auto& o : opts) {
        const Move m = o.move;
        if (m.op == PASS) continue;
        const int f = family(v, m);
        for (int i = 0; i < meta_count; ++i)
            o.add(2048 + f * meta_count + i, meta[i] * .5);
        o.add(2200 + f * 6 + role - 1, .5);
        if (phase == 2) {
            int id = v.seals[m.slot].id;
            o.add(2260 + id, need * .45);
            o.add(2280 + id, time * .45);
            if (id == 4) {
                o.add(2300, v.s.money < 5);
                o.add(2301, std::min(1., v.s.money / 15.));
            }
            continue;
        }
        bool buy = m.op == BUY || m.op == REPLACE;
        Item item = buy ? v.offers[m.slot] : Item{};
        int sale = m.op == REPLACE ? m.other : m.op == SELL ? m.slot : -1;
        int delta = buy ? -item.price() : m.op == REFRESH ? -v.cost : 0;
        if (sale >= 0) delta += inventory(v.s.jokers[sale]).sale();
        if (m.op == SELL_SEAL) delta += v.seals[m.slot].sale();
        // The sixth inventory slot and the lost play occur together on the
        // second deck. Reuse the public features in a conditional block so
        // optimizing scarce opening turns does not change the other decks.
        if (role == 2 && f <= 4) {
            int key = 500 + 8 * f;
            const int balance = v.s.money + delta;
            o.add(key, 1.);
            o.add(key + 1, v.index <= 4);
            o.add(key + 2, v.index <= 8);
            o.add(key + 3, danger);
            o.add(key + 4, meta[2]);
            o.add(key + 5, balance < 6);
            o.add(key + 6, balance >= 15 && v.cost == 4);
            o.add(key + 7, std::min(3, rolls) / 3.);
        }
        if (delta) {
            int balance = v.s.money + delta;
            const int key = 3340 + f * 16;
            o.add(key, runway);
            o.add(key + 1, danger);
            o.add(key + 2, drinks);
            o.add(key + 3, std::min(3, rolls) * .33);
            o.add(key + 4, (can_roll(balance) - rolls) * .5);
            o.add(key + 5, (balance < 6 && v.s.money >= 6 && danger));
            o.add(key + 6, danger * (balance < 9));
            o.add(key + 7, danger * (balance >= v.cost + 6));
            o.add(key + 8, std::clamp((balance - 25) * .1, -1., 1.) * runway);
            o.add(key + 9, runway * (balance >= 25));
            o.add(key + 10, runway * (v.cost > 4));
            o.add(key + 11, runway * (v.s.money < 16));
            o.add(key + 12, has_cash * runway * delta * .15);
            o.add(key + 13, nheld(v.s, 43) * drinks * .5);
            o.add(key + 14, nheld(v.s, 58) * .5);
            o.add(key + 15, meta[2] * (v.s.money < 20));
            o.add(2310 + f * 5, balance < 10 && time > .1);
            o.add(2311 + f * 5, balance < v.cost && need > 0);
            o.add(2312 + f * 5, balance >= 25);
            o.add(2313 + f * 5, std::min(balance, 25) / 25. * need);
            o.add(2314 + f * 5, delta * .12 * time);
            o.add(2358,
                  std::clamp((balance - 25) / 10., -1., 1.) - std::clamp((v.s.money - 25) / 10., -1., 1.));
        }
        if (m.op == REFRESH) {
            const float expense = v.cost * .1f;
            o.add(584, expense * expense);
            o.add(585, expense * expense * expense);
            o.add(586, expense);
            o.add(587, expense * danger);
            o.add(588, double(v.cost) / std::max(1, v.s.money));
            o.add(589, expense * nheld(v.s, 58));
            for (auto j : v.s.jokers)
                o.add(2360 + j.id, need * .3);
            o.add(2435, (v.s.money - v.cost >= v.cost + 1));
            o.add(2436, need * meta[14]);
            continue;
        }
        if (m.op == SELL_SEAL) continue;
        if (item.type == 3) {
            o.add(2440 + item.id, need * .6);
            o.add(2460 + item.id, meta[8]);
            o.add(2480 + item.id, meta[6]);
            o.add(2500 + item.id, meta[7]);
            continue;
        }
        State s = round;
        if (sale >= 0) s.jokers.erase(s.jokers.begin() + sale);
        if (item.type == 1) s.jokers.push_back(fresh(item));
        if (item.type == 2) {
            int k = game_data::planet[item.id];
            ++s.levels[k];
            o.add(2520 + k, std::min(6, s.levels[k]) / 6.);
            o.add(2535 + k, (s.levels[k] <= 2));
            o.add(2550 + k, need * .7);
        }
        if (m.op == SWAP) std::swap(s.jokers[m.slot], s.jokers[m.other]);
        reset_counts(s, role, v.level);
        const auto cur = profile(s, role);
        double diff = strength(cur, role) - power;
        const double gap = power + std::log(std::max(1, round.hands)) - std::log(v.target);
        double gain = diff + std::log(std::max(1, s.hands) / double(std::max(1, round.hands)));
        o.add(2570, diff);
        o.add(2571, diff * need);
        o.add(2572, diff * time);
        o.add(2573, std::min(.15, gap + gain) - std::min(.15, gap));
        o.add(2574, gain);
        o.add(2575, gain * meta[6]);
        o.add(2576, gain * meta[7]);
        o.add(2577, gain * std::max(0.f, meta[3]));
        if (role == 2 && buy) {
            o.add(540, gain);
            o.add(541, gain * (v.index <= 5));
            o.add(542, gain * danger);
            o.add(543, gain * (v.s.money + delta < 8));
            o.add(544, std::min(0., gap + gain) - std::min(0., gap));
            o.add(545, item.eternal);
            o.add(546, item.eternal * meta[10]);
            o.add(547, item.edition > 1);
            o.add(548, (cur.chips - old.chips) * runway);
            o.add(549, (cur.mult - old.mult) * runway);
            o.add(550, (cur.factor - old.factor) * runway);
            o.add(551, v.s.jokers.size() <= 1);
        }
        if (m.op == SWAP) {
            // A distant exchange costs 2*distance-1 adjacent panel moves.
            // Compare all nine hands and the final-play triple separately.
            double worst = 0, best = 0, last_gain = 0;
            auto compare = [&](const Profile& a, const Profile& b) {
                for (int k = 0; k < 9; ++k) {
                    double diff = b.logpoints[k] - a.logpoints[k];
                    worst = std::min(worst, diff);
                    best = std::max(best, diff);
                }
            };
            compare(old, cur);
            if (last_triple) {
                s.hands = 1;
                const auto last = profile(s, role);
                compare(last_profile, last);
                last_gain = strength(last, role) - strength(last_profile, role);
            }
            o.add(4070, best == 0 && worst == 0);
            o.add(4071, last_gain);
            o.add(4072, 2 * std::abs(m.slot - m.other) - 1);
            o.add(4073, worst);
            o.add(4074, best);
            continue;
        }
        for (int k = 0; k < 9; ++k) {
            double change = cur.logpoints[k] - old.logpoints[k];
            o.add(2580 + 3 * k, .35 * change);
            o.add(2581 + 3 * k, .35 * change * need);
            o.add(2582 + 3 * k, .35 * change * time);
        }
        const auto asset = [&](const Joker& j, double sign) {
            o.add(2610 + j.id, .4 * sign * need);
            o.add(2690 + j.id, .5 * sign * meta[7]);
            o.add(2770 + j.id, .5 * sign * meta[10]);
            o.add(2850 + j.id, .4 * sign * meta[6]);
            o.add(2930 + j.id, .5 * sign * (j.eternal ? 1. : 0.));
            o.add(3010 + j.id,
                  .4 * sign * std::min(1., j.chips / 250. + j.mult / 100. + (j.factor - 1) / 2.));
            o.add(3500 + j.id, .45 * sign * std::min(1., v.index / 12.) * runway);
            o.add(3580 + j.id, .45 * sign * (runway < .5));
            o.add(3660 + j.id, .45 * sign * (j.edition > 1));
            o.add(3740 + j.id, .45 * sign * (v.s.money < 15));
            o.add(3820 + j.id, .45 * sign * danger);
            o.add(3900 + j.id, .45 * sign * drinks);
            o.add(3980 + j.id, .45 * sign * (role == 2) * danger);
            if (j.id == 42) o.add(4060, sign / (1. + round.hands));
            if (j.id == 43) o.add(4061, sign * drinks * runway);
            if (j.id == 58) o.add(4062, sign * std::min(1., rolls / 3.));
        };
        if (sale >= 0) asset(v.s.jokers[sale], -1.);
        if (item.type == 1) asset(s.jokers.back(), 1.);
        for (const auto& j : v.s.jokers) {
            if (item.type == 2) o.add(3100 + j.id, .2);
            if (m.op == REPLACE) o.add(3180 + j.id, .2);
        }
    }
}
} // namespace rv
