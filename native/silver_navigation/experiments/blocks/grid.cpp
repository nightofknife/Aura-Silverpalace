// Sample the actual Detour floors inside a study window. This builds only
// proposal/coverage neighbours. Final curves require both native sweeps.
#include "streets.hpp"
#include <iostream>

using namespace sc;
namespace {
struct Cell {
    Floor f;
    double room;
    u32 next[4] = {nil, nil, nil, nil};
};
bool link(const World& w, Field& field, const Cell& a, const Cell& b) {
    auto u = a.f, v = b.f;
    if (std::abs(v.p.z - u.p.z) > step + dist(u.p, v.p) * .7 || !w.visible(u, v) || !w.visible(v, u))
        return false;
    auto cost = w.price(u.p, v.p, 20.);
    if (cost.lane || cost.terrain > 50.)
        return false;
    double prev = u.p.z;
    for (int k = 1; k <= 3; k++) {
        auto q = lerp(u.p, v.p, k / 4.);
        Floor hit;
        if (w.locate(q, 0, hit) || std::abs(prev - hit.p.z) > step || field.room(hit.id, hit.p) < 25.)
            return false;
        prev = hit.p.z;
    }
    return std::abs(v.p.z - prev) <= step;
}
template <class T> void put(std::ofstream& out, const T& x) {
    out.write(reinterpret_cast<const char*>(&x), sizeof(x));
}
} // namespace
int main(int argc, char** argv) try {
    ensure(argc == 8, "sc_block_grid map output xmin ymin xmax ymax step_cm");
    Planner p(std::filesystem::u8path(argv[1]));
    const auto& w = p.w;
    int x0 = std::stoi(argv[3]), y0 = std::stoi(argv[4]), x1 = std::stoi(argv[5]), y1 = std::stoi(argv[6]),
        d = std::stoi(argv[7]);
    ensure(d >= 25 && d <= 200 && x0 < x1 && y0 < y1 && x1 - x0 <= 300000 && y1 - y0 <= 300000, "bad window");
    std::vector<Cell> cells;
    const int width = 1 + (x1 - x0 - 1) / d;
    std::vector<u32> off{0};
    // Query all decks, independent of the starting Z. Keep distinct surfaces
    // at the same XY and store links by vertex ID rather than by XY.
    for (int j = 0, y = y0; y < y1; y += d, ++j) {
        if (!(j % 32))
            p.field.reset();
        for (int i = 0, x = x0; x < x1; x += d, ++i) {
            auto pos = xyz({x + d * .373, y + d * .417, 32000.});
            const float extent[3] = {.01f, 2000.f, .01f};
            dtPolyRef refs[256];
            int n = 0;
            auto st = w.query->queryPolygons(pos.data(), extent, &w.filter, refs, &n, 256);
            ensure(dtStatusSucceed(st) && n < 256, "surface query failed");
            for (int k = 0; k < n; k++) {
                auto id = w.id(refs[k]);
                P q = cm(pos.data());
                if (id == nil || !w.height(id, q))
                    continue;
                bool lane = false;
                w.road(q, &lane);
                if (lane)
                    continue;
                double room = p.field.room(id, q);
                if (room < 25.)
                    continue;
                bool duplicate = false;
                for (auto l = off.back(); l < cells.size(); l++)
                    if (std::abs(cells[l].f.p.z - q.z) < .5)
                        duplicate = true;
                if (duplicate)
                    continue;
                Cell cell{{id, q}, room};
                for (int s = 0; s < 4; s++) {
                    int dx[] = {-1, -1, 0, 1};
                    if (i + dx[s] < 0 || i + dx[s] >= width || (!j && s))
                        continue;
                    auto slot = (j - (s ? 1 : 0)) * width + i + dx[s];
                    for (auto z = off[slot]; z < off[slot + 1]; z++) {
                        if (link(w, p.field, cell, cells[z])) {
                            cell.next[s] = z;
                            break;
                        }
                    }
                }
                cells.push_back(cell);
            }
            off.push_back(u32(cells.size()));
        }
    }
    std::ofstream dst(std::filesystem::u8path(argv[2]), std::ios::binary);
    dst.exceptions(std::ios::badbit | std::ios::failbit);
    dst.write(w.revision.data(), 64);
    for (int x : {x0, y0, x1, y1, d})
        put(dst, x);
    for (auto& c : cells) {
        put(dst, c.f.p);
        put(dst, c.room);
        put(dst, w.faces[c.f.id].ref);
        put(dst, c.next);
    }
    std::cout << cells.size() << " samples\n";
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << "\n";
    return 1;
}
