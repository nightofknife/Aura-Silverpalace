#include "cost.hpp"
#include "streets.hpp"
#include "network.hpp"
#include <future>
namespace sc {
namespace {
struct Label {
    u32 gate, prev, shortcut;
    double cost, heading, incoming, speed;
};
using Queue =
    std::priority_queue<std::pair<double, u32>, std::vector<std::pair<double, u32>>, std::greater<>>;
u64 key(const Label& node) {
    const unsigned h = unsigned((std::remainder(node.heading, 2 * pi) + pi) * (8 / pi) + .5) & 15;
    return u64(node.gate) * 48 + 16 * gear(node.speed) + h;
}
struct Preference {
    double lane, width, turn;
    bool hierarchical;
};
constexpr Preference modes[] = {
    {1., 1., .38, true},    // portal graph with in-region witness chains
    {1.15, 1., .32, false}, // full directed graph, prefer sidewalks
    {.03, .65, .23, false}, // time alternative, priced with full road cost at the end
    {.8, 3., .55, false}    // prefer wider approaches
};
constexpr u32 expansionLimit = 175000;

// A free crossing is especially useful across an open square, where a
// medial anchor may send a route to the far end of a long portal. Carry
// the last crossing forward, keeping the proposal inside the opening.
std::optional<Topology>
projected(const World& w, Floor start, Floor goal, double yaw, sc_stats& stats, bool sidewalks, u32 budget = expansionLimit) {
    struct Item {
        u32 face, arc, prev;
        P p;
        double yaw, cost;
    };
    std::unordered_map<u32, u32> best;
    Queue q;
    std::vector<Item> labels;
    auto push = [&](Item v) {
        auto i = best.find(v.face);
        if (i != best.end() && labels[i->second].cost <= v.cost)
            return;
        const auto j = u32(labels.size());
        best[v.face] = j;
        labels.push_back(v);
        q.emplace(v.cost + dist(v.p, goal.p) / sprint, j);
    };
    push({start.id, nil, nil, start.p, yaw, 0});
    u32 n = 0;
    while (!q.empty() && n++ < budget) {
        auto i = q.top().second;
        q.pop();
        auto cur = labels[i];
        if (best[cur.face] != i)
            continue;
        ++stats.expansions;
        if (cur.face == goal.id) {
            Topology result;
            result.kind = sidewalks ? 5 : 4;
            for (auto j = i; labels[j].prev != nil; j = labels[j].prev)
                result.edges.push_back(labels[j].arc);
            std::reverse(result.edges.begin(), result.edges.end());
            return result;
        }
        for (auto k = w.faces[cur.face].begin; k < w.end(cur.face); ++k) {
            auto [a, b] = w.portal(k);
            P v = b - a;
            auto target = lerp(a, b, .16 + .68 * sat(dot(cur.p - a, v) / std::max(1., dot(v, v))));
            double d = dist(cur.p, target), heading = bearing(cur.p, target);
            double seconds = std::hypot(d, cur.p.z - target.z) / sprint;
            double extra = sat(d / 300.) * std::max(0., bend(cur.yaw, heading) / omega - seconds * .5);
            if (sidewalks) {
                auto c = w.price(cur.p, target, 140.);
                extra += (1.35 * c.road + c.terrain) / sprint;
            }
            push({w.edges[k].to, k, i, target, d > 50 ? heading : cur.yaw, cur.cost + seconds + extra});
        }
    }
    return std::nullopt;
}
} // namespace
// Region shortcuts retain the original ordered arcs. A coarse search result
// never grants permission to leave its floor. Full graph runs can choose a
// different ingress, speed band or a different side of the same street.
std::optional<Topology> Planner::search(u32 mode, u32 budget) {
    if (mode >= 4)
        return projected(w, start, goal, request.yaw_deg * rad, stats, mode == 5, budget);
    const auto& pref = modes[mode];
    const auto& g = w.graph;
    if (start.id == goal.id)
        return Topology{};
    const auto targetRegion = w.faces[goal.id].region;
    Queue queue;
    std::vector<Label> nodes;
    nodes.reserve(4096);
    std::unordered_map<u64, u32> best;
    best.reserve(4096);
    auto offer = [&](Label node) {
        auto k = key(node);
        auto old = best.find(k);
        if (old != best.end() && nodes[old->second].cost <= node.cost + 1e-6)
            return;
        u32 index = u32(nodes.size());
        best[k] = index;
        nodes.push_back(node);
        double left = dist(g.gate[node.gate].point(), goal.p) / sprint;
        queue.emplace(node.cost + left, index);
    };
    auto price = [&](double distance, double width, double road, double terrain) {
        return (pref.lane * road + terrain + pref.width * cramped(width) * distance) / sprint;
    };
    for (auto i = w.faces[start.id].begin; i < w.end(start.id); ++i) {
        auto a = g.gate[i].point();
        double length = dist(start.p, a), yaw = bearing(start.p, a);
        auto c = w.price(start.p, a);
        double turn = std::max(0., bend(request.yaw_deg * rad, yaw) / omega - length / sprint * .5);
        auto seconds = travelTime(length, request.velocity_cm_s, sprint) + turn +
                       price(length, g.gate[i].room, c.road, c.terrain);
        offer({i, nil, nil, seconds, yaw, length, length > 240 ? sprint : run});
    }
    u32 finish = nil, expanded = 0;
    double winner = inf;
    while (!queue.empty() && expanded < budget) {
        auto [bound, index] = queue.top();
        queue.pop();
        if (bound >= winner)
            break;
        auto node = nodes[index];
        if (best.at(key(node)) != index)
            continue;
        ++expanded;
        const auto gate = node.gate, face = w.edges[gate].to;
        auto p = g.gate[gate].point();
        const double gap = g.gate[gate].room;
        if (face == goal.id) {
            auto length = dist(p, goal.p);
            auto c = w.price(p, goal.p);
            auto tc =
                turnCost(bend(node.heading, bearing(p, goal.p)), node.incoming, length, gap, node.speed);
            double cost = node.cost + travelTime(length, tc.speed, walk) + tc.delay * pref.turn +
                          price(length, gap, c.road, c.terrain);
            if (cost < winner) {
                winner = cost;
                finish = index;
            }
            continue;
        }
        if (pref.hierarchical && w.faces[face].region != targetRegion && !g.connections(gate).empty()) {
            // All recorded transfers end on a real directed exit of this region.
            for (auto& c : g.connections(gate)) {
                auto tc = turnCost(bend(node.heading, c.headingIn), node.incoming, c.length, gap, node.speed);
                auto length = c.length;
                const double seconds = length / sprint +
                                       pref.turn * (tc.delay + std::max(0., c.seconds - length / sprint)) +
                                       price(length, std::max(80.f, c.gap), c.road, c.terrain);
                offer({c.exit, index, u32(&c - g.links.data()), node.cost + seconds, c.headingOut,
                       std::min(350., double(length)), c.radius * omega >= sprint ? sprint : run});
            }
            continue;
        }
        for (const auto& e : g.steps(gate)) {
            const double length = e.length;
            const double heading = length < 8 ? node.heading : e.yaw;
            auto turn = turnCost(bend(node.heading, heading), node.incoming, length, gap, node.speed);
            // Keep a long turn from being charged repeatedly on a sliver of mesh.
            const double wgt = std::min(1., length / 170.);
            const double trans = travelTime(length, turn.speed, sprint);
            double seconds = length / sprint + pref.turn * wgt * (turn.delay + trans - length / sprint) +
                             price(length, e.room, e.road + (mode == 1 ? 2.5 * e.skew : 0), e.terrain) +
                             .00001;
            offer({e.exit, index, nil, node.cost + seconds, heading, length,
                   length > 240 ? sprint : turn.speed});
        }
    }
    stats.expansions += expanded;
    if (finish == nil)
        return std::nullopt;
    Topology result;
    result.weight = winner;
    result.kind = mode;
    for (u32 i = finish; i != nil;) {
        const auto& n = nodes[i];
        if (n.shortcut == nil)
            result.edges.push_back(n.gate);
        else {
            auto& c = g.links[n.shortcut];
            for (u32 k = c.count; k > 0; k--)
                result.edges.push_back(g.seq[c.first + k - 1]);
            result.shortcuts.push_back(n.shortcut);
        }
        i = n.prev;
    }
    std::reverse(result.edges.begin(), result.edges.end());
    std::reverse(result.shortcuts.begin(), result.shortcuts.end());
    stats.shortcuts += u32(result.shortcuts.size());
    return result;
}
int Planner::plan(const sc_request& query) {
    const auto begin = Clock::now();
    results.clear();
    error.clear();
    field.reset();
    stats = {};
    street = {};
    networkStats = {};
    streetPath.clear();
    streetUses.clear();
    request = query;
    auto done = [&](int code, const char* why) {
        stats.total_ms = ms(begin);
        stats.candidates = u32(results.size());
        error = why;
        return code;
    };
    if (query.workers > 4 || !std::isfinite(query.yaw_deg) || !std::isfinite(query.velocity_cm_s) ||
        query.velocity_cm_s < 0 || query.velocity_cm_s > 2000 || query.limit > 64)
        return done(SC_INVALID, "invalid request");
    if (auto rc = w.locate(query.start, query.from_surface, start))
        return done(rc, "start");
    if (auto rc = w.locate(query.goal, query.to_surface, goal))
        return done(rc, "goal");
    stats.locate_ms = ms(begin);
    if (w.graph.island[start.id] != w.graph.island[goal.id])
        return done(SC_NO_PATH, "disconnected_ground_components");
    if (streetMap && streetMode) {
        auto arrival = Clock::now();
        bool found = network ? planNetwork(*this) : planStreet(*this);
        street.elapsed_ms = ms(arrival);
        if (found)
            return done(SC_OK, "");
        if (network) {
            networkStats.mode=4;
            stats={};
            stats.locate_ms=std::chrono::duration<double,std::milli>(arrival-begin).count();
        }
    }
    std::vector<Topology> topologies;
    bool budget = false;
    for (u32 mode = 0; mode < std::size(modes) + 2; mode++) {
        auto before = stats.expansions;
        auto route =
            mode >= 4 ? projected(w, start, goal, query.yaw_deg * rad, stats, mode == 5) : search(mode);
        if (!route) {
            budget |= stats.expansions - before >= expansionLimit;
            if (mode == 1 && !budget && topologies.empty())
                break;
            continue;
        }
        bool duplicate = false;
        for (auto& prior : topologies)
            if (prior.edges == route->edges) {
                duplicate = true;
                break;
            }
        if (!duplicate)
            topologies.push_back(std::move(*route));
        if (start.id == goal.id)
            break;
    }
    stats.search_ms = ms(begin) - stats.locate_ms;
    stats.topologies = u32(topologies.size());
    if (topologies.empty())
        return done(budget ? SC_BUDGET : SC_NO_PATH, budget ? "budget" : "no_directed_path");
    const auto shapeStart = Clock::now();
    const size_t workers = query.workers ? query.workers : 4;
    // Form alternatives concurrently but merge in generation order. Ties
    // and output geometry must not depend on thread scheduling.
    for (size_t first = 0; first < topologies.size(); first += workers) {
        std::vector<std::future<std::pair<std::vector<PathLine>, sc_stats>>> futures;
        const auto stop = std::min(first + workers, topologies.size());
        for (size_t i = first + 1; i < stop; i++) {
            futures.push_back(std::async(std::launch::async, [this, &topologies, i] {
                Planner task(*this, Worker{});
                task.shape(topologies[i]);
                return std::make_pair(std::move(task.results), task.stats);
            }));
        }
        shape(topologies[first]);
        for (auto& task : futures) {
            auto [lines, s] = task.get();
            stats.anchors_ms += s.anchors_ms;
            stats.sweep_ms += s.sweep_ms;
            stats.refine_ms += s.refine_ms;
            stats.rejected += s.rejected;
            stats.inspected += s.inspected;
            for (auto& line : lines)
                results.push_back(std::move(line));
        }
    }
    polish();
    std::stable_sort(results.begin(), results.end(), [](auto& a, auto& b) { return a.score < b.score; });
    // When returning multiple options, include a wider turn that avoids a
    // walk transition without following a vehicle lane for too long.
    if (query.limit != 1 && results.size() > 3 && results.front().metrics.peak_turn_deg > 70. * 100. / run) {
        const auto& top = results.front();
        auto alternative = std::find_if(results.begin() + 1, results.end(), [&](const auto& v) {
            const auto& a = top.metrics;
            const auto& b = v.metrics;
            return b.peak_turn_deg <= 70. * 100. / run && b.estimate_s <= a.estimate_s + 1. &&
                   b.margin_cm + .5 >= std::min(a.margin_cm, 65.) && b.road_cm <= a.road_cm + 450. &&
                   b.along_cm <= a.along_cm + 60. && v.score < top.score + 3.;
        });
        if (alternative != results.end())
            std::rotate(results.begin() + 1, alternative, alternative + 1);
    }
    u32 kept = 0;
    const auto count = query.limit ? query.limit : 6u;
    for (size_t i = 0; i < results.size() && kept < count; ++i) {
        if (!profile(results[i])) {
            ++stats.rejected;
            continue;
        }
        if (kept != i)
            results[kept] = std::move(results[i]);
        ++kept;
    }
    results.resize(kept);
    stats.shape_ms = ms(shapeStart);
    if (results.empty())
        return done(SC_NO_GEOMETRY, "no_verified_ground_profile");
    return done(SC_OK, "");
}
} // namespace sc
