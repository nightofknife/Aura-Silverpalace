#include "network.hpp"
#include "guide.hpp"
#include <numeric>
#include <tuple>
namespace sc {
namespace {
constexpr u32 directKind = 8100000, networkKind = 8200000, localKind = 8300000;
P axis(double angle) {
    return {std::cos(angle), std::sin(angle), 0};
}
double heading(P a) {
    return std::atan2(a.y, a.x);
}
struct Leg {
    PathLine curve;
    u32 node;
    double direction, cost;
    bool labelled, sliding;
};
struct Idea {
    u32 node, edge;
    double yaw, rank;
    bool visible;
    const Access* label;
};
struct Chain {
    u32 head, tail;
    double price;
    std::vector<u32> arcs;
};
struct Route {
    PathLine line;
    std::vector<u32> ids;
    double primary = 0, secondaryLength = 0, links = 0, inlet = 0, outlet = 0, score = inf;
    u32 labelled = 0, sliding = 0, crossings = 0, linkCount = 0;
};
struct Equation {
    Floor start, goal;
    Planner& p;
    explicit Equation(Planner& owner, Floor a, Floor b) : start(owner.start), goal(owner.goal), p(owner) {
        p.start = a;
        p.goal = b;
    }
    ~Equation() {
        p.start = start;
        p.goal = goal;
    }
};
// The signed end direction is always expressed in actual travel order.
// Generate curves geometrically from the endpoint to the socket and reverse
// the final geometry for a tail before the directed V9 test.
struct Query {
    Planner& p;
    const Network& g;
    const World& w;
    sc_network_stats& report;
    const double direct;
    const double startRoom, goalRoom;
    std::vector<Leg> heads, tails;
    std::vector<Route> routes;
    explicit Query(Planner& owner)
        : p(owner), g(*owner.network), w(owner.w), report(owner.networkStats),
          direct(dist(owner.start.p, owner.goal.p)), startRoom(p.field.room(p.start.id, p.start.p)),
          goalRoom(p.field.room(p.goal.id, p.goal.p)) {}
    bool prove(PathLine& r, Floor a, Floor b, bool cost = true) {
        auto t = Clock::now();
        Equation replace(p, a, b);
        ++report.checks;
        bool ok = p.sweep(r) && p.profile(r);
        p.stats.sweep_ms += ms(t);
        if (ok && cost)
            rateSweptLine(r, p.request);
        return ok;
    }
    bool allowed(const sc_metrics& m) const {
        return m.along_cm <= 100. && m.terrain_cost_cm <= 100. && (m.road_cm <= .35 * m.length_cm + .01) &&
               (p.streetMode != SC_STREET_CROSS || m.across_cm * 3. + .01 >= m.road_cm * 2.);
    }
    double price(const PathLine& r) const {
        auto& m = r.metrics;
        return r.score + 1.5 * m.estimate_s + .28 * m.slow_seconds + .001 * m.heading_change_deg +
               1.5 * (m.road_cm - m.across_cm) / sprint;
    }
    bool straight() {
        if (direct <= .1 || !w.visible(p.start, p.goal))
            return false;
        auto c = w.price(p.start.p, p.goal.p, 100.);
        if (c.parallel > 110. || c.terrain > 120.)
            return false;
        Route v;
        auto& r = v.line;
        r.line = {p.start.p, p.goal.p};
        r.metrics.kind = directKind;
        if (!prove(r, p.start, p.goal) || !allowed(r.metrics))
            return false;
        auto& m = r.metrics;
        if (m.margin_cm + 1. < std::min({startRoom, goalRoom, 44.}))
            return false;
        v.score = price(r);
        bool fast = m.margin_cm + .25 >= std::min({startRoom, goalRoom, 105.}) && m.road_cm == 0.;
        routes.push_back(std::move(v));
        return fast;
    }

    std::vector<Idea> proposals(bool tail) {
        const Floor endpoint = tail ? p.goal : p.start;
        const P target = tail ? p.start.p : p.goal.p;
        const double yaw = p.request.yaw_deg * rad;
        auto labels = g.labels(endpoint.id, tail);
        (tail ? report.tail_labels : report.head_labels) = u32(labels.size());
        std::vector<Idea> out;
        auto offer = [&](u32 id, const Access* label) {
            auto n = g.nodes[id];
            const P offset = n.p - endpoint.p;
            const double d = len(offset);
            if (!label && (w.graph.island[n.face] != w.graph.island[endpoint.id] ||
                           std::abs(offset.z) > d * .65 + step))
                return;
            const auto a = tail ? n.floor() : endpoint, b = tail ? endpoint : n.floor();
            bool clear = d < .01 ? n.face == endpoint.id : w.visible(a, b);
            if (!clear && !label)
                return;
            if (clear && d < .01 && n.face != endpoint.id)
                return;
            const double aim = heading(target - n.p);
            const auto price = clear && d > .01 ? w.price(a.p, b.p, 110.) : Cost{};
            if (!label && (price.parallel > 95. || price.terrain > 100.))
                return;
            const double cost =
                clear ? d + price.road + price.skew * 2. + price.parallel * 4. + price.terrain : label->cost;
            auto test = [&](u32 edge) {
                auto& e = g.arcs[edge];
                if (e.kind == RoadKind::link)
                    return;
                // Distinguish an arrival from the main graph from a
                // departure to it. A local dead end cannot seed a long trip.
                if (direct > 6200. && !(g.reachability[edge] & (tail ? 1 : 2)))
                    return;
                const double axis = tail ? e.exit + pi : e.entry;
                const double delta = d < .5 ? 0. : bend(axis, heading(offset));
                if (clear && delta > 1.98 && d > 2.)
                    return;
                // One connector serves all tangent-equivalent departures at
                // the same fork. The graph still considers every legal turn.
                for (auto j = out.rbegin(); j != out.rend() && j->node == id; ++j)
                    if (bend(j->yaw, axis) < .11)
                        return;
                const double turn = clear ? std::min(1., d / 200.) * delta : 0.;
                const double first = tail ? 0. : bend(yaw, d > 15. ? heading(offset) : axis);
                const double score = cost + dist(n.p, target) - direct + .078 * d + 195. * sqr(turn) +
                                     135. * sqr(bend(aim, axis)) + 42. * first;
                out.push_back({id, edge, axis, score, clear, label});
            };
            if (tail) {
                for (auto i : g.in(id))
                    test(i);
            } else
                for (auto& e : g.out(id))
                    test(u32(&e - g.arcs.data()));
        };
        for (auto& a : labels)
            offer(a.node, &a);
        const double range = std::clamp(1250. + direct * .33, 1500., 5100.);
        const auto& index = g.grid;
        for (int x = index.cell(endpoint.p.x - range); x <= index.cell(endpoint.p.x + range); x++)
            for (int y = index.cell(endpoint.p.y - range); y <= index.cell(endpoint.p.y + range); y++) {
                auto it = index.cells.find(Lookup::key(x, y));
                if (it == index.cells.end())
                    continue;
                for (u32 id : it->second) {
                    if (dist(endpoint.p, g.nodes[id].p) > range)
                        continue;
                    if (std::any_of(labels.begin(), labels.end(), [&](auto& a) { return a.node == id; }))
                        continue;
                    offer(id, nullptr);
                }
            }
        std::stable_sort(out.begin(), out.end(),
                         [](const Idea& a, const Idea& b) { return a.rank < b.rank; });
        return out;
    }
    // Recover the chosen ordered portals, including turns behind occluding
    // walls. Different Z layers at coincident XY never share a label.
    std::vector<P> approach(const Idea& idea, bool tail) {
        auto endpoint = tail ? p.goal : p.start, socket = g.nodes[idea.node].floor();
        if (idea.visible)
            return {endpoint.p, socket.p};
        Topology t;
        for (auto a = idea.label; a && a->next != nil; a = &g.access[a->next]) {
            if (t.edges.size() >= 380)
                return {};
            t.edges.push_back(a->gate);
        }
        if (tail)
            std::reverse(t.edges.begin(), t.edges.end());
        if (t.edges.empty())
            return {};
        Equation replace(p, tail ? socket : endpoint, tail ? endpoint : socket);
        Guide guide(p, t);
        auto points = guide.solve(.95, 85., true);
        if (tail)
            std::reverse(points.begin(), points.end());
        return points;
    }
    // Only round the access chain. Its last curve has its own station and
    // tangent on the chosen interval; the rest of the street stays fixed.
    std::vector<P> blend(const std::vector<P>& line, P end, P tangent, double amount, bool sliding) const {
        if (line.size() < 2)
            return {};
        auto q = line;
        const double length = dist(q[q.size() - 2], q.back());
        if (length < .1)
            return {};
        const auto incoming = unit(q.back() - q[q.size() - 2]);
        double delta = angle(incoming, tangent);
        double cut =
            std::min({length * .88, 1450., (225. + 820. * std::tan(std::min(delta, 2.) * .5)) * amount});
        if (line.size() == 2)
            cut = std::min(length, cut * 1.55);
        const P start = lerp(q.back(), q[q.size() - 2], cut / length);
        q.back() = start;
        if (q.size() > 2 && dist(start, q[q.size() - 2]) < .5)
            return {};
        std::vector<P> out;
        if (q.size() > 2)
            out = roundAccess(q, amount);
        else if (dist(q.front(), start) > .3)
            out = {q.front(), start};
        else
            out = {q.front()};
        auto origin = out.back();
        const double d = dist(end, origin);
        if (d < .1)
            return {};
        double b = d * (sliding ? .37 : .31) * std::clamp(amount, .66, 1.12);
        P v = end - tangent * b;
        const auto startHeading = out.size() == 1 && !sliding ? unit(v - origin) : incoming;
        auto u = origin + startHeading * (d * (sliding ? .37 : .29));
        const int n = std::max(5, int(std::ceil(d / 29.)));
        for (int k = 1; k <= n; ++k) {
            auto t = double(k) / n, s = 1. - t;
            auto vtx = origin * (s * s * s) + u * (3. * s * s * t) + v * (3. * s * t * t) + end * (t * t * t);
            if (dist(out.back(), vtx) > .025)
                out.push_back(vtx);
        }
        out.back() = end;
        return out;
    }
    bool
    fit(const Idea& idea, const std::vector<P>& line, bool tail, Leg& best, bool constrainedRoute = false) {
        auto endpoint = tail ? p.goal : p.start;
        auto& root = g.nodes[idea.node];
        auto& edge = g.arcs[idea.edge];
        const auto approachHeading = unit(line.back() - line[line.size() - 2]);
        const double delta = angle(approachHeading, axis(idea.yaw));
        const double gap = dist(line.back(), line[line.size() - 2]);
        if (gap < .000001 && line.size() == 2 && root.face == endpoint.id) {
            PathLine single;
            single.line = {endpoint.p};
            single.offsets = {0};
            single.corridor = {w.faces[root.face].ref};
            single.metrics.margin_cm = tail ? goalRoom : startRoom;
            best = {std::move(single), idea.node, tail ? idea.yaw + pi : idea.yaw, 0., true, false};
            return true;
        }
        if (gap < .1 || delta > 2.45)
            return false;
        const bool canSlide =
            edge.kind != RoadKind::crossing && edge.kind != RoadKind::link && edge.length > 110.;
        const double floor = std::min(tail ? goalRoom : startRoom, constrainedRoute ? narrowRoom : 41.);
        auto along = g.points(edge);
        auto point = [&](size_t k) { return tail ? along[along.size() - 1 - k] : along[k]; };
        bool chosen = false;
        for (int pass = 0; pass < (constrainedRoute ? 8 : 4); pass++) {
            const bool slide = canSlide && (pass % 2 == 0);
            if (!slide && (pass % 2 == 0))
                continue;
            constexpr double trims[] = {1., .58, .31, .14};
            const double gain = trims[pass / 2];
            u32 end = idea.node;
            std::vector<P> curve;
            if (slide) {
                // Slide the join along arc length, using the true local
                // derivative and reserving enough distance before the bend.
                double target =
                    std::min(edge.length, gain * (120. + 600. * std::tan(std::min(2.2, delta) * .5)));
                size_t j = 1;
                double before = 0.;
                while (j + 1 < along.size() && before + dist(point(j), point(j - 1)) < target) {
                    before += dist(point(j), point(j - 1));
                    ++j;
                }
                auto a = point(j - 1), b = point(j);
                P entry = lerp(a, b, sat((target - before) / std::max(.01, dist(a, b))));
                if (dist(b, entry) < 5.)
                    entry = b;
                curve = blend(line, entry, unit(b - a), gain, true);
                if (curve.empty())
                    continue;
                for (; j < along.size(); j++)
                    if (dist(curve.back(), point(j)) > .05)
                        curve.push_back(point(j));
                end = tail ? edge.from : edge.to;
            } else {
                curve = blend(line, point(0), axis(idea.yaw), gain, false);
            }
            if (curve.size() < 2)
                continue;
            if (tail)
                std::reverse(curve.begin(), curve.end());
            PathLine leg;
            leg.line = std::move(curve);
            auto station = g.nodes[end].floor();
            ++report.patches;
            // The time and curvature model needs only XY. Eliminate kinks
            // before collecting the detailed elevation and collision proof.
            sc_request req = p.request;
            if (tail)
                req.yaw_deg = bearing(leg.line[0], leg.line[1]) / rad;
            for (size_t j = 1; j < leg.line.size(); j++)
                leg.metrics.length_cm += dist(leg.line[j - 1], leg.line[j]);
            rateSweptLine(leg, req);
            if (leg.metrics.min_radius_cm < (constrainedRoute ? walk / omega : 120.))
                continue;
            leg.metrics = {};
            if (!prove(leg, tail ? station : endpoint, tail ? endpoint : station, false))
                continue;
            auto& m = leg.metrics;
            if (m.margin_cm + .1 < floor || m.along_cm > 100. || m.terrain_cost_cm > 100.)
                continue;
            rateSweptLine(leg, req);
            const double dir = tail ? bearing(leg.line[0], leg.line[1])
                                    : bearing(leg.line[leg.line.size() - 2], leg.line.back());
            const double cost = m.estimate_s - std::min(1., m.length_cm / 400.) * 1.5 +
                                (m.road_cost_cm + 2.9 * m.skew_cm + .95 * (m.road_cm - m.across_cm) +
                                 5. * m.along_cm + m.terrain_cost_cm) /
                                    sprint +
                                .45 * m.slow_seconds + .003 * m.heading_change_deg +
                                2.2 * sqr(std::max(0., 1. - m.margin_cm / 105.));
            const bool good = m.min_radius_cm >= 390. && m.margin_cm >= 56.;
            if (!chosen || cost + dist(station.p, (tail ? p.start : p.goal).p) / sprint <
                               best.cost + dist(g.nodes[best.node].p, (tail ? p.start : p.goal).p) / sprint) {
                best = {std::move(leg), end, dir, cost, idea.label != nullptr, slide};
                chosen = true;
            }
            if (good || m.min_radius_cm >= 260. || pass >= 1)
                break;
        }
        return chosen;
    }
    // An occluded endpoint may have no clear long tangent on the first
    // centreline. Try the stored portal strip with progressively shorter
    // trims, then a bounded, endpoint-only ground corridor. Never bypass
    // visibility, per-sample height, wall, lane or seam checks.
    void constrained(std::vector<Leg>& out, const std::vector<Idea>& ideas, bool tail) {
        auto end = tail ? p.goal : p.start;
        struct Candidate {
            const Idea* approach;
            Topology route;
        };
        std::vector<Candidate> targets;
        for (auto& idea : ideas) {
            if (!idea.label)
                continue;
            auto station = g.nodes[idea.node].floor();
            if (dist(end.p, station.p) > 12500.)
                continue;
            Topology t;
            for (auto x = idea.label; x && x->next != nil; x = &g.access[x->next]) {
                t.edges.push_back(x->gate);
                if (t.edges.size() > 180)
                    break;
            }
            if (t.edges.size() > 180)
                continue;
            if (tail)
                std::reverse(t.edges.begin(), t.edges.end());
            targets.push_back({&idea, std::move(t)});
        }
        std::stable_sort(targets.begin(), targets.end(), [](const auto& a, const auto& b) {
            return a.approach->label->cost < b.approach->label->cost;
        });
        for (int pass = 0; pass < 3 && out.empty(); ++pass) {
            u32 attempts = 0;
            for (const auto& item : targets) {
                const auto& idea = *item.approach;
                if (std::any_of(out.begin(), out.end(), [&](const Leg& l) { return l.node == idea.node; }))
                    continue;
                auto station = g.nodes[idea.node].floor();
                auto a = tail ? station : end, b = tail ? end : station;
                Topology t = item.route;
                std::vector<P> path;
                {
                    Equation restore(p, a, b);
                    if (pass > 0) {
                        if (attempts >= 6)
                            break;
                        auto route = p.search(pass == 1 ? 5 : 0, 4096);
                        if (!route || route->edges.empty() || route->edges.size() > 200)
                            continue;
                        t = std::move(*route);
                    }
                    Guide guide(p, t);
                    path = guide.solve(pass == 0 ? .72 : .55, pass == 0 ? 72. : 86., pass > 0);
                    if (tail)
                        std::reverse(path.begin(), path.end());
                }
                if (path.size() < 2)
                    continue;
                ++attempts;
                Leg leg;
                if (!fit(idea, path, tail, leg, true))
                    continue;
                // Improve a sharp free end without changing any cached span.
                // Keep the same socket heading so its transition remains legal.
                if (leg.curve.metrics.min_radius_cm < run / omega) {
                    auto root = g.nodes[leg.node].floor();
                    Equation eq(p, tail ? root : end, tail ? end : root);
                    p.results.push_back(leg.curve);
                    p.polish(true);
                    for (size_t i = 1; i < p.results.size(); i++) {
                        auto& option = p.results[i];
                        auto& q = option.line;
                        double dir = tail ? bearing(q[0], q[1]) : bearing(q[q.size() - 2], q.back());
                        if (bend(dir, leg.direction) > .09 ||
                            option.metrics.margin_cm + .1 <
                                std::min(narrowRoom, leg.curve.metrics.margin_cm) ||
                            option.metrics.slow_seconds > leg.curve.metrics.slow_seconds ||
                            option.metrics.along_cm > leg.curve.metrics.along_cm + .1 ||
                            option.metrics.terrain_cost_cm > 100. || price(option) >= price(leg.curve) ||
                            !p.profile(option))
                            continue;
                        leg.cost = std::max(option.metrics.length_cm / sprint,
                                            leg.cost + .4 * (price(option) - price(leg.curve)));
                        leg.direction = dir;
                        leg.curve = std::move(option);
                    }
                    p.results.clear();
                }
                // A freshly searched strip is not a cached portal chain.
                if (pass)
                    leg.labelled = false;
                out.push_back(std::move(leg));
                if (out.size() >= 2)
                    break;
            }
        }
    }
    std::vector<Leg> connectors(bool tail) {
        auto t = Clock::now();
        auto ideas = proposals(tail);
        report.label_ms += ms(t);
        auto begin = Clock::now();
        std::vector<Leg> out;
        int probes = 0;
        for (const auto& idea : ideas) {
            if (probes >= 10 || out.size() >= 4)
                break;
            if (!idea.label && probes >= 8 && out.size() >= 3)
                continue;
            if (!idea.label && out.size() >= 1 && std::any_of(out.begin(), out.end(), [&](auto& v) {
                    return dist(g.nodes[idea.node].p, g.nodes[v.node].p) < 1250. &&
                           bend(v.direction, idea.yaw + (tail ? pi : 0.)) < .65;
                }))
                continue;
            auto guide = approach(idea, tail);
            if (guide.size() < 2)
                continue;
            ++probes;
            Leg leg;
            if (!fit(idea, guide, tail, leg))
                continue;
            bool duplicate = false;
            for (auto& prior : out) {
                if (leg.node == prior.node && bend(leg.direction, prior.direction) < .12) {
                    if (leg.cost < prior.cost)
                        prior = std::move(leg);
                    duplicate = true;
                    break;
                }
            }
            if (!duplicate)
                out.push_back(std::move(leg));
        }
        if (out.empty())
            constrained(out, ideas, tail);
        report.connector_ms += ms(begin);
        (tail ? report.tail_options : report.head_options) = u32(out.size());
        return out;
    }

    // A target set has a different final connector cost for each socket.
    // Precompute both sides of |d(L,v)-d(L,t)| + tail(t), then take a
    // maximum of lower bounds. Using one nearest target would be incorrect.
    struct Lower {
        std::array<double, landmarkCount> lo, hi;
        Lower(const Network& g, const std::vector<Leg>& tails) {
            lo.fill(inf);
            hi.fill(inf);
            for (auto& t : tails)
                for (size_t k = 0; k < landmarkCount; k++) {
                    auto d = g.potentials[t.node][k];
                    if (d == nil) {
                        lo[k] = hi[k] = -inf;
                        continue;
                    }
                    lo[k] = std::min(lo[k], t.cost * sprint + d);
                    hi[k] = std::min(hi[k], t.cost * sprint - d);
                }
        }
        double estimate(const Network& g, u32 node, P end) const {
            auto& marks = g.potentials[node];
            double optimistic = dist(g.nodes[node].p, end);
            for (size_t k = 0; k < landmarkCount; k++) {
                if (marks[k] == nil)
                    continue;
                optimistic = std::max(optimistic, std::max(lo[k] - marks[k], hi[k] + marks[k]));
            }
            return optimistic / sprint;
        }
    };
    // One set of labels shared by the entry and exit sets. The last directed
    // span, not its endpoint, is the state because turns have restrictions.
    std::vector<Chain> search() {
        std::vector<Chain> answers;
        if (heads.empty() || tails.empty())
            return answers;
        ++report.searches;
        Lower bounds(g, tails);
        // Preserve a second arrival with better road exposure. A cheap
        // oblique crossing must not erase the only admissible transverse
        // arrival before downstream legs are attached.
        struct Label {
            double cost, debt, along, terrain, exposure;
            u32 edge, parent, first;
            double balanced() const { return cost + 3. * std::max(0., debt) / sprint; }
        };
        std::vector<Label> states;
        states.reserve(512);
        std::vector<std::array<u32, 2>> best(g.arcs.size(), {nil, nil});
        using Event = std::pair<double, u32>;
        std::priority_queue<Event, std::vector<Event>, std::greater<Event>> open;
        std::vector<int> last(g.nodes.size(), -1), chain(tails.size(), -1);
        for (int j = 0; j < int(tails.size()); ++j) {
            u32 i = tails[j].node;
            chain[j] = last[i];
            last[i] = j;
        }
        auto relax = [&](u32 i, double cost, u32 parent, u32 first) {
            auto& arc = g.arcs[i];
            cost += arc.price;
            if (cost > std::max(28., direct * 3.8 / sprint + 12.))
                return;
            auto& ids = best[i];
            if (ids[0] != nil && cost >= states[ids[0]].cost - 1.e-9 && ids[1] != nil &&
                cost >= states[ids[1]].balanced() - 1.e-9)
                return;
            auto& m = heads[first].curve.metrics;
            const auto prev = parent == nil ? Label{0.,
                                                    2. * m.road_cm - 3. * m.across_cm,
                                                    m.along_cm,
                                                    m.terrain_cost_cm,
                                                    m.road_cm - .35 * m.length_cm,
                                                    nil,
                                                    nil,
                                                    first}
                                            : states[parent];
            Label x{cost,
                    prev.debt + 2. * arc.lane - 3. * arc.across,
                    prev.along + arc.along,
                    prev.terrain + arc.terrain,
                    prev.exposure + arc.lane - .35 * arc.length,
                    i,
                    parent,
                    first};
            if (x.along > 100. || x.terrain > 100.)
                return;
            u32 id = u32(states.size());
            if (ids[0] == nil || cost < states[ids[0]].cost - 1.e-9)
                ids[0] = id;
            if (ids[1] == nil || x.balanced() < states[ids[1]].balanced() - 1.e-9)
                ids[1] = id;
            if (ids[0] != id && ids[1] != id)
                return;
            states.push_back(x);
            double optimistic = bounds.estimate(g, arc.to, p.goal.p);
            open.emplace(cost + optimistic, id);
        };
        for (u32 i = 0; i < heads.size(); ++i) {
            auto& h = heads[i];
            for (auto& e : g.out(h.node)) {
                double delta = bend(h.direction, e.entry);
                if (delta > 12. * rad)
                    continue;
                relax(u32(&e - g.arcs.data()), h.cost + 3. * sqr(delta), nil, i);
            }
        }
        double minCost = inf;
        while (!open.empty()) {
            auto [lower, id] = open.top();
            open.pop();
            const auto state = states[id];
            auto edge = state.edge;
            if (id != best[edge][0] && id != best[edge][1])
                continue;
            if (lower > minCost + 3. || answers.size() >= 12)
                break;
            auto& a = g.arcs[edge];
            ++report.expanded;
            for (int j = last[a.to]; j >= 0; j = chain[j]) {
                auto& t = tails[j];
                auto delta = bend(t.direction, a.exit);
                if (delta > 12. * rad)
                    continue;
                double value = state.cost + t.cost + 3. * sqr(delta);
                if (value > minCost + 3.)
                    continue;
                auto& m = t.curve.metrics;
                if (state.along + m.along_cm > 100. || state.terrain + m.terrain_cost_cm > 100. ||
                    state.exposure + m.road_cm > .35 * m.length_cm + .01 ||
                    (p.streetMode == SC_STREET_CROSS &&
                     state.debt + 2. * m.road_cm - 3. * m.across_cm > .01)) {
                    ++p.street.rejected_road;
                    continue;
                }
                Chain path{state.first, u32(j), value, {}};
                std::unordered_set<u32> nodes{a.to};
                for (u32 k = id; k != nil; k = states[k].parent) {
                    auto e = states[k].edge;
                    if (!nodes.insert(g.arcs[e].from).second) {
                        path.arcs.clear();
                        break;
                    }
                    path.arcs.push_back(e);
                }
                if (path.arcs.empty())
                    continue;
                minCost = std::min(value, minCost);
                std::reverse(path.arcs.begin(), path.arcs.end());
                answers.push_back(std::move(path));
            }
            for (auto e : g.neighbours(edge))
                relax(e, state.cost + 3. * sqr(bend(a.exit, g.arcs[e].entry)), id, state.first);
        }
        std::stable_sort(answers.begin(), answers.end(),
                         [](const auto& a, const auto& b) { return a.price < b.price; });
        return answers;
    }
    // The newly created boundary needs its own rolling contact history.
    // At most the last/first 1.15 m of adjacent geometry is replayed from
    // stored ground samples. No mesh lookup along the interior of the route.
    bool joint(const PathLine& line, u32 pos) const {
        if (!pos || pos + 1 >= line.line.size())
            return true;
        u32 first = pos, last = pos;
        double distance = 0;
        while (first > 0 && distance < 115.) {
            distance += dist(line.line[first], line.line[first - 1]);
            --first;
        }
        distance = 0.;
        while (last + 1 < line.line.size() && distance < 115.) {
            distance += dist(line.line[last], line.line[last + 1]);
            ++last;
        }
        History h(line.line[first]);
        for (u32 j = first; j < last; ++j) {
            u32 b = line.offsets[j], n = line.offsets[j + 1] - b - 1;
            for (u32 i = 1; i <= n; ++i) {
                P point = lerp(line.line[j], line.line[j + 1], double(i) / n);
                point.z = line.heights[b + i];
                if (!h.advance(w, point))
                    return false;
            }
        }
        return true;
    }
    bool assemble(Chain& path) {
        auto& h = heads[path.head];
        auto& t = tails[path.tail];
        Route v;
        v.line = h.curve;
        auto& q = v.line;
        auto& m = q.metrics;
        v.inlet = m.length_cm;
        v.outlet = t.curve.metrics.length_cm;
        v.labelled = u32(h.labelled) + u32(t.labelled);
        v.sliding = u32(h.sliding) + u32(t.sliding);
        // These fields depend on the final continuous curve; the distance
        // and street/terrain integrals are additive across exact joins.
        m.estimate_s = m.peak_turn_deg = m.heading_change_deg = m.lane_seconds = m.slow_seconds =
            q.lowInLane = 0;
        q.line.reserve(q.line.size() + path.arcs.size() * 15 + t.curve.line.size());
        q.offsets.reserve(q.line.capacity());
        q.heights.reserve(q.line.capacity() * 3);
        auto join = [&](std::span<const P> pts, std::span<const u32> refs, std::span<const u32> cuts,
                        std::span<const double> z) {
            if (q.corridor.back() != refs.front() || dist(q.line.back(), pts.front()) > .0001 ||
                std::abs(q.line.back().z - pts.front().z) > .001)
                return false;
            q.line.insert(q.line.end(), pts.begin() + 1, pts.end());
            q.corridor.insert(q.corridor.end(), refs.begin() + 1, refs.end());
            const u32 start = u32(q.heights.size());
            for (size_t j = 1; j < pts.size(); ++j)
                q.offsets.push_back(start + (cuts[j] - cuts.front()));
            q.heights.insert(q.heights.end(), z.begin() + cuts.front(), z.begin() + cuts.back());
            return true;
        };
        auto first = u32(q.line.size() - 1);
        for (auto index : path.arcs) {
            auto& e = g.arcs[index];
            if (!join(g.points(e), g.faces.subspan(e.face, e.faces), g.offsets.subspan(e.first, e.count),
                      g.heights))
                return false;
            for (auto& a : g.lanes.subspan(e.visit, e.visits))
                q.occupancy.push_back({m.length_cm + a.first, m.length_cm + a.last, {}});
            if (e.room < 108.)
                q.tight.push_back({{}, m.length_cm + e.length * .5, e.room, 0, {}});
            m.length_cm += e.length;
            m.margin_cm = std::min(m.margin_cm, e.room);
            m.road_cm += e.lane;
            m.road_cost_cm += e.road;
            m.terrain_cost_cm += e.terrain;
            m.along_cm += e.along;
            m.across_cm += e.across;
            m.skew_cm += e.skew;
            if (e.kind == RoadKind::link) {
                v.links += e.length;
                ++v.linkCount;
            } else if (secondary(e.kind))
                v.secondaryLength += e.length;
            else
                v.primary += e.length;
            if (e.kind == RoadKind::crossing)
                ++v.crossings;
        }
        auto last = u32(q.line.size() - 1);
        auto& b = t.curve;
        if (!join(b.line, b.corridor, b.offsets, b.heights))
            return false;
        if (!joint(q, first) || !joint(q, last))
            return false;
        for (auto a : b.tight) {
            a.station += m.length_cm;
            q.tight.push_back(a);
        }
        for (auto a : b.occupancy) {
            a.first += m.length_cm;
            a.last += m.length_cm;
            q.occupancy.push_back(a);
        }
        auto& r = b.metrics;
        m.length_cm += r.length_cm;
        m.margin_cm = std::min(m.margin_cm, r.margin_cm);
        m.road_cm += r.road_cm;
        m.road_cost_cm += r.road_cost_cm;
        m.terrain_cost_cm += r.terrain_cost_cm;
        m.along_cm += r.along_cm;
        m.across_cm += r.across_cm;
        m.skew_cm += r.skew_cm;
        m.vertices = u32(q.line.size());
        m.faces = u32(q.corridor.size());
        m.samples = u32(q.heights.size());
        m.kind = networkKind;
        // Count separated bends, including the baked interior. Vertex
        // count alone would report every densely sampled curve as a bend.
        int direction = 0;
        for (size_t i = 2; i < q.line.size(); ++i) {
            double turn = std::remainder(
                bearing(q.line[i - 1], q.line[i]) - bearing(q.line[i - 2], q.line[i - 1]), 2 * pi);
            int next = std::abs(turn) < .002 ? 0 : (turn > 0. ? 1 : -1);
            if (next && next != direction)
                ++m.curves;
            direction = next;
        }
        if (!allowed(m)) {
            if (m.terrain_cost_cm > 100.)
                ++p.street.rejected_margin;
            else
                ++p.street.rejected_road;
            return false;
        }
        rateSweptLine(q, p.request);
        v.score = price(q);
        v.ids = std::move(path.arcs);
        routes.push_back(std::move(v));
        return true;
    }
    // Two end labels can meet before either of them reaches a street.
    // Trim the common suffix, preserving the directed portals on each side.
    // This is particularly useful for short paths in the unserved pockets.
    std::optional<Topology> shared() {
        struct Visit {
            const Access* root;
            const Access* stop;
            double length;
        };
        std::unordered_map<u32, Visit> front;
        auto visit = [&](bool tail, auto offer) {
            auto origin = tail ? p.goal : p.start;
            auto labels = g.labels(origin.id, tail);
            (tail ? report.tail_labels : report.head_labels) = u32(labels.size());
            for (auto& root : labels) {
                auto pos = origin.p;
                auto a = &root;
                auto face = origin.id;
                double length = 0;
                for (int i = 0; i < 120; ++i) {
                    offer(face, Visit{&root, a, length}, pos);
                    if (a->next == nil || length > direct * 1.7 + 400.)
                        break;
                    face = tail ? w.from[a->gate] : w.edges[a->gate].to;
                    auto pt = w.graph.gate[a->gate].point();
                    length += dist(pos, pt);
                    pos = pt;
                    a = &g.access[a->next];
                }
            }
        };
        visit(false, [&](u32 f, Visit v, P) {
            if (!front.contains(f) || front[f].length > v.length)
                front[f] = v;
        });
        double best = inf;
        Visit x{}, y{};
        visit(true, [&](u32 f, Visit v, P) {
            auto it = front.find(f);
            if (it == front.end())
                return;
            double d = it->second.length + v.length;
            if (d < best) {
                x = it->second;
                y = v;
                best = d;
            }
        });
        if (best == inf)
            return std::nullopt;
        Topology t;
        for (auto a = x.root; a != x.stop; a = &g.access[a->next])
            t.edges.push_back(a->gate);
        auto n = t.edges.size();
        for (auto b = y.root; b != y.stop; b = &g.access[b->next])
            t.edges.push_back(b->gate);
        std::reverse(t.edges.begin() + n, t.edges.end());
        t.kind = 6;
        return t;
    }
    void local() {
        auto t = Clock::now();
        auto overlap = shared();
        const bool close = direct < 4100.;
        const double desired = std::min({startRoom, goalRoom, 70.});
        bool satisfactory = false;
        std::vector<std::vector<u32>> prior;
        auto process = [&](std::optional<Topology> option, bool full) {
            if (!option || satisfactory ||
                std::find(prior.begin(), prior.end(), option->edges) != prior.end())
                return;
            ++p.stats.topologies;
            auto begin = Clock::now();
            bool fromLabels = option->kind == 6;
            if (full) {
                p.shape(*option);
            } else {
                p.results = groundComparison(p, *option);
            }
            auto byCost = [](auto& a, auto& b) { return a.score < b.score; };
            if (!p.results.empty()) {
                std::stable_sort(p.results.begin(), p.results.end(), byCost);
                auto& m = p.results.front().metrics;
                if (full &&
                    (m.margin_cm < desired - .5 || m.skew_cm > 100. || m.min_radius_cm < run / omega)) {
                    p.polish(true);
                    std::stable_sort(p.results.begin(), p.results.end(), byCost);
                }
                for (auto& line : p.results) {
                    auto& score = line.metrics;
                    if (line.line.size() < 2 || !p.profile(line))
                        continue;
                    satisfactory = (score.margin_cm + .5 >= desired && score.min_radius_cm >= 285. &&
                                    score.length_cm < direct * 1.28 + 400. && score.along_cm < 1. &&
                                    score.skew_cm < 60.);
                    Route v;
                    v.score = price(line);
                    v.labelled = fromLabels ? 2 : 0;
                    line.metrics.kind = localKind;
                    v.line = std::move(line);
                    routes.push_back(std::move(v));
                    break;
                }
                p.results.clear();
            }
            p.stats.shape_ms += ms(begin);
            prior.push_back(std::move(option->edges));
        };
        p.stats.search_ms += ms(t);
        auto seek = [&](u32 mode, bool full) {
            if (satisfactory)
                return;
            auto before = Clock::now();
            auto path = p.search(mode, 24000);
            p.stats.search_ms += ms(before);
            process(std::move(path), full);
        };
        if (close) {
            if (overlap)
                process(*overlap, true);
            if (prior.empty())
                seek(0, true);
            else
                seek(0, false);
            seek(5, false);
        } else {
            seek(5, false);
            if (!satisfactory && overlap)
                process(*overlap, false);
            if (!satisfactory && direct < 20500. &&
                std::none_of(
                    routes.begin(), routes.end(),
                    [&](auto& r) {
                        auto& m = r.line.metrics;
                        return !r.ids.empty() && m.length_cm < direct * 1.18 + 200. &&
                               m.min_radius_cm > 360. && allowed(m);
                    }))
                seek(0, false);
        }
    }
    // Treat open plazas as a local alternative when the end neighbourhoods
    // overlap, particularly where the floor projection cuts obliquely through
    // traffic. Never run a second whole-city street search.
    void acrossSquare() {
        if (direct < 4100. || direct > 21000.)
            return;
        double cap = inf;
        for (auto& v : routes) {
            auto& m = v.line.metrics;
            if (!allowed(m))
                continue;
            cap = std::min(cap, m.length_cm);
            if (m.length_cm <= 1.15 * direct + 180. && m.min_radius_cm >= 345. &&
                m.margin_cm >= std::min({56., startRoom, goalRoom}) - .5)
                return;
        }
        if (!routes.empty() && std::none_of(routes.begin(), routes.end(),
                                            [](const auto& v) { return v.line.metrics.road_cm > 1.; }))
            return;
        auto t = Clock::now();
        auto choices = plazaCurves(p);
        p.stats.search_ms += ms(t);
        auto tryChoice = [&](PathLine& q) {
            auto& m = q.metrics;
            if (m.length_cm > std::min(cap * 1.16, direct * 1.33 + 240.) || m.min_radius_cm < run / omega ||
                m.margin_cm < std::min({startRoom, goalRoom, streetRoom}) - .1 || !allowed(m))
                return false;
            Route v;
            v.score = price(q);
            q.metrics.kind = localKind;
            v.line = std::move(q);
            routes.push_back(std::move(v));
            return true;
        };
        auto begin = Clock::now();
        // Curvature is exact in XY; rough exposure only orders the trials.
        for (auto& q : choices) {
            if (q.line.size() < 2)
                continue;
            auto& m = q.metrics;
            for (size_t k = 1; k < q.line.size(); ++k) {
                auto a = q.line[k - 1], b = q.line[k];
                auto c = w.price(a, b, 80.);
                m.length_cm += dist(a, b);
                m.road_cm += c.lane;
                m.across_cm += c.across;
                m.road_cost_cm += c.road;
                m.skew_cm += c.skew;
                m.along_cm += c.parallel;
                m.terrain_cost_cm += c.terrain;
            }
            m.margin_cm = reach;
            rateSweptLine(q, p.request);
            q.score = m.min_radius_cm < run / omega ? inf : price(q) + (allowed(m) ? 0. : 6.);
            m = {};
        }
        std::stable_sort(choices.begin(), choices.end(), [](auto& a, auto& b) { return a.score < b.score; });
        int tried = 0;
        for (auto& q : choices) {
            if (q.score == inf || ++tried > 2)
                break;
            if (!prove(q, p.start, p.goal))
                continue;
            if (tryChoice(q))
                break;
            if (!allowed(q.metrics)) {
                auto aligned = alignStreetCrossing(q, .86);
                if (aligned.line.size() > 1 && prove(aligned, p.start, p.goal) && tryChoice(aligned))
                    break;
            }
        }
        p.stats.shape_ms += ms(begin);
    }
    void improveLocal() {
        if (direct > 11000. || routes.empty())
            return;
        auto compare = [](const Route& a, const Route& b) { return a.score < b.score; };
        const auto& top = *std::min_element(routes.begin(), routes.end(), compare);
        const auto m = top.line.metrics;
        const double preferred = std::min({startRoom, goalRoom, 60.});
        const bool constrained =
            m.min_radius_cm < run / omega || m.along_cm > 60. || m.margin_cm + .5 < preferred;
        const bool indirect = m.length_cm > direct * 1.52 + 750.;
        if (!constrained && !indirect)
            return;
        if (top.ids.empty() && m.margin_cm >= preferred - .5 && m.slow_seconds < .01 && m.along_cm < 10.)
            return;
        // Polish a fresh local alternative only. A baked turn and its
        // neighbours are immutable, even if a previous chord was shorter.
        if (m.length_cm > 23000.)
            return;
        auto begin = Clock::now();
        auto local = p.search(2, 13500);
        p.stats.search_ms += ms(begin);
        if (!local)
            return;
        ++p.stats.topologies;
        begin = Clock::now();
        p.shape(*local);
        if (!p.results.empty()) {
            auto byCost = [](auto& a, auto& b) { return a.score < b.score; };
            std::stable_sort(p.results.begin(), p.results.end(), byCost);
            auto& first = p.results.front().metrics;
            if (first.margin_cm < preferred || first.min_radius_cm < run / omega || first.skew_cm > 75.) {
                p.polish(true);
                std::stable_sort(p.results.begin(), p.results.end(), byCost);
            }
            for (auto& line : p.results) {
                auto& q = line.metrics;
                if (q.margin_cm + .5 < std::min(m.margin_cm, preferred) || q.along_cm > m.along_cm + 10. ||
                    q.road_cm > m.road_cm + 160. || q.terrain_cost_cm > m.terrain_cost_cm + 10.)
                    continue;
                double candidate = price(line);
                if (candidate >= top.score || !p.profile(line))
                    continue;
                Route v;
                v.score = candidate;
                line.metrics.kind = localKind;
                v.line = std::move(line);
                routes.push_back(std::move(v));
                break;
            }
            p.results.clear();
        }
        p.stats.shape_ms += ms(begin);
    }
    bool publish() {
        improveLocal();
        std::erase_if(routes, [](const Route& v) { return v.line.metrics.along_cm > 110.; });
        report.alternatives = u32(routes.size());
        auto& s = p.street;
        s.entrances = report.head_options;
        s.exits = report.tail_options;
        s.expansions = report.expanded;
        s.proposals = report.alternatives;
        s.sweeps = report.checks;
        s.join_ms = report.connector_ms + report.label_ms;
        s.search_ms = report.graph_ms;
        s.shape_ms = report.assemble_ms;
        if (routes.empty()) {
            report.fallback = 1;
            return false;
        }
        std::stable_sort(routes.begin(), routes.end(),
                         [](const auto& x, const auto& y) { return x.score < y.score; });
        auto& v = routes.front();
        report.mode = v.ids.empty() ? (v.line.metrics.kind == directKind ? 1 : 3) : 2;
        s.hit = report.mode == 2;
        report.cached_edges = u32(v.ids.size());
        report.primary_cm = v.primary;
        report.secondary_cm = v.secondaryLength;
        report.link_edges = v.linkCount;
        report.link_cm = v.links;
        report.cached_cm = v.primary + v.secondaryLength + v.links;
        report.lead_cm = v.inlet;
        report.tail_cm = v.outlet;
        report.labels_used = v.labelled;
        report.intervals = v.sliding;
        report.crossings = v.crossings;
        s.retained_cm = s.span_cm = report.cached_cm;
        p.stats.search_ms += report.label_ms + report.graph_ms;
        p.stats.shape_ms += report.connector_ms + report.assemble_ms;
        p.stats.expansions += report.expanded;
        p.stats.inspected += report.checks;
        p.stats.topologies += report.searches;
        const size_t limit = p.request.limit ? p.request.limit : 6u;
        for (auto& a : routes) {
            if (p.results.size() >= limit)
                break;
            if (!p.results.empty() && a.ids.empty() == bool(s.hit))
                continue;
            if (std::any_of(p.results.begin(), p.results.end(), [&](const auto& b) {
                    return b.line.size() == a.line.line.size() &&
                           std::abs(b.metrics.length_cm - a.line.metrics.length_cm) < .01 &&
                           std::equal(
                               b.line.begin(), b.line.end(), a.line.line.begin(),
                               [](auto l, auto r) { return dist(l, r) < .05; });
                }))
                continue;
            p.results.push_back(std::move(a.line));
            double length = a.primary + a.secondaryLength + a.links;
            p.streetUses.push_back({std::move(a.ids), length, length});
        }
        return true;
    }
    bool solve() {
        auto before = Clock::now();
        const bool fast = straight();
        p.stats.shape_ms += ms(before);
        if (fast)
            return publish();
        if (direct < .1) {
            report.fallback = 1;
            return false;
        }
        const double preferred = std::min({startRoom, goalRoom, 64.});
        bool localTried = direct < 4100. || (direct < 6300. && w.price(p.start.p, p.goal.p, 110.).lane < 1.);
        if (localTried) {
            local();
            for (auto& v : routes) {
                auto& m = v.line.metrics;
                if (m.margin_cm + .5 >= preferred && m.along_cm <= 1. && m.road_cm < 1. &&
                    m.min_radius_cm >= 310. && m.length_cm <= direct * 1.16 + 160.)
                    return publish();
            }
            // Nearby points may need a tight passage. Treat a genuinely
            // local request as local, without forcing two street merges.
            if (direct < 4100. && !routes.empty() &&
                std::any_of(
                    routes.begin(), routes.end(),
                    [&](const auto& v) {
                        return v.line.metrics.length_cm <= direct * 1.7 + 1000. ||
                               (v.line.metrics.margin_cm >= preferred - .5 &&
                                v.line.metrics.min_radius_cm > 260.);
                    }))
                return publish();
        }
        heads = connectors(false);
        tails = connectors(true);
        auto start = Clock::now();
        auto paths = search();
        report.graph_ms = ms(start);
        auto a = Clock::now();
        u32 accepted = 0;
        for (auto& c : paths) {
            if (assemble(c))
                ++accepted;
            if (accepted >= 5)
                break;
        }
        report.assemble_ms = ms(a);
        acrossSquare();
        if (!localTried && direct <= 20500. &&
            (routes.empty() || std::all_of(routes.begin(), routes.end(), [&](auto& r) {
                 auto& m = r.line.metrics;
                 return direct <= 20000. && (m.length_cm > direct * 1.17 + 160. || m.min_radius_cm < 295. ||
                                             m.margin_cm < preferred - .5 || !allowed(m));
             })))
            local();
        std::erase_if(routes, [&](const Route& v) {
            auto& m = v.line.metrics;
            return v.ids.empty() && direct >= 4100. &&
                   (m.margin_cm < std::min(45., preferred) - .5 || m.along_cm > 110.);
        });
        if (direct >= 4100. && !routes.empty() && std::none_of(routes.begin(), routes.end(), [&](auto& v) {
                return v.line.metrics.margin_cm >= std::min(25., preferred) - .5;
            })) {
            report.fallback = 2;
            return false;
        }
        return publish();
    }
};
} // namespace
bool planNetwork(Planner& p) {
    return Query(p).solve();
}
} // namespace sc
