// Offline differential test. Shorten rounds to one play after recording
// starting conditions; this checks transitions, not a policy's win rate.
#include "game.hpp"
#include <cassert>
#include <iostream>

using namespace rv;

template<class F> void reject(F f) {
    try { f(); }
    catch (const std::runtime_error&) { return; }
    throw std::logic_error("invalid action accepted");
}

void inventory(const Game& g) {
    int counts[9] = {};
    for (const auto& card : g.deck) {
        assert(card.number > 0 && card.suit > 0);
        ++counts[card.buff];
    }
    for (int i = 0; i < 9; ++i) assert(g.s.deck_counts[i] == counts[i]);
    assert(g.s.deck_left + g.s.hand.size() <= g.deck.size());
}

void check_level(int level) {
    Game g(level, level + 42);
    for (;;) {
        inventory(g);
        assert(g.phase == 0 && g.s.hand.size() == unsigned(g.hand_limit));
        assert(g.total == 0 && !g.s.previous_kind && !g.s.marked_played);
        std::cout << "level " << level << ' ' << g.round_index << ' ' << g.num_rounds << ' '
                  << g.target << ' ' << g.next_target << ' ' << g.role << ' ' << g.s.money
                  << ' ' << g.s.hands << ' ' << g.s.discards << ' ' << g.hand_limit << ' '
                  << g.max_jokers << ' ' << g.deck.size() << ' ' << g.s.deck_left;
        for (int i = 1; i <= 4; ++i)
            std::cout << ' ' << std::count_if(g.deck.begin(), g.deck.end(),
                [i](const Card& c){ return c.suit == i; });
        g.act((1u << 30) | 5u);
        const double before = g.target - 1;
        g.total = before;
        auto expected = score(g.s, 1u);
        g.act(1u);
        assert(g.total == before + expected.points);
        assert(g.s.played[expected.kind] > 0);
        std::cout << ' ' << g.s.money << ' ' << g.phase << '\n';
        if (g.phase == 2) return;
        assert(g.phase == 1);
        for (auto item : g.offers) {
            assert(item.price() > 0 && item.type >= 1 && item.type <= 3);
            assert(item.type != 3 || item.id != 16);
        }
        g.next_round();
    }
}

void check_seals() {
    for (int id = 1; id <= 18; ++id) {
        Game g(104, 778);
        g.s.jokers = {{16}, {38}, {65}, {66}};
        g.seals = {{3, id}};
        const auto first = g.s.hand.front();
        reject([&]{ g.use(0, 1u << 15); });
        g.use(0, id == 4 ? 0 : 1u);
        assert(g.seals.empty());
        inventory(g);
        std::cout << "seal " << id << ' ' << first.number << ' ' << first.suit << ' '
                  << g.deck.size() << ' ' << g.s.money << ' ' << g.s.jokers[0].factor
                  << ' ' << g.s.jokers[1].factor << ' ' << g.s.jokers[2].chips
                  << ' ' << g.s.jokers[3].factor << '\n';
        for (const auto& c : g.deck)
            std::cout << "card " << c.number << ' ' << c.suit << ' ' << c.buff << ' '
                      << c.edition << ' ' << c.buff_value << '\n';
    }
    for (int seed = 0; seed < 200; ++seed) {
        Game g(104, seed);
        g.seals = {{3, 18}, {3, 18}};
        g.use(0, 0x81);
        g.use(0, 0x24);
        inventory(g);
        assert(g.deck.size() == 48 && g.s.deck_left == 40);
        g.s.discards = 8;
        bool seen[14][5] = {};
        for (int k = 0; k <= 8; ++k) {
            for (int i = 0; i < (k == 8 ? 8 : 5); ++i) {
                const auto& c = g.s.hand[i];
                assert(!seen[c.number][c.suit]);
                seen[c.number][c.suit] = true;
            }
            if (k < 8) g.act((1u << 30) | 31u);
        }
        assert(!g.s.deck_left);
    }
}

void check_shop() {
    {
        Game full(106, 19);
        full.total = full.target - 1;
        full.act(1);
        full.s.money = 19;
        full.s.jokers = {{71}, {56}, {40}, {54}, {62}};
        full.offers = {Item{1,22,1}, Item{1,24,5}, Item{2,8}, Item{3,7}};
        reject([&]{ full.buy(1); });
        assert(full.s.money == 19 && full.offers[1].id == 24 && full.s.jokers.size() == 5);
        full.sell(2);
        full.buy(1);
        assert(full.max_jokers == 6 && full.s.jokers.size() == 5);
        full.buy(0);
        assert(full.max_jokers == 6 && full.s.jokers.size() == 6);
    }
    Game g(104, 19);
    g.total = g.target - 1;
    g.act(1);
    reject([&]{ g.act(1); });
    g.offers = {Item{1, 58, 1}, Item{2, 5}, Item{3, 12}, Item{1, 21, 5, true}};
    g.s.money = 100;
    g.buy(0);
    reject([&]{ g.buy(0); });
    g.buy(1);
    g.buy(2);
    g.buy(3);
    assert(g.s.money == 100 - 8 - 3 - 3 - 12);
    assert(g.s.levels[7] == 2 && g.drinks_used == 1);
    assert(g.max_jokers == 6 && g.hand_limit == 7);
    reject([&]{ g.sell(1); });
    g.refresh();
    assert(g.refresh_cost == 5 && g.s.money == 70);
    assert(g.s.jokers.front().chips == 40 && g.s.jokers.front().factor == 1.1);
    g.sell(0);
    g.sell_seal(0);
    assert(g.s.money == 75 && g.s.jokers.front().eternal && g.seals.empty());
    g.s.money = 0;
    reject([&]{ g.refresh(); });
    reject([&]{ g.buy(0); });
    g.next_round();
    assert(g.s.hands == 4 && g.s.discards == 7 && g.s.hand.size() == 7);
    reject([&]{ g.next_round(); });
    reject([&]{ g.act(0); });
    reject([&]{ g.act(63); });
    reject([&]{ g.act(128); });
    g.target = 1e12;
    for (int i = 0; i < 4; ++i) g.act(1);
    assert(g.phase == 3);
    reject([&]{ g.act(1); });
}

int main() {
    reject([]{ Game unknown(109, 0); });
    reject([]{ Game unknown(204, 0); });
    for (int role = 1; role <= 6; ++role)
        for (int i = 1; i <= (role == 1 ? 8 : 3); ++i)
            check_level(100 * role + i);
    for (int kind = 1; kind <= 3; ++kind)
        for (int id = 1; id <= (kind == 1 ? 72 : kind == 2 ? 9 : 18); ++id)
            for (int ed = kind == 1; ed <= (kind == 1 ? 5 : 0); ++ed) {
                Item item{kind, id, ed};
                std::cout << "price " << kind << ' ' << id << ' ' << ed << ' '
                          << item.price() << ' ' << item.sale() << '\n';
            }
    check_shop();
    check_seals();
}
