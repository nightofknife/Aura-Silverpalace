#pragma once
// Offline campaign simulator. The full deck is an inventory; shuffled indices
// are private. The campaign rules and approximations mirror campaign.py.
#include "game_data.hpp"
#include "score.hpp"
#include <array>
#include <iterator>
#include <numeric>
#include <stdexcept>

namespace rv {

struct Item {
    int type = 0, id = 0, edition = 0;
    bool eternal = false;

    int price() const {
        if (!type) return 0;
        if (type == 1 && id >= 1 && id <= 72 && edition >= 1 && edition <= 5)
            return game_data::prices[id] + game_data::surcharge[edition];
        if (!eternal && !edition) {
            if (type == 2 && id >= 1 && id <= 9) return 3;
            if (type == 3 && id >= 1 && id <= 18) return game_data::seal_buy[id];
        }
        throw std::runtime_error("invalid shop item");
    }
    int sale() const {
        if (eternal) return 0;
        const int cost = price();
        return type == 3 ? game_data::seal_sell[id] : cost / 2;
    }
};

struct Game {
    State s;
    std::mt19937 rng;
    int level, role, round_index = 1, num_rounds, hand_limit, max_jokers;
    int refresh_cost = 4, drinks_used = 0;
    double total = 0, target = 0, next_target = 0;
    std::vector<Card> deck;
    std::vector<Item> seals;
    std::array<Item, 4> offers{};
    int phase = 0; // table, shop, won, lost

    Game(int level_id, int seed);
    void act(unsigned action);
    void next_round();
    void refresh();
    void buy(int slot);
    void sell(int joker_slot);
    void sell_seal(int slot);
    void use(int slot, unsigned mask);
    // Reconstruct a random hidden state from the public history only.
    void sample_public(const State& visible,int round,double points,double goal,
                       const std::vector<Item>& inventory,const std::array<Item,4>& stock,
                       int cost,bool shopping,std::vector<Card>* redraw=nullptr);

private:
    int difficulty, start_hands;
    std::vector<int> pile, held;
    const game_data::Room& room() const { return game_data::rooms[difficulty]; }
    int count(int id) const {
        return static_cast<int>(std::count_if(s.jokers.begin(), s.jokers.end(),
            [id](const Joker& j) { return j.id == id; }));
    }
    int negatives() const {
        return static_cast<int>(std::count_if(s.jokers.begin(), s.jokers.end(),
            [](const Joker& j) { return j.edition == 5; }));
    }
    void update_limits();
    void update_target();
    void start();
    void draw();
    void commit(unsigned remove);
    void finish();
    void roll();
    int selection(unsigned mask) const;
};

inline Game::Game(int level_id, int seed) : rng(seed), level(level_id), role(level_id / 100) {
    const int index = level_id % 100;
    if (role < 1 || role > 6 || index < 1 || index > (role == 1 ? 8 : 3))
        throw std::runtime_error("unknown level");
    difficulty = index + (role == 1 ? 0 : 5);
    num_rounds = room().rounds;
    update_target();
    std::fill(s.levels + 4, s.levels + 13, 1);
    s.money = role == 1 ? 15 : 5;
    deck.reserve(80);
    pile.reserve(80);
    held.reserve(16);
    s.hand.reserve(16);
    s.jokers.reserve(11);
    seals.reserve(2);
    for (int n = 1; n <= (role == 3 ? 10 : 13); ++n) {
        for (int k = 1; k <= 4; ++k)
            deck.push_back({n, role == 6 ? (k % 2 ? 1 : 4) : k});
    }
    start();
}

inline void Game::update_limits() {
    max_jokers = 5 + (role == 2) - (role == 5) + std::min(5, negatives());
    hand_limit = 8 + 2 * (role == 5) + 2 * count(70) + count(48) - count(21);
}

inline void Game::update_target() {
    target = room().targets[round_index - 1];
    next_target = round_index < num_rounds ? room().targets[round_index] : 0;
}

inline void Game::start() {
    update_limits();
    start_hands = 4 - (role == 2) - count(70);
    if (start_hands <= 0 || hand_limit <= 0 || hand_limit > 30 || deck.empty())
        throw std::runtime_error("invalid round limits");
    phase = 0;
    total = 0;
    offers = {};
    s.hands = start_hands;
    s.discards = 4 - room().discard_penalty + 3 * count(21) + count(49);
    s.marked_played = s.previous_kind = 0;
    s.exposed.clear();
    std::fill(s.deck_counts, s.deck_counts + 9, 0);
    for (const auto& c : deck) ++s.deck_counts[c.buff];
    pile.resize(deck.size());
    std::iota(pile.begin(), pile.end(), 0);
    std::shuffle(pile.begin(), pile.end(), rng);
    held.clear();
    draw();
}

inline void Game::sample_public(const State& visible,int round,double points,double goal,
                                const std::vector<Item>& inventory,const std::array<Item,4>& stock,
                                int cost,bool shopping,std::vector<Card>* redraw) {
    if (round<1 || round>num_rounds || goal<=0) throw std::invalid_argument("unknown round");
    // This object was constructed from a new independent seed. Never copy
    // the referee's shuffled pile or its random state into a search node.
    round_index=round;
    update_target();
    target=goal;
    total=shopping?0:points;
    s=visible;
    seals=inventory;
    offers=stock;
    refresh_cost=cost;
    update_limits();
    start_hands=4-(role==2)-count(70);
    drinks_used=0;
    for(int k=4;k<=12;++k) drinks_used+=std::max(0,s.levels[k]-1);
    if(shopping) {
        phase=1;
        s.hand.clear();
        s.exposed.clear();
    } else {
        phase=0;
        if(s.hand.empty() || s.deck_left<0 || s.deck_left>256 || s.exposed.size()>256)
            throw std::invalid_argument("invalid public pile");
    }
    const int known=int(s.hand.size()+s.exposed.size());
    int inventory_size=0;
    int left[9]={};
    for(int i=0;i<=8;++i) inventory_size+=(left[i]=s.deck_counts[i]);
    int size=shopping?inventory_size:known+s.deck_left;
    if(size<=0 || size>256) throw std::invalid_argument("invalid deck size");
    // The live persistent summary can omit stones created by informant 39.
    if(size>inventory_size && count(39)) left[8]+=size-inventory_size;
    std::vector<Card> other;
    other.swap(deck); // role's starter cards, in canonical order
    deck.reserve(size);
    auto expose=[&](Card c) {
        if(c.buff<0 || c.buff>8) throw std::invalid_argument("unknown card mark");
        --left[c.buff];
        // Generated stones do not remove a normal rank from the starter deck.
        if(c.buff!=8) {
            auto it=std::find_if(other.begin(),other.end(),[&](auto& x){
                return x.number==c.number && x.suit==c.suit;
            });
            if(it!=other.end()) other.erase(it);
        }
        deck.push_back(c);
    };
    for(auto c:s.hand) expose(c);
    for(auto c:s.exposed) expose(c);
    std::shuffle(other.begin(),other.end(),rng);
    int hidden=size-known;
    while(int(other.size())<hidden) {
        other.push_back({std::uniform_int_distribution<int>(1,role==3?10:13)(rng),
                         std::uniform_int_distribution<int>(1,4)(rng)});
    }
    other.resize(hidden);
    int pos=hidden;
    for(int k=8;k>=1;--k) for(int j=0;j<left[k] && pos>0;++j) {
        auto& c=other[--pos];
        c.buff=k;
        c.buff_value=k==1?4:0;
    }
    deck.insert(deck.end(),other.begin(),other.end());
    held.resize(s.hand.size());
    std::iota(held.begin(),held.end(),0);
    pile.resize(hidden);
    std::iota(pile.begin(),pile.end(),known);
    std::shuffle(pile.begin(),pile.end(),rng);
    if(redraw) {
        redraw->clear();
        for(int i=0;i<std::min(5,hidden);++i)
            redraw->push_back(deck[pile[hidden-1-i]]);
    }
    std::fill(s.deck_counts,s.deck_counts+9,0);
    for(auto c:deck) ++s.deck_counts[c.buff];
}

inline void Game::draw() {
    while (!pile.empty() && static_cast<int>(held.size()) < hand_limit) {
        held.push_back(pile.back());
        pile.pop_back();
    }
    // Stable insertion sort preserves the identity of identical copies.
    auto before = [&](int i, int j) {
        const Card& a = deck[i];
        const Card& b = deck[j];
        if (a.number == b.number) return a.suit < b.suit;
        return (a.number == 1 ? 14 : a.number) > (b.number == 1 ? 14 : b.number);
    };
    for (int i = 1; i < static_cast<int>(held.size()); ++i) {
        for (int j = i; j && before(held[j], held[j-1]); --j)
            std::swap(held[j], held[j-1]);
    }
    s.hand.clear();
    for (int i : held) s.hand.push_back(deck[i]);
    s.deck_left = static_cast<int>(pile.size());
}

inline int Game::selection(unsigned mask) const {
    if (phase || s.hand.size() != held.size() || mask >> held.size())
        throw std::runtime_error("invalid card mask or phase");
    int n = 0;
    for (; mask; mask &= mask - 1) ++n;
    return n;
}

inline void Game::commit(unsigned remove) {
    // Write per-card changes back to the persistent deck. Played and discarded
    // cards leave the hand only. Destroyed cards must also leave the deck.
    int kept = 0;
    for (int i = 0; i < static_cast<int>(held.size()); ++i) {
        const int idx = held[i];
        const Card c = s.hand[i];
        --s.deck_counts[deck[idx].buff];
        if (!c.number) {
            deck.erase(deck.begin() + idx);
            for (auto& h : held) h -= h > idx;
            for (auto& p : pile) p -= p > idx;
            continue;
        }
        ++s.deck_counts[c.buff];
        deck[idx] = c;
        if (!(remove & (1u << i))) {
            s.hand[kept] = c;
            held[kept++] = idx;
        }
    }
    held.resize(kept);
    s.hand.resize(kept);
}

inline void Game::act(unsigned action) {
    constexpr unsigned discard = 1u << 30;
    const unsigned mask = action & ~discard;
    const int n = selection(mask);
    if (n < 1 || n > 5 || s.hands <= 0)
        throw std::runtime_error("invalid selection");
    if (action & discard) {
        if (s.discards <= 0 || pile.empty()) throw std::runtime_error("cannot discard");
        --s.discards;
        const bool all_faces = count(31) != 0;
        int faces = 0, marked = 0;
        for (int i = 0; i < static_cast<int>(s.hand.size()); ++i) {
            if (!(mask & (1u << i))) continue;
            const Card& c = s.hand[i];
            faces += all_faces || (c.buff != 8 && c.number >= 11 && c.number <= 13);
            marked += c.buff != 0;
        }
        for (auto& j : s.jokers) {
            if (j.id == 22) j.chips += 5 * faces;
            if (j.id == 25 && marked >= 2) s.money += 5;
        }
    } else {
        const auto result = score(s, mask, &rng);
        if (!result.supported) throw std::runtime_error("unsupported score effect");
        total += result.points;
        --s.hands;
    }
    for(unsigned bits=mask;bits;bits&=bits-1) {
        const auto& c=s.hand[score_detail::rv_low(bits)];
        if(c.number) s.exposed.push_back(c);
    }
    commit(mask);
    if (total >= target) finish();
    else if (!s.hands || (pile.empty() && held.empty())) phase = 3;
    else draw();
}

inline void Game::finish() {
    // Role 4 replaces interest with another payment for unused plays and discards.
    int bonus = room().reward + s.hands + (role == 4 ? s.hands + s.discards : std::min(s.money / 5, 5));
    for (const Card& c : s.hand) if (c.buff == 6) bonus += 3;
    for (auto& j : s.jokers) {
        if (j.id == 17) bonus += 4;
        if (j.id == 23 && s.discards >= 3) j.factor += .3;
        if (j.id == 43) bonus += drinks_used;
        if (j.id == 55) {
            if (s.hands == start_hands - 1) j.factor += .1;
            else bonus += 3;
        }
    }
    s.money += bonus;
    if (round_index == num_rounds) {
        phase = 2;
        return;
    }
    ++round_index;
    update_target();
    phase = 1;
    refresh_cost = 4;
    roll();
}

inline void Game::next_round() {
    if (phase != 1) throw std::runtime_error("not in shop");
    for (int quantity = count(39); quantity; --quantity) {
        deck.push_back({std::uniform_int_distribution<int>(1, 13)(rng),
                        std::uniform_int_distribution<int>(1, 4)(rng), 8});
        for (auto& j : s.jokers) if (j.id == 38) j.factor += .2;
    }
    start();
}

inline void Game::roll() {
    // Observed layout: two mixed slots, one drink, one seal. Sample the
    // conditional CDF directly; don't reroll until a requested type appears.
    const auto pick = [&](const auto& cdf) {
        const int value = std::uniform_int_distribution<int>(1, *std::prev(std::end(cdf)))(rng);
        return static_cast<int>(std::lower_bound(std::begin(cdf), std::end(cdf), value) - std::begin(cdf));
    };
    for (int slot=0; slot<4; ++slot) {
        auto& item=offers[slot];
        const auto& cdf=game_data::weight_cdf;
        const int lo=slot==3?81:slot==2?72:0;
        const int hi=slot==2?81:int(std::size(cdf));
        int ix;
        do {
            const int ticket=std::uniform_int_distribution<int>(lo?cdf[lo-1]+1:1,cdf[hi-1])(rng);
            ix=int(std::lower_bound(cdf+lo,cdf+hi,ticket)-cdf);
        } while(ix<72 && (count(ix+1) ||
                (slot==1 && offers[0].type==1 && offers[0].id==ix+1)));
        if (ix < 72) {
            const int edition = 1 + pick(game_data::edition_cdf);
            const bool eternal = std::uniform_int_distribution<int>(0, 99)(rng) < room().eternal_percent;
            item = Item{1, ix + 1, edition, eternal};
        } else if (ix < 81) {
            item = Item{2, ix - 71};
        } else {
            // SKU 16 is absent from all four mixed pools.
            item = Item{3, ix - 80 + (ix >= 96)};
        }
    }
}

inline void Game::refresh() {
    if (phase != 1 || s.money < refresh_cost) throw std::runtime_error("cannot refresh");
    s.money -= refresh_cost++;
    roll();
    for (auto& j : s.jokers) if (j.id == 58) {
        j.chips += 20;
        j.factor += .1;
    }
}

inline void Game::buy(int slot) {
    if (phase != 1 || slot < 0 || slot >= 4) throw std::runtime_error("invalid shop slot");
    Item& o = offers[slot];
    const int cost = o.price();
    if (!o.type || s.money < cost) throw std::runtime_error("sold or insufficient clues");
    if (o.type == 1) {
        if (static_cast<int>(s.jokers.size()) >= max_jokers)
            throw std::runtime_error("no informant slot");
        if ((o.id == 70 && 4 - (role == 2) - count(70) <= 1) || (o.id == 21 && hand_limit <= 1))
            throw std::runtime_error("purchase would prevent next round");
        Joker j{o.id, o.edition};
        j.eternal = o.eternal;
        if (j.id == 58) j.chips = 20;
        if (j.id == 61) j.chips = 50;
        if (j.id == 56) j.mult = 5;
        s.jokers.push_back(j);
        update_limits();
    } else if (o.type == 2) {
        ++s.levels[game_data::planet[o.id]];
        ++drinks_used;
    } else {
        if (seals.size() >= 2) throw std::runtime_error("no seal slot");
        seals.push_back(o);
    }
    s.money -= cost;
    o = {};
}

inline void Game::sell(int slot) {
    if (phase != 1 || slot < 0 || slot >= static_cast<int>(s.jokers.size()) || s.jokers[slot].eternal)
        throw std::runtime_error("cannot sell informant");
    const auto& j = s.jokers[slot];
    s.money += Item{1, j.id, j.edition}.sale();
    s.jokers.erase(s.jokers.begin() + slot);
    update_limits();
}

inline void Game::sell_seal(int slot) {
    if (phase != 1 || slot < 0 || slot >= static_cast<int>(seals.size()))
        throw std::runtime_error("invalid seal slot");
    s.money += seals[slot].sale();
    seals.erase(seals.begin() + slot);
}

// Currency, duplication and destruction affect the inventory itself and
// are handled separately from these single-card transformations.
inline void transform_card(Card& c, int id) {
    if (id >= 5 && id <= 8) {
        constexpr int suits[] = {3, 4, 2, 1};
        c.suit = suits[id - 5];
    } else if (id >= 13 && id <= 15) {
        c.edition = id - 11;
    } else {
        constexpr int buffs[] = {0, 1, 2, 3, 0, 0, 0, 0, 0, 8, 5, 4, 6, 0, 0, 0, 0, 7};
        c.buff = buffs[id];
        c.buff_value = c.buff == 1 ? 4 : 0;
    }
}

inline void Game::use(int slot, unsigned mask) {
    const int n = selection(mask);
    if (slot < 0 || slot >= static_cast<int>(seals.size())) throw std::runtime_error("invalid seal");
    const int id = seals[slot].id;
    if (seals[slot].type != 3 || id < 1 || id > 18) throw std::runtime_error("invalid seal SKU");
    const int limit = id == 4 ? 0 : (id <= 2 || id == 18) ? 2 : (id >= 5 && id <= 8) ? 3 : 1;
    if (n > limit || (!n && limit) || (id == 18 && n >= static_cast<int>(deck.size())))
        throw std::runtime_error("invalid seal target count");
    if (id == 4) s.money += std::min(20, s.money);
    for (int i = 0; i < static_cast<int>(s.hand.size()); ++i) {
        if (!(mask & (1u << i))) continue;
        auto& c = s.hand[i];
        if (id == 16) {
            deck.push_back(c);
            ++s.deck_counts[c.buff];
            for (auto& j : s.jokers) if (j.id == 38) j.factor += .2;
        } else if (id == 18) {
            const bool face = count(31) || (c.buff != 8 && c.number >= 11 && c.number <= 13);
            for (auto& j : s.jokers) {
                if (j.id == 65) j.chips += 20;
                if (j.id == 66 && face) j.factor += .3;
            }
            c.number = 0;
        } else {
            transform_card(c, id);
        }
    }
    commit(0);
    for (auto& j : s.jokers) if (j.id == 16) j.factor += .1;
    seals.erase(seals.begin() + slot);
    draw();
    if (s.hand.empty()) phase = 3;
}

} // namespace rv
