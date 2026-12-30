#include "guide.hpp"
namespace sc {
namespace {
PathLine rounding(const std::vector<P>& seed, double amount, u32 kind) {
    PathLine result{};
    result.metrics.kind = kind;
    auto& out = result.line;
    out.push_back(seed.front());
    const size_t n = seed.size();
    std::vector<double> trim(n);
    for (size_t i = 1; i + 1 < n; i++) {
        P a = seed[i - 1], v = seed[i], b = seed[i + 1];
        const double theta = angle(v - a, b - v);
        if (theta < .018 || theta > 2.95)
            continue;
        // Allow a single open bend to borrow more than half a long straight.
        trim[i] = std::min(
            {amount * (200. + 1120. * std::tan(theta * .5)), .87 * dist(a, v), .87 * dist(v, b), 1600.});
    }
    for (size_t i = 0; i + 1 < n; i++) {
        double avail = .94 * dist(seed[i], seed[i + 1]);
        if (trim[i] + trim[i + 1] > avail) {
            const double ratio = avail / (trim[i] + trim[i + 1]);
            trim[i] *= ratio;
            trim[i + 1] *= ratio;
        }
    }
    auto emit = [&](P p) {
        if (dist(out.back(), p) > .1)
            out.push_back(p);
    };
    for (size_t i = 1; i + 1 < n; i++) {
        P a = seed[i - 1], v = seed[i], b = seed[i + 1];
        if (trim[i] < 7) {
            emit(v);
            continue;
        }
        const double theta = angle(v - a, b - v);
        P x = lerp(v, a, trim[i] / dist(a, v)), y = lerp(v, b, trim[i] / dist(v, b));
        emit(x);
        int steps = std::max(4, int(std::ceil(std::max(trim[i] / 27., theta * 11))));
        for (int j = 1; j <= steps; j++)
            emit(fillet(x, v, y, double(j) / steps));
        ++result.metrics.curves;
    }
    if (dist(out.back(), seed.back()) < .1 && out.size() > 1)
        out.back() = seed.back();
    else
        out.push_back(seed.back());
    return result;
}
// Price continuous geometry at fixed station intervals. Otherwise splitting
// a straight into extra vertices would artificially change the time estimate.
double cruiseGap(const PathLine& path) {
    // A goal adjacent to a wall must not hide a tight bend several metres
    // upstream. Keep endpoints in the absolute sweep, rank transit separately.
    double gap = 108.;
    for (const auto& f : path.tight)
        if (f.station > 130. && f.station < path.metrics.length_cm - 130.)
            gap = std::min(gap, f.gap);
    return gap;
}
void rate(PathLine& path, const sc_request& request) {
    auto& m = path.metrics;
    m.min_radius_cm = 1.e6;
    int count = std::max(1, int(std::ceil(m.length_cm / 70.)));
    double dx = m.length_cm / count;
    std::vector<double> bands(count, sprint);
    size_t index = 1;
    double offset = 0, previous = request.yaw_deg * rad, braking = 0;
    P point = path.line.front();
    double ramp = 0;
    for (int i = 0; i < count; i++) {
        double target = (i + 1) * dx;
        while (index + 1 < path.line.size() &&
               offset + dist(path.line[index - 1], path.line[index]) < target) {
            offset += dist(path.line[index - 1], path.line[index]);
            ++index;
        }
        auto p = path.line[index - 1], q = path.line[index];
        auto next = lerp(p, q, sat((target - offset) / std::max(.001, dist(p, q))));
        double yaw = bearing(point, next), delta = bend(previous, yaw);
        if (i == 0)
            ramp = std::max(0., delta / omega - dx / sprint);
        else {
            const double radius = dx / std::max(1.e-6, delta);
            m.min_radius_cm = std::min(m.min_radius_cm, radius);
            m.peak_turn_deg = std::max(m.peak_turn_deg, delta / rad);
            m.heading_change_deg += delta / rad;
            if (delta > dx * omega / sprint) {
                const bool tight = delta > dx * omega / run;
                const int first = std::max(0, i - int(std::ceil((tight ? 190 : 160) / std::max(1., dx))));
                for (int j = first; j <= i; j++)
                    bands[j] = std::min(bands[j], tight ? walk : run);
                braking += std::max(0., delta / omega - dx / walk);
            }
        }
        previous = yaw;
        point = next;
    }
    double seconds = ramp + braking;
    for (int i = 0; i < count; i++) {
        seconds += dx / bands[i];
        if (bands[i] <= walk)
            m.slow_seconds += dx / bands[i];
        if (i && bands[i] != bands[i - 1])
            seconds += .05;
    }
    for (auto& visit : path.occupancy) {
        const int band = std::clamp(int(.5 * (visit.first + visit.last) / std::max(.001, dx)), 0, count - 1);
        m.lane_seconds += (visit.last - visit.first) / bands[band];
        if (bands[band] <= walk)
            path.lowInLane += (visit.last - visit.first) / bands[band];
    }
    // The last few metres include a finite approach. This score orders
    // alternatives. Timing reports come from independent replay.
    m.estimate_s = seconds + std::min(1., m.length_cm / 400.) * 1.5;
    const double slack = m.margin_cm - sprint / 60.;
    const double inside = cruiseGap(path);
    const double laneSlow = std::max(0., m.lane_seconds - m.road_cm / sprint);
    path.score = m.estimate_s + .30 * m.slow_seconds + 2.0 * laneSlow +
                 (m.road_cost_cm + m.terrain_cost_cm + 2.7 * m.skew_cm + 3. * m.along_cm) / sprint +
                 8 * sqr(std::max(0., 1 - slack / 55.)) + .65 * sqr(std::max(0., 1 - slack / 160.)) +
                 .003 * m.heading_change_deg + 1.6 * sqr(std::max(0., 1 - inside / 85.)) +
                 9. * sqr(std::max(0., 1. - inside / 48.));
}
} // namespace
std::vector<P> roundAccess(const std::vector<P>& pts,double amount) {
    return rounding(pts,amount,0).line;
}
// Geometric cost for verified sections or assembled paths.
void rateSweptLine(PathLine& line, const sc_request& request) {
    rate(line, request);
}
void Planner::shape(const Topology& path) {
    auto open = Clock::now();
    Guide guide(*this, path);
    stats.anchors_ms += ms(open);
    const size_t begin = results.size();
    const double attainable = std::min({78., field.room(start.id, start.p), field.room(goal.id, goal.p)});
    auto emit = [&](const std::vector<P>& seed, u32 variant) {
        if (seed.size() < 2)
            return;
        double bestGap = 0.;
        int accepted = 0;
        for (double amount : {1., .68, .42, .23, .10, 0.}) {
            auto line = rounding(seed, amount, path.kind * 100 + variant);
            auto beginSweep = Clock::now();
            ++stats.inspected;
            bool clear = sweep(line);
            stats.sweep_ms += ms(beginSweep);
            if (!clear) {
                ++stats.rejected;
                continue;
            }
            rate(line, request);
            auto& m = line.metrics;
            ++accepted;
            bool enough = m.margin_cm >= attainable - .1 || amount == 0. || seed.size() == 2 ||
                          (accepted > 1 && m.margin_cm > 30 && m.margin_cm <= bestGap + 3.);
            bestGap = std::max(bestGap, m.margin_cm);
            bool unique = true;
            for (auto& r : results)
                if (r.line.size() == line.line.size() && std::abs(r.metrics.length_cm - m.length_cm) < .02 &&
                    std::equal(r.line.begin(), r.line.end(), line.line.begin(),
                               [](P a, P b) { return dist(a, b) < .05; })) {
                    unique = false;
                    break;
                }
            if (unique)
                results.push_back(std::move(line));
            if (enough)
                break;
        }
    };
    // The centre and pedestrian alternatives see the original floor heights
    // before competing. All surviving segments are proved, including seams.
    emit(guide.solve(.55, 78., true), 4);
    emit(guide.solve(1., 110.), 1);
    bool expand = results.size() == begin;
    if (!expand) {
        const auto best = std::min_element(results.begin() + begin, results.end(),
                                           [](const auto& a, const auto& b) { return a.score < b.score; });
        expand = best->metrics.margin_cm < std::min(65., attainable - .1) ||
                 best->metrics.peak_turn_deg > 18. || best->metrics.road_cm > best->metrics.length_cm * .23;
    }
    if (expand || path.kind == 5) {
        emit(guide.solve(.58, 170.), 2);
        emit(guide.solve(1.40, 74.), 3);
    }
    if (results.size() == begin || !path.shortcuts.empty())
        emit(guide.templateLine(), 5);
    if (results.size() == begin) {
        std::vector<P> seed{start.p};
        for (auto e : path.edges) {
            auto p = w.graph.gate[e].point();
            if (dist(seed.back(), p) > .1 && dist(goal.p, p) > .1)
                seed.push_back(p);
        }
        seed.push_back(goal.p);
        emit(seed, 6);
    }
}
// A local displacement over arc length, with zero first and second derivatives
// at both ends. Move away from the active wall rather than shrinking every
// bend in an otherwise wide corridor. A displaced curve is always re-swept.
namespace {
struct StationLine {
    const std::vector<P>& points;
    std::vector<double> lengths{0};
    explicit StationLine(const std::vector<P>& line) : points(line) {
        for (size_t i = 1; i < points.size(); i++)
            lengths.push_back(lengths.back() + dist(line[i - 1], line[i]));
    }
    P at(double s) const {
        if (s <= 0)
            return points.front();
        if (s >= lengths.back())
            return points.back();
        size_t i = size_t(std::upper_bound(lengths.begin(), lengths.end(), s) - lengths.begin());
        return lerp(points[i - 1], points[i], (s - lengths[i - 1]) / (lengths[i] - lengths[i - 1]));
    }
};
double bump(double ratio) {
    if (std::abs(ratio) >= 1.)
        return 0;
    double q = 1. - ratio * ratio;
    return q * q * q;
}
PathLine offset(const PathLine& path, double strength, double width) {
    PathLine out{};
    out.metrics.kind = path.metrics.kind + 1000;
    out.metrics.curves = path.metrics.curves;
    StationLine s(path.line);
    double length = s.lengths.back();
    std::vector<Focus> samples = path.tight;
    std::sort(samples.begin(), samples.end(), [](const auto& a, const auto& b) { return a.gap < b.gap; });
    std::vector<Focus> troughs;
    for (auto& f : samples) {
        if (f.gap > 96. || std::min(f.station, length - f.station) < 150.)
            continue;
        bool covered = false;
        for (auto& g : troughs)
            if (std::abs(g.station - f.station) < 410.) {
                covered = true;
                break;
            }
        if (!covered)
            troughs.push_back(f);
    }
    if (troughs.empty() && path.metrics.peak_turn_deg < 8.)
        return out;
    const int count = std::max(2, int(std::ceil(length / 45.)));
    auto& line = out.line;
    line.reserve(count + 1);
    line.push_back(path.line.front());
    for (int i = 1; i < count; i++) {
        double x = length * i / count;
        P src = s.at(x), shift{};
        // A symmetric low pass rounds short, alternating turns. Recompute
        // every Z on the active surface. No smoothing across a missing floor.
        double half = std::min({x * .6, (length - x) * .6, 155. * width});
        auto delta = (s.at(x - half) + s.at(x + half) - src * 2) * .22 +
                     (s.at(x - 2 * half) + s.at(x + 2 * half) - src * 2) * .08;
        shift = shift + delta;
        for (auto& f : troughs) {
            const double r = std::clamp(740. + (90. - f.gap) * 4., 640., 1150.) * width;
            const double support = std::min(r, x < f.station ? f.station : length - f.station);
            auto scale = bump((x - f.station) / support);
            if (scale > 0)
                shift = shift + f.delta * ((100. - f.gap) * scale);
        }
        if (len(shift) > 95.)
            shift = shift * (95. / len(shift));
        line.push_back(src + shift * strength);
    }
    line.push_back(path.line.back());
    return out;
}
// On a narrow street either shoulder can become the limiting wall. Find
// the local maximum of the exact distance field along the inward normal.
// The displacement is temporary until its entire support is swept.
PathLine balance(const PathLine& src, Field& field, double width, bool bottlenecks = false) {
    PathLine dst;
    auto samples = src.tight;
    const double length = src.metrics.length_cm;
    std::stable_sort(samples.begin(), samples.end(), [](auto a, auto b) { return a.gap < b.gap; });
    std::vector<Focus> centers;
    for (auto f : samples) {
        const double at = std::min(f.station, length - f.station);
        if (f.gap > (bottlenecks ? 62. : 84.) || at < 190.)
            continue;
        if (std::any_of(centers.begin(), centers.end(), [&](auto& c) {
                return std::abs(c.station - f.station) < (bottlenecks ? 240. : 355.);
            }))
            continue;
        auto walls = field.nearWalls(f.face);
        double best = f.gap, offset = 0;
        for (double d = 2.; d <= std::min(82., (bottlenecks ? 67. : 103.) - f.gap); d += 2.) {
            double room = Field::room(walls, f.p + f.delta * d);
            if (room < best - 4.)
                break;
            double benefit = room - .055 * d;
            if (benefit > best) {
                best = benefit;
                offset = d;
            }
        }
        if (offset < 2.)
            continue;
        f.delta = f.delta * offset;
        centers.push_back(f);
    }
    if (centers.empty())
        return dst;
    StationLine s(src.line);
    if (bottlenecks) {
        // Preserve all existing knots and their interpolation away from a
        // constrained cross section, including the approach to each end.
        for (size_t i = 0; i < src.line.size(); i++) {
            auto p = src.line[i];
            for (const auto& c : centers) {
                const double support = std::min({width, c.station, length - c.station});
                p = p + c.delta * bump((s.lengths[i] - c.station) / support);
            }
            dst.line.push_back(p);
        }
        dst.metrics.kind = src.metrics.kind + 20000;
        dst.metrics.curves = src.metrics.curves;
        return dst;
    }
    const int steps = std::max(2, int(std::ceil(length / 43.)));
    dst.line.push_back(src.line.front());
    for (int i = 1; i < steps; i++) {
        const double at = length * i / steps;
        P p = s.at(at);
        for (const auto& c : centers) {
            const double radius = std::min({width, c.station, length - c.station});
            p = p + c.delta * bump((at - c.station) / radius);
        }
        dst.line.push_back(p);
    }
    dst.line.push_back(src.line.back());
    dst.metrics.kind = src.metrics.kind + 10000;
    dst.metrics.curves = src.metrics.curves;
    return dst;
}
// Re-open the single sharpest bend on an otherwise useful route. A symmetric
// filter on stations smooths the incoming and outgoing tangents. On a turn
// around a building, return some of the apex displacement over a longer
// interval, so that a larger turn radius need not cut through the corner.
PathLine openBend(const PathLine& src, double radius, double restore) {
    PathLine dst;
    StationLine line(src.line);
    const double length = line.lengths.back();
    double worst = 0, center = 0;
    for (double at = 75; at + 75 < length; at += 25) {
        const auto p = line.at(at);
        double theta = angle(p - line.at(at - 70), line.at(at + 70) - p);
        if (theta > worst) {
            worst = theta;
            center = at;
        }
    }
    radius = std::min({radius, center * .6, (length - center) * .6});
    if (radius < 120 || worst < 70 * omega / run)
        return dst;
    auto change = [&](double s) {
        const auto p = line.at(s);
        P v{};
        double weight = 0;
        for (int j = 1; j <= 8; j++) {
            const double frac = j / 8., w = 1. - frac * .72, offset = radius * frac;
            v = v + (line.at(s - offset) + line.at(s + offset) - p * 2) * w;
            weight += 2 * w;
        }
        return v * (1. / weight);
    };
    auto bias = change(center) * restore;
    double span = std::min({3.25 * radius, center, length - center});
    std::vector<double> positions;
    for (auto s : line.lengths)
        if (std::abs(s - center) >= span)
            positions.push_back(s);
    const int count = int(std::ceil(2 * span / 38.));
    for (int i = 0; i <= count; i++)
        positions.push_back(center + span * (2. * i / count - 1));
    std::sort(positions.begin(), positions.end());
    for (double s : positions) {
        if (s >= length - .5)
            continue;
        P p = line.at(s);
        if (std::abs(s - center) < span) {
            double u = std::abs(s - center) / span;
            double falloff = bump(std::max(0., (u - .4) / .6));
            p = p + change(s) * falloff - bias * bump(u);
        }
        if (dst.line.empty() || dist(dst.line.back(), p) > .5)
            dst.line.push_back(p);
    }
    dst.line.push_back(src.line.back());
    dst.metrics.kind = src.metrics.kind + 100000;
    dst.metrics.curves = src.metrics.curves;
    return dst;
}
// Form road bands along the already verified 3-D route. Neighbouring,
// similarly oriented lanes share a crossing. No planar "nearest road" on
// another floor is allowed. Reposition the turns *outside* a crossing.
struct Crossing {
    double start, end;
    P tangent;
};
std::vector<Crossing> crossings(const PathLine& src) {
    std::vector<Crossing> out;
    for (auto pass : src.occupancy) {
        auto length = pass.last - pass.first;
        auto t = pass.axis;
        if (out.empty() || pass.first - out.back().end > 180. ||
            std::abs(dot(unit(out.back().tangent), t)) < .82) {
            out.push_back({pass.first, pass.last, t * length});
        } else {
            auto& v = out.back();
            v.end = pass.last;
            v.tangent = v.tangent + t * (dot(t, v.tangent) < 0 ? -length : length);
        }
    }
    for (auto& group : out)
        group.tangent = unit(group.tangent);
    return out;
}
PathLine straighten(const PathLine& src, const Crossing& road, double strength, double radius) {
    PathLine out;
    StationLine s(src.line);
    double length = s.lengths.back();
    const double l = road.start, r = road.end;
    const double mid = (l + r) * .5;
    if (r - l < 120 || l < 200 || length - r < 200)
        return out;
    auto a = s.at(l), b = s.at(r);
    auto axis = road.tangent;
    // A longitudinal section cannot be solved by projecting it to a point.
    // Compare other topologies there, including off-lane sidewalks.
    const auto alignment = std::abs(dot(unit(b - a), axis));
    if (alignment < .34 || alignment > .89 || std::abs(cross(b - a, axis)) < 100.)
        return out;
    // Stop once the heading is close to normal. Overcorrecting a gentle
    // diagonal produces two gratuitous turns on the sidewalk.
    strength = std::min(strength, 1. - .34 * std::sqrt(1. - alignment * alignment) / alignment);
    if (strength < .06)
        return out;
    const double pre = std::min(l, radius), post = std::min(length - r, radius);
    const double x0 = l - pre, x1 = r + post;
    const int n = std::max(3, int(std::ceil((x1 - x0) / 40.)));
    P center = s.at(mid);
    auto append = [&](P p) {
        if (out.line.empty() || dist(p, out.line.back()) > .5)
            out.line.push_back(p);
    };
    for (size_t i = 0; i < s.lengths.size() && s.lengths[i] < x0 - .5; i++)
        append(src.line[i]);
    for (int j = 0; j <= n; j++) {
        double at = x0 + (x1 - x0) * j / n;
        auto p = s.at(at);
        double correction = dot(p - center, axis);
        if (at < l || at > r) {
            // Quintic Hermite displacement. Match both derivatives at the
            // curb and leave the tangents of the outer approach untouched.
            double t = at < l ? (at - x0) / pre : (x1 - at) / post;
            double value = t * t * t * (10. - 15. * t + 6. * t * t);
            double derivative = t * t * t * (-4. + 7. * t - 3. * t * t);
            double gate = at < l ? l : r;
            double slope = dot(unit(s.at(gate + 20.) - s.at(gate - 20.)), axis);
            correction =
                value * dot((at < l ? a : b) - center, axis) + derivative * slope * (at < l ? pre : -post);
        }
        auto candidate = p - axis * (strength * correction);
        if (!out.line.empty() && dot(candidate - out.line.back(), p - s.at(std::max(0., at - 15.))) < -.01)
            return {};
        append(candidate);
    }
    for (size_t i = 0; i < s.lengths.size(); i++)
        if (s.lengths[i] > x1 + .5)
            append(src.line[i]);
    out.line.front() = src.line.front();
    out.line.back() = src.line.back();
    out.metrics.kind = src.metrics.kind + 1000000;
    out.metrics.curves = src.metrics.curves + 2;
    return out;
}
} // namespace
PathLine alignStreetCrossing(const PathLine& path, double strength) {
    auto bands = crossings(path);
    double skew = 0.;
    PathLine best;
    StationLine s(path.line);
    for (const auto& road : bands) {
        auto delta = s.at(road.end) - s.at(road.start);
        double lateral = std::abs(dot(delta, road.tangent));
        if (lateral <= skew)
            continue;
        auto corrected = straighten(path, road, strength, 1350.);
        if (corrected.line.size() < 2)
            continue;
        skew = lateral;
        best = std::move(corrected);
    }
    return best;
}

// One medial solution is sufficient for a cheap detour comparison.
// The unrestricted solver below keeps its larger search budget.
std::vector<PathLine> groundComparison(Planner& p, const Topology& topology) {
    Guide guide(p, topology);
    const auto seed = guide.solve(.55, 78., true);
    std::vector<PathLine> out;
    if (seed.size() < 2)
        return out;
    for (double amount : {1., .68, .42}) {
        auto line = rounding(seed, amount, topology.kind * 100 + 4);
        ++p.stats.inspected;
        if (!p.sweep(line))
            continue;
        rate(line, p.request);
        if (line.metrics.margin_cm < 76.) {
            auto shifted = offset(line, 1., 1.1);
            if (shifted.line.size() > 1) {
                ++p.stats.inspected;
                if (p.sweep(shifted)) {
                    rate(shifted, p.request);
                    out.push_back(std::move(shifted));
                }
            }
        }
        out.push_back(std::move(line));
        if (out.front().metrics.margin_cm > 56.7 || out.size() >= 2)
            break;
    }
    return out;
}
void Planner::polish(bool local) {
    if (results.empty())
        return;
    const auto count = results.size();
    std::vector<size_t> order(count);
    for (size_t i = 0; i < count; i++)
        order[i] = i;
    std::stable_sort(order.begin(), order.end(),
                     [&](size_t a, size_t b) { return results[a].score < results[b].score; });
    const double best = results[order.front()].score;
    std::unordered_set<u32> seen;
    std::vector<PathLine> alternatives;
    for (auto i : order) {
        auto& path = results[i];
        if (seen.size() >= (local ? 1u : 3u) || path.score > best + 3.)
            break;
        if (!seen.insert(path.metrics.kind).second)
            continue;
        if (path.metrics.length_cm < 350.)
            continue;
        for (auto [strength, width] : {std::pair{1., 1.1}, std::pair{.65, .85}, std::pair{.35, .68}}) {
            auto alt = offset(path, strength, width);
            if (alt.line.size() < 2)
                break;
            auto t = Clock::now();
            ++stats.inspected;
            bool ok = sweep(alt);
            stats.sweep_ms += ms(t);
            if (!ok) {
                ++stats.rejected;
                continue;
            }
            rate(alt, request);
            bool good = alt.metrics.margin_cm >= 70. && alt.score <= path.score;
            if (alt.score <= path.score + .7)
                alternatives.push_back(std::move(alt));
            if (good)
                break;
        }
    }
    for (auto& alt : alternatives)
        results.push_back(std::move(alt));
    // The first displacement can reveal a second bottleneck. Iterate only
    // on the current winning line. Never change a fixed endpoint or force
    // a sharper turn just to gain width in an already open street.
    for (int pass = 0; pass < 2; pass++) {
        auto bestPath = std::min_element(results.begin(), results.end(),
                                         [](auto& a, auto& b) { return a.score < b.score; });
        auto& path = *bestPath;
        if (path.metrics.margin_cm > 80. || path.metrics.length_cm < 400.)
            break;
        auto alt = offset(path, pass == 0 ? .75 : .45, pass == 0 ? .83 : .66);
        if (alt.line.size() < 2)
            break;
        auto t = Clock::now();
        ++stats.inspected;
        const bool ok = sweep(alt);
        stats.sweep_ms += ms(t);
        if (!ok) {
            ++stats.rejected;
            break;
        }
        rate(alt, request);
        if (alt.score + .005 >= path.score || alt.metrics.margin_cm + 1. < path.metrics.margin_cm)
            break;
        results.push_back(std::move(alt));
    }
    for (double width : {570., 390., 350., 580.}) {
        auto index = size_t(std::min_element(results.begin(), results.end(),
                                             [](const auto& a, const auto& b) { return a.score < b.score; }) -
                            results.begin());
        const bool narrow = width == 350. || width == 580.;
        if (results[index].metrics.margin_cm > 78.)
            break;
        if (narrow && (results[index].metrics.margin_cm >= 62. || results[index].metrics.margin_cm < 30.))
            continue;
        auto alt = balance(results[index], field, width, narrow);
        if (alt.line.empty())
            continue;
        auto t = Clock::now();
        ++stats.inspected;
        bool clear = sweep(alt);
        stats.sweep_ms += ms(t);
        if (!clear) {
            ++stats.rejected;
            continue;
        }
        rate(alt, request);
        if (alt.metrics.margin_cm + .5 >= results[index].metrics.margin_cm &&
            alt.score <= results[index].score + .5)
            results.push_back(std::move(alt));
    }
    // Preserve a low-curvature alternative within a small time/road budget.
    // Validation and deduplication are identical for every map location.
    std::vector<size_t> ranked(results.size());
    for (size_t i = 0; i < ranked.size(); i++)
        ranked[i] = i;
    std::stable_sort(ranked.begin(), ranked.end(),
                     [&](size_t i, size_t j) { return results[i].score < results[j].score; });
    if (results[ranked.front()].metrics.peak_turn_deg > 70 * 100 / run) {
        for (size_t k = 0; k < std::min(size_t(local ? 1 : 3), ranked.size()); k++) {
            auto index = ranked[k];
            if (results[index].metrics.length_cm < 650. ||
                results[index].metrics.peak_turn_deg <= 70 * 100 / run)
                continue;
            unsigned attempts = 0;
            for (auto [radius, restore] : {std::pair{510., .95}, std::pair{430., .38}, std::pair{330., 1.02},
                                           std::pair{490., 1.18}, std::pair{410., .72}}) {
                if (local && ++attempts > 3)
                    break;
                auto alt = openBend(results[index], radius, restore);
                if (alt.line.empty())
                    continue;
                auto t = Clock::now();
                ++stats.inspected;
                const bool ok = sweep(alt);
                stats.sweep_ms += ms(t);
                if (!ok) {
                    ++stats.rejected;
                    continue;
                }
                rate(alt, request);
                // Reshaping a corner may transfer its bottleneck to the
                // outside shoulder. Recenter there before rejecting the
                // wider turn or comparing it with an abrupt approach.
                if (cruiseGap(alt) < 55.) {
                    auto balanced = balance(alt, field, 520., true);
                    if (!balanced.line.empty()) {
                        auto before = Clock::now();
                        ++stats.inspected;
                        bool valid = sweep(balanced);
                        stats.sweep_ms += ms(before);
                        if (valid) {
                            rate(balanced, request);
                            if (cruiseGap(balanced) > cruiseGap(alt) + 1. &&
                                balanced.metrics.peak_turn_deg <= alt.metrics.peak_turn_deg + 3. &&
                                balanced.score < alt.score)
                                alt = std::move(balanced);
                        } else
                            ++stats.rejected;
                    }
                }
                auto& original = results[index];
                if (alt.metrics.peak_turn_deg + 1. > original.metrics.peak_turn_deg ||
                    alt.metrics.margin_cm + .5 < std::min(56., original.metrics.margin_cm) ||
                    alt.metrics.road_cm > original.metrics.road_cm + 180. || alt.score > original.score + .6)
                    continue;
                results.push_back(std::move(alt));
            }
        }
        // A predicted drop below run in a bend is an independent comfort cost.
        for (auto& p : results)
            p.score += std::min(1.5, std::max(0., p.metrics.peak_turn_deg - 70 * 100 / run) * .055);
    }
    // Occupancy is a soft preference. Every alternative must still pass the
    // continuous V9 sweep and cannot introduce a walk-speed turn at the curb.
    auto winner = size_t(
        std::min_element(results.begin(), results.end(), [](auto& a, auto& b) { return a.score < b.score; }) -
        results.begin());
    auto bands = crossings(results[winner]);
    // Process from the end: a local change cannot move earlier stations.
    double untouched = results[winner].metrics.length_cm;
    int budget = 18;
    for (auto iter = bands.rbegin(); iter != bands.rend() && budget > 0; ++iter) {
        const auto& road = *iter;
        if (road.end > untouched + .1)
            continue;
        size_t original = winner;
        for (auto [gain, width] : {std::pair{.86, 1360.}, std::pair{.52, 1160.}, std::pair{.30, 870.}}) {
            auto alt = straighten(results[original], road, gain, width);
            if (alt.line.empty())
                continue;
            --budget;
            ++stats.inspected;
            auto t = Clock::now();
            bool clear = sweep(alt);
            stats.sweep_ms += ms(t);
            if (!clear) {
                ++stats.rejected;
                continue;
            }
            rate(alt, request);
            const auto& old = results[winner];
            auto& a = alt.metrics;
            auto& b = old.metrics;
            if (a.margin_cm + .5 < std::min(b.margin_cm, 65.) ||
                cruiseGap(alt) + 1. < std::min(50., cruiseGap(old)) ||
                a.peak_turn_deg > std::max(70. * 100. / run, b.peak_turn_deg + 1.) ||
                alt.lowInLane > old.lowInLane + .001 || a.slow_seconds > b.slow_seconds + .1 ||
                a.lane_seconds > b.lane_seconds + .02 || a.along_cm > b.along_cm + 10. ||
                a.skew_cm >= b.skew_cm - 3. || alt.score >= old.score - .025)
                continue;
            winner = results.size();
            results.push_back(std::move(alt));
            untouched = std::min(untouched, road.start - width);
        }
    }
    // Recheck newly created approach bends. In particular an edge parallel
    // to the lane can become the bottleneck only after straightening.
    if (cruiseGap(results[winner]) < 63.) {
        for (double width : {540., 760., 380.}) {
            auto alt = balance(results[winner], field, width, true);
            if (alt.line.size() < 2)
                break;
            auto t = Clock::now();
            ++stats.inspected;
            const bool safe = sweep(alt);
            stats.sweep_ms += ms(t);
            if (!safe) {
                ++stats.rejected;
                continue;
            }
            rate(alt, request);
            const auto& src = results[winner];
            if (cruiseGap(alt) <= cruiseGap(src) + .75 || alt.metrics.along_cm > src.metrics.along_cm + 8. ||
                alt.metrics.peak_turn_deg > std::max(70. * 100. / run, src.metrics.peak_turn_deg + 1.) ||
                alt.metrics.slow_seconds > src.metrics.slow_seconds + .1 || alt.score > src.score + .4)
                continue;
            results.push_back(std::move(alt));
        }
    }
}
} // namespace sc
