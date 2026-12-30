#include "streets.hpp"
#include "cost.hpp"

namespace sc {
namespace {
// The running search sees a directed graph of fully swept, grade-aware
// transitions. No coordinates, route IDs or actor state from benchmarks.
struct Approach {
    u32 node;
    double length, heading, room, road, lane, skew, along, terrain;
};
struct JunctionLabel {
    u32 at, previous, via;
    double price, heading, last, distance;
};
struct Chain {
    std::vector<u32> arcs;
    double cost = inf;
};
struct Option {
    PathLine route;
    std::vector<u32> edges;
    double reuse = 0., span = 0.;
    double score = inf;
};

std::vector<Approach> approach(Planner& p, const Streets& g, Floor origin, Floor target, bool leave) {
    std::vector<std::pair<double, u32>> near;
    const double direct = dist(origin.p, target.p);
    const double range = std::clamp(.27 * direct + 350., 1450., 3800.);
    const auto& w = p.w;
    for (int x = g.grid.cell(origin.p.x - range); x <= g.grid.cell(origin.p.x + range); x++)
        for (int y = g.grid.cell(origin.p.y - range); y <= g.grid.cell(origin.p.y + range); y++) {
            auto bucket = g.grid.cells.find(Lookup::key(x, y));
            if (bucket == g.grid.cells.end())
                continue;
            for (auto i : bucket->second) {
                const auto& n = g.nodes[i];
                double d = dist(n.p, origin.p);
                if (d < 45. || d > range || w.graph.island[n.face] != w.graph.island[origin.id] ||
                    std::abs(n.p.z - origin.p.z) > .55 * d + 45.)
                    continue;
                double extra = d + dist(n.p, target.p) - direct;
                if (extra > std::min(3000., .3 * direct + 500.))
                    continue;
                near.emplace_back(extra + .23 * d, i);
            }
        }
    std::sort(near.begin(), near.end());
    std::vector<Approach> open;
    for (auto [rank, i] : near) {
        if (open.size() >= 32)
            break;
        auto a = leave ? origin : g.nodes[i].floor(), b = leave ? g.nodes[i].floor() : origin;
        if (!w.visible(a, b))
            continue;
        const double length = dist(a.p, b.p);
        const auto c = w.price(a.p, b.p, 45.);
        if (c.parallel > 115. || c.terrain > 100.)
            continue;
        double room = g.nodes[i].gap;
        const int n = int(std::ceil(length / 80.));
        double z = a.p.z;
        for (int j = 1; j < n && room > 35.; ++j) {
            auto q = lerp(a.p, b.p, double(j) / n);
            q.z = z;
            Floor f;
            if (w.locate(q, 0, f)) {
                room = 0.;
                break;
            }
            z = f.p.z;
            room = std::min(room, p.field.room(f.id, f.p));
        }
        if (room > 35.)
            open.push_back(
                {i, length, bearing(a.p, b.p), room, c.road, c.lane, c.skew, c.parallel, c.terrain});
    }
    return open;
}

Chain search(Planner& p,
             const Streets& g,
             const std::vector<Approach>& head,
             const std::vector<Approach>& tail,
             int pref) {
    std::unordered_map<u32, const Approach*> exits;
    for (const auto& t : tail)
        exits.emplace(t.node, &t);
    std::priority_queue<std::pair<double, u32>, std::vector<std::pair<double, u32>>, std::greater<>> queue;
    std::vector<JunctionLabel> labels;
    labels.reserve(8192);
    std::unordered_map<u32, u32> visited;
    visited.reserve(8192);
    const auto distance = dist(p.start.p, p.goal.p);
    const double maxLength = 1.32 * distance + 320.;
    const double exposure = pref == 1 ? .75 : pref == 2 ? 1.85 : pref == 3 ? .23 : pref == 4 ? .04 : 1.1;
    const double curve = pref == 1 ? 1.85 : pref == 2 ? .84 : pref == 3 ? .45 : pref == 4 ? .19 : 1.2;
    const double clearance = pref == 2 ? 2.2 : pref == 3 ? .55 : 1.2;
    auto push = [&](JunctionLabel x) {
        const double left = dist(g.nodes[x.at].p, p.goal.p);
        if (x.distance + left > maxLength)
            return;
        u32 id = u32(labels.size());
        if (x.via != nil) {
            auto it = visited.find(x.via);
            if (it != visited.end() && labels[it->second].price <= x.price + .00001)
                return;
            visited[x.via] = id;
        }
        labels.push_back(x);
        queue.emplace(x.price + left / sprint, id);
    };
    auto travel = [&](double t, double length, double room, double road, double skew, double along,
                      double terrain) {
        return t +
               (clearance * cramped(room) * length + exposure * (road + 2.9 * skew + 4. * along) + terrain) /
                   sprint;
    };
    for (const auto& a : head) {
        const double entrance =
            std::max(0., bend(p.request.yaw_deg * rad, a.heading) / omega - a.length / sprint * .5);
        auto price = travel(a.length / sprint, a.length, a.room, a.road, a.skew, a.along, a.terrain);
        push({a.node, nil, nil, price + entrance, a.heading, a.length, a.length});
    }
    Chain result;
    u32 best = nil;
    const double maxExpand = std::clamp(2600. + distance * .78, 3000., 62000.);
    u32 expansions = 0;
    while (!queue.empty() && expansions < maxExpand) {
        auto [bound, id] = queue.top();
        queue.pop();
        if (bound >= result.cost)
            break;
        const auto x = labels[id];
        if (x.via != nil && visited.at(x.via) != id)
            continue;
        ++expansions;
        const auto& here = g.nodes[x.at];
        auto penalty = [&](double heading, double len) {
            const auto turn = bend(x.heading, heading);
            if (turn > 2.36)
                return inf;
            const auto tc = turnCost(turn, x.last, len, here.gap, sprint);
            const double ramp = std::max(0., 1. - tc.radius * omega / sprint);
            return curve * (.22 * turn * turn + .12 * turn + tc.delay + 1.9 * ramp * ramp);
        };
        auto it = exits.find(x.at);
        if (it != exits.end() && x.via != nil) {
            const auto& a = *it->second;
            const auto price =
                x.price + penalty(a.heading, a.length) +
                travel(a.length / sprint, a.length, a.room, a.road, a.skew, a.along, a.terrain);
            if (price < result.cost && x.distance + a.length <= maxLength) {
                best = id;
                result.cost = price;
            }
        }
        for (const auto& e : g.out(x.at)) {
            if ((x.previous != nil && e.to == labels[x.previous].at) || x.distance + e.length > maxLength)
                continue;
            const auto extra = penalty(e.entry, e.length);
            if (!std::isfinite(extra))
                continue;
            double price =
                x.price + extra + travel(e.seconds, e.length, e.room, e.road, e.skew, e.along, e.ground);
            price += e.type == Track::access ? .025 : .001;
            push({e.to, id, u32(&e - g.arcs.data()), price, e.exit, e.length, x.distance + e.length});
        }
    }
    p.street.expansions += expansions;
    while (best != nil && labels[best].via != nil) {
        result.arcs.push_back(labels[best].via);
        best = labels[best].previous;
    }
    std::reverse(result.arcs.begin(), result.arcs.end());
    return result;
}

struct Piece {
    std::vector<P> line;
    std::vector<double> distances{0.};
    double length() const { return distances.back(); }
    void add(P p) {
        if (!line.empty()) {
            double d = dist(p, line.back());
            if (d < .02)
                return;
            distances.push_back(length() + d);
        }
        line.push_back(p);
    }
    P at(double t) const {
        if (t <= 0.)
            return line.front();
        if (t >= length())
            return line.back();
        auto j = std::upper_bound(distances.begin(), distances.end(), t) - distances.begin();
        return lerp(line[j - 1], line[j], (t - distances[j - 1]) / (distances[j] - distances[j - 1]));
    }
};
std::vector<Piece> sections(const Planner& p, const Streets& g, const Chain& c) {
    std::vector<Piece> pieces(c.arcs.size() + 2);
    pieces.front().add(p.start.p);
    pieces.front().add(g.nodes[g.arcs[c.arcs.front()].from].p);
    for (size_t i = 0; i < c.arcs.size(); i++) {
        auto& v = pieces[i + 1];
        const auto& e = g.arcs[c.arcs[i]];
        v.add(g.nodes[e.from].p);
        for (auto pt : g.middle(e))
            v.add(pt);
        v.add(g.nodes[e.to].p);
    }
    pieces.back().add(g.nodes[g.arcs[c.arcs.back()].to].p);
    pieces.back().add(p.goal.p);
    return pieces;
}
// Cut tangents on the original lines, retaining the precomputed interior
// of each segment. Only the short inlet/outlet blends are built online.
Option stitch(const std::vector<Piece>& pieces, const Chain& chain, double scale) {
    const auto size = pieces.size();
    std::vector<double> trim(size + 1, 0.);
    for (size_t i = 1; i < size; ++i) {
        const auto& a = pieces[i - 1];
        const auto& b = pieces[i];
        const auto p = b.line.front();
        // Interior street joins have a shared tangent. Keep their baked
        // curvature instead of replacing it with a second, tighter fillet.
        if (i > 1 && i + 1 < size && a.line.size() > 1 && b.line.size() > 1 &&
            angle(p - a.line[a.line.size() - 2], b.line[1] - p) < .02)
            continue;
        const auto angleHere = angle(p - a.at(a.length() - 65.), b.at(65.) - p);
        if (angleHere < .012)
            continue;
        trim[i] = std::min(
            {scale * (205. + 970. * std::tan(angleHere * .5)), .88 * a.length(), .88 * b.length(), 1580.});
    }
    for (size_t i = 0; i < size; i++) {
        auto available = .94 * pieces[i].length();
        if (trim[i] + trim[i + 1] > available) {
            double t = available / (trim[i] + trim[i + 1]);
            trim[i] *= t;
            trim[i + 1] *= t;
        }
    }
    Option out;
    auto& line = out.route.line;
    auto emit = [&](P p) {
        if (line.empty() || dist(p, line.back()) > .1)
            line.push_back(p);
    };
    out.edges = chain.arcs;
    for (size_t i = 0; i < size; ++i) {
        auto& s = pieces[i];
        double begin = trim[i], end = s.length() - trim[i + 1];
        emit(s.at(begin));
        for (size_t j = 1; j + 1 < s.line.size(); j++)
            if (s.distances[j] > begin + .1 && s.distances[j] < end - .1)
                emit(s.line[j]);
        emit(s.at(end));
        if (i > 0 && i + 1 < size) {
            out.reuse += end - begin;
            out.span += s.length();
        }
        if (i + 1 >= size || trim[i + 1] < .1)
            continue;
        double k = trim[i + 1];
        const auto& next = pieces[i + 1];
        auto a = s.at(end), b = next.at(k);
        auto first = unit(a - s.at(end - 50.));
        auto last = unit(next.at(k + 50.) - b);
        int steps = std::max(5, int(std::ceil(2 * k / 35.)));
        for (int j = 1; j < steps; j++) {
            double t = double(j) / steps, f = 1. - t;
            emit(a * (f * f * f * (f * f + 5 * t * f + 10 * t * t)) +
                 b * (t * t * t * (t * t + 5 * f * t + 10 * f * f)) +
                 first * (k * .386 * 5 * t * f * f * f * (f + 4 * t)) -
                 last * (k * .386 * 5 * f * t * t * t * (t + 4 * f)));
        }
        ++out.route.metrics.curves;
    }
    out.route.metrics.kind = 7000000u;
    return out;
}
// Only the retained portion of an independently baked narrow curve gets
// the smaller envelope. A newly cut corner or approach must qualify on its own.
bool onNarrowArc(const Streets& g, const Option& choice, P q) {
    for (auto id : choice.edges) {
        const auto& arc = g.arcs[id];
        if (arc.type >= Track::crossing || arc.room >= streetRoom || arc.room + .01 < narrowRoom)
            continue;
        auto a = g.nodes[arc.from].p;
        if (dist(a, q) > arc.length + 1.)
            continue;
        auto contains = [&](P b) {
            const auto d = b - a;
            const auto foot = lerp(a, b, sat(dot(d, q - a) / std::max(.01, dot(d, d))));
            a = b;
            return dist(foot, q) < 1. && std::abs(foot.z - q.z) <= step;
        };
        for (auto point : g.middle(arc))
            if (contains(point))
                return true;
        if (contains(g.nodes[arc.to].p))
            return true;
    }
    return false;
}
bool eligible(Planner& p, Option& choice, double straight, bool proven = false) {
    auto& stats = p.street;
    auto& route = choice.route;
    auto& m = route.metrics;
    if (!proven) {
        ++stats.sweeps;
        if (!p.sweep(route)) {
            ++stats.rejected_geometry;
            return false;
        }
        rateSweptLine(route, p.request);
    }
    if (m.length_cm > straight * 1.28 + 200.) {
        ++stats.rejected_detour;
        return false;
    }
    if (m.min_radius_cm < (choice.edges.empty() ? run / omega : streetRadius)) {
        ++stats.rejected_radius;
        return false;
    }
    const double endpoint = std::min(p.field.room(p.start.id, p.start.p), p.field.room(p.goal.id, p.goal.p));
    const bool checkNarrow = !choice.edges.empty() && m.margin_cm < streetRoom;
    const double minimum = checkNarrow ? narrowRoom : streetRoom;
    auto blocked = [&](const Focus& point) {
        if (point.gap >= streetRoom)
            return false;
        if (point.station <= 140. || m.length_cm - point.station <= 140.)
            return point.gap + .01 < std::min(streetRoom, endpoint);
        return !checkNarrow || point.gap < narrowRoom || !onNarrowArc(*p.streetMap, choice, point.p);
    };
    if (m.terrain_cost_cm > 100. || m.margin_cm + .01 < std::min(minimum, endpoint) ||
        std::any_of(route.tight.begin(), route.tight.end(), blocked)) {
        ++stats.rejected_margin;
        return false;
    }
    if (m.along_cm > 100. || m.road_cm > .35 * m.length_cm ||
        (p.streetMode == SC_STREET_CROSS && m.across_cm * 3. + .01 < m.road_cm * 2.)) {
        ++stats.rejected_road;
        return false;
    }
    choice.score =
        route.score + 1.85 * m.estimate_s + 1.2 * std::max(0., 1. - m.min_radius_cm * omega / sprint);
    return true;
}
} // namespace

// A pair of endpoint neighbourhoods can overlap in an open square.
// Offer one local corridor from the baked plaza/access skeleton. Its
// fillets are new geometry and receive no credit as retained network spans.
std::vector<PathLine> plazaCurves(Planner& p) {
    auto& g = *p.streetMap;
    const auto before = p.street.expansions;
    auto head = approach(p, g, p.start, p.goal, true);
    auto tail = approach(p, g, p.goal, p.start, false);
    if (head.empty() || tail.empty())
        return {};
    // One shared query, favouring transverse access over diagonal cuts.
    auto route = search(p, g, head, tail, 2);
    p.stats.expansions += p.street.expansions - before;
    if (route.arcs.empty() || std::none_of(route.arcs.begin(), route.arcs.end(),
                                            [&](u32 e) { return g.arcs[e].type >= Track::plaza; }))
        return {};
    auto parts = sections(p, g, route);
    std::vector<PathLine> choices;
    for (double strength : {1.5, 1., .64})
        choices.push_back(stitch(parts, route, strength).route);
    return choices;
}

bool planStreet(Planner& p) {
    auto t = Clock::now();
    auto& stats = p.street;
    auto& g = *p.streetMap;
    const double distance = dist(p.start.p, p.goal.p);
    if (distance < 2800. || p.field.room(p.start.id, p.start.p) < 12. ||
        p.field.room(p.goal.id, p.goal.p) < 12.)
        return false;
    auto head = approach(p, g, p.start, p.goal, true);
    auto tail = approach(p, g, p.goal, p.start, false);
    stats.entrances = u32(head.size());
    stats.exits = u32(tail.size());
    stats.join_ms = ms(t);
    if (head.empty() || tail.empty())
        return false;
    std::vector<Chain> options;
    auto before = Clock::now();
    for (int k : {0, 3, 1, 2}) {
        auto result = search(p, g, head, tail, k);
        if (result.arcs.empty())
            continue;
        if (std::none_of(options.begin(), options.end(),
                         [&](const auto& prev) { return result.arcs == prev.arcs; }))
            options.push_back(std::move(result));
    }
    stats.search_ms = ms(before);
    stats.proposals = u32(options.size());
    if (options.empty())
        return false;
    before = Clock::now();
    std::vector<Option> available;
    auto tryLine = [&](Option choice, bool proven, bool align) {
        auto rejected = stats.rejected_road;
        const bool accepted = eligible(p, choice, distance, proven);
        bool satisfied = accepted && choice.route.metrics.min_radius_cm >= sprint / omega &&
                         choice.route.metrics.margin_cm >= 65.;
        if (align && stats.rejected_road > rejected && choice.route.metrics.along_cm < 100.) {
            // Allow the turn to start on the sidewalk rather than spending
            // extra time diagonally in the street. Recheck the whole proposal.
            for (double gain : {.86, .52}) {
                Option adjusted;
                adjusted.route = alignStreetCrossing(choice.route, gain);
                if (adjusted.route.line.empty())
                    break;
                adjusted.edges = choice.edges;
                if (!eligible(p, adjusted, distance))
                    continue;
                adjusted.span = choice.span;
                adjusted.reuse = std::max(0., choice.reuse - 2700. - choice.route.metrics.road_cm);
                available.push_back(std::move(adjusted));
                satisfied = true;
                break;
            }
        }
        if (accepted)
            available.push_back(std::move(choice));
        return satisfied;
    };
    for (auto& chain : options) {
        auto pieces = sections(p, g, chain);
        for (double strength : {1., 1.5, .64, .36}) {
            auto proposal = stitch(pieces, chain, strength);
            if (tryLine(std::move(proposal), false, strength == 1.5))
                break;
        }
    }
    if (!available.empty()) {
        const auto& best = *std::min_element(available.begin(), available.end(),
                                             [](auto& a, auto& b) { return a.score < b.score; });
        // Long off-axis detours deserve a comparison with one ordinary
        // hierarchical corridor. It never receives credit as a reused edge.
        if (best.route.metrics.length_cm > distance * 1.063 + 120.) {
            Planner plain(p, Planner::Worker{});
            std::vector<u32> prior;
            for (u32 policy : {0u, 5u}) {
                auto alt = plain.search(policy);
                if (!alt || prior == alt->edges)
                    continue;
                for (auto& r : groundComparison(plain, *alt)) {
                    Option test;
                    test.route = std::move(r);
                    tryLine(std::move(test), true, true);
                }
                prior = std::move(alt->edges);
            }
            stats.sweeps += plain.stats.inspected;
            stats.expansions += plain.stats.expansions;
        }
    }
    std::stable_sort(available.begin(), available.end(), [](auto& a, auto& b) { return a.score < b.score; });
    for (auto& item : available) {
        if (!p.results.empty() && (item.edges.empty() != p.streetPath.empty()))
            continue;
        if (!p.profile(item.route)) {
            ++stats.rejected_geometry;
            continue;
        }
        if (p.results.empty()) {
            stats.retained_cm = item.reuse;
            stats.span_cm = item.span;
            p.streetPath = item.edges;
        }
        p.streetUses.push_back({std::move(item.edges), item.span, item.reuse});
        p.results.push_back(std::move(item.route));
        if (p.results.size() >= std::min(3u, p.request.limit ? p.request.limit : 6u))
            break;
    }
    stats.shape_ms = ms(before);
    if (p.results.empty())
        return false;
    stats.hit = p.streetPath.empty() ? 0 : 1;
    p.stats.expansions = stats.expansions;
    p.stats.topologies = stats.proposals;
    p.stats.inspected = stats.sweeps;
    p.stats.search_ms = stats.search_ms + stats.join_ms;
    p.stats.shape_ms = stats.shape_ms;
    return true;
}
} // namespace sc
