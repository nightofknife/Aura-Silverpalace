#pragma once
// Public observations only. No access to the simulator's draw pile or RNG.
#include "game.hpp"
#include <array>
#include <cstdint>
#include <tuple>

namespace rv {
constexpr int actor_size = 2048;
enum Action { PASS, REFRESH, BUY, SELL, SELL_SEAL, REPLACE, SWAP, USE };
struct Move { int op=PASS, slot=-1, other=-1, mask=0; };
struct View {
    State s;
    int level=0, index=0, length=0, limit=0, cost=0;
    double target=0, total=0;
    std::array<Item,4> offers{};
    std::vector<Item> seals;
};
struct Feature { int key; float x; };
using Features = std::vector<Feature>;
struct Option {
    Move move;
    Features f;
    float z=0;
    explicit Option(Move m) : move(m) { f.reserve(48); }
    void add(int key, double x=1) {
        if (x != 0) f.push_back({key, float(x)});
    }
};

// Scores on a fixed set of public test combinations, one per base hand.
// These are input features, not action priorities or demonstrations.
struct Profile {
    double logpoints[9]{}, mean=0, chips=0, mult=0, factor=0;
};
inline Profile profile(State& s, int deck_role=0) {
    static constexpr int ranks[][5] = {
        {13,12,11,10,9}, {7,7,7,7,3}, {6,6,6,2,2}, {1,11,8,4,2}, {10,9,8,7,6},
        {12,12,12,9,2}, {11,11,5,5,3}, {8,8,6,4,3}, {1,10,7,4,2}
    };
    // Role 3 starts with only A..10. Evaluating its purchases on queens
    // or jacks gives a spurious positive return for face-only effects.
    static constexpr int short_deck[][5] = {
        {10,9,8,7,6}, {7,7,7,7,3}, {6,6,6,2,2}, {1,10,8,4,2}, {10,9,8,7,6},
        {10,10,10,9,2}, {9,9,5,5,3}, {8,8,6,4,3}, {1,10,7,4,2}
    };
    Profile p;
    s.hand.resize(5);
    for (int k=0;k<9;++k) {
        for (int i=0;i<5;++i) {
            int suit=k==0 || k==3 ? k+1 : 1+(i+k)%4;
            if(deck_role==6) suit=(suit%2?1:4);
            s.hand[i]=Card{deck_role==3?short_deck[k][i]:ranks[k][i],suit};
        }
        const auto r=score(s,31);
        p.mean += (p.logpoints[k]=std::log1p(r.points))/9.;
        p.chips += r.dc/90.;
        p.mult += r.dm/45.;
        p.factor += r.df/1.8;
    }
    return p;
}

inline void change(Option& a, const Profile& old, const Profile& cur, double gap, double time) {
    const double diff = cur.mean-old.mean;
    a.add(0,diff);
    a.add(1,diff*gap);
    a.add(2,diff*time);
    for (int k=0;k<9;++k) a.add(3+k,(cur.logpoints[k]-old.logpoints[k]-diff)*.3);
    a.add(12,cur.chips-old.chips);
    a.add(13,cur.mult-old.mult);
    a.add(14,cur.factor-old.factor);
    a.add(15,(cur.chips-old.chips)*time);
    a.add(16,(cur.mult-old.mult)*time);
    a.add(17,(cur.factor-old.factor)*time);
}

inline void item_features(Option& a, Item item, int sign, double time, double gap, int role) {
    const int sku=item.id+(item.type==1 ? 0 : item.type==2 ? 72 : 81);
    a.add(200+sku,sign);
    a.add(300+sku,sign*time*.6);
    a.add(400+sku,sign*gap*.4);
    a.add(500+100*role+sku,sign*.23);
    if (item.type==1) {
        a.add(20+item.edition,sign);
        a.add(26,sign*item.eternal);
    }
}
inline Joker fresh(Item v) {
    return Joker{v.id,v.edition,v.id==58 ? 20. : v.id==61 ? 50. : 0.,
                 v.id==56 ? 5. : 0.,1.,v.eternal};
}
inline Item inventory(const Joker& j) {return Item{1,j.id,j.edition,j.eternal};}
inline int nheld(const State& s, int k) {
    return int(std::count_if(s.jokers.begin(),s.jokers.end(),[=](const Joker& j){return j.id==k;}));
}
inline void reset_counts(State& s, int role, int level) {
    s.hands=4-(role==2)-nheld(s,70);
    s.discards=4-(role==1 ? level>=107 : level%100>=2)+3*nheld(s,21)+nheld(s,49);
}
inline void market(const View& v, std::vector<Option>& opts, bool reorder=false, bool role_deck=false) {
    opts.clear();
    opts.emplace_back(Move{});
    State s=v.s;
    const int role=v.level/100, n=int(s.jokers.size());
    reset_counts(s,role,v.level);
    const int deck_role=role_deck?role:0;
    const auto old=profile(s,deck_role);
    const double time=(v.length-v.index)/20.;
    const double gap=std::clamp((old.mean + std::log(std::max(1,s.hands)) - std::log(v.target))*.5,-1.5,1.5);
    const int money=s.money;
    const int neg=int(std::count_if(s.jokers.begin(),s.jokers.end(),[](const Joker& j){return j.edition==5;}));
    if (reorder) {
        for (int j=0;j<n;++j) for (int k=0;k<j;++k) {
            std::swap(s.jokers[j],s.jokers[k]);
            auto& o=opts.emplace_back(Move{SWAP,j,k});
            change(o,old,profile(s,deck_role),gap,time);
            o.add(1200+s.jokers[j].id,.3);
            o.add(1200+s.jokers[k].id,-.3);
            std::swap(s.jokers[j],s.jokers[k]);
        }
        return;
    }
    auto common=[&](Option& o,int delta,int family) {
        const int base=32+family*20;
        o.add(base);
        o.add(base+1,time);
        o.add(base+2,gap);
        o.add(base+3,n/5.);
        o.add(base+4,std::min(money,40)/20.);
        o.add(base+5,(v.cost-4)/4.);
        o.add(base+6,v.index==v.length);
        o.add(base+7,n==v.limit);
        o.add(base+8+role,.4);
        o.add(180,delta/5.);
        o.add(181,delta*gap/5.);
        o.add(182,delta*time/5.);
        o.add(183,(std::min(5,(money+delta)/5)-std::min(5,money/5))*.5);
        o.add(184,(money+delta)<5);
        o.add(185,(money+delta)<10);
        o.add(186,(money+delta)>=25);
        o.add(187,delta*std::min(money,40)/120.);
    };
    if (money>=v.cost) {
        auto& o=opts.emplace_back(Move{REFRESH});
        common(o,-v.cost,0);
        for (auto& j:s.jokers) {
            o.add(1300+j.id,.35);
            if (j.id==58) { j.chips+=20; j.factor+=.1; }
        }
        if (nheld(s,58)) {
            change(o,old,profile(s,deck_role),gap,time);
            s.jokers=v.s.jokers;
        }
    }
    for (int j=0;j<n;++j) if (!s.jokers[j].eternal) {
        auto item=inventory(s.jokers[j]);
        auto& o=opts.emplace_back(Move{SELL,j});
        common(o,item.sale(),1);
        item_features(o,item,-1,time,gap,role);
        s.jokers.erase(s.jokers.begin()+j);
        reset_counts(s,role,v.level);
        change(o,old,profile(s,deck_role),gap,time);
        s.jokers=v.s.jokers;
        reset_counts(s,role,v.level);
    }
    for (int j=0;j<int(v.seals.size());++j) {
        auto& o=opts.emplace_back(Move{SELL_SEAL,j});
        common(o,v.seals[j].sale(),2);
        item_features(o,v.seals[j],-1,time,gap,role);
    }
    for (int i=0;i<4;++i) {
        const auto item=v.offers[i];
        if (!item.type) continue;
        const int price=item.price();
        if (item.type==1) {
            const bool space=n<v.limit;
            for (int j=-1;j<n;++j) {
                if (j<0 && !space) continue;
                if (j>=0 && s.jokers[j].eternal) continue;
                // The original offline benchmark did not enumerate a
                // composite sale and purchase when a direct buy was possible.
                if (!role_deck && j>=0 && space && price<=money) continue;
                int delta=-price;
                if (j>=0) {
                    // Selling an active capacity bonus can leave the inventory
                    // full even after removing a card. Check before buying.
                    const int lost_slot = s.jokers[j].edition==5 && neg<=5;
                    if (n-1 >= v.limit-lost_slot) continue;
                    delta+=inventory(s.jokers[j]).sale();
                }
                if (money+delta<0) continue;
                if (j>=0) s.jokers.erase(s.jokers.begin()+j);
                s.jokers.push_back(fresh(item));
                reset_counts(s,role,v.level);
                if (s.hands>0 && nheld(s,21)<8+2*(role==5)+nheld(s,48)+2*nheld(s,70)) {
                    auto& o=opts.emplace_back(Move{j<0?BUY:REPLACE,i,j});
                    common(o,delta,j<0?3:4);
                    item_features(o,item,1,time,gap,role);
                    if (j>=0) item_features(o,inventory(v.s.jokers[j]),-1,time,gap,role);
                    change(o,old,profile(s,deck_role),gap,time);
                    for (const auto& z:v.s.jokers) {
                        o.add(1400+z.id,.15);
                        o.add(188,z.id==item.id);
                    }
                }
                s.jokers=v.s.jokers;
                reset_counts(s,role,v.level);
            }
        } else if (price<=money && (item.type==2 || v.seals.size()<2)) {
            auto& o=opts.emplace_back(Move{BUY,i});
            common(o,-price,item.type==2?5:6);
            item_features(o,item,1,time,gap,role);
            if (item.type==2) {
                constexpr int kinds[]={0,11,9,6,5,7,8,10,4,12};
                int k=kinds[item.id];
                ++s.levels[k];
                change(o,old,profile(s,deck_role),gap,time);
                --s.levels[k];
            }
        }
    }
}

inline void seals(const View& v,std::vector<Option>& opts) {
    opts.clear();
    opts.emplace_back(Move{});
    const int n=int(v.s.hand.size());
    for (int j=0;j<int(v.seals.size());++j) {
        const int id=v.seals[j].id;
        const int limit=id==4?0:(id>=5&&id<=8)?3:(id==1||id==2||id==18)?2:1;
        for (int mask=limit?1:0;mask<(limit?(1<<n):1);++mask) {
            int count=0;
            for(int bits=mask;bits;bits&=bits-1) ++count;
            if (count>limit || (id==18 && count>=n+v.s.deck_left)) continue;
            auto& o=opts.emplace_back(Move{USE,j,-1,mask});
            o.add(1500+id);
            o.add(1520+id,v.s.hands/4.);
            o.add(1540+id,v.s.discards/4.);
            o.add(1560+id,std::min(30,v.s.money)/30.);
            o.add(1580+id,count/3.);
            for (int i=0;i<n;++i) if ((mask>>i)&1) {
                const auto& c=v.s.hand[i];
                o.add(1600+id*16+c.number,.5);
                o.add(1900+id*5+c.suit,.35);
                o.add(2000,c.buff!=0);
                o.add(2001,c.edition>1);
                o.add(2002,c.number==1?1.:c.number/13.);
                o.add(2003,c.number>=11);
            }
        }
    }
}
} // namespace rv
