// Partition only after band seams have been reconstructed. The 50 cm lattice
// can contain multiple cells per XY. Adjacencies, never XY, determine a route.
#include "streets.hpp"
#include <iostream>
#include <numeric>
using namespace sc;
namespace {
#pragma pack(push, 1)
struct Cell {
    P p;
    double room;
    u32 ref, next[4];
};
#pragma pack(pop)
static_assert(sizeof(Cell) == 52);
constexpr double verge = 420.;
using Pair = std::pair<double, u32>;
struct Lattice {
    Mapping image;
    std::span<const Cell> cells;
    std::vector<u32> begin, reverse, component, order;
    std::vector<double> distance;
    explicit Lattice(const Path& path, const std::string& revision) : image(path) {
        auto bytes = image.bytes();
        ensure(bytes.size() >= 84 && (bytes.size() - 84) % sizeof(Cell) == 0 &&
                   !memcmp(bytes.data(), revision.data(), 64),
               "grid revision");
        cells = {reinterpret_cast<const Cell*>(bytes.data() + 84), (bytes.size() - 84) / sizeof(Cell)};
        ensure(cells.size() < 100000000, "survey too large");
        u32 n = u32(cells.size());
        begin.resize(n + 1);
        for (u32 i = 0; i < n; i++)
            for (u32 j : cells[i].next)
                if (j != nil) {
                    ensure(j < i, "bad survey link");
                    ++begin[j + 1];
                }
        std::partial_sum(begin.begin(), begin.end(), begin.begin());
        reverse.resize(begin.back());
        auto head = begin;
        for (u32 i = 0; i < n; i++)
            for (u32 j : cells[i].next)
                if (j != nil)
                    reverse[head[j]++] = i;
        distance.assign(n, inf);
    }
    template <class F> void neighbours(u32 i, F f) const {
        for (u32 j : cells[i].next)
            if (j != nil)
                f(j);
        for (auto j = begin[i]; j < begin[i + 1]; ++j)
            f(reverse[j]);
    }
    double cost(u32 a, u32 b) const {
        const P d = cells[b].p - cells[a].p;
        return std::sqrt(dot(d, d) + d.z * d.z);
    }
    void flood(const Streets& s) {
        std::priority_queue<Pair, std::vector<Pair>, std::greater<Pair>> pq;
        auto seed = [&](P p) {
            auto lo = std::lower_bound(cells.begin(), cells.end(), p.y - 41.5,
                                       [](const Cell& c, double y) { return c.p.y < y; });
            u32 id = nil;
            double best = sqr(41.5);
            for (auto it = lo; it != cells.end() && it->p.y <= p.y + 41.5;) {
                const double y = it->p.y;
                auto end = std::upper_bound(it, cells.end(), y,
                                            [](double val, const Cell& c) { return val < c.p.y; });
                auto a =
                    std::lower_bound(it, end, p.x - 41.5, [](const Cell& c, double x) { return c.p.x < x; });
                for (; a != end && a->p.x <= p.x + 41.5; ++a) {
                    const P d = a->p - p;
                    const double q = dot(d, d) + d.z * d.z;
                    if (q < best) {
                        id = u32(a - cells.begin());
                        best = q;
                    }
                }
                it = end;
            }
            if (id != nil && distance[id] > 0) {
                distance[id] = 0;
                pq.emplace(0, id);
            }
        };
        for (auto& a : s.arcs) {
            if (a.type >= Track::crossing || a.from >= a.to)
                continue;
            std::vector<P> curve{s.nodes[a.from].p};
            auto mid = s.middle(a);
            curve.insert(curve.end(), mid.begin(), mid.end());
            curve.push_back(s.nodes[a.to].p);
            double length = 0;
            for (size_t i = 1; i < curve.size(); ++i)
                length += dist(curve[i - 1], curve[i]);
            const int n = std::max(1, int(std::ceil(length / 25.)));
            size_t j = 1;
            double before = 0;
            for (int k = 0; k <= n; k++) {
                double t = k * length / n;
                while (j + 1 < curve.size() && before + dist(curve[j - 1], curve[j]) < t) {
                    before += dist(curve[j - 1], curve[j]);
                    ++j;
                }
                seed(lerp(curve[j - 1], curve[j],
                          sat((t - before) / std::max(.0001, dist(curve[j - 1], curve[j])))));
            }
        }
        std::cout << "seed cells " << pq.size() << std::endl;
        while (!pq.empty()) {
            auto [d, i] = pq.top();
            pq.pop();
            if (d > distance[i])
                continue;
            neighbours(i, [&](u32 j) {
                if (distance[j] <= d)
                    return;
                auto alt = d + cost(i, j);
                if (alt < distance[j]) {
                    distance[j] = alt;
                    pq.emplace(alt, j);
                }
            });
        }
    }
    void split(const Path& dir) {
        component.assign(cells.size(), nil);
        std::vector<std::pair<u32, u32>> sets;
        u32 linked = 0;
        for (u32 i = 0; i < cells.size(); i++) {
            if (!std::isfinite(distance[i]))
                continue;
            ++linked;
            if (distance[i] <= verge || component[i] != nil)
                continue;
            u32 start = u32(order.size());
            order.push_back(i);
            component[i] = i;
            for (size_t j = start; j < order.size(); ++j) {
                neighbours(order[j], [&](u32 k) {
                    if (distance[k] > verge && component[k] == nil) {
                        component[k] = i;
                        order.push_back(k);
                    }
                });
            }
            sets.emplace_back(u32(order.size()) - start, start);
        }
        std::sort(sets.begin(), sets.end(), [](auto a, auto b) {
            return a.first > b.first || (a.first == b.first && a.second < b.second);
        });
        std::cout << "cells " << cells.size() << " linked " << linked << " interior " << order.size()
                  << " components " << sets.size() << std::endl;
        auto out = dir / "regions";
        std::filesystem::create_directories(out);
        std::ofstream f(dir / "regions.csv");
        f.exceptions(std::ios::badbit | std::ios::failbit);
        f << "id,cells,deep,peak,x0,y0,z0,x1,y1,z1,loose\n";
        std::vector<double> r(cells.size(), inf);
        std::vector<u32> remap(cells.size(), nil);
        u32 label = 0;
        for (auto [n, start] : sets) {
            label++;
            auto list = std::span<u32>(order).subspan(start, n);
            double peak = 0, x = inf, y = inf, z = inf, X = -inf, Y = -inf, Z = -inf;
            u32 deep = 0, loose = 0;
            for (auto v : list) {
                auto p = cells[v].p;
                x = std::min(x, p.x);
                y = std::min(y, p.y);
                z = std::min(z, p.z);
                X = std::max(X, p.x);
                Y = std::max(Y, p.y);
                Z = std::max(Z, p.z);
                peak = std::max(peak, distance[v]);
                deep += distance[v] > 1000.;
                loose += cells[v].room >= 549.9;
            }
            f << label << ',' << n << ',' << deep << ',' << peak << ',' << x << ',' << y << ',' << z << ','
              << X << ',' << Y << ',' << Z << ',' << loose << '\n';
            if (!deep)
                continue;
            std::priority_queue<Pair, std::vector<Pair>, std::greater<Pair>> pq;
            std::vector<u32> members(list.begin(), list.end());
            // Extend towards R3.1 only; never borrow another block's interior.
            for (auto v : list)
                r[v] = 0;
            auto grow = [&](u32 i, double d) {
                neighbours(i, [&](u32 j) {
                    if (component[j] != nil || r[j] <= d)
                        return;
                    double k = d + cost(i, j);
                    if (k < 690. && k < r[j]) {
                        if (!std::isfinite(r[j]))
                            members.push_back(j);
                        r[j] = k;
                        pq.emplace(k, j);
                    }
                });
            };
            for (auto v : list)
                grow(v, 0.);
            while (!pq.empty()) {
                auto [d, i] = pq.top();
                pq.pop();
                if (d <= r[i])
                    grow(i, d);
            }
            std::sort(members.begin(), members.end());
            for (u32 i = 0; i < members.size(); i++)
                remap[members[i]] = i;
            std::ofstream stream(out / (std::to_string(label) + ".dat"), std::ios::binary);
            stream.exceptions(std::ios::badbit | std::ios::failbit);
            for (auto id : members) {
                Cell c = cells[id];
                for (auto& j : c.next)
                    if (j != nil)
                        j = remap[j];
                stream.write(reinterpret_cast<const char*>(&c), sizeof(c));
                stream.write(reinterpret_cast<const char*>(&distance[id]), sizeof(double));
                stream.write(reinterpret_cast<const char*>(&id), sizeof(u32));
            }
            for (auto v : members) {
                r[v] = inf;
                remap[v] = nil;
            }
        }
        std::ofstream costs(dir / "distances.bin", std::ios::binary);
        costs.write(reinterpret_cast<const char*>(distance.data()), sizeof(double) * distance.size());
    }
};
} // namespace
int main(int argc, char** argv) try {
    ensure(argc == 3, "sc_block_regions map work");
    auto map = std::filesystem::u8path(argv[1]), dir = std::filesystem::u8path(argv[2]);
    Planner planner(map);
    ensure(bool(planner.streetMap), "missing primary streets");
    Lattice g(dir / "city.dat", planner.w.revision);
    g.flood(*planner.streetMap);
    g.split(dir);
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << "\n";
    return 1;
}
