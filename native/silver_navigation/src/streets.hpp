#pragma once
#include "nav.hpp"

namespace sc {
// The loaded controller reserves 8% of its nominal turn rate for tracking.
// A small extra margin also covers station interpolation at the joins.
constexpr double streetRadius = 450.;
// Extra room on the capsule-eroded ground. Only retained, swept street
// curves may use the narrow allowance away from the query endpoints.
constexpr double streetRoom = 56.7, narrowRoom = 25.;
enum class Track : u32 { sidewalk, junction, early, crossing, plaza, access, count };
constexpr u32 trackCount = u32(Track::count);
struct StreetNode {
    P p;
    u32 face, strip, side, socket;
    double gap;
    Floor floor() const { return {face, p}; }
};
struct StreetArc {
    u32 from, to, first, count, witness, faces, hub;
    Track type;
    float length, entry, exit, room, radius, seconds, lane, road, skew, along, cross, ground;
};
struct StreetHeader {
    char magic[8];
    uint8_t inputs[32];
    u64 worldHash, graphHash, payloadHash;
    u32 nodes, arcs, points, faces, strips, hubs, step, early;
};
static_assert(sizeof(StreetNode) == 48 && sizeof(StreetArc) == 80 && sizeof(StreetHeader) == 96);
struct Streets {
    Mapping file;
    StreetHeader header{};
    std::span<const StreetNode> nodes;
    std::span<const StreetArc> arcs;
    std::span<const P> points;
    std::span<const u32> witness, offsets;
    Lookup grid{1200., {}};
    explicit Streets(const World&, const Path&);
    std::span<const StreetArc> out(u32 i) const {
        return arcs.subspan(offsets[i], offsets[i + 1] - offsets[i]);
    }
    std::span<const P> middle(const StreetArc& a) const { return points.subspan(a.first, a.count); }
};
inline u64 graphDigest(const World& w) {
    ensure(w.storage != nullptr, "missing base graph");
    Reader reader{w.storage->bytes()};
    return reader.take<GraphHeader>(1)[0].graphHash;
}
void rateSweptLine(PathLine&, const sc_request&);
PathLine alignStreetCrossing(const PathLine&, double);
std::vector<PathLine> groundComparison(Planner&, const Topology&);
std::vector<PathLine> plazaCurves(Planner&);
void bakeStreets(const Path&, u32 workers, const Path& review = {});
bool planStreet(Planner&);
} // namespace sc
