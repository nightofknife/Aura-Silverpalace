#include "nav.hpp"
namespace sc {
namespace {
// The line is checked with both the walk query and an unbroken ray in the
// navigation surface. A point that can slide around a corner is insufficient.
bool advance(
    const World& w, dtNavMeshQuery& query, Floor& floor, P point, History& past, std::vector<u32>* out) {
    const auto x = xyz(floor.p), y = xyz(point);
    const auto ref = w.faces[floor.id].ref;
    float hit[3];
    dtPolyRef touched[32];
    int n = 0;
    auto st = query.moveAlongSurface(ref, x.data(), y.data(), &w.filter, hit, touched, &n, 32);
    if (dtStatusFailed(st) || n == 0 || n >= 32 || dist(cm(hit), point) > .1)
        return false;
    const u32 next = w.id(touched[n - 1]);
    if (next == nil)
        return false;
    if (n > 1) {
        if (!w.visible(floor, {next, point}))
            return false;
        for (int i = 1; i < n; i++) {
            auto from = w.id(touched[i - 1]), to = w.id(touched[i]);
            if (from == nil || to == nil || w.arc(from, to) == nil)
                return false;
        }
    }
    if (!w.height(next, point) || !past.advance(w, point))
        return false;
    floor = {next, point};
    if (out)
        for (int i = 1; i < n; i++)
            if (out->back() != touched[i])
                out->push_back(touched[i]);
    return true;
}
} // namespace
// Re-query actual detail heights at <=20 cm intervals. Unlike linearly
// interpolated endpoints, these correctly represent ramps and steps.
bool Planner::sweep(PathLine& result) {
    auto& line = result.line;
    if (line.size() < 2 || dist(start.p, line.front()) > .1 || dist(goal.p, line.back()) > .1)
        return false;
    auto& m = result.metrics;
    m.margin_cm = reach;
    auto last = start;
    History past(last.p);
    result.corridor.push_back(w.faces[start.id].ref);
    result.offsets.push_back(0);
    for (size_t k = 1; k < line.size(); k++) {
        auto a = last.p, b = line[k];
        double d = dist(a, b);
        if (!valid(b) || d > 1.e6 || (d < .01 && line.size() > 2))
            return false;
        const int n = std::max(1, int(std::ceil(d / 20.)));
        result.heights.push_back(a.z);
        for (int i = 1; i <= n; ++i) {
            auto prev = last.p;
            P q = lerp(a, b, double(i) / n);
            q.z = prev.z;
            if (!advance(w, scratch, last, q, past, &result.corridor))
                return false;
            result.heights.push_back(last.p.z);
            auto c = w.price(prev, last.p);
            m.road_cm += c.lane;
            m.road_cost_cm += c.road;
            m.along_cm += c.parallel;
            m.across_cm += c.across;
            m.skew_cm += c.skew;
            if (c.lane > 0)
                result.occupancy.push_back({past.along - c.lane, past.along, c.tangent});
            m.terrain_cost_cm += c.terrain;
            // Query all walls on the current floor. A wall distance along a
            // segment is 1-Lipschitz. Extra samples are cheap near tight edges.
            auto walls = field.nearWalls(last.id);
            double gap = Field::room(walls, last.p), r = dist(prev, last.p);
            if (gap < 108.) {
                for (const auto& wall : walls) {
                    if (wall.distance2(last.p) > sqr(gap + .00001))
                        continue;
                    const P dir{wall.dx, wall.dy, 0};
                    const P v = last.p - P{wall.x, wall.y, last.p.z};
                    const auto normal = unit(v - dir * sat(dot(v, dir) / dot(dir, dir)));
                    result.tight.push_back({normal, past.along, gap, last.id, last.p});
                    break;
                }
            }
            m.margin_cm = std::min(m.margin_cm, gap);
            if (gap - r < m.margin_cm) {
                for (int j = 1; j <= 3; j++)
                    m.margin_cm =
                        std::min(m.margin_cm, Field::room(walls, lerp(prev, last.p, j * .25), m.margin_cm));
            }
        }
        result.offsets.push_back(u32(result.heights.size()));
        line[k].z = last.p.z;
        m.length_cm += d;
    }
    if (std::abs(last.p.z - goal.p.z) > .5)
        return false;
    if (last.id != goal.id) {
        if (w.arc(last.id, goal.id) == nil)
            return false;
        result.corridor.push_back(w.faces[goal.id].ref);
    }
    line.back() = goal.p;
    result.heights.back() = goal.p.z;
    m.vertices = u32(line.size());
    m.faces = u32(result.corridor.size());
    m.samples = u32(result.heights.size());
    return true;
}
// A second, independent sample lattice checks that V9 can reconstruct the
// returned route at 25 cm from its actual preceding floor, including seams.
bool Planner::profile(const PathLine& route) const {
    const auto& line = route.line;
    const std::unordered_set<u32> allowed(route.corridor.begin(), route.corridor.end());
    History h(line.front());
    for (size_t i = 1; i < line.size(); i++) {
        P a = line[i - 1], b = line[i];
        const auto n = std::max(1, int(std::ceil(dist(a, b) / 25)));
        for (int j = 1; j <= n; j++) {
            P p = lerp(a, b, double(j) / n);
            p.z = h.prev.back().z;
            Floor f;
            if (w.locate(p, 0, f) != SC_OK || !allowed.contains(w.faces[f.id].ref))
                return false;
            if (j == n && std::abs(f.p.z - b.z) > .5)
                return false;
            p.z = j == n ? b.z : f.p.z;
            if (!h.advance(w, p))
                return false;
        }
    }
    return true;
}
bool Planner::validate(const PathLine& result, std::span<const P> samples, sc_audit& audit) {
    error.clear();
    auto last = start;
    History past(last.p);
    audit = {};
    audit.slack_cm = reach;
    audit.clearance_cm = reach;
    auto fail = [&](const char* why) {
        error = why;
        audit.fault_sample = audit.samples;
        return false;
    };
    for (auto b : samples) {
        P a = last.p;
        const double d = dist(a, b);
        if (!valid(b) || d > 80.)
            return fail("sample spacing");
        if (!advance(w, scratch, last, b, past, nullptr))
            return fail("wall or step");
        if (std::abs(b.z - last.p.z) > 45.)
            return fail("floor");
        auto walls = field.nearWalls(last.id);
        int n = std::max(1, int(std::ceil(d / 5.)));
        for (int i = 1; i <= n; i++) {
            const double gap = Field::room(walls, lerp(a, last.p, double(i) / n));
            audit.clearance_cm = std::min(audit.clearance_cm, gap);
            audit.slack_cm = std::min(audit.slack_cm, gap - d / 3);
        }
        const auto cost = w.price(a, last.p);
        audit.lane_cm += cost.lane;
        audit.along_cm += cost.parallel;
        audit.across_cm += cost.across;
        audit.skew_cm += cost.skew;
        audit.road_cost_cm += cost.road;
        audit.terrain_cm += cost.terrain;
        audit.length_cm += d;
        ++audit.samples;
    }
    if (dist(last.p, goal.p) > 35.01 || std::abs(last.p.z - goal.p.z) > 40.01)
        return fail("goal");
    auto ref = w.faces[last.id].ref;
    if (std::find(result.corridor.begin(), result.corridor.end(), ref) == result.corridor.end())
        return fail("arrival outside corridor");
    audit.fault_sample = nil;
    return true;
}
} // namespace sc
