#include "streets.hpp"
#include <atomic>
#include <future>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <set>

namespace sc {
namespace {
constexpr double socketStride = 1000., early = 400.;
struct Strip {
    struct Sample {
        P p;
        double width;
    };
    std::vector<Sample> line;
    std::vector<double> s{0.};
    u32 ends[2]{};
    double total() const { return s.back(); }
    Sample at(double t) const {
        t = std::clamp(t, 0., total());
        const size_t k =
            std::clamp<size_t>(std::upper_bound(s.begin(), s.end(), t) - s.begin(), 1, line.size() - 1);
        const double a = (t - s[k - 1]) / std::max(.001, s[k] - s[k - 1]);
        return {lerp(line[k - 1].p, line[k].p, a), std::lerp(line[k - 1].width, line[k].width, a)};
    }
    P heading(double t) const { return unit(at(t + 280.).p - at(t - 280.).p); }
};
// Tangent points out of the junction, independent of lane direction.
struct Arm {
    u32 road, end;
    P tangent{};
};
struct Junction {
    bool official = false;
    P centre{};
    std::vector<Arm> arms;
    u32 combinations = 0, mouths = 0;
};
struct Ticket {
    u32 a, b;
    Track type;
    u32 hub = nil;
    u32 earlyA = nil, earlyB = nil;
    P u{}, v{};
};
struct Result {
    StreetArc arc{};
    std::vector<u32> faces;
    std::vector<P> middle;
    double score = inf;
};
struct Bundle {
    const World& w;
    std::vector<Strip> strips;
    std::vector<Junction> hubs;
    std::vector<StreetNode> nodes;
    std::vector<Ticket> tasks;
    Lookup cells{1000., {}};
    u32 missing = 0, bases = 0, attempts = 0, freeBegin = 0, relocated = 0;
    std::vector<std::vector<Result>> completed;
    std::vector<std::string> holes;
    u32 add(Floor f, u32 road, u32 side, u32 socket, double gap) {
        const auto id = u32(nodes.size());
        nodes.push_back({f.p, f.id, road, side, socket, gap});
        cells.put(id, f.p, f.p, 0.);
        return id;
    }
    template <class Fn> void near(P p, double radius, Fn fn) const {
        for (int x = cells.cell(p.x - radius); x <= cells.cell(p.x + radius); x++)
            for (int y = cells.cell(p.y - radius); y <= cells.cell(p.y + radius); y++) {
                auto bucket = cells.cells.find(Lookup::key(x, y));
                if (bucket != cells.cells.end())
                    for (u32 i : bucket->second) {
                        auto d = dist(p, nodes[i].p);
                        if (d <= radius)
                            fn(i, d);
                    }
            }
    }
    void load(const Path& dir) {
        std::ifstream file(dir / "streets.txt");
        file.exceptions(std::ios::badbit | std::ios::failbit);
        std::string token, revision;
        u32 nh = 0, nr = 0;
        file >> token >> revision >> nh >> nr;
        ensure(token == "SCSTREET1" && revision == w.revision && nh > 0 && nr > 0 && nh < 10000 && nr < 10000,
               "street input mismatch");
        hubs.resize(nh);
        strips.resize(nr);
        for (u32 k = 0; k < nh; k++) {
            u32 id, real;
            file >> id >> real;
            ensure(k == id, "invalid junction id");
            hubs[k].official = real != 0;
        }
        for (u32 k = 0; k < nr; k++) {
            auto& r = strips[k];
            u32 id, n;
            file >> id >> r.ends[0] >> r.ends[1] >> n;
            ensure(k == id && r.ends[0] < nh && r.ends[1] < nh && n >= 2 && n < 65536, "invalid street");
            r.line.resize(n);
            for (u32 i = 0; i < n; i++) {
                auto& a = r.line[i];
                file >> a.p.x >> a.p.y >> a.p.z >> a.width;
                ensure(valid(a.p) && a.width >= 0 && a.width < 2500, "invalid station");
                if (i)
                    r.s.push_back(r.total() + dist(r.line[i - 1].p, a.p));
            }
            ensure(r.total() > 1., "empty strip");
            for (u32 m = 0; m < 2; m++) {
                auto& h = hubs[r.ends[m]];
                Arm arm{k, m};
                arm.tangent = r.heading(m ? r.total() : 0.) * (m ? -1. : 1.);
                h.arms.push_back(arm);
                h.centre = h.centre + (m ? r.line.back().p : r.line.front().p);
            }
        }
        for (auto& h : hubs) {
            ensure(!h.arms.empty(), "missing arm");
            h.centre = h.centre * (1. / h.arms.size());
        }
    }
    u32 breaks = 0, spanned = 0, forks = 0, refitted = 0;
    // Outside the motor network (promenades, plazas, ramps and deep
    // sidewalks), select a sparse subset of the actual same-floor medial
    // points. A nearby point on another deck cannot suppress a proposal.
    void plazas(Field& field) {
        struct Offer {
            P p;
            double gap, rank;
            u32 face;
        };
        std::vector<Offer> choices;
        choices.reserve(w.faces.size());
        auto offer = [&](P p, u32 id, double gap) {
            if (gap < 78.)
                return;
            bool lane = false;
            double price = w.road(p, &lane);
            if (lane)
                return;
            choices.push_back({p, gap, std::min(gap, 480.) - price * 145., id});
        };
        // Very small roof/island fragments have no room for even one
        // meaningful trunk link. They remain available to ordinary P4.
        std::vector<u32> componentSize(w.faces.size());
        for (auto id : w.graph.island)
            ++componentSize[id];
        for (u32 index = 0; index < w.faces.size(); ++index) {
            if (index % 2048 == 0)
                field.reset();
            if (componentSize[w.graph.island[index]] < 6)
                continue;
            auto mid = w.center(index);
            if (!w.height(index, mid))
                continue;
            offer(mid, index, field.room(index, mid));
            for (u32 k = w.faces[index].begin; k < w.end(index); k++) {
                const auto& g = w.graph.gate[k];
                if (g.room < 79. || g.span < 120.)
                    continue;
                const auto a = g.point();
                auto p = lerp(a, mid, std::min(.35, 9. / std::max(1., dist(mid, a))));
                if (!w.height(index, p))
                    continue;
                offer(p, index, field.room(index, p));
            }
        }
        field.reset();
        std::stable_sort(choices.begin(), choices.end(), [](auto& a, auto& b) { return a.rank > b.rank; });
        for (auto v : choices) {
            const double spacing = std::clamp(350. + v.gap * 1.42, 495., 920.);
            bool keep = true;
            near(v.p, spacing, [&](u32 k, double d) {
                if (!keep)
                    return;
                const auto& n = nodes[k];
                if (w.graph.island[n.face] != w.graph.island[v.face] ||
                    std::abs(n.p.z - v.p.z) > d * .64 + 30)
                    return;
                if (n.face == v.face || w.visible({v.face, v.p}, n.floor()))
                    keep = false;
            });
            if (keep) {
                Floor f;
                if (w.locate(v.p, 0, f) == SC_OK && f.id == v.face)
                    add(f, nil, nil, 2, v.gap);
            }
        }
        std::cout << "wide ground candidates=" << choices.size() << " retained=" << nodes.size() - freeBegin
                  << std::endl;
    }
    // Voronoi boundaries on the actual directed ground mesh identify corners
    // missed by the straight visibility graph. This includes promenades that
    // pass behind buildings and have no adjacent traffic lane in the source.
    void gaps() {
        using Pair = std::pair<double, u32>;
        struct Mark {
            double length = inf;
            u32 id = nil;
            P p{};
        };
        std::vector<Mark> v(w.faces.size());
        std::priority_queue<Pair, std::vector<Pair>, std::greater<>> q;
        for (u32 i = 0; i < nodes.size(); i++) {
            auto f = nodes[i].face;
            if (v[f].id != nil)
                continue;
            v[f] = {0., i, nodes[i].p};
            q.emplace(0., f);
        }
        while (!q.empty()) {
            auto [cost, i] = q.top();
            q.pop();
            if (v[i].length != cost)
                continue;
            for (u32 a = w.faces[i].begin; a < w.end(i); a++) {
                const auto next = w.edges[a].to;
                auto& g = w.graph.gate[a];
                if (v[next].length <= cost || g.room < 57.)
                    continue;
                auto pt = g.point();
                double far = cost + dist(v[i].p, pt) * (1. + .45 * g.road) + .00001;
                if (far >= v[next].length || far > 2400.)
                    continue;
                v[next] = {far, v[i].id, pt};
                q.emplace(far, next);
            }
        }
        std::vector<std::vector<Pair>> nearLinks(nodes.size());
        for (const auto& rr : completed)
            for (auto& link : rr)
                nearLinks[link.arc.from].emplace_back(link.arc.length, link.arc.to);
        std::set<std::pair<u32, u32>> fix;
        for (u32 k = 0; k < w.meta.arcs; k++) {
            auto& a = v[w.from[k]];
            auto& b = v[w.edges[k].to];
            if (a.id == nil || b.id == nil || a.id == b.id || w.graph.gate[k].room < 57. ||
                (a.id < freeBegin && b.id < freeBegin))
                continue;
            double d = dist(nodes[a.id].p, nodes[b.id].p);
            if (d < 290. || d > 3900. || a.length + b.length > d * 1.7 + 425.)
                continue;
            bool good = false;
            for (auto [cost, to] : nearLinks[a.id]) {
                if (to == b.id) {
                    good = true;
                    break;
                }
                if (cost > 1.12 * d)
                    continue;
                for (auto [cost2, t] : nearLinks[to])
                    if (t == b.id && cost + cost2 < 1.18 * d + 95.) {
                        good = true;
                        break;
                    }
                if (good)
                    break;
            }
            if (!good)
                fix.emplace(std::min(a.id, b.id), std::max(a.id, b.id));
        }
        for (auto [i, j] : fix) {
            auto axis = unit(nodes[j].p - nodes[i].p);
            tasks.push_back({i, j, Track::access, nil, nil, nil, axis, axis});
        }
        std::cout << "ground gap candidates " << fix.size() << std::endl;
    }
    void visibility() {
        std::set<std::pair<u32, u32>> exists;
        for (auto& job : tasks)
            if (job.type != Track::junction)
                exists.emplace(std::min(job.a, job.b), std::max(job.a, job.b));
        // A few long chords allow a turn to begin before a narrow gate.
        // Limit the neighbours per heading to keep the city graph sparse.
        struct Entry {
            double gap = inf;
            u32 id = nil;
        };
        for (u32 i = 0; i < nodes.size(); ++i) {
            auto& a = nodes[i];
            std::array<Entry, 20> buckets;
            near(a.p, 2750., [&](u32 j, double d) {
                if (j == i || d < 190.)
                    return;
                auto& b = nodes[j];
                if (w.graph.island[a.face] != w.graph.island[b.face] ||
                    std::abs(a.p.z - b.p.z) > d * .48 + 45.)
                    return;
                if (i < freeBegin && j < freeBegin)
                    return;
                const auto dir = bearing(a.p, b.p);
                const int bucket = int(std::floor((dir + pi) * (10. / pi))) % 20;
                auto& slot = buckets[bucket];
                double rank = std::abs(d - 1620.) * .25 + std::max(0., 160. - b.gap);
                if (rank >= slot.gap || !w.visible(a.floor(), b.floor()))
                    return;
                auto c = w.price(a.p, b.p, 90.);
                if (c.parallel > 10. || c.terrain > 90. || c.skew > .3 * c.lane || c.lane > d * .76)
                    return;
                rank += c.road;
                if (rank < slot.gap)
                    slot = {rank, j};
            });
            for (auto& choice : buckets) {
                u32 j = choice.id;
                if (j == nil || !exists.emplace(std::min(i, j), std::max(i, j)).second)
                    continue;
                auto type = a.strip == nil && nodes[j].strip == nil ? Track::plaza : Track::access;
                tasks.push_back({i, j, type});
            }
        }
    }
};
std::vector<P> quintic(P a, P b, P u, P v, double x, double y, double bulge = 0.) {
    const double d = dist(a, b);
    auto side = normal(unit(b - a));
    std::vector<P> points{a};
    int n = std::max(6, int(std::ceil(d / 43.)));
    for (int i = 1; i < n; i++) {
        double t = double(i) / n, f = 1. - t;
        const auto q = a * (f * f * f * (f * f + 5 * t * f + 10 * t * t)) +
                       b * (t * t * t * (t * t + 5 * f * t + 10 * f * f)) +
                       u * (d * x * 5 * t * f * f * f * (f + 4 * t)) -
                       v * (d * y * 5 * f * t * t * t * (t + 4 * f)) +
                       side * (bulge * std::pow(4 * t * f, 3));
        if (dist(q, points.back()) > .1 && dist(q, b) > .1)
            points.push_back(q);
    }
    points.push_back(b);
    return points;
}
// Recheck the approach angle to a crossing on a finer lattice. World::road
// is 1.2 at 205 cm (the 2 m band plus 5 cm tracking allowance). Keep a
// little angular margin over 30 degrees at both entry and exit.
bool crossesCleanly(const World& world, std::span<const P> line) {
    for (size_t i = 1; i < line.size(); ++i) {
        auto a = line[i - 1], b = line[i], v = unit(b - a);
        const int count = std::max(1, int(std::ceil(dist(a, b) / 9.)));
        for (int j = 0; j < count; ++j) {
            P axis;
            double risk = world.road(lerp(a, b, (j + .5) / count), nullptr, &axis);
            if (risk > 1.2 && std::abs(dot(v, axis)) > .845)
                return false;
        }
    }
    return true;
}
void consider(Planner& p,
              Floor a,
              Floor b,
              u32 from,
              u32 to,
              Track type,
              u32 hub,
              const std::vector<P>& points,
              Result& winner,
              P in = {},
              P out = {},
              bool narrowPass = false) {
    if (points.size() < 2)
        return;
    if (p.w.graph.island[a.id] != p.w.graph.island[b.id] || dist(a.p, b.p) < 50.)
        return;
    p.start = a;
    p.goal = b;
    p.request = {};
    p.request.start = a.p;
    p.request.goal = b.p;
    const P first = unit(points[1] - points[0]), last = unit(points.back() - points[points.size() - 2]);
    p.request.yaw_deg = std::atan2(first.y, first.x) / rad;
    PathLine r;
    r.line = points;
    if (!p.sweep(r))
        return;
    auto& m = r.metrics;
    const bool crossing = type == Track::crossing;
    const bool junction = type == Track::junction || type == Track::early;
    const bool along = type == Track::sidewalk;
    // A narrow pavement is preferable to travelling down the carriageway.
    // Keep bona fide crossings, including short changes of side at a split.
    if (m.along_cm > (along || junction ? 0. : 75.))
        return;
    if (along && m.road_cm > (narrowPass ? 760. : 0.))
        return;
    if ((junction || along) && m.road_cm > 0. && !crossesCleanly(p.w, r.line))
        return;
    const double room = (junction || (narrowPass && along)) ? narrowRoom : streetRoom;
    if (m.margin_cm < room || m.terrain_cost_cm > 98. || m.length_cm > dist(a.p, b.p) * 1.28 + 200.)
        return;
    if (!crossing && !junction && !along && m.road_cm > 0 && m.across_cm < m.road_cm * .666)
        return;
    if (crossing && m.road_cm > 0 && m.across_cm < m.road_cm * .66)
        return;
    rateSweptLine(r, p.request);
    if (m.min_radius_cm < run / omega)
        return;
    double endShift = 0.;
    if (len(in) > .2)
        endShift += angle(in, first);
    if (len(out) > .2)
        endShift += angle(last, out);
    // Cost in seconds. The exact bend needed for each predecessor and
    // successor is evaluated again by the directional runtime search.
    double score = r.score + endShift * 2.2 + std::max(0., 1. - m.min_radius_cm / 402.) * 1.3;
    if (score >= winner.score || !p.profile(r))
        return;
    winner.score = score;
    auto& e = winner.arc;
    e.from = from;
    e.to = to;
    e.type = type;
    e.hub = hub;
    e.length = float(m.length_cm);
    e.room = float(m.margin_cm);
    e.entry = float(std::atan2(first.y, first.x));
    e.exit = float(std::atan2(last.y, last.x));
    e.radius = float(m.min_radius_cm);
    e.seconds = float(std::max(m.length_cm / sprint, m.estimate_s - std::min(1., m.length_cm / 400.) * 1.5));
    e.lane = float(m.road_cm);
    e.road = float(m.road_cost_cm);
    e.skew = float(m.skew_cm);
    e.along = float(m.along_cm);
    e.cross = float(m.across_cm);
    e.ground = float(m.terrain_cost_cm);
    winner.faces.clear();
    for (u32 id : r.corridor)
        winner.faces.push_back(p.w.id(id));
    winner.middle.assign(r.line.begin() + 1, r.line.end() - 1);
}
// All geometry in the primary road graph is bidirectional. The two sweeps
// have separate floor witnesses but share one curve, including at junctions.
struct Pair {
    Result fwd, rev;
    bool ok() const { return fwd.score < inf && rev.score < inf; }
    double margin() const { return std::min(fwd.arc.room, rev.arc.room); }
    double radius() const { return std::min(fwd.arc.radius, rev.arc.radius); }
};

// Each chord is tested against the adjacent chord over their mean station
// spacing. Charge each endpoint half its own chord. Two segments meeting the
// same tangent then satisfy the same bound when concatenated, in either order.
double chordRadius(std::span<const P> path, P in, P out) {
    double radius = 1.e6, previous = 0.;
    for (size_t i = 1; i < path.size(); ++i) {
        auto v = path[i] - path[i - 1];
        const double step = len(v);
        if (step < .1)
            return 0.;
        radius = std::min(radius, .5 * (previous + step) / std::max(1.e-9, angle(in, v)));
        previous = step;
        in = v;
    }
    return std::min(radius, .5 * previous / std::max(1.e-9, angle(in, out)));
}

Pair checkPair(
    Planner& p, Floor a, Floor b, Track role, std::vector<P> path, P u, P v, bool narrowPass = false) {
    Pair link;
    const bool smooth = role != Track::crossing;
    const double r = smooth ? chordRadius(path, u, v) : 1.e6;
    if (r < streetRadius)
        return {};
    consider(p, a, b, nil, nil, role, nil, path, link.fwd, u, v, narrowPass);
    if (link.fwd.score == inf || link.fwd.arc.radius < streetRadius)
        return {};
    std::reverse(path.begin(), path.end());
    consider(p, b, a, nil, nil, role, nil, path, link.rev, v * -1., u * -1., narrowPass);
    if (!link.ok() || link.rev.arc.radius < streetRadius)
        return {};
    for (auto* edge : {&link.fwd.arc, &link.rev.arc})
        edge->radius = std::min(edge->radius, float(r));
    return link;
}

// A single quintic can miss two clearances that occur at different stations.
// Only use this search for missing sidewalk continuations or a perimeter
// bend that would enter traffic. Control points lie on chord-normal sections.
// The resulting quadratic spline has the exact incoming and outgoing tangents.
std::vector<P> fitSections(Planner& planner, Floor a, Floor b, P u, P v, bool crossing, bool fine) {
    P chord = unit(b.p - a.p), left = normal(chord);
    double length = dist(a.p, b.p);
    if (dot(chord, u) < .44 || dot(chord, v) < .44 || length < 920.)
        return {};
    const int n = std::max(5, int(std::round(length / (fine ? 155. : 200.))));
    const double ds = length / n, tick = fine ? 8. : 15.;
    const int span = int(std::ceil(std::min(1220., .34 * length) / tick));
    const int width = span * 2 + 1;
    const int samples = fine ? 6 : 5;
    const double first = .5 * ds * dot(u, left) / dot(u, chord);
    const double last = -.5 * ds * dot(v, left) / dot(v, chord);
    auto point = [&](double at, double offset) { return lerp(a.p, b.p, at / n) + left * offset; };
    struct Cell {
        float cost = -1;
        float along = 0., side = 0.;
    };
    const double spacing = tick * .5;
    const int columns = 4 * span + 1;
    std::vector<Cell> grid((n * samples + 1) * columns);
    auto probe = [&](int station, double lateral) -> const Cell& {
        int j = std::clamp(int(std::round(lateral / spacing)), -2 * span, 2 * span);
        auto& cell = grid[station * columns + j + 2 * span];
        if (cell.cost >= 0.)
            return cell;
        cell.cost = 1.e8f;
        P q = point(double(station) / samples, j * spacing);
        Floor f;
        // Heights here merely seed a search. checkPair proves every chord
        // from both directions on the actual surface, including steps.
        bool found = false;
        for (double dz : {0., 79., -79., 157., -157.}) {
            if (planner.w.locate(q + P{0., 0., dz}, 0, f) == SC_OK &&
                planner.w.graph.island[f.id] == planner.w.graph.island[a.id]) {
                found = true;
                break;
            }
        }
        if (!found)
            return cell;
        P tangent{};
        bool lane = false;
        double road = planner.w.road(f.p, &lane, &tangent);
        if (!crossing && road > (fine ? 1.17 : 1.08))
            return cell;
        double gap = planner.field.room(f.id, f.p);
        if (gap < narrowRoom + (fine ? 4. : 11.))
            return cell;
        if (crossing && road > 1.15) {
            cell.along = float(dot(chord, tangent));
            cell.side = float(dot(left, tangent));
        }
        cell.cost = float(.10 * road + (lane ? 1.3 : 0.) + .06 * sqr(j * spacing / 400.) +
                          2. * sqr(std::max(0., 1. - gap / 135.)) + 3. * sqr(std::max(0., 1. - gap / 64.)));
        return cell;
    };
    struct State {
        double prev, y, cost;
        int parent, column;
    };
    std::vector<std::vector<State>> layers(n + 1);
    layers[0].push_back({-first, first, 0., -1, 0});
    std::vector<int> index(width * width, -1);
    for (int i = 0; i < n; ++i) {
        const auto& current = layers[i];
        auto& next = layers[i + 1];
        std::fill(index.begin(), index.end(), -1);
        for (int k = 0; k < int(current.size()); ++k) {
            const auto& s = current[k];
            const double dy = s.y - s.prev;
            const double slope = dy / ds;
            const double bound = ds * ds / streetRadius * std::pow(1. + slope * slope, 1.5);
            int lo = std::max(-span, int(std::floor((s.y + dy - bound) / tick)));
            int hi = std::min(span, int(std::ceil((s.y + dy + bound) / tick)));
            if (i >= n - 2)
                lo = hi = 0;
            for (int j = lo; j <= hi; ++j) {
                const double y = i == n - 1 ? -last : i == n - 2 ? last : j * tick;
                const double delta = y - s.y - dy;
                const double endSlope = (y - s.y) / ds;
                if (std::abs(endSlope) > 2.1)
                    continue;
                const double small =
                    slope * endSlope <= 0. ? 0. : std::min(std::abs(slope), std::abs(endSlope));
                const double curvature = std::abs(delta) / (ds * ds * std::pow(1. + small * small, 1.5));
                if (curvature * (streetRadius + 5.) > 1.)
                    continue;
                double cost =
                    s.cost + 1.8 * sqr(.5 * (slope + endSlope)) + 2.4 * sqr(curvature * streetRadius);
                int& slot = index[(s.column + span) * width + j + span];
                if (slot >= 0 && next[slot].cost <= cost)
                    continue;
                bool ok = true;
                for (int h = 1; h <= samples; ++h) {
                    const double t = double(h) / samples;
                    const auto& sample = probe(i * samples + h, s.y + dy * (t - .5) + .5 * delta * t * t);
                    if (sample.cost > 1.e6) {
                        ok = false;
                        break;
                    }
                    const double w = slope + t * delta / ds;
                    const double cosine2 = sqr(sample.along + sample.side * w) / (1. + w * w);
                    if (cosine2 > sqr(.80)) {
                        ok = false;
                        break;
                    }
                    cost += (sample.cost + 2. * cosine2) / samples;
                }
                if (!ok)
                    continue;
                State q{s.y, y, cost, k, j};
                if (slot < 0) {
                    slot = int(next.size());
                    next.push_back(q);
                } else if (next[slot].cost > cost)
                    next[slot] = q;
            }
        }
        if (next.empty())
            return {};
    }
    std::vector<double> y(n + 2);
    int k = 0;
    for (int i = n; i >= 0; --i) {
        auto& s = layers[i][k];
        y[i + 1] = s.y;
        k = s.parent;
    }
    y[0] = -first;
    std::vector<P> path{a.p};
    for (int i = 0; i < n; ++i) {
        double m = y[i + 1] - y[i], change = (y[i + 2] - y[i + 1]) - m;
        int steps = int(std::ceil(std::hypot(ds, std::max(std::abs(m), std::abs(m + change))) / 38.));
        for (int j = 1; j <= steps; ++j) {
            const double t = double(j) / steps;
            path.push_back(point(i + t, y[i + 1] + (t - .5) * m + .5 * change * t * t));
        }
    }
    path.back() = b.p;
    return path;
}

// At a compact corner, the first or last tangent can be almost perpendicular
// to the chord. Round that end before fitting the rest of the connection.
// The arc and its continuation are always swept together.
template <class Accept> void roundPort(P a, P b, P u, P v, bool backwards, Accept accept) {
    if (backwards) {
        std::swap(a, b);
        std::swap(u, v);
        u = u * (-1.);
        v = v * (-1.);
    }
    const auto forward = unit(b - a);
    const double turn = std::atan2(cross(u, forward), dot(u, forward));
    if (std::abs(turn) < 42. * rad || std::abs(turn) > 125. * rad)
        return;
    const auto side = normal(u) * (turn < 0. ? -1. : 1.);
    for (double radius : {streetRadius + 8., streetRadius + 24., 550., 700., 900.}) {
        for (double adjust : {0., -12., 12., -25., 25.}) {
            const double bend = std::abs(turn) + adjust * rad;
            if (bend * radius > .72 * dist(a, b))
                continue;
            const int n = std::max(6, int(std::ceil(radius * bend / 32.)));
            std::vector<P> curve{a};
            for (int j = 1; j <= n; ++j) {
                const double angle0 = bend * j / n;
                auto q = a + u * (radius * std::sin(angle0)) + side * (radius * (1. - std::cos(angle0)));
                q.z = std::lerp(a.z, b.z, sat(dist(q, a) / dist(a, b)));
                curve.push_back(q);
            }
            const auto heading = u * std::cos(bend) + side * std::sin(bend);
            if (dot(b - curve.back(), heading) < 200.)
                continue;
            for (double factor : {.20, .27, .15}) {
                auto rest = quintic(curve.back(), b, heading, v, factor, factor);
                auto line = curve;
                line.insert(line.end(), rest.begin() + 1, rest.end());
                if (backwards)
                    std::reverse(line.begin(), line.end());
                accept(std::move(line));
            }
        }
    }
}

struct Waypoint {
    Floor floor;
    P tangent;
    double offset, gap, cost;
    u32 station;
};
struct Label {
    Waypoint point;
    double cost = inf;
    int parent = -1;
    Pair incoming;
};
struct ChainPoint {
    Waypoint point;
    Pair incoming;
    u32 id = nil, owner = nil;
    u32 slot = nil;
};
struct Side {
    std::vector<ChainPoint> chain;
    std::vector<double> stations;
    std::vector<u32> empty;
};

// An actor can coast a few centimetres past a node. Prefer a stance
// with room on the same polygon, even when the next polygon is walkable.
double stopRoom(const World& w, Floor f) {
    const dtMeshTile* tile;
    const dtPoly* poly;
    w.mesh->getTileAndPolyByRefUnsafe(w.faces[f.id].ref, &tile, &poly);
    double margin = 38.;
    for (int i = 0; i < poly->vertCount; ++i) {
        auto a = cm(tile->verts + 3 * poly->verts[i]);
        auto b = cm(tile->verts + 3 * poly->verts[(i + 1) % poly->vertCount]);
        auto d = b - a;
        if (dot(d, d) > .0001)
            margin = std::min(margin, dist(f.p, a + d * sat(dot(f.p - a, d) / dot(d, d))));
    }
    return margin;
}

// Lateral alternatives are kept until the whole street has been searched.
// Coordinates and heights come from the current V9 surface, never a road spline.
std::vector<Waypoint> alternatives(Planner& p,
                                   const Strip& strip,
                                   u32 side,
                                   u32 k,
                                   double station,
                                   bool dense,
                                   u32 component,
                                   bool narrowPass) {
    std::vector<Waypoint> choices;
    auto propose = [&](double t, double offset) {
        if (t < 0. || t > strip.total())
            return;
        const auto q = strip.at(t);
        const P axis = strip.heading(t);
        const P pos = q.p + normal(axis) * ((side ? 1. : -1.) * (q.width + offset));
        Floor f;
        // A raised pavement can differ from the lane by several metres.
        // Height probes only seed the search. Both full ground proofs must
        // still traverse every intervening height and mesh transition.
        for (double dz : {0., 63., -63., 122., -122., 192., -192., 260., -260., 335., -335., 412., -412.,
                          490., -490., 562., -562.}) {
            if (!narrowPass && std::abs(dz) > 122.)
                break;
            if (p.w.locate(pos + P{0, 0, dz}, 0, f))
                continue;
            bool lane = false;
            double risk = p.w.road(f.p, &lane);
            if (lane || (component != nil && p.w.graph.island[f.id] != component))
                return;
            const double gap = p.field.room(f.id, f.p);
            if (gap < (narrowPass ? 30. : 65.))
                return;
            double landing = 38. - stopRoom(p.w, f);
            // Look beyond a port. A valid stopping point at a railing or
            // above a ramp may leave no continuation to the junction.
            if (narrowPass && (k == 0 || strip.total() - station < 2350.)) {
                const P forward = axis * (k == 0 ? -1. : 1.);
                for (double look : {375., 650.}) {
                    Floor next;
                    if (p.w.locate(f.p + forward * look, 0, next) || !p.w.visible(f, next))
                        landing += 26.;
                    else
                        landing += .24 * std::max(0., 125. - p.field.room(next.id, next.p));
                }
            }
            const double cost = (k == 0 || std::min(t, strip.total() - t) < 3600. ? 12. : 1.15) * landing +
                                .25 * std::abs(offset - 510.) + .36 * std::abs(t - station) +
                                .9 * std::abs(pos.z - f.p.z) + 170. * risk + 1.9 * std::max(0., 140. - gap) +
                                .16 * std::max(0., 280. - gap);
            choices.push_back({f, axis, offset, gap, cost, k});
            return;
        }
    };
    for (double offset : {510., 435., 585., 360., 660., 735., 825., 940., 1040., 285.})
        propose(station, offset);
    // A small longitudinal adjustment near a junction often keeps the
    // whole stopping disc on one polygon without moving closer to traffic.
    if (!dense && !narrowPass && (k == 0 || std::min(station, strip.total() - station) < 3600.)) {
        const size_t n = choices.size();
        for (size_t i = 0; i < n; ++i) {
            double off = choices[i].offset;
            if (stopRoom(p.w, choices[i].floor) >= 35.)
                continue;
            for (double ds : {-68., 68., -125., 125.}) {
                size_t previous = choices.size();
                propose(station + ds, off);
                if (choices.size() > previous && stopRoom(p.w, choices.back().floor) >= 35.)
                    break;
            }
        }
    }
    // Probe the outer band densely before trying a refuge between
    // separated traffic lanes. All knots must remain clear of both lanes.
    if (narrowPass)
        for (double offset : {205., 206., 211., 218., 233., 230., 247.,  267.,  306.,  337.,  385., 405.,
                              470., 550., 620., 700., 785., 890., 1150., 1275., 1410., 1560., 1720.})
            propose(station, offset);
    if (narrowPass && strip.at(station).width < 1. && k > 1)
        propose(station, 201.5);
    if (narrowPass && strip.at(station).width < 1. && k == 0 && station > 500.) {
        for (double off : {-215., -233., -248., -254., -260., -265., -270., -275., -283., -292., -312.})
            propose(station, off);
    }
    if (narrowPass && strip.at(station).width > 300.) {
        for (double off : {-230., -280., -350., -460., -570., -720.})
            if (strip.at(station).width + off >= 85.)
                propose(station, off);
    }
    if ((dense && !narrowPass) || choices.size() < 2) {
        for (double offset : {207., 228., 252., 315., 390., 470., 625., 695., 780., 885., 1180., 1320.})
            propose(station, offset);
        for (double dt : {-150., 150., -300., 300.})
            for (double offset : {495., 405., 585., 675., 315., 785., 925., 1050., 214., 241.})
                propose(station + dt, offset);
    }
    std::stable_sort(choices.begin(), choices.end(),
                     [](const auto& a, const auto& b) { return a.cost < b.cost; });
    return choices;
}

Pair fitSide(Planner& p, const Waypoint& a, const Waypoint& b, bool expanded, bool narrowPass) {
    const auto x = a.floor.p, y = b.floor.p, u = a.tangent, v = b.tangent;
    const double d = dist(x, y);
    if (d < 90. || dot(y - x, u + v) < .72 * d ||
        p.w.graph.island[a.floor.id] != p.w.graph.island[b.floor.id])
        return {};
    auto fit = [&](double handle, double shift) {
        return checkPair(p, a.floor, b.floor, Track::sidewalk, quintic(x, y, u, v, handle, handle, shift), u,
                         v, narrowPass);
    };
    // At a split, fit a short crossing from the entrance refuge.
    if (narrowPass && a.offset < 0 && b.offset > 0 && a.station == 0) {
        if (d > 2650.)
            return {};
        Pair best;
        double least = inf;
        for (double shift : {0., -90., 90., -170., 170., -270., 270., -345., 345.})
            for (double left : {.12, .16, .19, .22, .25, .30})
                for (double right : {.15, .19, .22, .25, .30}) {
                    auto q = checkPair(p, a.floor, b.floor, Track::sidewalk,
                                       quintic(x, y, u, v, left, right, shift), u, v, true);
                    if (!q.ok())
                        continue;
                    auto score =
                        q.fwd.arc.skew + q.fwd.arc.lane * .3 + 50. * std::max(0., 1. - q.radius() / 660.);
                    if (score < least) {
                        least = score;
                        best = std::move(q);
                    }
                }
        return best;
    }
    auto line = fit(.22, 0.);
    if (line.ok())
        return line;
    if (expanded || d > 1450.) {
        for (double shift : {-170., 170., -320., 320.}) {
            line = fit(.22, shift);
            if (line.ok())
                return line;
        }
    }
    if (expanded) {
        for (double handle : {.29, .15}) {
            line = fit(handle, 0.);
            if (line.ok())
                return line;
        }
    }
    return {};
}

// Acyclic dynamic program over the ordered cross-sections. A break is more
// expensive than any lateral change. Longer edges can start *before* a blocker
// and return to the sidewalk downstream without keeping a stranded waypoint.
Side solveSide(Planner& p,
               const Strip& strip,
               u32 side,
               const std::vector<double>& stations,
               const std::set<u32>& repair,
               bool fallback = false) {
    Side result;
    result.stations = stations;
    std::vector<Label> states;
    std::vector<std::vector<int>> layers(stations.size());
    std::unordered_map<u32, u32> votes;
    u32 component = nil, highest = 0;
    for (double t : stations) {
        Floor f;
        if (!p.w.locate(strip.at(t).p, 0, f)) {
            const auto part = p.w.graph.island[f.id];
            auto cnt = ++votes[part];
            if (cnt > highest) {
                component = part;
                highest = cnt;
            }
        }
    }
    if (highest * 2 < stations.size())
        component = nil;
    int best = -1;
    for (u32 k = 0; k < stations.size(); ++k) {
        const bool wide = fallback || repair.contains(k);
        auto choices = alternatives(p, strip, side, k, stations[k], wide, component, fallback);
        if (choices.empty()) {
            result.empty.push_back(k);
            continue;
        }
        auto& row = layers[k];
        for (const auto& point : choices) {
            Label next{point};
            next.parent = best;
            next.cost = (best < 0 ? 0. : states[best].cost + 1.e6) + point.cost;
            for (u32 span = 1; span <= std::min(k, wide ? 5u : 3u); ++span) {
                const auto& origins = layers[k - span];
                for (auto ix : origins) {
                    auto& prev = states[ix];
                    double lower = prev.cost + point.cost + 310. * (span - 1);
                    if (lower >= next.cost)
                        break;
                    lower += .52 * std::abs(point.offset - prev.point.offset);
                    if (lower >= next.cost)
                        continue;
                    auto link = fitSide(p, prev.point, point, wide, fallback);
                    if (!link.ok())
                        continue;
                    const double loss =
                        1.8 * std::max(0., 155. - link.margin()) +
                        75. * std::max(0., 1. - link.radius() / 1100.) + .5 * link.fwd.arc.road +
                        link.fwd.arc.ground +
                        (link.fwd.arc.lane > 30. ? 2200. + link.fwd.arc.lane * 3. + link.fwd.arc.road * 2.
                                                 : 0.);
                    if (lower + loss < next.cost) {
                        next.cost = lower + loss;
                        next.parent = ix;
                        next.incoming = std::move(link);
                    }
                }
            }
            row.push_back(int(states.size()));
            states.push_back(std::move(next));
        }
        std::stable_sort(row.begin(), row.end(),
                         [&](int a, int b) { return states[a].cost < states[b].cost; });
        best = row.front();
    }
    while (best >= 0) {
        auto& node = states[best];
        result.chain.push_back({node.point, std::move(node.incoming)});
        best = node.parent;
    }
    std::reverse(result.chain.begin(), result.chain.end());
    return result;
}
Side traceSide(Planner& p, const Strip& strip, const std::vector<Junction>& hubs, u32 side) {
    double cut[2]{};
    for (int end = 0; end < 2; ++end) {
        const auto& j = hubs[strip.ends[end]];
        const double t = end ? strip.total() : 0.;
        auto outward = strip.heading(t) * (end ? -1. : 1.);
        double delta = dot(strip.at(t).p - j.centre, outward);
        if (j.official)
            cut[end] = std::clamp(2200. - delta, std::min(70., .27 * strip.total()), .27 * strip.total());
    }
    const double length = strip.total() - cut[0] - cut[1];
    const int count = std::max(1, int(std::round(length / socketStride)));
    std::vector<double> stations;
    for (int i = 0; i <= count; ++i)
        stations.push_back(cut[0] + length * i / count);
    auto path = solveSide(p, strip, side, stations, {});
    std::set<u32> repair;
    auto widen = [&](int k) {
        for (int j = std::max(0, k - 2); j <= std::min(count, k + 2); ++j)
            repair.insert(u32(j));
    };
    for (auto k : path.empty)
        widen(int(k));
    for (size_t i = 1; i < path.chain.size(); ++i)
        if (!path.chain[i].incoming.ok())
            widen(int(path.chain[i].point.station));
    if (!repair.empty())
        path = solveSide(p, strip, side, stations, repair);
    // A local repair cannot switch sides of a long barrier in mid-span.
    // Search the whole side again with narrow / raised pavement candidates.
    auto missing = [](const Side& s) {
        return std::count_if(s.chain.begin(), s.chain.end(),
                             [](const ChainPoint& q) { return !q.incoming.ok(); });
    };
    const bool noEnd =
        std::any_of(path.empty.begin(), path.empty.end(), [&](auto k) { return k == 0 || int(k) == count; });
    if (missing(path) > 1 || noEnd) {
        auto alt = solveSide(p, strip, side, stations, {}, true);
        if (missing(alt) < missing(path) ||
            (missing(alt) == missing(path) && alt.empty.size() < path.empty.size()))
            path = std::move(alt);
    }
    return path;
}
// A port only moves along the already verified sidewalk, never sideways
// off its tangent. Ports are ordered from the junction towards the street.
struct Port {
    std::vector<u32> options;
    P outward;
};
struct Mouth {
    P outward, centre;
    Port left, right;
};
// A shared prefix must end at the last divergence. Reject branches that
// cross again after the split; the crossing would not be a graph vertex.
bool crossAfterFork(P fork, const Result& a, P endA, const Result& b, P endB) {
    auto point = [](const Result& e, P last, size_t j) { return j < e.middle.size() ? e.middle[j] : last; };
    P x = fork;
    for (size_t i = 0; i <= a.middle.size(); ++i) {
        const auto to = point(a, endA, i), u = to - x;
        P y = fork;
        for (size_t j = 0; j <= b.middle.size(); ++j) {
            const auto next = point(b, endB, j), v = next - y;
            const double det = cross(u, v);
            if (std::abs(det) > 1.e-7) {
                const double s = cross(y - x, v) / det, t = cross(y - x, u) / det;
                if (s >= 0. && s <= 1. && t >= 0. && t <= 1.) {
                    const P q = lerp(x, to, s);
                    if (dist(q, fork) > 1. && std::abs(q.z - std::lerp(y.z, next.z, t)) < step)
                        return true;
                }
            }
            y = next;
        }
        x = to;
    }
    return false;
}

struct RoadGraph {
    Bundle& b;
    Planner& p;
    std::vector<Side> sides;
    std::vector<P> axis;
    std::set<std::pair<u32, u32>> used;

    void publish(u32 a, u32 z, Track role, Pair pair, u32 hub = nil) {
        ensure(pair.ok() && a != z && used.emplace(std::min(a, z), std::max(a, z)).second,
               "invalid or duplicate street movement");
        for (auto* arc : {&pair.fwd.arc, &pair.rev.arc}) {
            arc->from = a;
            arc->to = z;
            arc->type = role;
            arc->hub = hub;
        }
        std::swap(pair.rev.arc.from, pair.rev.arc.to);
        b.tasks.push_back({a, z, role, hub});
        b.completed.emplace_back();
        b.completed.back().push_back(std::move(pair.fwd));
        b.completed.back().push_back(std::move(pair.rev));
    }

    // A pair of opposing lane splines may have different far endpoints.
    // Where both describe the same pavement, keep one verified chain and
    // join the longer approach to it before its first blocked span.
    void sharedSidewalks() {
        for (u32 i = 0; i < b.strips.size(); ++i) {
            const auto& r = b.strips[i];
            const auto first = r.at(0.);
            if (first.width > 1. || r.total() < 6500.)
                continue;
            for (auto arm : b.hubs[r.ends[0]].arms) {
                const u32 j = arm.road;
                if (!arm.end || j <= i)
                    continue;
                const auto& s = b.strips[j];
                if (s.total() <= r.total() || s.at(s.total()).width > 1.)
                    continue;
                // Check the same level and orientation over the full overlap.
                bool matching = true;
                for (double t = 0.; t < r.total() && matching; t += 450.) {
                    auto a = r.at(t).p;
                    matching = false;
                    for (double k = 0.; k < s.total() && k < r.total() + 1600.; k += 125.) {
                        const auto pos = s.total() - k;
                        auto z = s.at(pos).p;
                        if (dist(a, z) <= 640. && std::abs(a.z - z.z) <= 65. &&
                            dot(r.heading(t), s.heading(pos)) < -.87) {
                            matching = true;
                            break;
                        }
                    }
                }
                if (!matching)
                    continue;
                for (u32 side = 0; side < 2; ++side) {
                    const u32 owner = 2 * i + side;
                    auto& src = sides[owner].chain;
                    auto& dst = sides[2 * j + 1 - side].chain;
                    if (src.size() < 4 || dst.size() < 4 ||
                        std::any_of(src.begin() + 1, src.end(),
                                    [](const ChainPoint& q) { return !q.incoming.ok(); }))
                        continue;
                    auto& survey = sides[2 * j + 1 - side].stations;
                    bool done = false;
                    for (size_t m = src.size() - 1; m > src.size() / 2 && !done; --m) {
                        auto meet = src[m].point;
                        meet.tangent = meet.tangent * -1.;
                        for (size_t k = 1; k < dst.size(); ++k) {
                            if (k > 1 && !dst[k - 1].incoming.ok())
                                break;
                            auto gap = dist(dst[k].point.floor.p, meet.floor.p);
                            if (gap > 650. || std::abs(dst[k].point.floor.p.z - meet.floor.p.z) > 120. ||
                                dot(dst[k].point.tangent, meet.tangent) < .90 ||
                                dst[k].point.station + m >= survey.size())
                                continue;
                            auto hit = fitSide(p, dst[k - 1].point, meet, true, true);
                            if (!hit.ok() || hit.fwd.arc.along > 0.)
                                continue;
                            const auto start = dst[k].point.station;
                            auto last = dst.back().point.station;
                            if (last < start + m)
                                continue;
                            dst.resize(k);
                            for (size_t n = 0; n <= m; ++n) {
                                auto q = src[m - n].point;
                                q.tangent = q.tangent * (-1.);
                                const double s0 = sides[owner].stations[src[m].point.station],
                                             s1 = sides[owner].stations[src[0].point.station];
                                const double fraction = (s0 - sides[owner].stations[q.station]) / (s0 - s1);
                                q.station = std::clamp(u32(std::round(start + fraction * (last - start))),
                                                       dst.back().point.station + 1, last - u32(m - n));
                                dst.push_back({q, n ? Pair{} : std::move(hit), nil, owner, u32(m - n)});
                            }
                            done = true;
                            break;
                        }
                    }
                }
            }
        }
    }
    // Refit the incoming curve before merging nearby same-floor ports.
    void fuse() {
        for (const auto& hub : b.hubs) {
            for (const auto& a : hub.arms)
                for (const auto& z : hub.arms) {
                    if (a.road >= z.road || angle(a.tangent, z.tangent) > 20. * rad)
                        continue;
                    for (u32 i = 0; i < 2; ++i)
                        for (u32 j = 0; j < 2; ++j) {
                            auto& primary = sides[2 * a.road + i].chain;
                            auto& other = sides[2 * z.road + j].chain;
                            if (primary.size() < 2 || other.size() < 2)
                                continue;
                            auto& end = primary[a.end ? primary.size() - 1 : 0];
                            auto& meet = other[z.end ? other.size() - 1 : 0];
                            if (meet.owner != nil || dist(end.point.floor.p, meet.point.floor.p) > 165. ||
                                std::abs(end.point.floor.p.z - meet.point.floor.p.z) > 45. ||
                                !b.w.visible(end.point.floor, meet.point.floor))
                                continue;
                            auto moved = meet.point;
                            moved.floor = end.point.floor;
                            moved.gap = end.point.gap;
                            moved.tangent = end.point.tangent * (a.end == z.end ? 1. : -1.);
                            auto& next = other[z.end ? other.size() - 2 : 1];
                            Pair test = z.end ? fitSide(p, next.point, moved, true, false)
                                              : fitSide(p, moved, next.point, true, false);
                            if (!test.ok())
                                continue;
                            meet.point = moved;
                            meet.owner = 2 * a.road + i;
                            meet.slot = a.end ? u32(primary.size() - 1) : 0u;
                            (z.end ? meet : next).incoming = std::move(test);
                        }
                }
        }
    }

    // Drop only the redundant tail *beyond* a verified earlier divergence.
    // No unconnected side can be shortened to disguise a break.
    void trimTails() {
        std::vector<u32> turns(b.freeBegin), degree(b.freeBegin);
        for (auto& task : b.tasks) {
            auto& counts = task.type == Track::sidewalk ? degree : turns;
            ++counts[task.a];
            ++counts[task.b];
        }
        std::vector<bool> drop(b.freeBegin);
        for (auto& path : sides) {
            auto& row = path.chain;
            for (int end = 0; end < 2; ++end) {
                size_t cut = 0;
                for (size_t j = 0; j + 2 < row.size() && j <= 3; ++j) {
                    u32 id = row[end ? row.size() - 1 - j : j].id;
                    if (turns[id]) {
                        cut = j;
                        break;
                    }
                    if (degree[id] != (j ? 2u : 1u))
                        break;
                }
                for (size_t k = 0; k < cut; ++k) {
                    drop[(end ? row.back() : row.front()).id] = true;
                    if (end)
                        row.pop_back();
                    else
                        row.erase(row.begin());
                }
            }
        }
        auto old = std::move(b.nodes);
        auto dir = std::move(axis);
        b.cells.cells.clear();
        std::vector<u32> ids(old.size(), nil);
        b.nodes.clear();
        axis.clear();
        for (u32 i = 0; i < old.size(); ++i)
            if (!drop[i]) {
                auto& n = old[i];
                ids[i] = b.add(n.floor(), n.strip, n.side, n.socket, n.gap);
                axis.push_back(dir[i]);
            }
        used.clear();
        for (auto& path : sides)
            for (auto& item : path.chain)
                item.id = ids[item.id];
        size_t dest = 0;
        for (size_t i = 0; i < b.tasks.size(); ++i) {
            auto t = b.tasks[i];
            if (drop[t.a] || drop[t.b])
                continue;
            t.a = ids[t.a];
            t.b = ids[t.b];
            used.emplace(std::minmax(t.a, t.b));
            b.tasks[dest] = t;
            for (auto& e : b.completed[i]) {
                e.arc.from = ids[e.arc.from];
                e.arc.to = ids[e.arc.to];
            }
            if (i != dest)
                b.completed[dest] = std::move(b.completed[i]);
            ++dest;
        }
        b.tasks.resize(dest);
        b.completed.resize(dest);
    }

    void saveSide(u32 road, u32 side) {
        auto& line = sides[2 * road + side];
        b.attempts += u32(line.stations.size());
        b.missing += u32(line.empty.size());
        for (u32 k : line.empty)
            b.holes.push_back(std::to_string(road) + "," + std::to_string(side) + "," +
                              std::to_string(line.stations[k]) + ",missing");
        u32 prev = nil, last = 0;
        for (auto& item : line.chain) {
            const auto& q = item.point;
            if (item.owner == nil) {
                item.id = b.add(q.floor, road, side, 0, q.gap);
                axis.push_back(q.tangent);
            } else {
                const auto& row = sides[item.owner].chain;
                item.id = row.at(item.slot).id;
            }
            if (prev != nil) {
                if (item.owner != nil && used.contains(std::minmax(prev, item.id))) {
                    b.spanned += q.station - last - 1;
                } else if (item.incoming.ok()) {
                    b.spanned += q.station - last - 1;
                    publish(prev, item.id, Track::sidewalk, std::move(item.incoming));
                } else {
                    ++b.breaks;
                    b.holes.push_back(std::to_string(road) + "," + std::to_string(side) + "," +
                                      std::to_string(line.stations[q.station]) + ",break");
                }
            }
            prev = item.id;
            last = q.station;
        }
    }

    // Crosswalks are explicitly separate from the through-going tangent.
    // Use one perpendicular crossing at each end and space the rest apart.
    void crossings(u32 road) {
        auto& left = sides[road * 2];
        auto& right = sides[road * 2 + 1];
        std::vector<std::tuple<u32, u32, double>> candidates;
        for (auto& a : left.chain) {
            for (auto& z : right.chain) {
                if (a.point.station != z.point.station)
                    continue;
                auto delta = z.point.floor.p - a.point.floor.p;
                if (std::abs(dot(unit(delta), unit(a.point.tangent + z.point.tangent))) < .25)
                    candidates.emplace_back(a.id, z.id, left.stations[a.point.station]);
                break;
            }
        }
        double last = -inf;
        for (size_t i = 0; i < candidates.size(); ++i) {
            const auto [a, z, s] = candidates[i];
            double remaining = std::get<2>(candidates.back()) - s;
            if (s - last < 1800. || (last >= 0. && remaining > 0. && (s - last < 3500. || remaining < 1800.)))
                continue;
            if (a == z || used.contains(std::minmax(a, z)))
                continue;
            auto f = b.nodes[a].floor(), g = b.nodes[z].floor();
            auto trial = checkPair(p, f, g, Track::crossing, {f.p, g.p}, {}, {});
            if (!trial.ok())
                continue;
            publish(a, z, Track::crossing, std::move(trial));
            last = s;
        }
    }

    Port port(const Arm& arm, bool left) const {
        const auto& row = sides[2 * arm.road + (u32(left) ^ arm.end)].chain;
        Port result{{}, arm.tangent};
        for (size_t k = 0; k < std::min<size_t>(row.size(), 4); ++k) {
            auto id = row[arm.end ? row.size() - 1 - k : k].id;
            if (k) {
                auto prev = result.options.back();
                if (!used.contains(std::minmax(prev, id)) ||
                    dist(b.nodes[result.options[0]].p, b.nodes[id].p) > 2550.)
                    break;
            }
            result.options.push_back(id);
        }
        return result;
    }

    // Two independent lane splines can describe one physical street near
    // a fork. Retain the outer ports of an overlapping, same-level mouth.
    std::vector<Mouth> mouths(const Junction& hub) const {
        std::vector<Mouth> arms;
        for (auto& arm : hub.arms) {
            auto& r = b.strips[arm.road];
            auto q = r.at(arm.end ? r.total() : 0.);
            Mouth m{arm.tangent, q.p, port(arm, true), port(arm, false)};
            bool merged = false;
            for (auto& a : arms) {
                if (angle(a.outward, m.outward) > 22. * rad || dist(a.centre, m.centre) > 2350. ||
                    std::abs(a.centre.z - m.centre.z) > 100.)
                    continue;
                auto combine = [&](Port& dest, Port& src, double sign) {
                    if (src.options.empty())
                        return;
                    if (dest.options.empty() ||
                        sign * cross(a.outward, b.nodes[src.options[0]].p - b.nodes[dest.options[0]].p) > 0.)
                        dest = src;
                };
                combine(a.left, m.left, 1.);
                combine(a.right, m.right, -1.);
                a.outward = unit(a.outward + m.outward);
                merged = true;
                break;
            }
            if (!merged)
                arms.push_back(std::move(m));
        }
        std::stable_sort(arms.begin(), arms.end(), [](const Mouth& a, const Mouth& b) {
            return bearing({}, a.outward) < bearing({}, b.outward);
        });
        return arms;
    }

    void junction(u32 hub, std::vector<u32>* components = nullptr) {
        auto& h = b.hubs[hub];
        auto arms = mouths(h);
        h.mouths = u32(arms.size());
        std::set<std::pair<u32, u32>> requested;
        std::set<u32> served;
        enum class Purpose { extra, perimeter, through };
        auto connect = [&](const Port& enter, const Port& leave, Purpose purpose = Purpose::extra) {
            if (enter.options.empty() || leave.options.empty())
                return;
            if (!requested
                     .emplace(std::min(enter.options[0], leave.options[0]),
                              std::max(enter.options[0], leave.options[0]))
                     .second)
                return;
            ++h.combinations;
            Pair best;
            double cost = inf;
            u32 from = nil, to = nil;
            size_t selected = 0;
            for (size_t step = 0; step < enter.options.size() + leave.options.size() - 1; ++step) {
                for (size_t j = 0; j < enter.options.size() && j <= step; ++j) {
                    if (step - j >= leave.options.size())
                        continue;
                    u32 a = enter.options[j], z = leave.options[step - j];
                    if (a == z || used.contains(std::minmax(a, z)))
                        continue;
                    auto f = b.nodes[a].floor(), g = b.nodes[z].floor();
                    if (p.w.graph.island[f.id] != p.w.graph.island[g.id])
                        continue;
                    const auto u = axis[a] * (dot(axis[a], enter.outward) > 0 ? -1. : 1.);
                    const auto v = axis[z] * (dot(axis[z], leave.outward) > 0 ? 1. : -1.);
                    const double d = dist(f.p, g.p);
                    if (d < 220. || angle(u, v) > 2.62 || d > 9400.)
                        continue;
                    auto evaluate = [&](std::vector<P> line, double shift) {
                        auto trial = checkPair(p, f, g, Track::junction, std::move(line), u, v, true);
                        if (!trial.ok())
                            return;
                        const auto& arc = trial.fwd.arc;
                        // Avoid serpentine alternatives around the same obstacle:
                        // a smooth, monotone bend has no excess heading change.
                        double extra = -angle(u, v);
                        P pos = f.p, heading = u;
                        for (auto q : trial.fwd.middle) {
                            extra += angle(heading, q - pos);
                            heading = q - pos;
                            pos = q;
                        }
                        extra += angle(heading, g.p - pos) + angle(g.p - pos, v);
                        const double score =
                            step * 2.4 + 4. * std::max(0., extra) + .4 * std::abs(shift) / 100. +
                            .8 * (arc.length - d) / 100. + arc.along / 50. + .12 * arc.road / 100. +
                            3.5 * std::max(0., 1. - trial.radius() / 1000.) +
                            3. * std::max(0., 1. - trial.margin() / 170.) +
                            10. * std::max(0., 1. - trial.margin() / 60.) + arc.skew / 85. + arc.lane / 500.;
                        if (score < cost) {
                            cost = score;
                            from = a;
                            to = z;
                            selected = step;
                            best = std::move(trial);
                        }
                    };
                    auto test = [&](double l, double r, double shift) {
                        evaluate(quintic(f.p, g.p, u, v, l, r, shift), shift);
                    };
                    for (auto [l, r] :
                         {std::pair{.22, .22}, {.30, .30}, {.16, .16}, {.16, .29}, {.29, .16}, {.37, .37}})
                        test(l, r, 0.);
                    if (!best.ok() || (best.margin() < 56.7 && cost > 2.4 * step + 3.))
                        for (double shift :
                             {-85., 85.,   -160., 160.,  -240., 240.,  -340., 340.,   -440., 440.,   -540.,
                              540., -650., 650.,  -770., 770.,  -900., 900.,  -1000., 1000., -1140., 1140.}) {
                            test(.24, .24, shift);
                            test(.15, .24, shift);
                            test(.24, .15, shift);
                            test(.32, .32, shift);
                            test(.26, .26, shift);
                        }
                    // Near a divided approach, control the two handles
                    // independently to turn before entering the lane band.
                    if (!best.ok() && !step && arms.size() >= 3)
                        for (double shift : {-390., 390., -435., 435., -525., 525., -615., 615.}) {
                            test(.20, .30, shift);
                            test(.30, .20, shift);
                            test(.24, .30, shift);
                            test(.30, .24, shift);
                        }
                    // A long L-shaped pavement may need straight approaches
                    // before and after the bend instead of a single spline.
                    if (!best.ok() && arms.size() == 2 && std::abs(cross(u, v)) > .65) {
                        auto corner = f.p + u * (cross(g.p - f.p, v) / cross(u, v));
                        for (double cut : {720., 850., 1000., 1200.}) {
                            P first = corner - u * cut, last = corner + v * cut;
                            if (dot(first - f.p, u) < 60. || dot(g.p - last, v) < 60.)
                                continue;
                            for (auto [left, right] :
                                 {std::pair{.2, .24}, {.24, .20}, {.24, .24}, {.30, .30}}) {
                                auto line = quintic(f.p, first, u, u, .2, .2);
                                auto bend = quintic(first, last, u, v, left, right);
                                auto tail = quintic(last, g.p, v, v, .2, .2);
                                line.insert(line.end(), bend.begin() + 1, bend.end());
                                line.insert(line.end(), tail.begin() + 1, tail.end());
                                evaluate(std::move(line), 0.);
                            }
                        }
                    }
                }
                if (cost <= 2.4 * (step + 1) + 1.6)
                    break;
            }
            // A perimeter bend should not enter a lane if a continuous
            // sidewalk exists. The opposite pair may need a real crossing.
            const bool perimeter = purpose == Purpose::perimeter;
            const bool repair =
                purpose != Purpose::extra &&
                (!best.ok() || (perimeter && (best.fwd.arc.lane > 0. || best.rev.arc.lane > 0.)));
            if (repair) {
                for (bool allowLane : {false, true}) {
                    if (allowLane && best.ok())
                        break;
                    if (!allowLane && !perimeter)
                        continue;
                    double rank = inf;
                    size_t budget = enter.options.size() + leave.options.size() - 1;
                    for (size_t level = 0; level < budget; ++level) {
                        for (size_t j = 0; j < enter.options.size() && j <= level; ++j) {
                            if (level - j >= leave.options.size())
                                continue;
                            const u32 a = enter.options[j], z = leave.options[level - j];
                            if (a == z || used.contains(std::minmax(a, z)))
                                continue;
                            const auto f = b.nodes[a].floor(), g = b.nodes[z].floor();
                            const auto u = axis[a] * (dot(axis[a], enter.outward) > 0. ? -1. : 1.);
                            const auto v = axis[z] * (dot(axis[z], leave.outward) > 0. ? 1. : -1.);
                            const double d = dist(f.p, g.p);
                            if (d < 220. || d > 9400. || angle(u, v) > 2.62 ||
                                p.w.graph.island[f.id] != p.w.graph.island[g.id])
                                continue;
                            auto accept = [&](std::vector<P> line) {
                                if (line.empty())
                                    return;
                                auto trial = checkPair(p, f, g, Track::junction, std::move(line), u, v, true);
                                if (!trial.ok())
                                    return;
                                auto& arc = trial.fwd.arc;
                                if (!allowLane && (arc.lane > 0. || trial.rev.arc.lane > 0.))
                                    return;
                                double score = .85 * level + .006 * (arc.length - d) + arc.skew / 100. +
                                               arc.lane / 340. +
                                               8. * sqr(std::max(0., 1. - trial.margin() / 85.)) +
                                               3.5 * std::max(0., 1. - trial.radius() / 940.);
                                if (score >= rank)
                                    return;
                                rank = score;
                                best = std::move(trial);
                                from = a;
                                to = z;
                                selected = level;
                            };
                            accept(fitSections(p, f, g, u, v, allowLane, false));
                            if (rank == inf || best.margin() < streetRoom || best.radius() < 650.)
                                accept(fitSections(p, f, g, u, v, allowLane, true));
                            if (rank == inf && (allowLane || best.ok())) {
                                roundPort(f.p, g.p, u, v, false, accept);
                                roundPort(f.p, g.p, u, v, true, accept);
                            }
                        }
                        // Inspect the next row of attachment points too. A move
                        // upstream often opens up a wider and much gentler bend.
                        if (rank < inf &&
                            (level > selected || (best.margin() >= 80. && best.radius() >= 940.)))
                            break;
                    }
                }
            }
            if (best.ok()) {
                publish(from, to, selected ? Track::early : Track::junction, std::move(best), hub);
                served.insert(enter.options[0]);
                served.insert(leave.options[0]);
            }
        };
        // A ring of matched sidewalks can still be a separate component.
        // Spend at most one new connection per component merge, with the
        // same tangency, grade, clearance and paired sweep as a normal turn.
        if (components) {
            for (auto& a : h.arms)
                for (auto& z : h.arms) {
                    if (a.road >= z.road || angle(a.tangent, z.tangent) < 45. * rad)
                        continue;
                    for (int k : {0, 1, 2, 3}) {
                        auto x = port(a, k & 1), y = port(z, k & 2);
                        if (x.options.empty() || y.options.empty())
                            continue;
                        auto first = (*components)[x.options[0]], second = (*components)[y.options[0]];
                        if (first == second)
                            continue;
                        size_t old = b.tasks.size();
                        connect(x, y);
                        if (old != b.tasks.size())
                            std::replace(components->begin(), components->end(), second, first);
                    }
                }
            return;
        }
        // Perimeter turns between angular neighbours, plus matched straight
        // continuations. Never connect every possible left/right permutation.
        const size_t n = arms.size();
        if (n < 2)
            return;
        for (size_t i = 0; i < n; ++i)
            connect(arms[i].left, arms[(i + 1) % n].right, Purpose::perimeter);
        for (size_t i = 0; i < n; ++i)
            for (size_t j = i + 1; j < n; ++j) {
                // Four physical approaches always have two opposite pairs,
                // even if a skewed intersection bends by more than 40 degrees.
                if (!(n == 4 && j == i + 2) && angle(arms[i].outward, arms[j].outward) < 140. * rad)
                    continue;
                connect(arms[i].left, arms[j].right, Purpose::through);
                connect(arms[i].right, arms[j].left, Purpose::through);
            }

        // On a divided T with a raised walk, a crosswalk between the two
        // near ports may be impossible. Let both outside walks reach the
        // stem without a U-turn. Each must pass the normal two-way proof.
        if (n == 3 && std::any_of(h.arms.begin(), h.arms.end(), [&](const Arm& arm) {
                for (u32 k = 0; k < 2; ++k) {
                    const auto& side = sides[2 * arm.road + k];
                    if (side.chain.empty())
                        continue;
                    const auto& q = (arm.end ? side.chain.back() : side.chain.front()).point;
                    if (std::abs(q.floor.p.z - b.strips[arm.road].at(side.stations[q.station]).p.z) > 165.)
                        return true;
                }
                return false;
            })) {
            for (size_t i = 0; i < n; ++i) {
                auto& a = arms[i];
                auto& z = arms[(i + 1) % n];
                auto& stem = arms[(i + 2) % n];
                if (angle(a.outward, z.outward) > 155. * rad) {
                    connect(a.left, stem.left);
                    connect(z.right, stem.right);
                    break;
                }
            }
        }

        // If an inner corner is obstructed, allow just one other validated
        // departure for that port. Never fan every port out to all exits.
        for (auto& source : h.arms)
            for (bool left : {true, false}) {
                auto entry = port(source, left);
                if (entry.options.empty() || served.contains(entry.options.front()))
                    continue;
                const auto id = entry.options.front();
                bool hidden = false;
                for (auto& other : h.arms)
                    if (&source != &other && angle(source.tangent, other.tangent) < 22. * rad)
                        for (bool l : {true, false}) {
                            auto near = port(other, l);
                            if (!near.options.empty() &&
                                dist(b.nodes[id].p, b.nodes[near.options[0]].p) < 230.)
                                hidden = true;
                        }
                if (hidden)
                    continue;
                std::vector<std::pair<double, Port>> attempts;
                for (auto& target : h.arms) {
                    if (angle(source.tangent, target.tangent) < 45. * rad)
                        continue;
                    for (bool l : {true, false}) {
                        auto out = port(target, l);
                        if (out.options.empty())
                            continue;
                        auto dst = out.options[0];
                        double score = dist(b.nodes[id].p, b.nodes[dst].p) +
                                       750. * angle(source.tangent * (-1.), target.tangent) +
                                       (served.contains(dst) ? 1200. : 0.);
                        attempts.emplace_back(score, std::move(out));
                    }
                }
                std::stable_sort(attempts.begin(), attempts.end(),
                                 [](const auto& a, const auto& b) { return a.first < b.first; });
                for (auto& option : attempts) {
                    connect(entry, option.second);
                    if (served.contains(id))
                        break;
                }
            }
    }

    // Adjacent turns that start out nearly coincident share a physical
    // branch. Keep one curve up to its fork and refit the other departure.
    // All three new pieces must pass in both directions before changing IDs.
    void shareTurns() {
        const auto before = b.tasks.size();
        std::vector<bool> shared(before);
        std::vector<std::vector<u32>> incident(b.nodes.size());
        for (u32 i = 0; i < before; i++) {
            auto& t = b.tasks[i];
            if (t.hub != nil) {
                incident[t.a].push_back(i);
                incident[t.b].push_back(i);
            }
        }
        auto oriented = [&](u32 i, u32 start) {
            const auto& r = b.completed[i][b.tasks[i].a == start ? 0 : 1];
            std::vector<P> line{b.nodes[start].p};
            line.insert(line.end(), r.middle.begin(), r.middle.end());
            line.push_back(b.nodes[r.arc.to].p);
            return line;
        };
        auto distances = [](const std::vector<P>& line) {
            std::vector<double> s{0.};
            for (size_t i = 1; i < line.size(); i++)
                s.push_back(s.back() + dist(line[i - 1], line[i]));
            return s;
        };
        for (u32 start = 0; start < incident.size(); ++start) {
            for (auto a : incident[start])
                for (auto z : incident[start]) {
                    const auto hub = b.tasks[a].hub;
                    if (a == z || shared[a] || shared[z] || hub != b.tasks[z].hub)
                        continue;
                    auto one = oriented(a, start), two = oriented(z, start);
                    if (angle(one[1] - one[0], two[1] - two[0]) > .03)
                        continue;
                    auto sa = distances(one), sb = distances(two);
                    auto branch = [&](u32 id) -> const Result& {
                        return b.completed[id][b.tasks[id].a == start ? 0 : 1];
                    };
                    // Give paths that diverge and reconverge a second chance
                    // to share their approach up to the last common section.
                    const bool recross =
                        crossAfterFork(one.front(), branch(a), one.back(), branch(z), two.back());
                    size_t end = 0;
                    for (size_t i = 1; i + 1 < one.size() && sa[i] + 600. < std::min(sa.back(), sb.back());
                         ++i) {
                        auto k = std::lower_bound(sb.begin(), sb.end(), sa[i]) - sb.begin();
                        if (dist(one[i], two[k]) > (recross ? 220. : 155.) ||
                            std::abs(one[i].z - two[k].z) > 35.)
                            break;
                        end = i;
                    }
                    if (sa[end] < 780.)
                        continue;
                    auto origin = b.nodes[start].floor();
                    u32 destA = b.tasks[a].a == start ? b.tasks[a].b : b.tasks[a].a;
                    u32 destB = b.tasks[z].a == start ? b.tasks[z].b : b.tasks[z].a;
                    auto direction = [](P t, P axis) { return axis * (dot(t, axis) > 0 ? 1. : -1.); };
                    auto u = direction(one[1] - one[0], axis[start]);
                    auto va = direction(one.back() - one[one.size() - 2], axis[destA]);
                    auto vb = direction(two.back() - two[two.size() - 2], axis[destB]);
                    for (size_t i = end; sa[i] > 580. && !shared[a]; --i) {
                        Floor mid;
                        if (b.w.locate(one[i], 0, mid))
                            continue;
                        P tangent = unit(one[i + 1] - one[i - 1]);
                        auto common = checkPair(p, origin, mid, Track::junction,
                                                std::vector<P>(one.begin(), one.begin() + i + 1), u, tangent);
                        if (!common.ok())
                            continue;
                        auto first = checkPair(p, mid, b.nodes[destA].floor(), b.tasks[a].type,
                                               std::vector<P>(one.begin() + i, one.end()), tangent, va);
                        if (!first.ok())
                            continue;
                        // First preserve the original alignment. Only a
                        // recrossing needs alternative handles and offsets.
                        constexpr std::pair<double, double> shapes[] = {
                            {.22, 0.},    {.15, 0.},   {.15, -40.},  {.15, 40.},  {.15, -80.}, {.15, 80.},
                            {.15, -100.}, {.15, 100.}, {.15, -140.}, {.15, 140.}, {.30, 0.}};
                        for (size_t shape = 0; shape < (recross ? std::size(shapes) : 1u) && !shared[a];
                             ++shape)
                            for (double lead : {1000., 1500., 2100., 3000., 5000., 9000.}) {
                                auto k = static_cast<size_t>(
                                    std::lower_bound(sb.begin(), sb.end(), sa[i] + lead) - sb.begin());
                                k = std::min(k, two.size() - 1);
                                auto heading = k + 1 == two.size() ? vb : unit(two[k + 1] - two[k - 1]);
                                const auto [handle, shift] = shapes[shape];
                                auto line = quintic(mid.p, two[k], tangent, heading, handle, handle, shift);
                                line.insert(line.end(), two.begin() + k + 1, two.end());
                                auto other = checkPair(p, mid, b.nodes[destB].floor(), b.tasks[z].type,
                                                       std::move(line), tangent, vb);
                                if (!other.ok() ||
                                    other.fwd.arc.length + common.fwd.arc.length > sb.back() + 150.)
                                    continue;
                                // Sharing a prefix must never move a sidewalk-only
                                // turn onto the roadway to follow its neighbour.
                                const auto& old = b.completed[z];
                                if ((old[0].arc.lane == 0. && old[1].arc.lane == 0.) &&
                                    (common.fwd.arc.lane > 0. || common.rev.arc.lane > 0. ||
                                     other.fwd.arc.lane > 0. || other.rev.arc.lane > 0.))
                                    continue;
                                if (crossAfterFork(mid.p, first.fwd, b.nodes[destA].p, other.fwd,
                                                   b.nodes[destB].p))
                                    continue;
                                auto fork = b.add(mid, nil, nil, 1, p.field.room(mid.id, mid.p));
                                axis.push_back(tangent);
                                auto replace = [&](u32 index, u32 destination, Pair& pair) {
                                    auto& t = b.tasks[index];
                                    used.erase(std::minmax(t.a, t.b));
                                    t.a = fork;
                                    t.b = destination;
                                    used.emplace(std::minmax(t.a, t.b));
                                    pair.fwd.arc.from = fork;
                                    pair.fwd.arc.to = destination;
                                    pair.rev.arc.from = destination;
                                    pair.rev.arc.to = fork;
                                    pair.fwd.arc.hub = pair.rev.arc.hub = hub;
                                    b.completed[index][0] = std::move(pair.fwd);
                                    b.completed[index][1] = std::move(pair.rev);
                                    shared[index] = true;
                                };
                                replace(a, destA, first);
                                replace(z, destB, other);
                                publish(start, fork, Track::junction, std::move(common), hub);
                                ++b.forks;
                                break;
                            }
                    }
                }
        }
    }

    // A rolling arrival can coast beyond an interior stop into a polygon
    // that is not part of the incoming route. Move the cut between the two
    // arcs to a nearby sample, retaining the complete through curve.
    // Never move a junction, an endpoint, or a requested runtime goal.
    void stabilizeStops() {
        std::vector<std::vector<u32>> incident(b.nodes.size());
        for (u32 i = 0; i < b.tasks.size(); ++i) {
            incident[b.tasks[i].a].push_back(i);
            incident[b.tasks[i].b].push_back(i);
        }
        for (u32 i = 0; i < b.nodes.size(); ++i) {
            auto& node = b.nodes[i];
            if (incident[i].size() != 2 || node.socket != 0 || stopRoom(b.w, node.floor()) >= 24.)
                continue;
            u32 left = incident[i][0], right = incident[i][1];
            auto& a = b.tasks[left];
            auto& z = b.tasks[right];
            if (a.type != Track::sidewalk || z.type != Track::sidewalk || a.b != i || z.a != i)
                continue;
            auto& enter = b.completed[left][0];
            auto& leave = b.completed[right][0];
            if (enter.arc.lane > 0. || leave.arc.lane > 0. || enter.middle.size() < 3 ||
                leave.middle.size() < 3)
                continue;
            const P along = unit(leave.middle.front() - enter.middle.back());
            auto coasts = [&](double stepCm) {
                Floor q;
                return b.w.locate(node.p + along * stepCm, 0, q) == SC_OK && q.id != node.face;
            };
            if (!coasts(-24.) && !coasts(24.))
                continue;
            auto start = b.nodes[a.a].floor(), end = b.nodes[z.b].floor();
            std::vector<P> line{start.p};
            line.insert(line.end(), enter.middle.begin(), enter.middle.end());
            const size_t cut = line.size();
            line.push_back(node.p);
            line.insert(line.end(), leave.middle.begin(), leave.middle.end());
            line.push_back(end.p);
            auto heading = [&](u32 id, P forward) {
                return axis[id] * (dot(axis[id], forward) < 0. ? -1. : 1.);
            };
            auto u = heading(a.a, line[1] - line.front()),
                 v = heading(z.b, line.back() - line[line.size() - 2]);
            for (size_t k : {cut - 1, cut + 1, cut - 2, cut + 2, cut - 3, cut + 3}) {
                if (k < 2 || k + 2 >= line.size() ||
                    dist(node.p, line[k]) > std::min({160., enter.arc.length * .2, leave.arc.length * .2}))
                    continue;
                Floor moved;
                if (b.w.locate(line[k], 0, moved) || dist(moved.p, line[k]) > .05 ||
                    stopRoom(b.w, moved) < 28. || !b.w.visible(node.floor(), moved))
                    continue;
                auto tangent = unit(line[k + 1] - line[k - 1]);
                auto head = checkPair(p, start, moved, Track::sidewalk,
                                      std::vector<P>(line.begin(), line.begin() + k + 1), u, tangent, true);
                if (!head.ok() || head.fwd.arc.lane > 0.)
                    continue;
                auto tail = checkPair(p, moved, end, Track::sidewalk,
                                      std::vector<P>(line.begin() + k, line.end()), tangent, v, true);
                if (!tail.ok() || tail.fwd.arc.lane > 0.)
                    continue;
                auto commit = [&](u32 index, Pair pair) {
                    const auto& task = b.tasks[index];
                    pair.fwd.arc.from = pair.rev.arc.to = task.a;
                    pair.fwd.arc.to = pair.rev.arc.from = task.b;
                    b.completed[index][0] = std::move(pair.fwd);
                    b.completed[index][1] = std::move(pair.rev);
                };
                commit(left, std::move(head));
                commit(right, std::move(tail));
                node.p = moved.p;
                node.face = moved.id;
                node.gap = p.field.room(moved.id, moved.p);
                axis[i] = tangent;
                ++b.relocated;
                break;
            }
        }
        b.cells.cells.clear();
        for (u32 i = 0; i < b.nodes.size(); ++i)
            b.cells.put(i, b.nodes[i].p, b.nodes[i].p, 0.);
        for (auto& s : sides)
            for (auto& q : s.chain) {
                auto& n = b.nodes[q.id];
                q.point.floor = n.floor();
                q.point.gap = n.gap;
                q.point.tangent = axis[q.id] * (dot(axis[q.id], q.point.tangent) < 0. ? -1. : 1.);
            }
    }

    // Optional, revision-bound observations from the offline motion audit.
    // Only nearby sidewalk spans on the same level are eligible. Refit in
    // the local normal direction with unchanged endpoints and tangent jets.
    // This is a new candidate, not a waiver for a failing sweep or a stop.
    void review(const Path& report) {
        if (report.empty())
            return;
        std::ifstream input(report);
        std::string revision;
        ensure((input >> revision) && revision == b.w.revision, "invalid street review revision");
        std::vector<P> misses;
        P pos;
        while (input >> std::ws && !input.eof()) {
            ensure((input >> pos.x >> pos.y >> pos.z) && valid(pos) && misses.size() < 4096,
                   "invalid street review sample");
            misses.push_back(pos);
        }
        for (u32 i = 0; i < b.tasks.size(); ++i) {
            auto& t = b.tasks[i];
            if (t.type != Track::sidewalk)
                continue;
            auto& edge = b.completed[i][0];
            auto a = b.nodes[t.a].floor(), z = b.nodes[t.b].floor();
            std::vector<P> path{a.p};
            path.insert(path.end(), edge.middle.begin(), edge.middle.end());
            path.push_back(z.p);
            auto gap = [&](const std::vector<P>& line) {
                double nearest = inf;
                for (P miss : misses) {
                    if (dist(miss, a.p) > edge.arc.length + 60.)
                        continue;
                    for (size_t j = 1; j < line.size(); ++j) {
                        P delta = line[j] - line[j - 1];
                        auto q = lerp(line[j - 1], line[j],
                                      sat(dot(delta, miss - line[j - 1]) / std::max(.01, dot(delta, delta))));
                        if (std::abs(q.z - miss.z) < 55.)
                            nearest = std::min(nearest, dist(q, miss));
                    }
                }
                return nearest;
            };
            const double initial = gap(path);
            if (initial > 16.)
                continue;
            auto u = axis[t.a], v = axis[t.b];
            if (dot(u, path[1] - a.p) < 0)
                u = u * (-1.);
            if (dot(v, z.p - path[path.size() - 2]) < 0)
                v = v * (-1.);
            auto normalDir = normal(unit(z.p - a.p));
            double best = inf;
            Pair winner;
            for (double amount : {12., -12., 24., -24., 42., -42., 65., -65., 90., -90.}) {
                auto line = path;
                for (size_t j = 1; j + 1 < line.size(); ++j) {
                    double x = double(j) / (line.size() - 1);
                    line[j] = line[j] + normalDir * (amount * std::pow(4 * x * (1. - x), 3));
                }
                const double extra = gap(line) - initial;
                if (extra < .3)
                    continue;
                auto trial = checkPair(p, a, z, Track::sidewalk, std::move(line), u, v);
                if (!trial.ok())
                    continue;
                double score =
                    std::abs(amount) + 1.5 * std::max(0., 120. - trial.margin()) - std::min(extra, 5.);
                if (score < best) {
                    best = score;
                    winner = std::move(trial);
                }
            }
            if (!winner.ok())
                continue;
            winner.fwd.arc.from = t.a;
            winner.fwd.arc.to = t.b;
            winner.rev.arc.from = t.b;
            winner.rev.arc.to = t.a;
            edge = std::move(winner.fwd);
            b.completed[i][1] = std::move(winner.rev);
            ++b.refitted;
        }
    }

    void build(u32 jobs) {
        sides.resize(b.strips.size() * 2);
        std::atomic<u32> next{};
        std::vector<std::future<void>> workers;
        for (u32 i = 0; i < jobs; ++i)
            workers.push_back(std::async(std::launch::async, [&] {
                Planner local(p, Planner::Worker{});
                for (;;) {
                    auto ix = next.fetch_add(1);
                    if (ix >= sides.size())
                        break;
                    local.field.reset();
                    sides[ix] = traceSide(local, b.strips[ix / 2], b.hubs, ix % 2);
                }
            }));
        for (auto& job : workers)
            job.get();
        sharedSidewalks();
        fuse();
        for (u32 i = 0; i < b.strips.size(); ++i) {
            saveSide(i, 0);
            saveSide(i, 1);
        }
        for (u32 i = 0; i < b.hubs.size(); ++i) {
            p.field.reset();
            junction(i);
        }
        std::vector<u32> parts(b.nodes.size());
        std::iota(parts.begin(), parts.end(), 0u);
        for (auto& edge : b.tasks) {
            u32 x = parts[edge.a], y = parts[edge.b];
            if (x != y)
                std::replace(parts.begin(), parts.end(), y, x);
        }
        if (std::any_of(parts.begin(), parts.end(), [&](u32 v) { return v != parts[0]; }))
            for (u32 i = 0; i < b.hubs.size(); ++i)
                junction(i, &parts);
        b.freeBegin = u32(b.nodes.size());
        trimTails();
        shareTurns();
        stabilizeStops();
        for (u32 i = 0; i < b.strips.size(); ++i)
            crossings(i);
        b.freeBegin = u32(b.nodes.size());
        b.bases = u32(b.tasks.size());
        std::cout << "corridors: skipped stations=" << b.spanned << " breaks=" << b.breaks << std::endl;
    }
};

void testDirection(
    Planner& p, const Bundle& bank, const Ticket& ticket, bool reverse, std::vector<Result>& out) {
    u32 a = reverse ? ticket.b : ticket.a, b = reverse ? ticket.a : ticket.b;
    P u = reverse ? ticket.v * (-1.) : ticket.u, v = reverse ? ticket.u * (-1.) : ticket.v;
    const auto type = ticket.type;
    Result choice;
    auto shapes = [&](u32 i, u32 j, Track role) {
        if (i == nil || j == nil)
            return;
        const P x = bank.nodes[i].p, y = bank.nodes[j].p;
        if (p.w.graph.island[bank.nodes[i].face] != p.w.graph.island[bank.nodes[j].face])
            return;
        auto test = [&](std::vector<P> path) {
            consider(p, bank.nodes[i].floor(), bank.nodes[j].floor(), i, j, role, ticket.hub, path, choice, u,
                     v);
        };
        test({x, y});
        if (len(u) < .5 || len(v) < .5 || dist(x, y) < 230.)
            return;
        for (auto [d1, d2] : {std::pair{.20, .20}, {.28, .28}, {.115, .115}, {.14, .27}, {.27, .14}})
            test(quintic(x, y, u, v, d1, d2));
        for (double amp : {-170., 170., -320., 320.})
            test(quintic(x, y, u, v, .22, .22, amp));
    };
    shapes(a, b, type);
    if (choice.score == inf && type == Track::access && len(u) > .2) {
        // A plaza entrance may curve around a median, railing or planter.
        // Recover such alignments during the bake, never create a blind gap.
        p.start = bank.nodes[a].floor();
        p.goal = bank.nodes[b].floor();
        if (p.w.graph.island[p.start.id] == p.w.graph.island[p.goal.id]) {
            p.request = {};
            p.request.start = p.start.p;
            p.request.goal = p.goal.p;
            p.request.yaw_deg = std::atan2(u.y, u.x) / rad;
            p.results.clear();
            auto path = p.search(1);
            if (path && path->edges.size() < 110) {
                p.shape(*path);
                for (auto& alt : p.results)
                    consider(p, bank.nodes[a].floor(), bank.nodes[b].floor(), a, b, type, ticket.hub,
                             alt.line, choice, u, v);
            }
        }
    }
    if (choice.score != inf)
        out.push_back(std::move(choice));
}
template <class T> void writeArray(std::ofstream& f, const std::vector<T>& arr) {
    if (!arr.empty())
        f.write(reinterpret_cast<const char*>(arr.data()), std::streamsize(arr.size() * sizeof(T)));
}
void save(const Path& dir, const Bundle& b) {
    StreetHeader h{};
    std::memcpy(h.magic, "SCPATH01", 8);
    std::memcpy(h.inputs, b.w.meta.inputs, 32);
    h.worldHash = b.w.hash;
    h.graphHash = graphDigest(b.w);
    h.nodes = u32(b.nodes.size());
    h.strips = u32(b.strips.size());
    h.hubs = u32(b.hubs.size());
    h.step = u32(socketStride);
    h.early = u32(early);
    std::vector<StreetArc> edges;
    std::vector<P> points;
    std::vector<u32> witness, offsets(b.nodes.size() + 1);
    std::array<u32, trackCount> counts{};
    std::vector<u32> directed(h.hubs), advanced(h.hubs), degree(h.nodes);
    std::ofstream jobs(dir / "street-checks.csv");
    jobs.exceptions(std::ios::badbit | std::ios::failbit);
    jobs << "a,b,type,junction,forward,reverse,shift_a,shift_b\n";
    std::unordered_set<u64> published;
    for (size_t i = 0; i < b.completed.size(); i++) {
        const auto& t = b.tasks[i];
        bool fwd = false, rev = false;
        for (const auto& row : b.completed[i]) {
            auto edge = row.arc;
            if (!published.insert((u64(edge.from) << 32) | edge.to).second)
                continue;
            if (edge.from == t.a || edge.from == t.earlyA)
                fwd = true;
            else
                rev = true;
            edge.first = u32(points.size());
            edge.count = u32(row.middle.size());
            edge.witness = u32(witness.size());
            edge.faces = u32(row.faces.size());
            points.insert(points.end(), row.middle.begin(), row.middle.end());
            witness.insert(witness.end(), row.faces.begin(), row.faces.end());
            edges.push_back(edge);
            ++offsets[edge.from + 1];
            ++counts[u32(edge.type)];
            ++degree[edge.from];
            if (edge.hub != nil && b.nodes[t.b].socket != 1) {
                ++directed[edge.hub];
                if (edge.type == Track::early)
                    ++advanced[edge.hub];
            }
        }
        if (i < b.bases)
            jobs << t.a << ',' << t.b << ',' << u32(t.type) << ',' << t.hub << ',' << fwd << ',' << rev << ','
                 << t.earlyA << ',' << t.earlyB << '\n';
    }
    std::stable_sort(edges.begin(), edges.end(), [](auto& a, auto& v) { return a.from < v.from; });
    for (u32 i = 0; i < h.nodes; i++)
        offsets[i + 1] += offsets[i];
    u32 sideCrossings = 0, laneTurns = 0, parallel = 0, narrow = 0;
    {
        std::ofstream csv(dir / "street-exposure.csv");
        csv.exceptions(std::ios::failbit | std::ios::badbit);
        csv << "edge,from,to,type,lane_cm,along_cm,margin_cm,radius_cm\n";
        for (u32 i = 0; i < edges.size(); ++i) {
            auto& a = edges[i];
            if (a.type < Track::crossing) {
                narrow += a.room < streetRoom;
                parallel += a.along > 0.;
            }
            if (a.type == Track::sidewalk && a.lane > 0.)
                ++sideCrossings;
            else if ((a.type == Track::junction || a.type == Track::early) && a.along > 0.)
                ++laneTurns;
            else
                continue;
            csv << i << ',' << a.from << ',' << a.to << ',' << u32(a.type) << ',' << a.lane << ',' << a.along
                << ',' << a.room << ',' << a.radius << '\n';
        }
    }
    h.arcs = u32(edges.size());
    h.points = u32(points.size());
    h.faces = u32(witness.size());
    auto temp = dir / "streets.part";
    {
        std::ofstream f(temp, std::ios::binary | std::ios::trunc);
        f.exceptions(std::ios::failbit | std::ios::badbit);
        f.write(reinterpret_cast<const char*>(&h), sizeof h);
        writeArray(f, b.nodes);
        writeArray(f, edges);
        writeArray(f, points);
        writeArray(f, witness);
        writeArray(f, offsets);
        f.close();
    }
    {
        Mapping file(temp);
        h.payloadHash = checksum(file.bytes().subspan(sizeof h)) ^
                        checksum(file.bytes().first(offsetof(StreetHeader, payloadHash))) ^
                        checksum(file.bytes().subspan(offsetof(StreetHeader, nodes),
                                                      sizeof(h) - offsetof(StreetHeader, nodes)));
    }
    {
        std::fstream file(temp, std::ios::binary | std::ios::in | std::ios::out);
        file.exceptions(std::ios::failbit | std::ios::badbit);
        file.write(reinterpret_cast<const char*>(&h), sizeof h);
    }
    // A separate read checks every directed witness before publishing.
    {
        Streets check(b.w, temp);
    }
    std::filesystem::rename(temp, dir / "streets.bin");
    {
        std::ofstream f(dir / "street-junctions.csv");
        f.exceptions(std::ios::badbit | std::ios::failbit);
        f << "index,official,x,y,z,arms,possible_directed,verified_directed,early_directed,mouths\n"
          << std::setprecision(12);
        for (u32 i = 0; i < h.hubs; i++) {
            const auto& j = b.hubs[i];
            f << i << ',' << j.official << ',' << j.centre.x << ',' << j.centre.y << ',' << j.centre.z << ','
              << j.arms.size() << ',' << j.combinations * 2 << ',' << directed[i] << ',' << advanced[i] << ','
              << j.mouths << '\n';
        }
    }
    {
        std::ofstream f(dir / "street-gaps.csv");
        f << "strip,side,station_cm,reason\n";
        for (const auto& missed : b.holes)
            f << missed << '\n';
    }
    std::ofstream summary(dir / "street-summary.json");
    summary.exceptions(std::ios::badbit | std::ios::failbit);
    summary << "{\n  \"revision\":\"" << b.w.revision << "\",\n  \"nodes\":" << h.nodes
            << ",\"arcs\":" << h.arcs << ",\"interior_knots\":" << h.points
            << ",\"face_witnesses\":" << h.faces << ",\n  \"attempts\":" << b.attempts
            << ",\"forks\":" << b.forks << ",\"refitted\":" << b.refitted
            << ",\"side_crossing_arcs\":" << sideCrossings << ",\"parallel_arcs\":" << parallel
            << ",\"narrow_arcs\":" << narrow << ",\"lane_turn_arcs\":" << laneTurns
            << ",\"missing\":" << b.missing << ",\"relocated\":" << b.relocated << ",\"breaks\":" << b.breaks
            << ",\"spanned\":" << b.spanned << ",\"streets\":" << b.freeBegin
            << ",\"isolated\":" << std::count(degree.begin(), degree.end(), 0) << ",\n  \"arc_counts\":[";
    for (u32 k = 0; k < trackCount; ++k)
        summary << (k ? "," : "") << counts[k];
    summary << "]\n}\n";
    std::cout << "graph: " << h.nodes << " nodes " << h.arcs << " directed paths " << h.points
              << " curve knots, types ";
    for (auto n : counts)
        std::cout << n << " ";
    std::cout << std::endl;
}
} // namespace
void bakeStreets(const Path& dir, u32 jobs, const Path& review) {
    const auto started = Clock::now();
    ensure(!std::filesystem::exists(dir / "streets.bin"),
           "choose an independent output directory for street bake");
    Planner p(dir);
    Bundle b{p.w};
    b.load(dir);
    RoadGraph roads{b, p};
    roads.build(jobs);
    roads.review(review);
    {
        std::ofstream csv(dir / "street-sides.csv");
        csv.exceptions(std::ios::failbit | std::ios::badbit);
        csv << "strip,side,station_cm,node\n" << std::setprecision(12);
        for (u32 i = 0; i < roads.sides.size(); ++i) {
            auto& line = roads.sides[i];
            for (auto& it : line.chain)
                csv << i / 2 << ',' << i % 2 << ',' << line.stations[it.point.station] << ',' << it.id
                    << '\n';
        }
    }
    std::cout << "sidewalks: " << b.attempts - b.missing << "/" << b.attempts << " survey stations, "
              << b.hubs.size() << " junctions, " << b.tasks.size() << " proposals after " << ms(started)
              << " ms" << std::endl;
    b.plazas(p.field);
    b.visibility();
    auto process = [&] {
        std::atomic<size_t> head = b.completed.size();
        b.completed.resize(b.tasks.size());
        std::cout << "testing " << b.tasks.size() << " pairs both directions at " << ms(started) << " ms"
                  << std::endl;
        std::vector<std::future<void>> work;
        for (u32 k = 0; k < jobs; k++)
            work.push_back(std::async(std::launch::async, [&] {
                Planner worker(p, Planner::Worker{});
                for (;;) {
                    size_t start = head.fetch_add(16);
                    if (start >= b.tasks.size())
                        return;
                    if (start % 16000 == 0)
                        std::cout << "verified up to batch " << start << " at " << ms(started) << " ms"
                                  << std::endl;
                    if (start % 256 == 0 || worker.field.local.size() > 8000)
                        worker.field.reset();
                    for (size_t i = start; i < std::min(start + 16, b.tasks.size()); i++) {
                        testDirection(worker, b, b.tasks[i], false, b.completed[i]);
                        testDirection(worker, b, b.tasks[i], true, b.completed[i]);
                    }
                }
            }));
        for (auto& task : work)
            task.get();
    };
    process();
    b.gaps();
    process();
    save(dir, b);
    std::cout << "street bake " << ms(started) << " ms" << std::endl;
}
} // namespace sc
