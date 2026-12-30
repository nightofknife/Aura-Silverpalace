#include "network.hpp"
#include "cost.hpp"
#include "guide.hpp"
#include <iostream>
#include <numeric>
using namespace sc;
#ifdef _WIN32
int wmain(int argc, wchar_t** argv) try {
#else
int main(int argc, char** argv) try {
#endif
    ensure(argc == 4, "sc_network <map> <link-input> <output>");
    buildNetwork(Path(argv[1]), Path(argv[2]), Path(argv[3]));
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << std::endl;
    return 1;
}
namespace sc {
namespace {
struct Input {
    char magic[8];
    u64 street;
    uint8_t layer[32];
    u32 nodes, edges, crossings, branches;
};
struct Interval {
    u32 a, b;
    RoadKind kind;
    u32 forward, backward, area, arm, count;
};
struct Cross {
    u32 a, b, forward, backward;
};
static_assert(sizeof(Input) == 64 && sizeof(Interval) == 32 && sizeof(Cross) == 16);
struct Edge {
    Span s{};
    PathLine proof;
};
struct Source {
    Interval row;
    std::vector<P> line;
};
struct Branch {
    u32 end;
    P tangent;
    double length;
};
struct Pair {
    Edge f, r;
    double price = inf;
};
double turn(double a, double b) {
    return std::abs(std::remainder(b - a, 2 * pi));
}
P heading(double a) {
    return {std::cos(a), std::sin(a), 0};
}
using Edges = std::vector<Edge>;
using Forks = std::vector<std::vector<u32>>;
template <class T> void store(std::ofstream& stream, const std::vector<T>& v) {
    if (!v.empty())
        stream.write(reinterpret_cast<const char*>(v.data()), std::streamsize(v.size() * sizeof(T)));
}

struct Baker {
    Planner p;
    const World& w;
    NetworkHeader h{};
    std::vector<Socket> nodes;
    Edges edges;
    Forks next;
    std::vector<u32> lookup;
    std::vector<Access> links;
    std::vector<char> mainAccess;
    std::vector<uint8_t> reachability;
    std::vector<Landmarks> potentials;
    u32 bad = 0;
    explicit Baker(const Path& dir) : p(dir), w(p.w) {
        ensure(p.streetMap != nullptr, "missing R3.1");
        std::memcpy(h.magic, "SCNWK003", 8);
        std::memcpy(h.inputs, w.meta.inputs, 32);
        h.world = w.hash;
        h.graph = graphDigest(w);
        h.street = p.streetMap->header.payloadHash;
        h.meshFaces = w.meta.faces;
        h.sockets = alternatives;
    }
    bool certify(
        Edge& dst, u32 u, u32 v, RoadKind type, u32 original, u32 area, u32 arm, const std::vector<P>& q) {
        auto& r = dst.proof;
        p.start = nodes[u].floor();
        p.goal = nodes[v].floor();
        r.line = q;
        if (!p.sweep(r) || !p.profile(r))
            return false;
        auto& s = dst.s;
        s.from = u;
        s.to = v;
        s.kind = type;
        s.source = original;
        s.area = area;
        s.arm = arm;
        s.entry = bearing(r.line[0], r.line[1]);
        s.exit = bearing(r.line[r.line.size() - 2], r.line.back());
        p.request.yaw_deg = s.entry / rad;
        rateSweptLine(r, p.request);
        auto& m = r.metrics;
        s.length = m.length_cm;
        s.room = m.margin_cm;
        s.radius = m.min_radius_cm;
        s.seconds = std::max(s.length / sprint, m.estimate_s - std::min(1., s.length / 400.) * 1.5);
        s.lane = m.road_cm;
        s.road = m.road_cost_cm;
        s.along = m.along_cm;
        s.skew = m.skew_cm;
        s.across = m.across_cm;
        s.terrain = m.terrain_cost_cm;
        if (s.room < 24.99 || s.along > 1. || s.terrain > 100. || !std::isfinite(s.seconds))
            return false;
        if (secondary(type) && s.lane > 1.)
            return false;
        return true;
    }
    bool both(Pair& result, Interval e, const std::vector<P>& line) {
        if (line.size() < 2)
            return false;
        if (!certify(result.f, e.a, e.b, e.kind, e.forward, e.area, e.arm, line))
            return false;
        if (!certify(result.r, e.b, e.a, e.kind, e.backward, e.area, e.arm, {line.rbegin(), line.rend()}))
            return false;
        return true;
    }
    void add(Pair& pair) {
        edges.push_back(std::move(pair.f));
        edges.push_back(std::move(pair.r));
    }
    std::vector<Source> read(Reader& reader, const Input& input) {
        std::vector<Source> rows;
        for (auto q : reader.take<P>(input.nodes)) {
            Floor f;
            if (w.locate(q, 0, f)) {
                std::cerr << "socket " << nodes.size() << " " << q.x << " " << q.y << " " << q.z << std::endl;
                throw std::runtime_error("failed socket");
            }
            nodes.push_back({f.p, f.id, 0});
        }
        for (u32 i = 0; i < input.edges; ++i) {
            auto a = reader.take<Interval>(1)[0];
            ensure(a.a < nodes.size() && a.b < nodes.size() && a.kind <= RoadKind::dense &&
                       a.kind != RoadKind::crossing,
                   "bad source interval");
            Source r{a, {nodes[a.a].p}};
            for (P pt : reader.take<P>(a.count)) {
                ensure(valid(pt), "bad street point");
                if (dist(pt, r.line.back()) >= .02 && dist(pt, nodes[a.b].p) >= .02)
                    r.line.push_back(pt);
            }
            r.line.push_back(nodes[a.b].p);
            rows.push_back(std::move(r));
        }
        return rows;
    }
    void certifySources(const std::vector<Source>& rows) {
        for (const auto& r : rows) {
            if (!(edges.size() % 2000))
                p.field.reset();
            Pair opt;
            if (!both(opt, r.row, r.line)) {
                ++bad;
                if (bad < 30)
                    std::cerr << "invalid split " << r.row.a << " " << r.row.b << " kind " << u32(r.row.kind)
                              << " origin " << r.row.forward << " block " << r.row.area << " knots "
                              << r.line.size() << " travelled " << opt.f.proof.metrics.length_cm << " room "
                              << opt.f.s.room << " road " << opt.f.s.lane << " reverse "
                              << opt.r.proof.metrics.length_cm << "\n";
                continue;
            }
            add(opt);
        }
        std::cout << "splits " << edges.size() << " invalid " << bad << std::endl;
        ensure(!bad, "unproven splits");
    }
    Forks forkIndex() const {
        Forks out(nodes.size());
        for (u32 i = 0; i < edges.size(); ++i)
            out[edges[i].s.from].push_back(i);
        return out;
    }
    // Keep both directions of the sidewalk. At a shared fork prefer its
    // straight continuation; each candidate is re-swept with the crossing.
    std::vector<std::vector<Branch>> arms(const Forks& out, u32 socket) const {
        std::vector<std::vector<Branch>> choices;
        for (u32 edge : out[socket]) {
            if (secondary(edges[edge].s.kind))
                continue;
            std::vector<Branch> v;
            double length = 0;
            for (int hop = 0; hop < 16 && edge != nil; hop++) {
                auto& e = edges[edge].s;
                length += e.length;
                if (length > 1370.)
                    break;
                if (length >= 170.)
                    v.push_back({e.to, heading(e.exit), length});
                double best = 15. * rad;
                edge = nil;
                for (auto j : out[e.to]) {
                    auto& n = edges[j].s;
                    auto angle = turn(e.exit, n.entry);
                    if (n.to != e.from && !secondary(n.kind) && angle < best) {
                        best = angle;
                        edge = j;
                    }
                }
            }
            std::sort(v.begin(), v.end(),
                      [](auto a, auto b) { return std::abs(a.length - 660.) < std::abs(b.length - 660.); });
            if (v.size() > 4)
                v.resize(4);
            if (!v.empty())
                choices.push_back(std::move(v));
        }
        return choices;
    }
    std::vector<P> bendIn(P from, P to, P u, P v, double handleA, double handleB) const {
        auto n = std::max(6, int(std::ceil(dist(from, to) / 26.)));
        std::vector<P> out;
        for (int i = 0; i <= n; i++) {
            auto t = double(i) / n, s = 1. - t;
            out.push_back(from * (s * s * s) + (from + u * handleA) * (3 * s * s * t) +
                          (to - v * handleB) * (3 * t * t * s) + to * (t * t * t));
        }
        return out;
    }
    void crossings(std::span<const Cross> items) {
        auto out = forkIndex();
        u32 fits = 0, covered = 0, possible = 0;
        for (auto c : items) {
            ensure(c.a < nodes.size() && c.b < nodes.size(), "crossing endpoint");
            p.field.reset();
            const auto a = nodes[c.a].p, b = nodes[c.b].p;
            const double width = dist(a, b);
            const auto axis = unit(b - a);
            bool any = false;
            const auto left = arms(out, c.a), right = arms(out, c.b);
            for (auto& l : left)
                for (auto& r : right) {
                    ++possible;
                    Pair best;
                    for (auto x : l) {
                        if (best.price < 2.25)
                            break;
                        for (auto y : r) {
                            if (x.end == y.end)
                                continue;
                            if (best.price < 2.25)
                                break;
                            for (double factor : {1., .76, 1.2, .52, .38, .28}) {
                                const double lead = std::min({x.length * factor, width * .49, 800.});
                                const double trail = std::min({y.length * factor, width * .49, 800.});
                                auto line = bendIn(nodes[x.end].p, lerp(a, b, lead / width),
                                                   x.tangent * (-1.), axis, x.length * .54, lead * .54);
                                auto end = bendIn(lerp(b, a, trail / width), nodes[y.end].p, axis, y.tangent,
                                                  trail * .54, y.length * .54);
                                line.insert(line.end(), end.begin(), end.end());
                                Pair opt;
                                if (!both(opt,
                                          {x.end, y.end, RoadKind::crossing, c.forward, c.backward, 0, 0, 0},
                                          line))
                                    continue;
                                auto& e = opt.f.s;
                                double radius = std::min(e.radius, opt.r.s.radius);
                                if (radius < 125. || e.room < 25. || e.skew > .30 * e.lane ||
                                    e.lane > width * 1.05)
                                    continue;
                                opt.price = std::max(0., 450. - radius) / 55. +
                                            std::max(0., 110. - e.room) / 30. + e.skew / 110. +
                                            std::abs(x.length - 610.) / 530. +
                                            std::abs(y.length - 610.) / 530.;
                                if (opt.price < best.price)
                                    best = std::move(opt);
                                if (best.price < 2.25)
                                    break;
                            }
                        }
                    }
                    if (best.price == inf) {
                        // On narrow roads keep the middle of the crossing
                        // orthogonal. Limit each fillet to the short verge.
                        for (auto x : l)
                            for (auto y : r)
                                for (double trim : {310., 250., 210., 175., 145.}) {
                                    if (x.end == y.end || trim > width * .49 ||
                                        trim + 10. > std::min(x.length, y.length))
                                        continue;
                                    auto head = lerp(a, nodes[x.end].p, trim / x.length);
                                    auto tail = lerp(b, nodes[y.end].p, trim / y.length);
                                    auto line = bendIn(head, a + axis * trim, unit(a - head), axis,
                                                       trim * .55, trim * .55);
                                    auto last = bendIn(b - axis * trim, tail, axis, unit(tail - b),
                                                       trim * .55, trim * .55);
                                    line.insert(line.begin(), nodes[x.end].p);
                                    line.insert(line.end(), last.begin(), last.end());
                                    line.push_back(nodes[y.end].p);
                                    Pair opt;
                                    if (!both(opt,
                                              {x.end, y.end, RoadKind::crossing, c.forward, c.backward, 0, 0,
                                               0},
                                              line))
                                        continue;
                                    auto& e = opt.f.s;
                                    double radius = std::min(e.radius, opt.r.s.radius);
                                    if (radius < 125. || e.room < 25. || e.skew > .30 * e.lane ||
                                        e.lane > width * 1.05)
                                        continue;
                                    opt.price = std::max(0., 450. - radius) / 55. +
                                                std::max(0., 110. - e.room) / 30. + e.skew / 110.;
                                    if (opt.price < best.price)
                                        best = std::move(opt);
                                }
                    }
                    if (best.price < inf) {
                        add(best);
                        ++fits;
                        any = true;
                    }
                }
            if (!any)
                std::cout << "no cross junction " << c.forward << " " << c.a << " " << c.b << " " << width
                          << std::endl;
            covered += any;
        }
        std::cout << "crossings " << covered << "/" << items.size() << " turns " << fits << "/" << possible
                  << std::endl;
    }
    // A newly split boundary has already been swept up to the node from
    // both sides. Check the rolling height / contact history across it too.
    bool seam(const PathLine& a, const PathLine& b) const {
        auto append = [&](History& history, const PathLine& path, size_t k) {
            P p = path.line[k], q = path.line[k + 1];
            const auto lo = path.offsets[k], n = path.offsets[k + 1] - lo - 1;
            for (u32 i = 1; i <= n; ++i) {
                auto v = lerp(p, q, double(i) / n);
                v.z = path.heights[lo + i];
                if (!history.advance(w, v))
                    return false;
            }
            return true;
        };
        size_t k = a.line.size() - 1;
        double len = 0;
        while (k && len < 115.) {
            len += dist(a.line[k], a.line[k - 1]);
            --k;
        }
        History hist(a.line[k]);
        for (; k + 1 < a.line.size(); ++k)
            if (!append(hist, a, k))
                return false;
        len = 0;
        for (k = 0; k + 1 < b.line.size() && len < 115.; ++k) {
            if (!append(hist, b, k))
                return false;
            len += dist(b.line[k], b.line[k + 1]);
        }
        return true;
    }
    // Bake a sparse set of smooth, local links across open gaps between
    // branches. No special points or requests are inputs. A nearby pair on
    // stacked floors is not a connection. Use true endpoint headings, and
    // retain a link only if a directed alternative is appreciably worse.
    void bridgeBlocks() {
        auto out = forkIndex();
        Lookup near{900., {}}, buckets{5600., {}};
        std::vector<u32> seats;
        std::vector<std::vector<double>> headings(nodes.size());
        std::vector<u32> order(nodes.size());
        std::iota(order.begin(), order.end(), 0);
        std::stable_sort(order.begin(), order.end(),
                         [&](u32 i, u32 j) { return out[i].size() > out[j].size(); });
        for (u32 i : order) {
            auto& a = nodes[i];
            bool candidate = false;
            for (auto edge : out[i]) {
                auto& v = edges[edge].s;
                if (v.kind == RoadKind::crossing)
                    continue;
                if (!v.arm || !secondary(v.kind))
                    candidate = true;
                if (std::none_of(headings[i].begin(), headings[i].end(),
                                 [&](double v0) { return turn(v0, v.entry) < 6. * rad; }))
                    headings[i].push_back(v.entry);
            }
            if (!candidate || headings[i].empty())
                continue;
            double spacing = out[i].size() > 2 ? 440. : 850.;
            bool close = false;
            for (u32 j : near.at(a.p)) {
                if (dist(a.p, nodes[j].p) < spacing && std::abs(a.p.z - nodes[j].p.z) < 80. &&
                    w.visible(a.floor(), nodes[j].floor())) {
                    close = true;
                    break;
                }
            }
            if (close)
                continue;
            near.put(i, a.p, a.p, 870.);
            buckets.put(i, a.p, a.p, 5600.);
            seats.push_back(i);
        }
        struct Join {
            u32 a, b;
            double start, end, length, key;
        };
        std::vector<Join> suggested;
        auto aligned = [&](u32 i, double aim) {
            return *std::min_element(headings[i].begin(), headings[i].end(),
                                     [&](double a, double b) { return turn(aim, a) < turn(aim, b); });
        };
        for (auto i : seats) {
            auto& a = nodes[i];
            for (auto j : buckets.at(a.p)) {
                if (j <= i)
                    continue;
                auto& b = nodes[j];
                double d = dist(a.p, b.p);
                if (d < 830. || d > 5600. || std::abs(a.p.z - b.p.z) > d * .45 + step)
                    continue;
                double chord = bearing(a.p, b.p);
                double u = aligned(i, chord + pi) + pi, v = aligned(j, chord);
                double x = turn(chord, u), y = turn(chord, v);
                if (std::max(x, y) > 1.32 || !w.visible(a.floor(), b.floor()))
                    continue;
                auto cost = w.price(a.p, b.p, 130.);
                if (cost.terrain > 100. || cost.parallel > 0. || cost.skew > .22 * cost.lane ||
                    cost.lane > d * .42)
                    continue;
                // Start with long, straight continuations. They also make
                // near-identical links to neighbouring sockets redundant.
                suggested.push_back(
                    {i, j, u, v, d, d * (1. + .18 * (x * x + y * y)) + .8 * cost.road + cost.skew * 4.});
            }
        }
        std::stable_sort(suggested.begin(), suggested.end(),
                         [](auto a, auto b) { return a.key - a.length * 1.14 < b.key - b.length * 1.14; });
        std::vector<double> distanceByEdge(edges.size(), inf);
        std::vector<u32> visited;
        auto covered = [&](const Join& c) {
            const double cap = c.key * 1.13 + 420.;
            for (auto j : visited)
                distanceByEdge[j] = inf;
            visited.clear();
            distanceByEdge.resize(edges.size(), inf);
            using Visit = std::pair<double, u32>;
            std::priority_queue<Visit, std::vector<Visit>, std::greater<Visit>> q;
            auto relax = [&](u32 j, double cost, double yaw) {
                auto& s = edges[j].s;
                if (turn(s.entry, yaw) > 12. * rad)
                    return;
                double g = cost + s.seconds * sprint + .75 * s.road + 2. * s.skew;
                if (g >= distanceByEdge[j])
                    return;
                double f = g + dist(nodes[s.to].p, nodes[c.b].p);
                if (f >= cap)
                    return;
                if (distanceByEdge[j] == inf)
                    visited.push_back(j);
                distanceByEdge[j] = g;
                q.push({f, j});
            };
            for (auto j : out[c.a])
                relax(j, 0., c.start);
            while (!q.empty()) {
                auto [f, j] = q.top();
                q.pop();
                auto& e = edges[j].s;
                if (e.to == c.b && turn(e.exit, c.end) <= 12. * rad)
                    return true;
                if (distanceByEdge[j] + dist(nodes[e.to].p, nodes[c.b].p) < f - .01)
                    continue;
                for (auto k : out[e.to])
                    relax(k, distanceByEdge[j], e.exit);
            }
            return false;
        };
        u32 tested = 0, count = 0, cross = 0;
        std::cout << "spanner seats " << seats.size() << " sight lines " << suggested.size() << std::endl;
        std::vector<u32> incident(nodes.size());
        for (auto c : suggested) {
            if (incident[c.a] >= 5 || incident[c.b] >= 5 || covered(c))
                continue;
            if (++tested % 1500 == 0) {
                std::cout << "link candidates " << tested << " accepted " << count << std::endl;
                p.field.reset();
            }
            auto a = nodes[c.a].p, b = nodes[c.b].p;
            double chord = bearing(a, b);
            auto handle = [&](double yaw) {
                return std::min(1850., c.length * (.32 + .14 * turn(chord, yaw)));
            };
            auto path = bendIn(a, b, heading(c.start), heading(c.end), handle(c.start), handle(c.end));
            PathLine probe;
            probe.line = path;
            for (size_t k = 1; k < path.size(); k++)
                probe.metrics.length_cm += dist(path[k - 1], path[k]);
            rateSweptLine(probe, p.request);
            if (probe.metrics.min_radius_cm < 345.)
                continue;
            Pair opt;
            if (!both(opt, {c.a, c.b, RoadKind::link, count, count, 0, 0, 0}, path))
                continue;
            const auto& e = opt.f.s;
            if (std::min(e.room, opt.r.s.room) < 68. || e.terrain > 1. || opt.r.s.terrain > 1.)
                continue;
            if (e.lane > 0.) {
                if (e.across < e.lane * .94 || e.skew > e.lane * .11 || e.lane > e.length * .39 ||
                    e.radius < 420.)
                    continue;
                ++cross;
            }
            if (turn(e.entry, c.start) > 6. * rad || turn(e.exit, c.end) > 6. * rad)
                continue;
            out[c.a].push_back(u32(edges.size()));
            out[c.b].push_back(u32(edges.size() + 1));
            add(opt);
            ++count;
            ++incident[c.a];
            ++incident[c.b];
        }
        std::cout << "links " << count << " including crossings " << cross << " tested " << tested
                  << std::endl;
        // Visible chords miss routes around a low wall or across a spacious
        // courtyard that is enclosed by an outer street loop. Share a bounded
        // ground expansion between all nearby targets. The resulting links
        // must meet the same tangency, layer and width tests as straight ones.
        std::vector<u32> anchors;
        Lookup cover{1450., {}};
        std::unordered_map<u32, std::vector<u32>> byFace;
        for (auto i : seats) {
            auto& a = nodes[i];
            bool close = false;
            for (u32 j : cover.at(a.p)) {
                if (dist(a.p, nodes[j].p) < 1460. && std::abs(a.p.z - nodes[j].p.z) < 140. &&
                    w.visible(a.floor(), nodes[j].floor())) {
                    close = true;
                    break;
                }
            }
            if (close)
                continue;
            anchors.push_back(i);
            cover.put(i, a.p, a.p, 1460.);
            byFace[a.face].push_back(i);
        }
        struct Record {
            double price, length, road;
            u32 gate;
        };
        struct Fit {
            Join c;
            double saving;
        };
        std::vector<Record> track(w.faces.size());
        std::vector<u32> stamp(w.faces.size(), nil);
        u32 tries = 0, success = 0, proposals = 0;
        std::cout << "regional anchors " << anchors.size() << std::endl;
        for (u32 site = 0; site < anchors.size(); site++) {
            if (site && site % 500 == 0) {
                std::cout << "ground anchors " << site << " tried " << tries << " accepted " << success
                          << std::endl;
                p.field.reset();
            }
            u32 source = anchors[site];
            auto& a = nodes[source];
            using Visit = std::pair<double, u32>;
            std::priority_queue<Visit, std::vector<Visit>, std::greater<Visit>> fringe;
            std::vector<Fit> fits;
            auto relax = [&](u32 face, Record r) {
                if (r.price > 21500. || r.length > 19100. ||
                    (stamp[face] == source && track[face].price <= r.price))
                    return;
                stamp[face] = source;
                track[face] = r;
                fringe.emplace(r.price, face);
            };
            relax(a.face, {0., 0., 0., nil});
            auto portals = [&](u32 face) {
                Topology t;
                for (auto k = track[face].gate; k != nil; k = track[w.from[k]].gate)
                    t.edges.push_back(k);
                std::reverse(t.edges.begin(), t.edges.end());
                return t;
            };
            while (!fringe.empty()) {
                auto [price, f] = fringe.top();
                fringe.pop();
                auto r = track[f];
                if (price > r.price)
                    continue;
                P from = r.gate == nil ? a.p : w.graph.gate[r.gate].point();
                auto other = byFace.find(f);
                if (other != byFace.end())
                    for (auto j : other->second) {
                        const auto& b = nodes[j];
                        double d = dist(a.p, b.p);
                        if (j == source || d < 1750. || d > 15300. ||
                            std::abs(a.p.z - b.p.z) > d * .46 + step)
                            continue;
                        auto extra = w.price(from, b.p, 120.);
                        double length = r.length + dist(from, b.p);
                        double rough = d + .55 * std::max(0., length - d) + .8 * (r.road + extra.road);
                        if (rough > 1.7 * d + 2400.)
                            continue;
                        auto t = portals(f);
                        P first = b.p, last = a.p;
                        for (auto k : t.edges) {
                            auto q = w.graph.gate[k].point();
                            if (dist(a.p, q) > std::min(900., .4 * d)) {
                                first = q;
                                break;
                            }
                        }
                        for (auto k = t.edges.rbegin(); k != t.edges.rend(); ++k) {
                            auto q = w.graph.gate[*k].point();
                            if (dist(b.p, q) > std::min(900., .4 * d)) {
                                last = q;
                                break;
                            }
                        }
                        double start = bearing(a.p, first), end = bearing(last, b.p);
                        double u = aligned(source, start + pi) + pi, v = aligned(j, end);
                        auto delta = turn(start, u) + turn(end, v);
                        if (std::max(turn(start, u), turn(end, v)) > 1.25)
                            continue;
                        Join c{source, j, u, v, d, rough + 210. * delta};
                        if (covered(c))
                            continue;
                        ++proposals;
                        fits.push_back({c, d - (rough - d) * 1.55 - 2000. * delta});
                    }
                if (r.gate == nil) {
                    for (u32 k = w.faces[f].begin; k < w.end(f); k++) {
                        auto x = w.graph.gate[k].point();
                        auto l = dist(from, x);
                        auto extra = w.price(from, x, 140.);
                        relax(w.edges[k].to, {l + extra.road + extra.terrain, l, extra.road, k});
                    }
                } else {
                    for (auto& t : w.graph.steps(r.gate)) {
                        auto to = w.edges[t.exit].to;
                        double extra = t.length * (1. + .5 * sqr(std::max(0., 1. - t.room / 85.))) +
                                       1.2 * t.road + 1.4 * t.skew + t.terrain;
                        relax(to, {r.price + extra, r.length + t.length, r.road + t.road, t.exit});
                    }
                }
            }
            std::stable_sort(fits.begin(), fits.end(),
                             [](const Fit& x, const Fit& y) { return x.saving > y.saving; });
            int checked = 0, used = 0;
            for (auto fit : fits) {
                auto c = fit.c;
                if (used >= 3 || checked >= 8)
                    break;
                if (used && covered(c))
                    continue;
                auto& b = nodes[c.b];
                if (incident[c.a] >= 7 || incident[c.b] >= 7)
                    continue;
                ++tries;
                ++checked;
                p.start = a.floor();
                p.goal = b.floor();
                auto t = portals(b.face);
                Guide guide(p, t);
                auto path = guide.solve(.69, 89., true);
                if (path.size() < 2)
                    continue;
                if (path.size() == 2)
                    path.insert(path.begin() + 1, lerp(a.p, b.p, .5));
                Pair best;
                for (double strength : {1., .7, .43}) {
                    auto points = path;
                    double la = std::min(1300., dist(a.p, points[1]) * .58) * strength;
                    double lb = std::min(1300., dist(b.p, points[points.size() - 2]) * .58) * strength;
                    if (la < 90. || lb < 90.)
                        break;
                    points.insert(points.begin() + 1, a.p + heading(c.start) * la);
                    points.insert(points.end() - 1, b.p - heading(c.end) * lb);
                    PathLine probe;
                    probe.line = roundAccess(points, strength);
                    for (size_t k = 1; k < probe.line.size(); k++)
                        probe.metrics.length_cm += dist(probe.line[k - 1], probe.line[k]);
                    rateSweptLine(probe, p.request);
                    if (probe.metrics.min_radius_cm < 255.)
                        continue;
                    Pair opt;
                    if (!both(opt, {c.a, c.b, RoadKind::link, count, count, 0, 1, 0}, probe.line))
                        continue;
                    auto& e = opt.f.s;
                    if (std::min(e.room, opt.r.s.room) < 56.8 || std::max(e.terrain, opt.r.s.terrain) > 1.)
                        continue;
                    if (e.lane > .01 && (e.across < e.lane * .90 || e.skew > .12 * e.lane ||
                                         e.lane > .38 * e.length || e.radius < 360.))
                        continue;
                    if (turn(e.entry, c.start) > 5. * rad || turn(e.exit, c.end) > 5. * rad)
                        continue;
                    auto cost = e.seconds * sprint + .8 * e.road + 2. * e.skew +
                                500. * sqr(std::max(0., 1. - e.room / 110.));
                    if (cost > c.key * 1.16 + 320.)
                        continue;
                    if (cost < best.price) {
                        opt.price = cost;
                        best = std::move(opt);
                    }
                    if (best.f.s.room >= 82. && best.f.s.radius >= 400.)
                        break;
                }
                if (best.price == inf)
                    continue;
                if (best.f.s.lane > .01)
                    ++cross;
                out[c.a].push_back(u32(edges.size()));
                out[c.b].push_back(u32(edges.size() + 1));
                add(best);
                ++count;
                ++incident[c.a];
                ++incident[c.b];
                ++used;
                ++success;
            }
        }
        std::cout << "regional proposals " << proposals << " attempts " << tries << " accepted " << success
                  << " total links " << count << " with crossings " << cross << std::endl;
        // Test all original sockets where coarse anchor spacing could hide
        // the single usable window between two buildings. Only a substantial
        // directed detour justifies an extra edge. A short crosswalk may
        // occupy most of this link, so enforce orientation here and enforce
        // total exposure on the assembled journey.
        Lookup fine{6400., {}};
        std::vector<u32> all;
        for (u32 i = 0; i < nodes.size(); ++i) {
            if (headings[i].empty() || std::none_of(out[i].begin(), out[i].end(), [&](u32 k) {
                    auto& e = edges[k].s;
                    return e.kind <= RoadKind::fork || (secondary(e.kind) && !e.arm);
                }))
                continue;
            all.push_back(i);
            fine.put(i, nodes[i].p, nodes[i].p, 6400.);
        }
        std::vector<Join> openings;
        for (u32 i : all) {
            auto a = nodes[i].floor();
            for (auto j : fine.at(a.p)) {
                if (j <= i)
                    continue;
                auto b = nodes[j].floor();
                auto d = dist(a.p, b.p);
                if (d < 920. || d > 6400. || std::abs(b.p.z - a.p.z) > d * .43 + step)
                    continue;
                auto axis = bearing(a.p, b.p);
                double u = aligned(i, axis + pi) + pi, v = aligned(j, axis);
                double turnSize = sqr(turn(u, axis)) + sqr(turn(v, axis));
                if (turnSize > 2.35 || !w.visible(a, b))
                    continue;
                auto lane = w.price(a.p, b.p, 115.);
                if (lane.parallel > 0. || lane.terrain > 100. || lane.skew > lane.lane * .245)
                    continue;
                double rough = d * (1. + turnSize * .14) + .70 * lane.road + lane.skew * 2.;
                openings.push_back({i, j, u, v, d, rough * 1.26 + 610.});
            }
        }
        std::stable_sort(openings.begin(), openings.end(),
                         [](auto& a, auto& b) { return a.key - a.length * 1.38 < b.key - b.length * 1.38; });
        u32 trials = 0, made = 0;
        std::vector<u32> fan(nodes.size());
        std::cout << "narrow windows " << openings.size() << std::endl;
        for (auto c : openings) {
            if (fan[c.a] >= 2 || fan[c.b] >= 2 || covered(c))
                continue;
            auto a = nodes[c.a].p, b = nodes[c.b].p;
            if (++trials % 4000 == 0) {
                std::cout << "window tests " << trials << " kept " << made << std::endl;
                p.field.reset();
            }
            double axis = bearing(a, b);
            auto handle = [&](double x) { return std::min(2100., c.length * (.32 + .135 * turn(x, axis))); };
            auto path = bendIn(a, b, heading(c.start), heading(c.end), handle(c.start), handle(c.end));
            PathLine probe;
            probe.line = path;
            for (size_t k = 1; k < path.size(); ++k)
                probe.metrics.length_cm += dist(path[k - 1], path[k]);
            rateSweptLine(probe, p.request);
            if (probe.metrics.min_radius_cm < 305.)
                continue;
            Pair opt;
            if (!both(opt, {c.a, c.b, RoadKind::link, count, count, 0, 2, 0}, path))
                continue;
            const auto& e = opt.f.s;
            if (std::min(e.room, opt.r.s.room) < streetRoom || e.terrain > 1. || opt.r.s.terrain > 1.)
                continue;
            if (e.lane > 0. && (e.across < e.lane * .80 || e.skew > e.lane * .17 || e.radius < 380.))
                continue;
            if (turn(e.entry, c.start) > 6. * rad || turn(e.exit, c.end) > 6. * rad)
                continue;
            if (e.lane > 0.)
                ++cross;
            out[c.a].push_back(u32(edges.size()));
            out[c.b].push_back(u32(edges.size() + 1));
            add(opt);
            ++fan[c.a];
            ++fan[c.b];
            ++count;
            ++made;
        }
        std::cout << "openings " << trials << " kept " << made << " total links " << count
                  << " with crossings " << cross << std::endl;
    }
    void landmarks(const Forks& out) {
        using Visit = std::pair<u32, u32>;
        std::vector<std::vector<Visit>> undirected(nodes.size());
        for (u32 i = 0; i < nodes.size(); ++i)
            for (auto j : out[i]) {
                const auto& a = edges[j].s;
                const u32 d = u32(std::floor(sprint * a.price));
                undirected[a.from].push_back({d, a.to});
                undirected[a.to].push_back({d, a.from});
            }
        potentials.resize(nodes.size());
        std::vector<u32> nearest(nodes.size(), nil);
        for (size_t landmark = 0; landmark < landmarkCount; landmark++) {
            auto origin = u32(std::max_element(nearest.begin(), nearest.end()) - nearest.begin());
            std::priority_queue<Visit, std::vector<Visit>, std::greater<Visit>> q;
            for (auto& row : potentials)
                row[landmark] = nil;
            potentials[origin][landmark] = 0;
            q.push({0u, origin});
            while (!q.empty()) {
                auto [d, i] = q.top();
                q.pop();
                if (potentials[i][landmark] != d)
                    continue;
                nearest[i] = std::min(nearest[i], d);
                for (auto [cost, j] : undirected[i]) {
                    if (u64(d) + cost >= potentials[j][landmark])
                        continue;
                    potentials[j][landmark] = d + cost;
                    q.push({d + cost, j});
                }
            }
        }
    }
    void transitions() {
        std::stable_sort(edges.begin(), edges.end(), [](auto& a, auto& b) { return a.s.from < b.s.from; });
        Forks out = forkIndex();
        u32 end = 0;
        for (u32 i = 0; i < nodes.size(); ++i) {
            nodes[i].first = end;
            end += u32(out[i].size());
        }
        next.resize(edges.size());
        reachability.resize(edges.size());
        for (auto& edge : edges) {
            auto& a = edge.s;
            const auto& pth = edge.proof.line;
            for (size_t k = 2; k < pth.size(); k++)
                a.rotation += angle(pth[k - 1] - pth[k - 2], pth[k] - pth[k - 1]);
            a.price = spanPrice(a);
        }
        landmarks(out);
        u32 rejected = 0, dead = 0;
        for (u32 i = 0; i < edges.size(); ++i) {
            auto& a = edges[i];
            for (u32 j : out[a.s.to]) {
                auto& b = edges[j];
                // No turns inferred between coincident crossings or mouths.
                if (b.s.to == a.s.from || turn(a.s.exit, b.s.entry) > 12. * rad)
                    continue;
                if (!seam(a.proof, b.proof)) {
                    ++rejected;
                    continue;
                }
                next[i].push_back(j);
            }
            dead += next[i].empty();
        }
        // Verify directed access to every stem. A turn from one blind arm
        // to another can be used locally but not from the primary without
        // a U-turn. Never advertise its interior as a primary entry.
        mainAccess.assign(nodes.size(), 1);
        Forks reverse(edges.size());
        for (u32 i = 0; i < edges.size(); i++)
            for (auto j : next[i])
                reverse[j].push_back(i);
        for (bool backwards : {false, true}) {
            std::vector<char> used(edges.size()), reached(nodes.size());
            std::vector<u32> q;
            for (u32 i = 0; i < edges.size(); ++i) {
                if (edges[i].s.kind <= RoadKind::fork) {
                    q.push_back(i);
                    used[i] = 1;
                }
            }
            for (size_t k = 0; k < q.size(); ++k) {
                u32 i = q[k];
                reachability[i] |= backwards ? 2 : 1;
                reached[backwards ? edges[i].s.from : edges[i].s.to] = 1;
                for (u32 j : (backwards ? reverse[i] : next[i]))
                    if (!used[j]) {
                        q.push_back(j);
                        used[j] = 1;
                    }
            }
            auto missing = std::count(reached.begin(), reached.end(), 0);
            for (u32 i = 0; i < nodes.size(); ++i)
                if (!reached[i]) {
                    mainAccess[i] = 0;
                    for (auto e : out[i])
                        ensure(secondary(edges[e].s.kind) && edges[e].s.arm,
                               "secondary stem unreachable without a U-turn");
                }
            std::cout << "route reach " << backwards << " local-only turn sockets=" << missing
                      << " dead ends=" << dead << " seam rejects=" << rejected << std::endl;
        }
    }
    void flood(bool tail, const Forks& incoming) {
        // For a start, expand incoming ground arcs in reverse. For an end,
        // use the real outgoing ground arcs. Store the original direction.
        struct Job {
            float cost;
            u32 face, node, gate, parent;
            bool operator>(const Job& b) const {
                return std::tie(cost, face, node, gate, parent) >
                       std::tie(b.cost, b.face, b.node, b.gate, b.parent);
            }
        };
        const u32 count = w.meta.faces;
        std::vector<Access> accepted(size_t(count) * alternatives);
        std::vector<uint8_t> filled(count);
        std::priority_queue<Job, std::vector<Job>, std::greater<Job>> queue;
        for (u32 i = 0; i < nodes.size(); i++)
            if (mainAccess[i])
                queue.push({0.f, nodes[i].face, i, nil, nil});
        while (!queue.empty()) {
            auto [cost, f, node, gate, parent] = queue.top();
            queue.pop();
            auto& n = filled[f];
            if (n >= alternatives)
                continue;
            auto first = f * alternatives;
            auto src = nodes[node].p;
            bool duplicate = false;
            for (u32 i = 0; i < n; ++i) {
                auto other = accepted[first + i].node;
                P b = nodes[other].p;
                if (other == node || (dist(src, b) < 760. && std::abs(src.z - b.z) < 135. &&
                                      w.visible(nodes[node].floor(), nodes[other].floor()))) {
                    duplicate = true;
                    break;
                }
            }
            if (duplicate)
                continue;
            auto id = first + n++;
            accepted[id] = {node, parent, gate, cost};
            auto origin = gate != nil ? w.graph.gate[gate].point() : src;
            auto expand = [&](u32 k, u32 target) {
                if (filled[target] >= alternatives)
                    return;
                auto& g = w.graph.gate[k];
                if (gate != nil && (tail ? w.from[gate] : w.edges[gate].to) == target)
                    return;
                double room = g.room;
                auto pt = g.point();
                double road, terrain, skew;
                if (gate != nil) {
                    u32 a = tail ? gate : k, b = tail ? k : gate;
                    auto steps = w.graph.steps(a);
                    auto it = std::find_if(steps.begin(), steps.end(),
                                           [&](const Travel& t) { return t.exit == b; });
                    if (it == steps.end())
                        return;
                    road = it->road;
                    terrain = it->terrain;
                    skew = it->skew;
                    room = std::min(room, double(it->room));
                } else {
                    auto c = tail ? w.price(origin, pt) : w.price(pt, origin);
                    road = c.road;
                    terrain = c.terrain;
                    skew = c.skew;
                }
                const double d = std::hypot(dist(origin, pt), origin.z - pt.z);
                // Label value is a proposal cost. A portal in a narrow
                // polygon still needs its actual query geometry checked.
                float price = float(cost + std::max(.25, d * (1. + cramped(room)) + 1.6 * road + terrain +
                                                             3. * skew + 1.5 * std::max(0., 35. - room)));
                if (price <= cost)
                    price = std::nextafter(cost, float(inf));
                queue.push({price, target, node, k, id});
            };
            if (tail) {
                for (u32 k = w.faces[f].begin; k < w.end(f); ++k)
                    expand(k, w.edges[k].to);
            } else
                for (u32 k : incoming[f])
                    expand(k, w.from[k]);
        }
        u32 initial = u32(lookup.size()) - 1;
        std::array<u32, alternatives + 1> sizes{};
        for (auto n : filled) {
            lookup.push_back(lookup.back() + n);
            ++sizes[n];
        }
        for (u32 i = 0; i < count; ++i)
            for (u32 j = 0; j < filled[i]; ++j) {
                auto a = accepted[i * alternatives + j];
                if (a.next != nil)
                    a.next = lookup[initial + a.next / alternatives] + a.next % alternatives;
                links.push_back(a);
            }
        std::cout << (tail ? "end" : "start") << " labels by face (0..5)";
        for (auto s : sizes)
            std::cout << " " << s;
        std::cout << std::endl;
    }
    void labels() {
        Forks incoming(w.meta.faces);
        for (u32 i = 0; i < w.meta.arcs; i++)
            incoming[w.edges[i].to].push_back(i);
        lookup.push_back(0);
        flood(false, incoming);
        flood(true, incoming);
    }
    void save(const Path& dest) {
        std::vector<Span> spans;
        std::vector<P> points;
        std::vector<double> heights;
        std::vector<Passage> occupancies;
        std::vector<u32> offsets, refs, turnIndex{0}, turns;
        for (u32 i = 0; i < edges.size(); i++) {
            auto& edge = edges[i];
            Span a = edge.s;
            auto& g = edge.proof;
            a.first = u32(points.size());
            a.count = u32(g.line.size());
            a.face = u32(refs.size());
            a.faces = u32(g.corridor.size());
            a.visit = u32(occupancies.size());
            a.visits = u32(g.occupancy.size());
            for (auto& hit : g.occupancy)
                occupancies.push_back({hit.first, hit.last});
            points.insert(points.end(), g.line.begin(), g.line.end());
            for (auto offset : g.offsets)
                offsets.push_back(offset + u32(heights.size()));
            heights.insert(heights.end(), g.heights.begin(), g.heights.end());
            refs.insert(refs.end(), g.corridor.begin(), g.corridor.end());
            spans.push_back(a);
            turns.insert(turns.end(), next[i].begin(), next[i].end());
            turnIndex.push_back(u32(turns.size()));
        }
        h.nodes = u32(nodes.size());
        h.arcs = u32(spans.size());
        h.points = u32(points.size());
        h.faces = u32(refs.size());
        h.heights = u32(heights.size());
        h.visits = u32(occupancies.size());
        h.turns = u32(turns.size());
        h.links = u32(links.size());
        {
            std::ofstream f(dest, std::ios::binary);
            f.exceptions(std::ios::badbit | std::ios::failbit);
            f.write(reinterpret_cast<const char*>(&h), sizeof(h));
            store(f, nodes);
            store(f, spans);
            store(f, points);
            store(f, heights);
            store(f, occupancies);
            store(f, offsets);
            store(f, refs);
            store(f, turnIndex);
            store(f, turns);
            store(f, lookup);
            store(f, links);
            store(f, potentials);
            store(f, reachability);
        }
        {
            Mapping file(dest);
            h.payload = networkDigest(file.bytes());
        }
        {
            std::fstream f(dest, std::ios::binary | std::ios::in | std::ios::out);
            f.exceptions(std::ios::badbit | std::ios::failbit);
            f.write(reinterpret_cast<const char*>(&h), sizeof(h));
        }
        Network check(dest, w, *p.streetMap);
        std::cout << "network " << h.nodes << " sockets " << h.arcs << " arcs " << h.turns << " transitions "
                  << h.links << " labels " << check.file.bytes().size() << " bytes" << std::endl;
    }
};
} // namespace
void buildNetwork(const Path& directory, const Path& raw, const Path& output) {
    auto start = Clock::now();
    Baker b(directory);
    Mapping src(raw);
    Reader reader{src.bytes()};
    auto input = reader.take<Input>(1)[0];
    ensure(!std::memcmp(input.magic, "SCLINK01", 8) && input.street == b.h.street, "wrong join input");
    std::memcpy(b.h.layer, input.layer, 32);
    b.h.branches = input.branches;
    b.h.primary = b.p.streetMap->header.arcs;
    auto rows = b.read(reader, input);
    auto cross = reader.take<Cross>(input.crossings);
    ensure(reader.left.empty(), "incomplete street layer");
    std::cout << "sockets " << b.nodes.size() << " parsed_ms " << ms(start) << std::endl;
    b.certifySources(rows);
    std::cout << "sections_ms " << ms(start) << std::endl;
    b.crossings(cross);
    std::cout << "crossing_ms " << ms(start) << std::endl;
    b.p.field.reset();
    b.bridgeBlocks();
    std::cout << "bridge_ms " << ms(start) << std::endl;
    b.p.field.reset();
    b.transitions();
    b.labels();
    std::cout << "labels_ms " << ms(start) << std::endl;
    b.save(output);
}
} // namespace sc
