#include "guide.hpp"
namespace sc {
namespace {
double loss(double gap, double preferred) {
    return 6 * sqr(std::max(0., 1 - gap / preferred)) + .15 * sqr(std::max(0., 1 - gap / 300.));
}
double steering(P a, P b, P c) {
    const double t = angle(b - a, c - b);
    const double tight = 1. - sat(std::min(dist(a, b), dist(b, c)) / 380);
    return (30 + 75 * tight) * t * t;
}
} // namespace
Guide::Guide(Planner& s, const Topology& t) : owner(s), w(s.w), topology(t) {
    const auto origin = s.start.p, end = s.goal.p;
    rows.reserve(t.edges.size() + 2);
    auto add = [&](Floor a) {
        const auto index = u32(rows.size());
        rows.push_back({a, {a.p, a.p}, nil, {{a.p, s.field.room(a.id, a.p), w.road(a.p), index}}, {}});
    };
    add(s.start);
    for (auto k : t.edges) {
        auto a = w.graph.gate[k];
        const u32 face = w.from[k];
        const auto [u, v] = w.portal(k);
        auto near = s.field.nearWalls(face);
        Row row{{face, a.point()}, {u, v}, k, {}, {}};
        auto axis = v - u;
        const double span = len(axis);
        // Cache a one-dimensional Lipschitz profile instead of scanning all
        // walls at every trial crossing. This never replaces the final sweep.
        row.clearance = w.graph.profile(k);
        auto sample = [&](P p) {
            if (!row.samples.empty() && dist(p, row.samples.front().p) < .1)
                return;
            w.height(face, p);
            row.samples.push_back({p, Field::room(near, p), w.road(p), u32(rows.size())});
        };
        sample(a.point());
        const int n = std::clamp(int(std::ceil(span / 85.)), 2, 30);
        for (int i = 0; i < n; i++)
            sample(lerp(u, v, (i + .5) / n));
        // A straight crossing of a large square need not visit a graph node.
        double det = cross(end - origin, axis);
        if (std::abs(det) > 1.e-7) {
            double x = cross(u - origin, end - origin) / det;
            if (x > .002 && x < .998)
                sample(lerp(u, v, x));
        }
        if (span > 300)
            for (double inset : {55., 110.}) {
                sample(lerp(u, v, inset / span));
                sample(lerp(v, u, inset / span));
            }
        rows.push_back(std::move(row));
    }
    add(s.goal);
}
// Check the ordered portal string, not just visibility in a 2D distance field.
bool Guide::passage(const Point& a, const Point& b, double inset, double& tight) const {
    tight = std::min(a.gap, b.gap);
    double prev = 0;
    P d = b.p - a.p;
    for (u32 k = a.gate + 1; k < b.gate; k++) {
        const Row& row = rows[k];
        const auto [x, y] = row.portal;
        auto axis = y - x;
        const double det = cross(d, axis);
        if (std::abs(det) < .000001)
            return false;
        double t = cross(x - a.p, axis) / det, u = cross(x - a.p, d) / det;
        if (t + 1.e-7 < prev || t > 1.0000001 || u < -.000001 || u > 1.000001)
            return false;
        prev = t;
        auto f = sat(u) * double(row.clearance.size() - 1);
        size_t idx = std::min(size_t(f), row.clearance.size() - 2);
        const double left = row.clearance[idx] * .01, right = row.clearance[idx + 1] * .01,
                     fraction = f - double(idx);
        const double length = w.graph.gate[row.side].span / double(row.clearance.size() - 1);
        const double minGap = std::min(inset, .78 * row.samples.front().gap);
        if (std::min(left + fraction * length, right + (1 - fraction) * length) + .01 < minGap)
            return false;
        double room = left + fraction * (right - left);
        if (std::max(left - fraction * length, right - (1 - fraction) * length) < minGap + .01)
            room = owner.field.room(row.start.id, lerp(x, y, u));
        if (room + 1.e-5 < minGap)
            return false;
        tight = std::min(tight, room);
    }
    return true;
}
std::vector<P> Guide::pull(const std::vector<Point>& points, double lane, double inset) const {
    auto t = Clock::now();
    const size_t n = points.size();
    std::vector<double> best(n, inf);
    std::vector<size_t> prev(n);
    best.front() = 0;
    for (size_t i = 0; i + 1 < n; i++) {
        const Point& a = points[i];
        for (size_t j = i + 1; j < n && j <= i + 90; j++) {
            const Point& b = points[j];
            double length = dist(a.p, b.p);
            if (best[i] + length + 47. >= best[j])
                continue;
            double tight;
            if (!passage(a, b, inset, tight))
                continue;
            auto cost = w.price(a.p, b.p, 105.);
            double penalty = loss(tight, inset) * std::min(length, 200.);
            double turn = i ? steering(points[prev[i]].p, a.p, b.p) : 0;
            double score = best[i] + length +
                           lane * (cost.road + (topology.kind == 1 ? 2.5 * cost.skew : 0.)) + cost.terrain +
                           penalty + turn + 47.;
            if (score < best[j]) {
                prev[j] = i;
                best[j] = score;
            }
        }
    }
    std::vector<Point> line;
    for (size_t i = n - 1; i; i = prev[i])
        line.push_back(points[i]);
    line.push_back(points[0]);
    std::reverse(line.begin(), line.end());
    // Adjust each surviving support point along its portal without changing
    // floors. A bend needs enough tangent distance on BOTH sides.
    for (int round = 0; round < 3; round++) {
        for (size_t p = 1; p + 1 < line.size(); p++) {
            auto i = (round & 1) ? line.size() - p - 1 : p;
            const auto& left = line[i - 1];
            const auto& right = line[i + 1];
            auto pick = line[i];
            double value = inf;
            for (auto& q : rows[pick.gate].samples) {
                double da, db;
                if (!passage(left, q, inset, da) || !passage(q, right, inset, db))
                    continue;
                const auto la = w.price(left.p, q.p, 115), lb = w.price(q.p, right.p, 115);
                auto cost = dist(left.p, q.p) + dist(q.p, right.p) + lane * (la.road + lb.road) + la.terrain +
                            lb.terrain + 180. * loss(q.gap, inset) + 120. * loss(std::min(da, db), inset) +
                            steering(left.p, q.p, right.p);
                if (i >= 2)
                    cost += .55 * steering(line[i - 2].p, left.p, q.p);
                if (i + 2 < line.size())
                    cost += .55 * steering(q.p, right.p, line[i + 2].p);
                if (cost < value) {
                    value = cost;
                    pick = q;
                }
            }
            line[i] = pick;
        }
    }
    std::vector<P> out{line.front().p};
    for (size_t i = 1; i + 1 < line.size(); i++)
        if (dist(out.back(), line[i].p) > 1. && dist(line[i].p, line.back().p) > 1.)
            out.push_back(line[i].p);
    out.push_back(line.back().p);
    owner.stats.refine_ms += ms(t);
    return out;
}
// A narrow DAG along one topological corridor: one time/sidewalk label per
// portal sample. The global search has already compared alternate streets.
std::vector<P> Guide::solve(double lane, double inset, bool ridge) {
    std::vector<Point> path(rows.size());
    if (ridge) {
        for (size_t i = 0; i < rows.size(); i++)
            path[i] = rows[i].samples.front();
    } else {
        std::vector<std::vector<u32>> parent(rows.size());
        std::vector<double> prior{0};
        for (size_t i = 1; i < rows.size(); i++) {
            auto& a = rows[i - 1].samples;
            auto& b = rows[i].samples;
            std::vector<double> next(b.size(), inf);
            parent[i].resize(b.size());
            for (u32 j = 0; j < b.size(); j++) {
                const auto& q = b[j];
                const double bias = loss(q.gap, inset);
                for (u32 k = 0; k < a.size(); k++) {
                    const auto& p = a[k];
                    const double d = dist(p.p, q.p);
                    if (prior[k] + d >= next[j])
                        continue;
                    double road = lane * .25 * (p.road + q.road + 2 * w.road(lerp(p.p, q.p, .5)));
                    double turn = i > 1 ? steering(rows[i - 2].samples[parent[i - 1][k]].p, p.p, q.p) : 0;
                    double cost = prior[k] + d * (1. + road) + bias * (std::min(250., d) + 45.) + turn * .50 +
                                  w.terrain(p.p, q.p);
                    if (cost < next[j]) {
                        parent[i][j] = k;
                        next[j] = cost;
                    }
                }
            }
            prior.swap(next);
        }
        u32 k = 0;
        for (size_t i = rows.size(); i-- > 0;) {
            path[i] = rows[i].samples[k];
            if (i)
                k = parent[i][k];
        }
    }
    return pull(path, lane, inset);
}
std::vector<P> Guide::templateLine() const {
    if (topology.shortcuts.empty())
        return {};
    std::vector<P> out{owner.start.p};
    size_t index = 0;
    auto add = [&](P p) {
        if (dist(out.back(), p) > 1.)
            out.push_back(p);
    };
    for (auto n : topology.shortcuts) {
        auto& c = w.graph.links[n];
        while (index < topology.edges.size() && topology.edges[index] != w.graph.seq[c.first])
            add(w.graph.gate[topology.edges[index++]].point());
        if (index >= topology.edges.size())
            return {};
        for (auto k : w.graph.knots.subspan(c.curveFirst, c.curveCount))
            add(k.point());
        add(w.graph.gate[c.exit].point());
        index += c.count;
    }
    while (index < topology.edges.size())
        add(w.graph.gate[topology.edges[index++]].point());
    add(owner.goal.p);
    out.back() = owner.goal.p;
    return out;
}
} // namespace sc
