#include "cost.hpp"
#include <atomic>
#include <iostream>
#include <mutex>
#include <thread>

namespace sc {
namespace {
template <class Body> void parallel(u32 jobs, u32 count, u32 block, Body body) {
    std::atomic<u32> next{};
    std::mutex lock;
    std::exception_ptr error;
    std::vector<std::jthread> threads;
    for (u32 n = 0; n < jobs; ++n)
        threads.emplace_back([&] {
            try {
                body([&](const auto& f) {
                    for (u32 i = next.fetch_add(block); i < count; i = next.fetch_add(block))
                        for (u32 j = i; j < std::min(i + block, count); ++j)
                            f(j);
                });
            } catch (...) {
                std::lock_guard guard(lock);
                error = std::current_exception();
                next = count;
            }
        });
    threads.clear();
    if (error)
        std::rethrow_exception(error);
}
template <class T> void append(std::ofstream& f, const std::vector<T>& v) {
    f.write(reinterpret_cast<const char*>(v.data()), std::streamsize(v.size() * sizeof(T)));
}
// A medial anchor on a portal is chosen against *walls*, not triangle width.
// Do not pay a second radius on a mesh eroded at bake time. Separate samples
// of height, clearance and lane price allow the runtime to move off the ridge.
BakedGate anchor(const World& w, u32 k, std::span<const Wall> near) {
    const auto [a, b] = w.portal(k);
    const double span = dist(a, b);
    const int n = std::clamp(2 * int(std::ceil(span / 250)), 2, 18);
    double best = -inf, gap = 0, lane = 0;
    P p{};
    for (int i = 0; i <= n; i++) {
        double t = .04 + .92 * i / n;
        auto q = lerp(a, b, t);
        double room = Field::room(near, q), road = w.road(q);
        double score = room - 130 * road - 15 * std::abs(t - .5);
        if (score > best) {
            p = q;
            best = score;
            gap = room;
            lane = road;
        }
    }
    w.height(w.from[k], p);
    return {float(p.x), float(p.y), float(p.z), float(gap), float(span), float(lane), 0};
}
Travel makeTravel(const World& w, const Graph& g, u32 from, u32 target, std::span<const Wall> walls) {
    auto a = g.gate[from].point(), b = g.gate[target].point();
    auto length = dist(a, b);
    double room = std::min(g.gate[from].room, g.gate[target].room);
    const int n = std::clamp(int(std::ceil(length / 110.)), 1, 64);
    for (int j = 1; j < n && room > 1; ++j)
        room = Field::room(walls, lerp(a, b, double(j) / n), room);
    auto cost = w.price(a, b, 90.);
    return {target,           float(length),       float(bearing(a, b)), float(room),
            float(cost.road), float(cost.terrain), float(cost.skew)};
}
struct Macro {
    Connection data{};
    std::vector<u32> ids;
    std::vector<Knot> knots;
};
// Shorten a sequence only if it still crosses the original openings in order,
// with room at each opening. Linear interpolation in XY is safe within each
// convex face. Z and capsule travel are checked separately before use.
bool chord(const World& w, std::span<const u32> sequence) {
    auto& g = w.graph;
    auto a = g.gate[sequence.front()].point(), b = g.gate[sequence.back()].point();
    auto d = b - a;
    double last = 0;
    for (size_t i = 1; i + 1 < sequence.size(); i++) {
        auto k = sequence[i];
        auto [u, v] = w.portal(k);
        auto axis = v - u;
        double det = cross(d, axis);
        if (std::abs(det) < 1.e-6)
            return false;
        double along = cross(u - a, axis) / det, t = cross(u - a, d) / det;
        const double inset = std::min(.23, 40. / std::max(1.f, g.gate[k].span));
        if (along < last || along > 1 || t < inset || t > 1 - inset)
            return false;
        last = along;
    }
    return true;
}
std::vector<Knot> skin(const World& w, const std::vector<u32>& through) {
    auto& g = w.graph;
    std::vector<P> line;
    line.push_back(g.gate[through[0]].point());
    for (size_t i = 0; i + 1 < through.size();) {
        size_t best = i + 1;
        for (size_t j = i + 2; j < through.size() && j <= i + 45; j++) {
            if (chord(w, std::span(through).subspan(i, j - i + 1)))
                best = j;
            else if (j > best + 3)
                break;
        }
        i = best;
        auto p = g.gate[through[i]].point();
        if (dist(line.back(), p) > 1.)
            line.push_back(p);
    }
    if (line.size() < 3)
        return {};
    std::vector<Knot> knots;
    auto emit = [&](P p) { knots.push_back({float(p.x), float(p.y), float(p.z)}); };
    // These are suggestions. Never trust a precomputed arc as a final trace.
    for (size_t i = 1; i + 1 < line.size(); i++) {
        auto a = line[i - 1], p = line[i], b = line[i + 1];
        double cut = std::min(420., .43 * std::min(dist(a, p), dist(p, b)));
        if (cut < 18. || angle(p - a, b - p) > 2.8) {
            emit(p);
            continue;
        }
        auto x = lerp(p, a, cut / dist(a, p)), y = lerp(p, b, cut / dist(p, b));
        for (int j = 0; j <= 4; j++)
            emit(fillet(x, p, y, j * .25));
    }
    return knots;
}
void connect(const World& w, u32 entry, std::vector<Macro>& output) {
    const auto& g = w.graph;
    const auto zone = w.faces[w.edges[entry].to].region;
    struct State {
        double cost, yaw, run, speed;
        u32 prev;
    };
    using Item = std::pair<double, u32>;
    std::priority_queue<Item, std::vector<Item>, std::greater<>> heap;
    std::unordered_map<u32, State> found;
    auto a = g.gate[entry].point();
    auto initial = bearing(w.center(w.from[entry]), a);
    found.emplace(entry, State{0, initial, 250, sprint, nil});
    heap.emplace(0, entry);
    while (!heap.empty()) {
        auto [cost, i] = heap.top();
        heap.pop();
        auto here = found.at(i);
        if (here.cost != cost)
            continue;
        if (w.faces[w.edges[i].to].region != zone) {
            Macro m;
            auto& c = m.data;
            c.exit = i;
            c.gap = g.gate[entry].room;
            c.radius = 1.e6f;
            for (u32 j = i; j != entry; j = found.at(j).prev)
                m.ids.push_back(j);
            std::reverse(m.ids.begin(), m.ids.end());
            std::vector<u32> chain{entry};
            double runIn = 0, yaw = 0, speed = sprint;
            for (auto j : m.ids) {
                auto r = chain.back();
                auto links = g.steps(r);
                auto leg =
                    std::find_if(links.begin(), links.end(), [&](const Travel& t) { return t.exit == j; });
                ensure(leg != links.end(), "missing transition in baked path");
                if (r == entry) {
                    c.headingIn = leg->yaw;
                    runIn = leg->length;
                    yaw = leg->yaw;
                }
                auto turn = turnCost(bend(yaw, leg->yaw), runIn, leg->length, g.gate[r].room, speed);
                c.radius = std::min(c.radius, float(turn.radius));
                c.seconds += float(travelTime(leg->length, turn.speed, sprint) + turn.delay);
                c.gap = std::min(c.gap, leg->room);
                c.road += leg->road;
                c.terrain += leg->terrain;
                c.length += leg->length;
                c.headingOut = leg->yaw;
                yaw = leg->yaw;
                runIn = leg->length;
                speed = leg->length > 230 ? sprint : turn.speed;
                chain.push_back(j);
            }
            m.knots = skin(w, chain);
            output.push_back(std::move(m));
            continue;
        }
        for (const auto& leg : g.steps(i)) {
            auto j = leg.exit;
            if (w.edges[j].to == w.from[entry] && w.from[j] == w.edges[entry].to)
                continue;
            double t = cost + transitionCost(leg, here.run, here.yaw, g.gate[i].room, here.speed) + .0001;
            auto it = found.find(j);
            if (it != found.end() && it->second.cost <= t)
                continue;
            auto turn = turnCost(bend(here.yaw, leg.yaw), here.run, leg.length, g.gate[i].room, here.speed);
            found[j] = {t, leg.yaw, leg.length, leg.length > 230 ? sprint : turn.speed, i};
            heap.emplace(t, j);
        }
    }
}
} // namespace

void bake(const Path& dir, u32 jobs) {
    auto t = Clock::now();
    World w(dir, false);
    const auto n = w.meta.arcs;
    std::vector<BakedGate> ga(n);
    std::vector<u32> offsets(n + 1), macro(n + 1), sources;
    const auto& f = w.faces;
    const auto& e = w.edges;
    // Disjoint ground components are a negative reachability certificate.
    // Membership is never used to grant a path through a one-way portal.
    std::vector<u32> island(f.size());
    for (u32 i = 0; i < f.size(); i++)
        island[i] = i;
    auto root = [&](u32 i) {
        while (island[i] != i) {
            island[i] = island[island[i]];
            i = island[i];
        }
        return i;
    };
    for (u32 i = 0; i < n; i++) {
        auto a = root(w.from[i]), b = root(e[i].to);
        if (a != b)
            island[std::max(a, b)] = std::min(a, b);
    }
    u32 components = 0;
    for (u32 i = 0; i < f.size(); i++) {
        island[i] = root(i);
        if (island[i] == i)
            ++components;
    }
    std::cout << "ground components=" << components << std::endl;
    u32 count = 0;
    for (u32 k = 0; k < n; k++) {
        auto [a, b] = w.portal(k);
        ga[k].first = count;
        count += 1 + std::max(1u, u32(std::ceil(dist(a, b) / 28.)));
        u32 next = e[k].to;
        if (f[w.from[k]].region != f[next].region)
            sources.push_back(k);
        u32 degree = 0;
        for (u32 j = f[next].begin; j < w.end(next); ++j)
            if (e[j].to != w.from[k])
                degree++;
        offsets[k + 1] = offsets[k] + degree;
    }
    std::cout << "V9 " << w.revision << " faces=" << f.size() << " arcs=" << n << " walls=" << w.walls.size()
              << " region entries=" << sources.size() << " import_ms=" << ms(t) << std::endl;
    std::vector<uint16_t> profile(count);
    parallel(jobs, w.meta.faces, 160, [&](auto each) {
        Neighbours work(w);
        each([&](u32 i) {
            if (f[i].begin == w.end(i))
                return;
            work.collect(w, i);
            for (u32 k = f[i].begin; k < w.end(i); k++) {
                auto [a, b] = w.portal(k);
                auto first = ga[k].first;
                const u32 pieces = std::max(1u, u32(std::ceil(dist(a, b) / 28.)));
                for (u32 j = 0; j <= pieces; j++) {
                    auto gap = Field::room(work.nearby, lerp(a, b, double(j) / pieces));
                    profile[first + j] = uint16_t(std::round(gap * 100.));
                }
                auto gate = anchor(w, k, work.nearby);
                gate.first = first;
                ga[k] = gate;
            }
        });
    });
    w.graph.gate = ga;
    std::cout << "baked clearance samples=" << profile.size() << " ms=" << ms(t) << std::endl;
    std::vector<Travel> legs(offsets.back());
    // Parallelize over the *interior* face so each wall set is built once.
    std::vector<std::vector<u32>> incoming(f.size());
    for (u32 k = 0; k < n; k++)
        incoming[e[k].to].push_back(k);
    parallel(jobs, w.meta.faces, 128, [&](auto each) {
        Neighbours work(w);
        each([&](u32 i) {
            if (incoming[i].empty() || w.end(i) - f[i].begin < 1)
                return;
            work.collect(w, i);
            for (auto k : incoming[i]) {
                u32 p = offsets[k];
                for (auto j = f[i].begin; j < w.end(i); j++) {
                    if (e[j].to == w.from[k])
                        continue;
                    legs[p++] = makeTravel(w, w.graph, k, j, work.nearby);
                }
                ensure(p == offsets[k + 1], "transition size");
            }
        });
    });
    incoming.clear();
    w.graph.legs = legs;
    w.graph.offsets = offsets;
    std::cout << "transition records=" << legs.size() << " ms=" << ms(t) << std::endl;
    std::vector<std::vector<Macro>> groups(sources.size());
    parallel(jobs, u32(sources.size()), 2,
             [&](auto each) { each([&](u32 i) { connect(w, sources[i], groups[i]); }); });
    std::vector<Connection> links;
    std::vector<u32> seq;
    std::vector<Knot> knots;
    for (u32 i = 0; i < sources.size(); ++i) {
        for (auto& row : groups[i]) {
            auto c = row.data;
            c.first = u32(seq.size());
            c.count = u32(row.ids.size());
            c.curveFirst = u32(knots.size());
            c.curveCount = u32(row.knots.size());
            seq.insert(seq.end(), row.ids.begin(), row.ids.end());
            knots.insert(knots.end(), row.knots.begin(), row.knots.end());
            links.push_back(c);
        }
        macro[sources[i] + 1] = u32(groups[i].size());
        groups[i].clear();
    }
    for (u32 k = 0; k < n; k++)
        macro[k + 1] += macro[k];
    std::cout << "region connectors=" << links.size() << " via=" << seq.size()
              << " curve knots=" << knots.size() << " ms=" << ms(t) << std::endl;
    GraphHeader h{};
    std::memcpy(h.magic, "SCGRPH05", 8);
    std::memcpy(h.inputs, w.meta.inputs, 32);
    h.components = components;
    h.samples = u32(profile.size());
    h.gates = n;
    h.steps = u32(legs.size());
    h.chains = u32(links.size());
    h.sequence = u32(seq.size());
    h.knots = u32(knots.size());
    h.regions = w.meta.regions;
    h.worldHash = w.hash;
    const auto tmp = dir / "graph.part";
    {
        std::ofstream file(tmp, std::ios::binary | std::ios::trunc);
        file.exceptions(std::ios::failbit | std::ios::badbit);
        file.write(reinterpret_cast<const char*>(&h), sizeof h);
        append(file, ga);
        append(file, offsets);
        append(file, legs);
        append(file, macro);
        append(file, links);
        append(file, seq);
        append(file, knots);
        append(file, island);
        append(file, profile);
        file.close();
    }
    {
        Mapping view(tmp);
        h.graphHash = checksum(view.bytes().subspan(sizeof h)) ^
                      checksum(view.bytes().first(offsetof(GraphHeader, graphHash)));
    }
    {
        std::fstream file(tmp, std::ios::binary | std::ios::in | std::ios::out);
        file.exceptions(std::ios::failbit | std::ios::badbit);
        file.write(reinterpret_cast<const char*>(&h), sizeof h);
        file.close();
    }
    std::filesystem::rename(tmp, dir / "graph.bin");
    std::cout << "graph bytes=" << std::filesystem::file_size(dir / "graph.bin") << " bake_ms=" << ms(t)
              << std::endl;
}
} // namespace sc
