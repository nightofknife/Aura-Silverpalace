#include "nav.hpp"
namespace sc {
void Lookup::put(u32 id, P a, P b, double pad) {
    ensure(valid(a) && valid(b) && dist(a, b) < 50000, "invalid map interval");
    const int x = cell(std::max(a.x, b.x) + pad), y = cell(std::max(a.y, b.y) + pad);
    for (int i = cell(std::min(a.x, b.x) - pad); i <= x; i++)
        for (int j = cell(std::min(a.y, b.y) - pad); j <= y; j++)
            cells[key(i, j)].push_back(id);
}
std::span<const u32> Lookup::at(P p) const {
    auto it = cells.find(key(cell(p.x), cell(p.y)));
    if (it == cells.end())
        return {};
    return it->second;
}
double World::road(P p, bool* inside, P* axis) const {
    double best = 410 * 410;
    P tangent{};
    for (auto i : laneIndex.at(p)) {
        const auto& l = lanes[i];
        const auto v = p - l.a;
        double t = sat(dot(v, l.d) / dot(l.d, l.d));
        auto off = v - l.d * t;
        if (std::abs(off.z) <= 100 && dot(off, off) < best) {
            best = dot(off, off);
            tangent = l.d;
        }
    }
    if (inside)
        *inside = best <= 200 * 200;
    if (axis)
        *axis = unit(tangent);
    double u = 1 - std::sqrt(best) / 410;
    return 2.4 * u * u * (3 - 2 * u);
}
double World::terrain(P a, P b) const {
    auto d = b - a;
    int n = int(std::ceil(std::max(std::abs(d.x), std::abs(d.y)) / 480.));
    const double length = len(d), pad = meta.pad;
    double total = 0;
    struct Interval {
        double lo, hi, density;
    };
    std::vector<Interval> intersections;
    for (int j = 0; j < n; ++j) {
        intersections.clear();
        for (auto i : lipIndex.at(a + d * ((j + .5) / n))) {
            const auto& l = lips[i];
            const auto v = a - l.a;
            double s = dot(v, l.u), ds = dot(d, l.u), u = cross(v, l.u), du = cross(d, l.u);
            double lo = double(j) / n, hi = double(j + 1) / n;
            auto clip = [&](double f, double df, double lb, double ub) {
                if (std::abs(df) < 1e-9)
                    return f >= lb && f <= ub;
                double p = (lb - f) / df, q = (ub - f) / df;
                lo = std::max(lo, std::min(p, q));
                hi = std::min(hi, std::max(p, q));
                return lo < hi;
            };
            if (!clip(u, du, -pad, pad) || !clip(s, ds, -pad, l.size + pad) ||
                !clip(v.z - s * l.u.z, d.z - ds * l.u.z, -l.rise - 30, 30))
                continue;
            const double outward = std::max(0., -du / length);
            intersections.push_back({lo, hi, l.compound ? 4 + 9 * outward : 2 + 2 * outward});
        }
        if (intersections.empty())
            continue;
        double left = double(j) / n, right = double(j + 1) / n;
        while (left < right) {
            double next = right, peak = 0;
            for (auto c : intersections) {
                if (c.lo > left)
                    next = std::min(next, c.lo);
                else if (c.hi > left) {
                    next = std::min(next, c.hi);
                    peak = std::max(peak, c.density);
                }
            }
            total += peak * (next - left);
            left = next;
        }
    }
    return total * length;
}
Cost World::price(P a, P b, double stride) const {
    Cost cost{};
    auto d = b - a;
    auto lenXY = len(d);
    int n = int(std::ceil(lenXY / stride));
    for (int i = 0; i < n; i++) {
        bool lane = false;
        P axis{};
        cost.road += road(a + d * ((i + .5) / n), &lane, &axis) * (lenXY / n);
        if (lane) {
            cost.lane += lenXY / n;
            const double cosine = std::abs(dot(d, axis)) / lenXY;
            cost.skew += sqr(cosine) * lenXY / n;
            if (cosine >= .8660254037844386)
                cost.parallel += lenXY / n;
            if (cosine <= .5)
                cost.across += lenXY / n;
            cost.tangent = axis;
        }
    }
    cost.terrain = terrain(a, b);
    return cost;
}
// Use only connected wall intervals on this floor. This is also the exact
// fallback at query time near any obstacle or small graded transition.
void Neighbours::collect(const World& w, u32 id) {
    auto p = w.center(id);
    double x0 = p.x, x1 = p.x, y0 = p.y, y1 = p.y;
    const dtMeshTile* t;
    const dtPoly* poly;
    w.mesh->getTileAndPolyByRefUnsafe(w.faces[id].ref, &t, &poly);
    for (int i = 0; i < poly->vertCount; i++) {
        auto q = cm(t->verts + 3 * poly->verts[i]);
        x0 = std::min(x0, q.x);
        x1 = std::max(x1, q.x);
        y0 = std::min(y0, q.y);
        y1 = std::max(y1, q.y);
    }
    x0 -= reach;
    x1 += reach;
    y0 -= reach;
    y1 += reach;
    auto outside = [&](double ax, double ay, double bx, double by) {
        return (ax < x0 && bx < x0) || (ax > x1 && bx > x1) || (ay < y0 && by < y0) || (ay > y1 && by > y1);
    };
    if (!++generation) {
        std::fill(marks.begin(), marks.end(), 0);
        ++generation;
    }
    nearby.clear();
    todo.clear();
    marks[id] = generation;
    todo.push_back(id);
    for (size_t j = 0; j < todo.size(); j++) {
        const auto i = todo[j];
        for (auto n = w.wallOffsets[i]; n < w.wallOffsets[i + 1]; ++n) {
            auto a = w.walls[n];
            if (!outside(a.x, a.y, double(a.x) + a.dx, double(a.y) + a.dy))
                nearby.push_back(a);
        }
        for (auto k = w.faces[i].begin; k < w.end(i); k++) {
            auto next = w.edges[k].to;
            if (marks[next] == generation)
                continue;
            auto [a, b] = w.portal(k);
            if (outside(a.x, a.y, b.x, b.y))
                continue;
            marks[next] = generation;
            todo.push_back(next);
        }
    }
}
std::span<const Wall> Field::nearWalls(u32 id) {
    auto [it, load] = local.try_emplace(id);
    if (load) {
        work.collect(w, id);
        it->second = work.nearby;
    }
    return it->second;
}
double Field::room(std::span<const Wall> walls, P p, double cap) {
    double r = cap * cap;
    for (auto& segment : walls)
        r = std::min(r, segment.distance2(p));
    return std::sqrt(r);
}
bool World::contact(P a, P b, std::span<const P> history) const {
    P delta = b - a;
    for (auto& l : contacts) {
        P n{l.nx, l.ny, 0};
        double du = dot(n, delta);
        if (du <= .000001)
            continue;
        double u = dot(n, a - l.a);
        if (u > .00001 || u + du <= .00001)
            continue;
        double f = std::max(0., -u / du), s = cross(n, a - l.a + delta * f);
        if (s < -.0001 || s > l.size + .0001)
            continue;
        double cap = l.a.z + s * l.slope;
        auto lower = [&](double z) {
            return cap - z >= std::max(l.lo * .5, l.lo - 40) && cap - z <= l.hi + 40;
        };
        if (lower(a.z + f * delta.z) || (len(delta) <= 80 && lower(a.z)))
            return true;
        double last = u;
        for (auto it = history.rbegin(); it != history.rend(); it++) {
            double dep = dot(*it - l.a, n);
            if (dep > last + .001 || dep < -84.01)
                break;
            if (dep < u - .001 && lower(it->z))
                return true;
            last = dep;
        }
    }
    return false;
}
bool History::advance(const World& w, P p) {
    auto a = prev.back();
    const double size = dist(a, p);
    if (!valid(p) || std::abs(p.z - a.z) > std::max(step, size) + .01 || w.contact(a, p, prev))
        return false;
    if (size == 0 && p.z == a.z)
        return true;
    along += size;
    for (size_t i = prev.size(); i > 0 && along - stations[i - 1] <= step + .01; --i)
        if (std::abs(p.z - prev[i - 1].z) > step + .01)
            return false;
    while (!prev.empty() && (along - stations.front() > 84.01 || prev.size() >= 64)) {
        prev.erase(prev.begin());
        stations.erase(stations.begin());
    }
    prev.push_back(p);
    stations.push_back(along);
    return true;
}
} // namespace sc
