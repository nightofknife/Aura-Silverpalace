// CPU rollouts. Only sampled actions and their own future outcomes enter the gradient.
#include "market.hpp"
#include "play.hpp"
#include <thread>
#include <cstdio>
#include <string>
#include <mutex>
#include <numeric>

#ifdef _WIN32
#define EXPORT extern "C" __declspec(dllexport)
#else
#define EXPORT extern "C"
#endif

namespace rv {
constexpr int stats_size=16;
constexpr int critic_size=256;
constexpr int width=actor_size+critic_size;
struct Trace {
    Features gradient, obs;
    double v=0, reward=0, discount=1;
};
inline View observe(const Game& g) {
    return {g.s,g.level,g.round_index,g.num_rounds,g.max_jokers,g.refresh_cost,
            g.target,g.total,g.offers,g.seals};
}
inline float dot(const Features& f,const float* w) {
    float y=0;
    for (auto x:f) y+=x.x*w[x.key];
    return y;
}
inline void critic(Trace& t,const View& v,int phase) {
    const auto& s=v.s;
    auto add=[&](int i,double x=1.) {t.obs.push_back({i,float(x)});};
    add(0);
    add(1,std::min(50,s.money)/25.);
    add(2,v.index/24.);
    add(3,v.length/24.);
    add(4,s.jokers.size()/5.);
    add(5,(v.cost-4)/4.);
    add(6,v.seals.size()/2.);
    add(7,phase==1);
    add(8,phase==2);
    add(9,v.total/std::max(v.total,v.target));
    add(10+v.level/100);
    add(20+v.index);
    add(50+v.length-v.index);
    for (auto& j:s.jokers) {
        add(80+j.id);
        add(160+j.edition,.35);
        add(170,std::min(500.,j.chips)/300);
        add(171,std::min(500.,j.mult)/200);
        add(172,(j.factor-1)/5);
    }
    for (int i=4;i<=12;++i) add(180+i,s.levels[i]/5.);
}

inline int pick(std::vector<Option>& opts,const float* w,std::mt19937* rng,Trace* trace) {
    int best=0;
    for(int i=0;i<int(opts.size());++i) {
        auto& o=opts[i];
        o.z=dot(o.f,w);
        if(o.z>opts[best].z) best=i;
    }
    if (!rng) return best;
    float high=opts[best].z, sum=0;
    for(auto& o:opts) sum+=(o.z=std::exp(o.z-high));
    float u=std::generate_canonical<float,24>(*rng)*sum;
    int ix=0;
    while (ix+1<int(opts.size()) && (u-=opts[ix].z)>0) ++ix;
    if(trace) {
        // Sparse gradient of log softmax. Combine repeated feature indices.
        float grad[actor_size]={};
        for(int i=0;i<int(opts.size());++i) {
            const float a=(i==ix)-opts[i].z/sum;
            for(auto e:opts[i].f) grad[e.key]+=e.x*a;
        }
        for(int i=0;i<actor_size;++i) if (std::abs(grad[i])>1e-7f)
            trace->gradient.push_back({i,grad[i]});
    }
    return ix;
}

struct Rollout {
    const PlayNet& play;
    const float* w;
    int train;
    std::mt19937 rng;
    std::vector<Trace> trajectory;
    std::vector<Option> opts;
    int* stats;
    Move choose(Game& g,int phase) {
        View v=observe(g);
        if (phase==2) seals(v,opts);
        else market(v,opts,phase==1);
        if (opts.size()==1) return {};
        Trace* t=nullptr;
        if (train) {
            t=&trajectory.emplace_back();
            critic(*t,v,phase);
            t->v=dot(t->obs,w+actor_size);
        }
        Move m=opts[pick(opts,w,train?&rng:nullptr,t)].move;
        ++stats[4+m.op];
        return m;
    }
    void shop(Game& g) {
        for(int k=0;;++k) {
            if (k>256) throw std::runtime_error("shop did not terminate");
            const Move a=choose(g,0);
            if(a.op==PASS) break;
            if(a.op==REFRESH) g.refresh();
            if(a.op==SELL) g.sell(a.slot);
            if(a.op==SELL_SEAL) g.sell_seal(a.slot);
            if(a.op==REPLACE) g.sell(a.other);
            if(a.op==REPLACE || a.op==BUY) g.buy(a.slot);
        }
        const Move m=choose(g,1);
        if (m.op==SWAP) std::swap(g.s.jokers[m.slot],g.s.jokers[m.other]);
        g.next_round();
    }
    void run(int level,int seed,double* gradient) {
        Game g(level,seed);
        for(;;) {
            const size_t begin=trajectory.size();
            if(g.phase==1) shop(g);
            int rid=g.round_index;
            double target=g.target;
            if (rid>g.num_rounds) throw std::runtime_error("round overflow");
            while(g.phase==0) {
                while (!g.seals.empty() && g.phase==0) {
                    const auto m=choose(g,2);
                    if (m.op!=USE) break;
                    g.use(m.slot,m.mask);
                }
                if(g.phase!=0) break;
                auto move=play.choose(g.s,level*100+rid,g.total,target,g.next_target);
                ++stats[(move>>30)?3:2];
                g.act(move);
            }
            bool passed=g.phase!=3;
            stats[0]+=passed;
            stats[1]=g.phase==2;
            stats[12]=rid;
            if (train && trajectory.size()>begin) {
                // Signal the actual round outcome, including score margin,
                // unspent plays and crossing the final target.
                auto& t=trajectory.back();
                t.reward=(passed?1.:-1.) + .42*std::log(.1+std::min(6.,g.total/target))
                    + .09*g.s.hands + (g.phase==2?3.:0.);
                t.discount=.91;
            }
            if(g.phase!=1) break;
        }
        if(!train) return;
        double ret=0, failure=stats[1]?0.:-1.;
        for(auto it=trajectory.rbegin();it!=trajectory.rend();++it) {
            auto& t=*it;
            ret=t.reward+t.discount*ret;
            // Train mode 2 uses the terminal win signal with a constant
            // success baseline. Discount once per round, not once per click.
            const double adv=train==2 ? failure : std::clamp(ret-t.v,-9.,9.);
            for(auto x:t.gradient) gradient[x.key]+=adv*x.x;
            if (train==1) for(auto x:t.obs) gradient[actor_size+x.key]+=adv*x.x;
            if (t.discount<1) failure*=.965;
        }
        stats[13]=int(trajectory.size());
    }
};
} // namespace rv

using namespace rv;
EXPORT int batch(const float* net,const float* parameters,const int* jobs,int count,int threads,
                 int train,double* gradient,int* stats,char* error) {
    try {
        PlayNet p;
        p.load(net);
        std::vector<std::thread> pool;
        std::mutex lock;
        std::string problem;
        std::vector<std::array<double,width>> local(threads);
        for(int k=0;k<threads;++k) pool.emplace_back([&,k] {
            for(int i=k;i<count;i+=threads) {
                try {
                    int seed=jobs[2*i+1];
                    Rollout r{p,parameters,train ? (train==1?1:2) : 0,
                              std::mt19937(unsigned(seed)^0x6c90a5d1^(train>1?unsigned(train)*0x45d9f3bu:0u)),
                              {},{},stats+i*stats_size};
                    r.run(jobs[2*i],seed,local[k].data());
                } catch(const std::exception& e) {
                    std::lock_guard<std::mutex> guard(lock);
                    if(problem.empty()) problem=std::to_string(jobs[i*2])+":"+
                         std::to_string(jobs[i*2+1])+" "+e.what();
                    stats[stats_size*i+15]=1;
                }
            }
        });
        for(auto& th:pool) th.join();
        for(auto& worker:local)
            for(int i=0;i<width;++i) gradient[i]+=worker[i];
        if(!problem.empty()) throw std::runtime_error(problem);
        return 0;
    } catch(const std::exception& e) {
        std::snprintf(error,512,"%s",e.what()); return -1;
    }
}

// Masking, encoding and actor inference are shared with the Python referee.
// No random state, full deck or game process is required by this entry point.
static int evaluate_market(const float* w,const double* data,int size,int phase,
                           int* out,float* logits,int capacity,bool all) {
    try {
        if(phase<0 || phase>2 || capacity<0) return -1;
        int i=0;
        auto get=[&]() {if(i>=size) throw std::runtime_error("short view"); return data[i++];};
        auto integer=[&]() {return int(get());};
        View v;
        v.level=integer();v.index=integer();v.length=integer();v.limit=integer();v.cost=integer();
        v.target=get();v.total=get();
        auto& s=v.s;
        s.money=integer();s.hands=integer();s.discards=integer();s.deck_left=integer();
        for(int k=4;k<=12;++k) s.levels[k]=integer();
        for(int k=0;k<=8;++k) s.deck_counts[k]=integer();
        auto item=[&]() {return Item{integer(),integer(),integer(),bool(integer())};};
        for(auto& o:v.offers) o=item();
        for(int j=integer();j>0;--j) v.seals.push_back(item());
        for(int j=integer();j>0;--j)
            s.jokers.push_back({integer(),integer(),get(),get(),get(),bool(integer())});
        for(int j=integer();j>0;--j)
            s.hand.push_back({integer(),integer(),integer(),integer(),integer(),get(),get()});
        if(i!=size) return -1;
        std::vector<Option> options;
        if(phase==2) seals(v,options);
        else market(v,options,phase==1);
        const int index=pick(options,w,nullptr,nullptr);
        // Export in generation order. A stable descending sort then preserves
        // the same first-max tie break as pick(). No softmax in either path.
        const int n=int(options.size());
        const int rows=all?n:1;
        if(capacity<rows) return n; // Size query or buffer too small. Write nothing.
        for(int j=0;j<rows;++j) {
            const auto& option=options[all?j:index];
            const Move m=option.move;
            out[4*j]=m.op;out[4*j+1]=m.slot;out[4*j+2]=m.other;out[4*j+3]=m.mask;
            logits[j]=option.z;
        }
        return n;
    } catch(...) {return -1;}
}

EXPORT int decide(const float* w,const double* data,int size,int phase,int* out,float* logits) {
    return evaluate_market(w,data,size,phase,out,logits,1,false);
}

EXPORT int market_rank_v1(const float* w,const double* data,int size,int phase,
                          int* out,float* logits,int capacity) {
    return evaluate_market(w,data,size,phase,out,logits,capacity,true);
}
