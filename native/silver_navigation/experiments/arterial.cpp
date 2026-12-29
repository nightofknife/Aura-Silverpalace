// Isolated experiment. A single reference street is frozen before selecting
// any test origins. No path for an origin/destination pair is cached.
#include "nav.hpp"
#include <iostream>
#include <iomanip>
#include <numeric>
#include <set>

namespace sc {
void rateSweptLine(PathLine&, const sc_request&);
}
namespace {
using namespace sc;
struct Street {
    std::vector<P> line;
    std::vector<double> stations{0};
    std::vector<u32> refs;
    explicit Street(const PathLine& path) : line(path.line), refs(path.corridor) {
        for (size_t i = 1; i < line.size(); i++)
            stations.push_back(stations.back() + dist(line[i], line[i - 1]));
    }
    double length() const { return stations.back(); }
    P at(double s) const {
        s = std::clamp(s, 0., length());
        if (s >= length())
            return line.back();
        size_t k = std::upper_bound(stations.begin(), stations.end(), s) - stations.begin();
        return lerp(line[k - 1], line[k], (s - stations[k - 1]) / (stations[k] - stations[k - 1]));
    }
    P heading(double s) const { return unit(at(s + 90.) - at(s - 90.)); }
    double project(P p) const {
        double best = inf, at = 0;
        for (size_t i = 1; i < line.size(); i++) {
            auto d = line[i] - line[i - 1];
            auto t = sat(dot(p - line[i - 1], d) / std::max(.0001, dot(d, d)));
            P q = line[i - 1] + d * t;
            double r = std::hypot(dist(p, q), p.z - q.z);
            if (r < best) {
                best = r;
                at = stations[i - 1] + t * (stations[i] - stations[i - 1]);
            }
        }
        return at;
    }
};
struct Approach {
    double price;
    P edge;
};
using Catchment = std::unordered_map<u32, Approach>;

// An optimistic feeder index. Use reciprocal portals only, track the
// approximate cost of reaching each face, and never certify a link from
// this table. Runtime must still sweep and reproject the entire proposal.
Catchment bakeApproach(const World& w, Floor socket) {
    Catchment result;
    using Item = std::pair<double, u32>;
    std::priority_queue<Item, std::vector<Item>, std::greater<>> queue;
    result[socket.id] = {0, socket.p};
    queue.emplace(0, socket.id);
    while (!queue.empty()) {
        auto [total, face] = queue.top();
        queue.pop();
        const auto p = result.at(face);
        if (p.price != total)
            continue;
        for (u32 k = w.faces[face].begin; k < w.end(face); k++) {
            auto next = w.edges[k].to;
            if (w.arc(next, face) == nil || w.graph.gate[k].room < 36.)
                continue;
            auto [a, b] = w.portal(k);
            auto d = b - a;
            auto q = lerp(a, b, .12 + .76 * sat(dot(p.edge - a, d) / std::max(1., dot(d, d))));
            auto cost = w.price(p.edge, q, 110.);
            double value = total + dist(p.edge, q) + .45 * cost.road + .6 * cost.skew + cost.terrain + .001;
            if (value > 4300.)
                continue;
            auto it = result.find(next);
            if (it != result.end() && it->second.price <= value)
                continue;
            result[next] = {value, q};
            queue.emplace(value, next);
        }
    }
    return result;
}
struct Socket {
    double s;
    Floor f;
    size_t corridor;
    Catchment reach;
    bool possible(Floor origin) const {
        auto it = reach.find(origin.id);
        if (it == reach.end())
            return false;
        auto& value = it->second;
        const double approach = dist(f.p, origin.p);
        return value.price + dist(origin.p, value.edge) <= std::min(3600., 1.28 * approach + 350.);
    }
};
struct Index {
    const Street& street;
    std::vector<Socket> entries;
    double spacing;
    double buildMs = 0;
    Index(const World& w, const Street& s, double stepCm, double fraction = 1., double phase = 0.)
        : street(s), spacing(stepCm) {
        auto t = Clock::now();
        size_t next = 0;
        for (double at = phase * spacing; at <= s.length(); at += spacing) {
            if (std::abs(at - s.length() * .5) > s.length() * fraction * .5)
                continue;
            Floor f;
            if (w.locate(s.at(at), 0, f) != SC_OK)
                continue;
            auto where = std::find(s.refs.begin() + next, s.refs.end(), w.faces[f.id].ref);
            if (where == s.refs.end())
                continue;
            next = size_t(where - s.refs.begin());
            entries.push_back({at, f, next, {}});
        }
        buildMs = ms(t);
    }
    void prepare(const World& w) {
        auto t = Clock::now();
        for (auto& s : entries)
            s.reach = bakeApproach(w, s.f);
        buildMs += ms(t);
    }
};
struct Pair {
    const Socket *a, *b;
    double distance, cost;
};
struct Test {
    P a, b;
    double yaw;
};
struct Answer {
    PathLine route;
    bool joined = false;
    double reused = 0, attempt = 0;
    int calls = 0;
    std::string why;
};
struct Group {
    std::string name;
    const Index* ix;
    bool topology;
    bool feeder = false;
    double minReuse = 0;
    int filter = 0;
};
sc_request query(const Test& pair) {
    sc_request r{};
    r.start = pair.a;
    r.goal = pair.b;
    r.yaw_deg = pair.yaw;
    r.limit = 1;
    r.workers = 4;
    return r;
}
bool setup(Planner& engine, const Test& pair) {
    engine.field.reset();
    engine.results.clear();
    engine.stats = {};
    engine.request = query(pair);
    return engine.w.locate(pair.a, 0, engine.start) == SC_OK &&
           engine.w.locate(pair.b, 0, engine.goal) == SC_OK;
}
Answer fallback(Planner& engine, const Test& sample, Answer answer) {
    if (engine.plan(query(sample)) == SC_OK)
        answer.route = std::move(engine.results.front());
    return answer;
}
std::vector<Pair> choices(const Index& ix, const Test& sample) {
    auto& s = ix.street;
    double sa = s.project(sample.a), sb = s.project(sample.b);
    const double dir = sb >= sa ? 1. : -1.;
    const double straight = dist(sample.a, sample.b);
    if (std::abs(sa - sb) < 3500 || straight < 3000)
        return {};
    std::vector<Pair> pairs;
    const double aGap = dist(sample.a, s.at(sa)), bGap = dist(sample.b, s.at(sb));
    for (auto& a : ix.entries) {
        double approach = dist(sample.a, a.f.p), ha = dot(unit(a.f.p - sample.a), s.heading(a.s) * dir);
        if ((a.s - sa) * dir <= 0 || approach > 3600. || ha < .28 || approach < 150.)
            continue;
        for (auto& b : ix.entries) {
            double departure = dist(b.f.p, sample.b), hb = dot(unit(sample.b - b.f.p), s.heading(b.s) * dir);
            double reused = (b.s - a.s) * dir;
            if ((sb - b.s) * dir <= 0 || departure > 3600. || hb < .28 || departure < 150. || reused < 1600.)
                continue;
            const double d = approach + departure + reused;
            if (d > straight * 1.36 + 300.)
                continue;
            const double score = d + 380. * (2 - ha - hb) +
                                 .3 * (std::abs(approach - 1.5 * aGap) + std::abs(departure - 1.5 * bGap));
            pairs.push_back({&a, &b, reused, score});
        }
    }
    std::sort(pairs.begin(), pairs.end(), [](const Pair& a, const Pair& b) { return a.cost < b.cost; });
    return pairs;
}
// C2 join at the socket, chord tangent at the side street.
std::vector<P> access(P point, P end, P tangent) {
    auto d = end - point;
    double len = dist(point, end);
    const int n = std::max(5, int(std::ceil(len / 42)));
    std::vector<P> line;
    for (int j = 0; j <= n; j++) {
        double t = double(j) / n;
        double slope = t * t * t * (t - 1.) * (4. - 3. * t);
        line.push_back(point + d * t + (tangent * len - d) * slope);
    }
    return line;
}
PathLine stitch(Planner& planner, const Street& s, const Test& sample, const Pair& p) {
    const auto& a = *p.a;
    const auto& b = *p.b;
    const bool forward = a.s < b.s;
    double dir = forward ? 1 : -1;
    PathLine alt;
    alt.line = access(sample.a, a.f.p, s.heading(a.s) * dir);
    auto tail = access(sample.b, b.f.p, s.heading(b.s) * (-dir));
    for (size_t i = 0; i < s.line.size(); i++) {
        size_t j = forward ? i : s.line.size() - 1 - i;
        if ((s.stations[j] - a.s) * dir > .5 && (b.s - s.stations[j]) * dir > .5)
            alt.line.push_back(s.line[j]);
    }
    alt.line.insert(alt.line.end(), tail.rbegin(), tail.rend());
    if (!planner.sweep(alt))
        return {};
    rateSweptLine(alt, planner.request);
    return alt;
}
PathLine useTopology(Planner& planner, const Street& s, const Pair& p) {
    auto& w = planner.w;
    const auto a = planner.start, b = planner.goal;
    planner.goal = p.a->f;
    auto in = planner.search(1);
    planner.start = p.b->f;
    planner.goal = b;
    auto out = planner.search(1);
    planner.start = a;
    if (!in || !out)
        return {};
    Topology route;
    route.edges = std::move(in->edges);
    int i = int(p.a->corridor), end = int(p.b->corridor), dir = end > i ? 1 : -1;
    while (i != end) {
        auto k = w.arc(w.id(s.refs[i]), w.id(s.refs[i + dir]));
        if (k == nil)
            return {};
        route.edges.push_back(k);
        i += dir;
    }
    route.edges.insert(route.edges.end(), out->edges.begin(), out->edges.end());
    planner.results.clear();
    planner.shape(route);
    planner.polish();
    std::stable_sort(planner.results.begin(), planner.results.end(),
                     [](auto& u, auto& v) { return u.score < v.score; });
    for (auto& candidate : planner.results)
        if (planner.profile(candidate))
            return std::move(candidate);
    return {};
}
// Plan only the two side-street pieces. Each may turn around buildings.
// Smooth through the socket over ~4 m on each side. The centre of the
// reference street never has to be rediscovered.
std::vector<P> arm(Planner& p, Floor from, Floor to, double yaw) {
    p.start = from;
    p.goal = to;
    p.request.start = from.p;
    p.request.goal = to.p;
    p.request.yaw_deg = yaw;
    auto topology = p.search(1);
    if (!topology)
        return {};
    p.results.clear();
    p.shape(*topology);
    p.polish();
    if (p.results.empty())
        return {};
    auto best = std::min_element(p.results.begin(), p.results.end(),
                                 [](auto& a, auto& b) { return a.score < b.score; });
    return std::move(best->line);
}
PathLine localJoin(Planner& p, const Street& road, const Pair& pair, double radius) {
    const auto start = p.start, goal = p.goal;
    const auto req = p.request;
    auto& a = *pair.a;
    auto& b = *pair.b;
    const bool forward = b.s > a.s;
    auto d = road.heading(b.s) * (forward ? 1 : -1);
    auto enter = arm(p, start, a.f, req.yaw_deg);
    auto exit = arm(p, b.f, goal, std::atan2(d.y, d.x) / rad);
    p.start = start;
    p.goal = goal;
    p.request = req;
    if (enter.size() < 2 || exit.size() < 2)
        return {};
    std::vector<P> line;
    std::vector<double> arc;
    auto push = [&](P point) {
        if (!line.empty() && dist(line.back(), point) < .05)
            return;
        arc.push_back(line.empty() ? 0 : arc.back() + dist(line.back(), point));
        line.push_back(point);
    };
    for (auto v : enter)
        push(v);
    double first = arc.back();
    for (size_t i = 0; i < road.line.size(); i++) {
        auto idx = forward ? i : road.line.size() - 1 - i;
        if ((road.stations[idx] - a.s) * (forward ? 1. : -1.) > .1 &&
            (b.s - road.stations[idx]) * (forward ? 1. : -1.) > .1)
            push(road.line[idx]);
    }
    push(exit.front());
    double last = arc.back();
    for (auto v : exit)
        push(v);
    auto at = [&](double pos) {
        if (pos <= 0)
            return line.front();
        if (pos >= arc.back())
            return line.back();
        auto i = std::upper_bound(arc.begin(), arc.end(), pos) - arc.begin();
        return lerp(line[i - 1], line[i], (pos - arc[i - 1]) / (arc[i] - arc[i - 1]));
    };
    PathLine alt;
    const auto n = int(std::ceil(arc.back() / 40.));
    for (int j = 0; j <= n; j++) {
        double center = arc.back() * j / n;
        auto v = at(center);
        auto delta = std::min(std::abs(center - first), std::abs(center - last));
        const double spread =
            std::min({radius, .85 * center, .85 * (arc.back() - center), .5 * (last - first)});
        if (spread > 1. && delta < 2. * spread) {
            P change{};
            double weight = 0;
            for (int k = 1; k <= 6; k++) {
                double h = spread * k / 6.;
                change = change + (at(center + h) + at(center - h) - v * 2) * (7. - k);
                weight += 2 * (7. - k);
            }
            auto u = sat((delta - spread) / spread);
            v = v + change * ((1 - u * u * (3 - 2 * u)) / weight);
        }
        alt.line.push_back(v);
    }
    if (!p.sweep(alt))
        return {};
    rateSweptLine(alt, req);
    return alt;
}
Answer evaluateRoute(Planner& p, const Group& mode, const Test& sample) {
    Answer result;
    if (!mode.ix)
        return fallback(p, sample, std::move(result));
    auto start = Clock::now();
    const auto& s = mode.ix->street;
    ensure(setup(p, sample), "endpoint");
    auto pairs = choices(*mode.ix, sample);
    if (mode.filter)
        std::erase_if(pairs, [&](const Pair& z) {
            if (mode.filter == 1)
                return !z.a->possible(p.start) || !z.b->possible(p.goal);
            return !p.w.visible(p.start, z.a->f) || !p.w.visible(z.b->f, p.goal);
        });
    if (mode.minReuse > 0 && (pairs.empty() || pairs.front().distance < mode.minReuse))
        pairs.clear();
    double best = inf;
    const double maxLength = dist(sample.a, sample.b) * 1.34 + 400.;
    result.why = pairs.empty() ? "no_join" : "shape_or_price";
    for (auto& pair : pairs) {
        // Same bounded effort regardless of spacing. The full held-out route
        // is not consulted when deciding whether to reuse the spine.
        if (result.calls >= (mode.topology ? 1 : 6))
            break;
        result.calls++;
        auto alt = mode.topology ? useTopology(p, s, pair) : stitch(p, s, sample, pair);
        auto& m = alt.metrics;
        if (alt.line.empty() || m.length_cm > maxLength || m.peak_turn_deg > 19 || m.margin_cm < 43. ||
            m.along_cm > 100. || m.road_cm > .35 * m.length_cm || alt.score >= best)
            continue;
        if (!mode.topology && !p.profile(alt))
            continue;
        result.route = std::move(alt);
        best = result.route.score;
        result.joined = true;
        result.reused = pair.distance;
        result.why = "verified";
    }
    if (!result.joined && mode.feeder) {
        for (size_t i = 0; i < std::min(pairs.size(), size_t(2)); ++i) {
            auto& pair = pairs[i];
            result.calls++;
            auto alt = localJoin(p, s, pair, i == 0 ? 510. : 360.);
            auto& m = alt.metrics;
            if (alt.line.empty() || m.length_cm > maxLength || m.peak_turn_deg > 19 || m.margin_cm < 43. ||
                m.along_cm > 100. || m.road_cm > .35 * m.length_cm || alt.score >= best || !p.profile(alt))
                continue;
            result.route = std::move(alt);
            best = result.route.score;
            result.joined = true;
            result.reused = std::max(0., pair.distance - 4 * (i == 0 ? 510. : 360.));
            result.why = "side_search";
        }
    }
    result.attempt = ms(start);
    if (!result.joined)
        return fallback(p, sample, std::move(result));
    return result;
}

// Deterministic off-axis origins on the same real PC mesh. Only static
// localization, lane membership and wall distance are used to place tests.
// The optimizer and any results from either branch are never consulted.
P sidePoint(Planner& planner, const Street& s, double fraction, double offset) {
    const auto& w = planner.w;
    const auto root = w.id(s.refs.front());
    const double station = fraction * s.length();
    double best = inf;
    P pick{};
    for (double ds = -1600; ds <= 1600; ds += 100) {
        double at = std::clamp(station + ds, 0., s.length());
        auto v = s.at(at), axis = normal(s.heading(at));
        for (double d = 360; d <= 1580; d += 65) {
            for (double sign : {-1., 1.}) {
                auto test = v + axis * (d * sign);
                Floor f;
                bool ok = false;
                for (double z : {0., 75., -75.}) {
                    P p = test;
                    p.z += z;
                    if (w.locate(p, 0, f) == SC_OK) {
                        ok = true;
                        break;
                    }
                }
                if (!ok || w.graph.island[f.id] != w.graph.island[root])
                    continue;
                bool lane = false;
                auto price = w.road(f.p, &lane);
                if (lane || planner.field.room(f.id, f.p) < 85.)
                    continue;
                auto closest = s.at(s.project(f.p));
                if (dist(f.p, closest) < 330.)
                    continue;
                double score = std::abs(ds) * .72 + std::abs(d * sign - offset) + price * 140.;
                if (score < best) {
                    best = score;
                    pick = f.p;
                }
            }
        }
    }
    ensure(std::isfinite(best), "no branch point");
    return pick;
}
void point(std::ostream& f, P p) {
    f << '[' << p.x << ',' << p.y << ',' << p.z << ']';
}
void save(
    std::ostream& f, const Group& g, const Test& q, int i, const Answer& r, int round, double duration) {
    f << "{\"mode\":\"" << g.name << "\",\"n\":" << i + 1 << ",\"round\":" << round << ",\"ms\":" << duration
      << ",\"attempt_ms\":" << r.attempt << ",\"joined\":" << int(r.joined) << ",\"calls\":" << r.calls
      << ",\"reused_cm\":" << r.reused << ",\"why\":\"" << r.why << "\"";
    auto& w = r.route;
    if (round == 0 && !w.line.empty()) {
        f << ",\"corridor\":[";
        for (size_t j = 0; j < w.corridor.size(); j++) {
            if (j)
                f << ',';
            f << w.corridor[j];
        }
        f << "],\"walk\":{\"points\":[";
        for (size_t j = 0; j < w.line.size(); j++) {
            if (j)
                f << ',';
            point(f, w.line[j]);
        }
        f << "],\"heights\":[";
        for (size_t j = 1; j < w.offsets.size(); j++) {
            if (j != 1)
                f << ',';
            f << '[';
            for (u32 k = w.offsets[j - 1]; k < w.offsets[j]; k++) {
                if (k > w.offsets[j - 1])
                    f << ',';
                f << w.heights[k];
            }
            f << ']';
        }
        f << "],\"radius\":35,\"tolerance\":40,\"walk_step_cm\":45,\"rolling\":true,\"pose\":[" << q.yaw
          << ",-11," << q.yaw << ",0,0,\"Walk\"]}";
    }
    f << ",\"length_cm\":" << w.metrics.length_cm << ",\"motion_review\":" << w.metrics.verify_motion
      << ",\"peak\":" << w.metrics.peak_turn_deg << ",\"minimum\":" << w.metrics.margin_cm << "}\n";
}
template <class F> void status(F& file) {
    file.exceptions(std::ios::badbit | std::ios::failbit);
    file << std::setprecision(16);
}
Test seedRequest(bool second) {
    if (!second)
        return {{122866.87588, 47340.607006, 32440.60001},
                {123246.59423828125, 78145.17211914062, 32114.999389648438}, 90.};
    Test seed{{123239.743944, 78163.994696, 32113.150096},
              {141327.44140625, 71663.56201171875, 32111.99951171875}, 0.};
    seed.yaw = bearing(seed.a, seed.b) / rad;
    return seed;
}
} // namespace
int main(int argc, char** argv) try {
    ensure(argc >= 3 && argc <= 7,
           "sc_arterial BUNDLE_DIRECTORY OUTPUT_DIRECTORY [rounds] [main|holdout] "
           "[all|filter|density] [street3|street4]");
    Planner p(std::filesystem::u8path(argv[1]));
    auto output = std::filesystem::u8path(argv[2]);
    int rounds = argc > 3 ? std::stoi(argv[3]) : 3;
    ensure(rounds > 0, "rounds must be positive");
    bool holdout = argc > 4 && std::string(argv[4]) == "holdout";
    bool filters = argc > 5 && std::string(argv[5]) == "filter";
    bool density = argc > 5 && std::string(argv[5]) == "density";
    bool second = argc > 6 && std::string(argv[6]) == "street4";
    ensure(argc <= 4 || holdout || std::string(argv[4]) == "main", "invalid sample");
    ensure(argc <= 5 || filters || density || std::string(argv[5]) == "all", "invalid experiment");
    ensure(argc <= 6 || second || std::string(argv[6]) == "street3", "invalid reference street");
    ensure(!std::filesystem::exists(output) || std::filesystem::is_empty(output), "output not empty");
    std::filesystem::create_directories(output);
    auto timer = Clock::now();
    // One prior street, unrelated to the test endpoints. Fixed default yaw
    // follows the chord. The original six-station route is never a query.
    const Test seed = seedRequest(second);
    ensure(p.plan(query(seed)) == SC_OK, "no street");
    Street street(p.results.front());
    double bakeTime = ms(timer);
    std::vector<Index> banks;
    for (double spacing : {4000., 2000., 1000., 500., 250.})
        banks.emplace_back(p.w, street, spacing);
    banks.emplace_back(p.w, street, 1000., .5);
    for (double coverage : {.25, .5, .75, .9})
        banks.emplace_back(p.w, street, 2000., coverage);
    banks.emplace_back(p.w, street, 3000.);
    banks.emplace_back(p.w, street, 1500.);
    banks.emplace_back(p.w, street, 2000., 1., .5);
    banks.emplace_back(p.w, street, 1000., 1., .5);
    if (filters) {
        banks.emplace_back(p.w, street, 2000.);
        banks.back().prepare(p.w);
    }
    std::vector<Group> groups{{"direct", nullptr, false},
                              {"topology10", &banks[2], true},
                              {"half10", &banks[5], false},
                              {"curve40", &banks[0], false},
                              {"curve20", &banks[1], false},
                              {"curve10", &banks[2], false},
                              {"curve5", &banks[3], false},
                              {"curve2.5", &banks[4], false},
                              {"access20", &banks[1], false, true},
                              {"access10", &banks[2], false, true},
                              {"access5", &banks[3], false, true},
                              {"access40", &banks[0], false, true},
                              {"access30", &banks[10], false, true},
                              {"access15", &banks[11], false, true},
                              {"access2.5", &banks[4], false, true},
                              {"coverage25", &banks[6], false, true},
                              {"coverage50", &banks[7], false, true},
                              {"coverage75", &banks[8], false, true},
                              {"coverage90", &banks[9], false, true},
                              {"phase20", &banks[12], false, true},
                              {"phase10", &banks[13], false, true}};
    if (holdout) {
        groups = {{"direct", nullptr, false},
                  {"access40", &banks[0], false, true},
                  {"access20", &banks[1], false, true},
                  {"access10", &banks[2], false, true},
                  {"access5", &banks[3], false, true},
                  {"phase20", &banks[12], false, true},
                  {"min80", &banks[1], false, true, 8000.},
                  {"min120", &banks[1], false, true, 12000.}};
    }
    if (filters) {
        groups = {{"direct", nullptr, false},
                  {"access20", &banks[1], false, true},
                  {"catchment20", &banks[14], false, true, 0., 1},
                  {"visible20", &banks[1], false, true, 0., 2}};
    }
    if (density) {
        groups = {{"direct", nullptr, false},
                  {"access20", &banks[1], false, true},
                  {"visible40", &banks[0], false, true, 0., 2},
                  {"visible20", &banks[1], false, true, 0., 2},
                  {"visible10", &banks[2], false, true, 0., 2},
                  {"visible5", &banks[3], false, true, 0., 2},
                  {"visible2.5", &banks[4], false, true, 0., 2}};
    }
    std::ofstream spec(output / "sample.json");
    status(spec);
    spec << "{\"street\":" << (second ? 4 : 3) << ",\"holdout\":" << (holdout ? "true" : "false")
         << ",\"mesh_revision\":\"" << p.w.revision << "\",\"bake_ms\":" << bakeTime
         << ",\"length_cm\":" << street.length() << ",\"knots\":" << street.line.size() << ",\"spine\":[";
    for (size_t i = 0; i < street.line.size(); i++) {
        if (i)
            spec << ',';
        point(spec, street.line[i]);
    }
    spec << "],\"anchors\":{";
    for (size_t i = 1; i < groups.size(); i++) {
        if (i > 1)
            spec << ',';
        spec << '\"' << groups[i].name << "\":" << groups[i].ix->entries.size();
    }
    spec << "},\"anchor_build_ms\":{";
    for (size_t i = 1; i < groups.size(); i++) {
        if (i > 1)
            spec << ',';
        spec << '\"' << groups[i].name << "\":" << groups[i].ix->buildMs;
    }
    spec << "},\"side_points\":[";
    std::vector<P> side;
    std::array<double, 13> lateral{-710., 490., 850., -430., 650., -980., 780.,
                                   -660., 450., 840., -550., 650., -790.};
    for (size_t i = 0; i < lateral.size(); i++) {
        const double station =
            holdout ? .021 + .951 * i / (lateral.size() - 1) : .035 + .93 * i / (lateral.size() - 1);
        auto a = sidePoint(p, street, station, holdout ? -1.19 * lateral[i] : lateral[i]);
        if (i)
            spec << ',';
        point(spec, a);
        side.push_back(a);
    }
    spec << "],\"pairs\":[";
    const std::array<int, 13> series{0, 6, 2, 11, 1, 12, 4, 5, 9, 7, 3, 10, 8};
    const std::array<int, 13> different{2, 10, 4, 0, 11, 7, 1, 9, 8, 3, 12, 5, 6};
    const auto& sequence = holdout ? different : series;
    std::vector<Test> queries;
    for (int n = 0; n < 12; n++) {
        P a = side[sequence[n]], b = side[sequence[n + 1]];
        if (n)
            spec << ',';
        spec << '[' << sequence[n] << ',' << sequence[n + 1] << ']';
        queries.push_back({a, b, bearing(a, b) / rad});
    }
    spec << "]}\n";
    spec.close();
    std::cout << "frozen street " << street.length() / 100 << " m, " << ms(timer)
              << " ms including sampling\n";
    std::ofstream f(output / "queries.jsonl");
    status(f);
    for (int r = 0; r < rounds; r++) {
        std::vector<double> durations(groups.size());
        std::vector<int> accepted(groups.size());
        for (int n = 0; n < 12; n++) {
            const auto& q = queries[n];
            for (size_t z = 0; z < groups.size(); z++) {
                auto offset = (z + size_t(n + r * 3)) % groups.size();
                const auto k = (r & 1) ? groups.size() - offset - 1 : offset;
                auto& g = groups[k];
                auto start = Clock::now();
                auto solution = evaluateRoute(p, g, q);
                auto duration = ms(start);
                save(f, g, q, n, solution, r, duration);
                durations[k] += duration;
                if (solution.joined)
                    ++accepted[k];
            }
            f.flush();
        }
        for (size_t i = 0; i < groups.size(); i++)
            std::cout << r << ' ' << groups[i].name << " hits=" << accepted[i] << " total_ms=" << durations[i]
                      << std::endl;
    }
    return 0;
} catch (const std::exception& ex) {
    std::cerr << ex.what() << '\n';
    return 1;
}
