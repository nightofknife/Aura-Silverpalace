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
struct Arm {
    u32 road, end;
    u32 base[2]{nil, nil}, advanced[2]{nil, nil};
    P tangent{};
};
struct Junction {
    bool official = false;
    P centre{};
    std::vector<Arm> arms;
    u32 combinations = 0;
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
    // Select a comfortable cross-section on the physical side of the
    // outermost driving lane, not a midpoint between two traffic splines.
    struct Point {
        Floor f;
        double gap, offset, rank;
    };
    std::optional<Point> pick(Field& field,
                              const Strip& r,
                              double station,
                              int side,
                              std::optional<Point> prev = {},
                              double search = 180.) const {
        std::optional<Point> answer;
        double best = inf;
        for (double ds : {0., -85., 85., -165., 165., -280., 280., -365., 365.}) {
            if (std::abs(ds) > search || station + ds < 0 || station + ds > r.total())
                continue;
            const double t = station + ds;
            const auto q = r.at(t);
            const auto axis = normal(r.heading(t)) * double(side);
            for (double off = 315.; off < 1030.; off += 43.) {
                if (std::abs(off - 510.) * .55 + std::abs(ds) * .8 > best + 365.)
                    continue;
                auto p = q.p + axis * (q.width + off);
                Floor f;
                bool valid = false;
                for (double dz : {0., 63., -63., 122., -122.}) {
                    if (!w.locate(p + P{0, 0, dz}, 0, f)) {
                        valid = true;
                        break;
                    }
                }
                if (!valid)
                    continue;
                bool lane = false;
                double risk = w.road(f.p, &lane);
                if (lane)
                    continue;
                double gap = field.room(f.id, f.p);
                if (gap < 65.)
                    continue;
                double rank = std::abs(ds) * .8 + std::abs(off - 510.) * .55 + std::abs(p.z - f.p.z) * 1.15 +
                              risk * 225. - std::min(340., gap) + std::max(0., 130. - gap) * 2.;
                if (prev) {
                    rank += std::abs(prev->offset - off) * .54;
                    if (w.graph.island[prev->f.id] != w.graph.island[f.id])
                        rank += 1800.;
                    else if (!w.visible(prev->f, f))
                        rank += 205.;
                }
                if (rank < best) {
                    answer = Point{f, gap, off, rank};
                    best = rank;
                }
            }
            if (ds == 0. && best < -150.)
                break;
        }
        return answer;
    }
    void sidewalks(Field& field) {
        for (u32 i = 0; i < strips.size(); i++) {
            auto& r = strips[i];
            Arm* ends[2]{};
            double cut[2]{};
            for (u32 m = 0; m < 2; m++) {
                auto& h = hubs[r.ends[m]];
                ends[m] = &*std::find_if(h.arms.begin(), h.arms.end(),
                                         [&](auto& a) { return a.road == i && a.end == m; });
                double station = m ? r.total() : 0.;
                double edge = dot(r.at(station).p - h.centre, ends[m]->tangent);
                cut[m] = h.official ? std::clamp(2200. - edge, 70., .27 * r.total()) : 0.;
            }
            double length = r.total() - cut[0] - cut[1];
            int count = std::max(1, int(std::round(length / socketStride)));
            std::vector<std::array<u32, 2>> seq(count + 1, {nil, nil});
            for (u32 side = 0; side < 2; side++) {
                std::optional<Point> prev;
                int last = -1;
                for (int k = 0; k <= count; k++) {
                    double station = cut[0] + length * k / count;
                    ++attempts;
                    auto q = pick(field, r, station, side ? 1 : -1, prev);
                    if (!q) {
                        q = pick(field, r, station, side ? 1 : -1, prev, 380.);
                        if (q)
                            ++relocated;
                    }
                    if (!q) {
                        ++missing;
                        holes.push_back(std::to_string(i) + "," + std::to_string(side) + "," +
                                        std::to_string(station));
                        continue;
                    }
                    u32 node = add(q->f, i, side, 0, q->gap);
                    seq[k][side] = node;
                    if (k == 0)
                        ends[0]->base[side] = node;
                    if (k == count)
                        ends[1]->base[side] = node;
                    if (last >= 0 && k - last <= 2) {
                        auto a = seq[last][side];
                        auto u = r.heading(cut[0] + length * last / count), v = r.heading(station);
                        tasks.push_back({a, node, Track::sidewalk, nil, nil, nil, u, v});
                    }
                    last = k;
                    prev = q;
                }
                // Moving a port outwards never moves a game destination.
                for (u32 m = 0; m < 2; m++) {
                    auto& arm = *ends[m];
                    const auto base = arm.base[side];
                    if (base == nil || count < 2 || !hubs[r.ends[m]].official)
                        continue;
                    const auto& b = nodes[base];
                    P p = b.p + arm.tangent * early;
                    Floor f;
                    bool lane = false;
                    if (w.locate(p, 0, f) || !w.visible(b.floor(), f))
                        continue;
                    w.road(f.p, &lane);
                    double gap = field.room(f.id, f.p);
                    if (lane || gap < 62.)
                        continue;
                    auto id = add(f, i, side, 1, gap);
                    arm.advanced[side] = id;
                    auto next = seq[m ? count - 1 : 1][side];
                    tasks.push_back({base, id, Track::sidewalk});
                    if (next != nil)
                        tasks.push_back({id, next, Track::sidewalk});
                }
            }
            for (int k = 0; k <= count; k++) {
                auto [a, b] = seq[k];
                if (a != nil && b != nil)
                    tasks.push_back({a, b, Track::crossing});
            }
            field.reset();
        }
        for (u32 k = 0; k < hubs.size(); k++) {
            auto& h = hubs[k];
            for (size_t i = 0; i < h.arms.size(); i++)
                for (size_t j = i + 1; j < h.arms.size(); j++) {
                    auto& a = h.arms[i];
                    auto& b = h.arms[j];
                    for (int x : {0, 1})
                        for (int y : {0, 1}) {
                            h.combinations++;
                            if (a.base[x] == nil || b.base[y] == nil)
                                continue;
                            auto u = strips[a.road].heading(a.end ? strips[a.road].total() : 0.) *
                                     (a.end ? 1. : -1.);
                            auto v = strips[b.road].heading(b.end ? strips[b.road].total() : 0.) *
                                     (b.end ? -1. : 1.);
                            tasks.push_back({a.base[x], b.base[y], Track::junction, k, a.advanced[x],
                                             b.advanced[y], u, v});
                        }
                }
        }
        bases = u32(tasks.size());
        freeBegin = u32(nodes.size());
    }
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
            if (a.id == nil || b.id == nil || a.id == b.id || w.graph.gate[k].room < 57.)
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
                if (a.strip != nil && b.strip != nil && a.strip != b.strip && d > 1700.)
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
                auto type = (a.strip == nil && nodes[j].strip == nil)
                                ? Track::plaza
                                : (a.strip == nodes[j].strip
                                       ? (a.side == nodes[j].side ? Track::sidewalk : Track::crossing)
                                       : Track::access);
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
void consider(Planner& p,
              const Bundle& bank,
              u32 from,
              u32 to,
              Track type,
              u32 hub,
              const std::vector<P>& points,
              Result& winner,
              P in = {},
              P out = {}) {
    if (points.size() < 2)
        return;
    auto a = bank.nodes[from].floor(), b = bank.nodes[to].floor();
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
    if (m.margin_cm < 56.7 || m.terrain_cost_cm > 98. || m.along_cm > 75. ||
        m.length_cm > dist(a.p, b.p) * 1.28 + 200.)
        return;
    if (along && m.road_cm > 30.)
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
            consider(p, bank, i, j, role, ticket.hub, path, choice, u, v);
        };
        test({x, y});
        if (len(u) < .5 || len(v) < .5 || dist(x, y) < 230.)
            return;
        if (role == Track::sidewalk && choice.score != inf && choice.arc.room > 125. &&
            angle(y - x, u) + angle(y - x, v) < .11)
            return;
        for (auto [d1, d2] : {std::pair{.20, .20}, {.28, .28}, {.115, .115}, {.14, .27}, {.27, .14}})
            test(quintic(x, y, u, v, d1, d2));
        if (role != Track::sidewalk || choice.score == inf)
            for (double amp : {-170., 170., -320., 320.})
                test(quintic(x, y, u, v, .22, .22, amp));
    };
    shapes(a, b, type);
    if (type == Track::junction)
        shapes(reverse ? ticket.earlyB : ticket.earlyA, reverse ? ticket.earlyA : ticket.earlyB,
               Track::early);
    if (choice.score == inf &&
        (type == Track::junction || type == Track::sidewalk || type == Track::access) && len(u) > .2) {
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
                    consider(p, bank, a, b, type, ticket.hub, alt.line, choice, u, v);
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
    for (size_t i = 0; i < b.completed.size(); i++) {
        const auto& t = b.tasks[i];
        bool fwd = false, rev = false;
        for (const auto& row : b.completed[i]) {
            auto edge = row.arc;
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
            if (edge.hub != nil) {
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
        f << "index,official,x,y,z,arms,possible_directed,verified_directed,early_directed\n"
          << std::setprecision(12);
        for (u32 i = 0; i < h.hubs; i++) {
            const auto& j = b.hubs[i];
            f << i << ',' << j.official << ',' << j.centre.x << ',' << j.centre.y << ',' << j.centre.z << ','
              << j.arms.size() << ',' << j.combinations * 2 << ',' << directed[i] << ',' << advanced[i]
              << '\n';
        }
    }
    {
        std::ofstream f(dir / "street-gaps.csv");
        f << "strip,side,station_cm\n";
        for (const auto& missed : b.holes)
            f << missed << '\n';
    }
    std::ofstream summary(dir / "street-summary.json");
    summary.exceptions(std::ios::badbit | std::ios::failbit);
    summary << "{\n  \"revision\":\"" << b.w.revision << "\",\n  \"nodes\":" << h.nodes
            << ",\"arcs\":" << h.arcs << ",\"interior_knots\":" << h.points
            << ",\"face_witnesses\":" << h.faces << ",\n  \"attempts\":" << b.attempts
            << ",\"missing\":" << b.missing << ",\"relocated\":" << b.relocated
            << ",\"streets\":" << b.freeBegin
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
void bakeStreets(const Path& dir, u32 jobs) {
    const auto started = Clock::now();
    ensure(!std::filesystem::exists(dir / "streets.bin"),
           "choose an independent output directory for street bake");
    Planner p(dir);
    Bundle b{p.w};
    b.load(dir);
    b.sidewalks(p.field);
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
