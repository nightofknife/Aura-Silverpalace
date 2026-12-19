#pragma once
// Offline simulator only. Public state mirrors red_vine/score.py and env.py.
#include <algorithm>
#include <cmath>
#include <random>
#include <vector>
#ifdef _MSC_VER
#include <intrin.h>
#endif

namespace rv {

struct Card {
    int number = 0, suit = 0, buff = 0, edition = 0, seal = 0;
    double buff_value = 0, extra = 0;
};
struct Joker {
    int id = 0, edition = 1;
    double chips = 0, mult = 0, factor = 1;
    bool eternal = false;
};
struct State {
    std::vector<Card> hand;
    std::vector<Card> exposed; // already played or discarded in this round
    std::vector<Joker> jokers;
    int levels[13] = {}, played[13] = {}, deck_counts[9] = {};
    int hands = 4, discards = 4, money = 0, deck_left = 0, marked_played = 0, previous_kind = 0;
};
struct Result {
    int kind = 0;
    double points = 0, dc = 0, dm = 0, df = 0;
    bool supported = true;
};

// Null RNG previews without mutating any input. With an RNG, apply scoring
// side effects only. Caller handles hand decrement, replacing selected cards
// and maintaining deck_counts. Destroyed cards have number == 0.
inline Result score(State& s, unsigned mask, std::mt19937* rng = nullptr);

} // namespace rv


namespace rv {
namespace score_detail {

#ifdef _MSC_VER
inline int rv_pop(unsigned bits) { return int(__popcnt(bits)); }
inline int rv_low(unsigned bits) {
    unsigned long index;
    _BitScanForward(&index, bits);
    return int(index);
}
inline int rv_top(unsigned bits) {
    unsigned long index;
    _BitScanReverse(&index, bits);
    return int(index);
}
#else
inline int rv_pop(unsigned bits) { return __builtin_popcount(bits); }
inline int rv_low(unsigned bits) { return __builtin_ctz(bits); }
inline int rv_top(unsigned bits) { return 31 - __builtin_clz(bits); }
#endif

inline int high(const Card& c) { return c.number == 1 ? 14 : c.number; }
inline int level(const State& s, int k) { return s.levels[k] ? s.levels[k] : 1; }

inline bool run(unsigned ranks, int need, bool gaps) {
    if (rv_pop(ranks) < need) return false;
    if (ranks & (1u << 14)) ranks |= 2u;  // A can also precede 2
    unsigned ends = ranks;
    for (int i = 1; i < need; ++i)
        ends = ranks & ((ends << 1) | (gaps ? ends << 2 : 0u));
    return ends != 0;
}

inline void edition(int e, double& chips, double& mult) {
    if (e == 2) chips += 50;
    else if (e == 3) mult += 10;
    else if (e == 4) mult *= 1.5;
}

inline bool roll(std::mt19937* rng, double probability) {
    return rng && (*rng)() < probability * 4294967296.0;
}

} // namespace score_detail

inline Result score(State& s, unsigned mask, std::mt19937* rng) {
    using namespace score_detail;
    Result out;
    const int size = rv_pop(mask);
    if (!size || size > 5 || s.hand.size() > 32 ||
        (s.hand.size() < 32 && (mask >> s.hand.size()))) {
        out.supported = false;
        return out;
    }
    bool splash = false, merge = false, gaps = false, faces = false;
    int need = 5, replay_face = 0, replay_odd = 0, replay_even = 0;
    for (const Joker& j : s.jokers) {
        if (j.id < 1 || j.id > 72 || j.edition < 0 || j.edition > 5) out.supported = false;
        switch (j.id) {
            case 15: splash = true; break;
            case 18: need = 4; break;
            case 20: merge = true; break;
            case 26: ++replay_odd; break;
            case 27: ++replay_even; break;
            case 29: gaps = true; break;
            case 31: faces = true; break;
            case 34: ++replay_face; break;
        }
    }

    // Groups are bit sets of displayed hand positions. Wilds still have a rank.
    unsigned groups[15] = {}, ranks = 0, stones = 0, marked = 0;
    int suits[5] = {}, wild = 0, max_suit = 0, largest = 0, pairs = 0;
    for (unsigned left = mask; left; left &= left - 1) {
        int i = rv_low(left);
        const auto& c = s.hand[i];
        if (c.seal || c.buff < 0 || c.buff > 8 || c.edition < 0 || c.edition > 5 ||
            (c.buff != 8 && (c.number < 1 || c.number > 14 || c.suit < 1 || c.suit > 4))) {
            out.supported = false;
            return out;
        }
        if (c.buff) marked |= 1u << i;
        if (c.buff == 8) {
            stones |= 1u << i;
            continue;
        }
        int r = high(c);
        ranks |= 1u << r;
        groups[r] |= 1u << i;
        int count = rv_pop(groups[r]);
        largest = std::max(largest, count);
        pairs += count == 2;
        if (c.buff == 3) ++wild;
        else max_suit = std::max(max_suit, ++suits[merge ? (c.suit + 1)/2 : c.suit]);
    }
    max_suit += wild;
    const bool flush = max_suit >= need, straight = run(ranks, need, gaps);
    int kind;
    if (straight && flush) kind = 4;
    else if (largest >= 4) kind = 5;
    else if (largest == 3 && pairs == 2) kind = 6;
    else if (flush) kind = 7;
    else if (straight) kind = 8;
    else if (largest == 3) kind = 9;
    else if (largest == 2) kind = pairs == 2 ? 10 : 11;
    else kind = 12;
    out.kind = kind;
    if (largest == 5 || (kind == 6 && max_suit == 5)) out.supported = false;
    if (!out.supported) return out;

    unsigned active = mask;
    if (!splash && ranks) {
        if (need==4 && size==5 && !stones && (kind==4 || kind==7 || kind==8)) {
            active=0;
            if(straight) {
                active=mask;
                if(rv_pop(ranks)==5) {
                    unsigned removable=0;
                    for(unsigned u=ranks;u;u&=u-1) {
                        unsigned bit=u&-u;
                        if(run(ranks^bit,4,gaps)) removable|=bit;
                    }
                    if(rv_pop(removable)==1) active&=~groups[rv_low(removable)];
                }
            }
            if(flush) for(unsigned u=mask;u;u&=u-1) {
                const int i=rv_low(u);
                const auto& c=s.hand[i];
                if(c.buff==3 || suits[merge?(c.suit+1)/2:c.suit]+wild>=4)
                    active|=1u<<i;
            }
        } else if (kind == 12) active = stones | groups[rv_top(ranks)];
        else if (kind == 5 || kind >= 9) {
            active = stones;
            for (unsigned bits = ranks; bits; bits &= bits - 1) {
                unsigned group = groups[rv_low(bits)];
                if (rv_pop(group) == largest) active |= group;
            }
        }
    }
    constexpr int base[9][4] = {
        {100, 40, 10, 5}, {80, 40, 8, 4}, {60, 25, 6, 3},
        {50, 15, 6, 3}, {40, 30, 4, 3}, {40, 20, 3, 2},
        {40, 20, 2, 2}, {30, 15, 2, 2}, {10, 10, 1, 2}
    };
    const int* row = base[kind - 4];
    int early = 0;
    if (rng) for (const auto& j : s.jokers)
        if (j.id == 41) early += roll(rng, 0.25);
    const int lvl = score_detail::level(s, kind) + early;
    double chips = row[0] + row[1] * (lvl - 1);
    double mult = row[2] + row[3] * (lvl - 1);
    int earnings = 0, lucky = 0, lost_faces = 0;
    unsigned destroyed = 0;
    for (unsigned left = active; left; left &= left - 1) {
        int i = rv_low(left);
        const auto& c = s.hand[i];
        int n = c.buff == 8 ? 0 : high(c);
        bool face = faces || (n >= 11 && n <= 13);
        bool odd = n == 14 || (n >= 3 && n <= 9 && (n & 1));
        bool even = n >= 2 && n <= 10 && !(n & 1);
        int repeats = 1 + face * replay_face + odd * replay_odd + even * replay_even;
        double printed = (n == 0 ? 50 : n == 14 ? 11 : std::min(10, n)) + c.extra;
        for (int t = 0; t < repeats; ++t) {
            chips += printed;
            switch (c.buff) {
                case 1: mult += c.buff_value ? c.buff_value : 4; break;
                case 2: chips += 30; break;
                case 4: mult *= 2; break;
                case 7:
                    if (roll(rng, 0.2)) { mult += 20; ++lucky; }
                    if (roll(rng, 0.07)) { earnings += 20; ++lucky; }
                    break;
            }
            for (const auto& j : s.jokers) {
                switch (j.id) {
                    case 1: case 2: case 3: case 4: {
                        constexpr int targets[] = {0, 3, 2, 1, 4};
                        int suit = targets[j.id];
                        if (n && (c.buff == 3 || c.suit == suit ||
                                  (merge && (c.suit+1)/2 == (suit+1)/2))) mult += 3;
                        break;
                    }
                    case 32: if (face) chips += 30; break;
                    case 33: if (face) mult += 6; break;
                    case 35: if (n == 12 || n == 13) mult *= 2; break;
                    case 45: if (even) mult += 4; break;
                    case 46: if (odd) chips += 31; break;
                }
            }
        }
        score_detail::edition(c.edition, chips, mult);
        if (c.buff == 4 && roll(rng, 0.25)) {
            destroyed |= 1u << i;
            lost_faces += face;
        }
    }
    for (unsigned i = 0; i < s.hand.size(); ++i)
        if (s.hand[i].buff == 5 && !(mask & (1u << i))) mult *= 1.5;

    const int participants = rv_pop(active), spare = size - participants;
    const bool contains[] = {largest >= 2, largest >= 3, pairs == 2, straight, flush};
    int upgrades = 0, extra_discards = 0;
    unsigned consumed = 0;
    int new_buff[32] = {};
    for (auto& slot : s.jokers) {
        Joker j = slot;
        switch (j.id) {
            case 5: case 6: case 7: case 8: case 9: {
                constexpr int bonus[] = {8,12,10,12,10};
                if (contains[j.id - 5]) mult += bonus[j.id - 5];
                break;
            }
            case 10: case 11: case 12: case 13: case 14: {
                constexpr int bonus[] = {50,80,60,60,60};
                if (contains[j.id - 10]) chips += bonus[j.id - 10];
                break;
            }
            case 16: case 23: case 38: case 55: mult *= j.factor; break;
            case 19: if (flush) mult *= 2; break;
            case 22: chips += j.chips; break;
            case 24: chips += 25 * s.discards; break;
            case 28:
                if (straight) j.chips += 15;
                chips += j.chips;
                break;
            case 30: if (straight) mult *= 3; break;
            case 36: if (s.discards >= 2) mult += 15; break;
            case 37: chips += 25 * s.deck_counts[8]; break;
            case 40: mult += 3 * s.jokers.size(); break;
            case 41: break; // Upgrades precede the current play's base score.
            case 42: if (s.hands == 1) mult *= 3; break;
            case 44: case 67: case 69: {
                int count = 0, types = 0;
                for (int i = 1; i <= 8; ++i) {
                    count += s.deck_counts[i];
                    types += s.deck_counts[i] != 0;
                }
                if (j.id == 44) mult *= 1 + 0.15 * (count / 2);
                else if (j.id == 67) mult += 10 * std::max(0, 52 - s.deck_counts[0] - count);
                else mult *= 1 + 0.3 * types;
                break;
            }
            case 47:
                consumed = marked & ~destroyed;
                j.factor += 0.1 * rv_pop(consumed);
                mult *= j.factor;
                break;
            case 50: extra_discards += (s.marked_played % 2 + rv_pop(marked)) / 2; break;
            case 51: {
                int sum = early;
                for (int k = 4; k <= 12; ++k) sum += score_detail::level(s, k);
                mult += 2 * sum;
                break;
            }
            case 52: upgrades += (kind == 10 && (s.played[10] + 1) % 4 == 0); break;
            case 53: if (kind == 12 && s.previous_kind == 12) earnings += 7; break;
            case 54:
                if (largest >= 2) j.mult += 8;
                mult += j.mult;
                break;
            case 56: j.mult += 4 * spare; mult += j.mult; break;
            case 57:
                if (rng && kind == 12)
                    for (unsigned left = active & ~marked; left; left &= left - 1)
                        new_buff[rv_low(left)] = 1 + ((*rng)() >> 29);
                break;
            case 58: chips += j.chips; mult *= j.factor; break;
            case 59: chips += 15 * lvl; break;
            case 60: if (participants >= 2 && !stones && largest == 1) chips += 60; break;
            case 61:
                if (straight && max_suit >= 3) j.chips += 50;
                chips += j.chips;
                break;
            case 62: if (participants == 5) j.mult += 4; mult += j.mult; break;
            case 63: if (participants == 2) mult += 15; break;
            case 64: chips += 20 * spare; break;
            case 65: j.chips += 20 * rv_pop(destroyed); chips += j.chips; break;
            case 66: j.factor += 0.3 * lost_faces; mult *= j.factor; break;
            case 68: j.factor += 0.2 * lucky; mult *= j.factor; break;
            case 71: if (spare == 2) j.mult += 10; mult += j.mult; break;
            case 72: {
                const int plain = rv_pop(active & ~marked);
                chips += 3 * plain;
                mult += 2 * plain;
                break;
            }
        }
        score_detail::edition(j.edition, chips, mult);
        out.dc += j.chips - slot.chips;
        out.dm += j.mult - slot.mult;
        out.df += j.factor - slot.factor;
        if (rng) slot = j;
    }
    // Match Python's multiply then add, including on machines with FMA.
    volatile double product = chips * mult;
    out.points = std::floor(product);
    if (rng) {
        for (unsigned left = mask; left; left &= left - 1) {
            int i = rv_low(left);
            if (destroyed & (1u << i)) s.hand[i].number = 0;
            else if ((consumed & (1u << i)) || new_buff[i]) s.hand[i].buff = new_buff[i];
        }
        s.money += earnings;
        s.discards += extra_discards;
        s.marked_played += rv_pop(marked);
        s.previous_kind = kind;
        s.levels[kind] = lvl + upgrades;
        ++s.played[kind];
    }
    return out;
}

} // namespace rv
