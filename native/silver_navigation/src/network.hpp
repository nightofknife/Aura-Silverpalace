#pragma once
#include "streets.hpp"

namespace sc {
// An oriented edge is the search state: a split is not permission to make a
// U-turn. Only the independently certified turn list can connect two edges.
enum class RoadKind : u32 { side, turn, fork, crossing, block, dense, link };
inline bool secondary(RoadKind k) {
    return k == RoadKind::block || k == RoadKind::dense;
}
struct Socket {
    P p;
    u32 face, first;
    Floor floor() const { return {face, p}; }
};
struct Span {
    u32 from, to;
    RoadKind kind;
    u32 source, area, arm;
    u32 first, count, face, faces, visit, visits;
    double entry, exit, length, room, seconds, radius;
    double lane, road, along, across, skew, terrain;
    double rotation, price; // radians of absolute bend, and static search cost in seconds
};
// Symmetric landmark distances ignore heading restrictions. Rounding the
// undirected minimum edge cost down keeps them a lower bound in either
// direction, even at a fork where reverse approaches have different costs.
constexpr size_t landmarkCount = 16;
using Landmarks = std::array<u32, landmarkCount>;
inline double spanPrice(const Span& a) {
    const double narrow = sqr(std::max(0., 1. - a.room / 112.));
    const double turn = std::max(0., a.seconds - a.length / sprint);
    return a.seconds + .25 * turn + .0034 * a.rotation / rad + 1.65 * sqr(std::max(0., 1. - a.room / 63.)) +
           (.88 * a.road + 1.7 * a.skew + .70 * (a.lane - a.across) + 4. * a.along + a.terrain +
            940. * sqr(std::max(0., 1. - a.room / 60.)) +
            a.length * (.48 * narrow + 4.8 * sqr(std::max(0., 1. - a.room / 73.)))) /
               sprint;
}
struct Passage {
    double first, last;
};
struct Access {
    u32 node, next, gate;
    float cost;
};
constexpr u32 alternatives = 5;
struct NetworkHeader {
    char magic[8];
    uint8_t inputs[32], layer[32];
    u64 world, graph, street, payload;
    u32 nodes, arcs, points, faces, heights, visits, turns, links;
    u32 meshFaces, branches, primary, sockets;
};
static_assert(sizeof(NetworkHeader) == 152 && sizeof(Span) == 160 && sizeof(Socket) == 32 &&
              sizeof(Access) == 16);
struct Network {
    Mapping file;
    NetworkHeader h;
    std::span<const Socket> nodes;
    std::span<const Span> arcs;
    std::span<const P> line;
    std::span<const double> heights;
    std::span<const Passage> lanes;
    std::span<const u32> offsets, faces, turnIndex, turns, lookup;
    std::span<const Access> access;
    std::span<const Landmarks> potentials;
    std::span<const uint8_t> reachability;
    std::vector<u32> inOffset, incoming;
    Lookup grid{1050., {}};
    explicit Network(const Path&, const World&, const Streets&);
    std::span<const Span> out(u32 i) const {
        u32 end = i + 1 < h.nodes ? nodes[i + 1].first : h.arcs;
        return arcs.subspan(nodes[i].first, end - nodes[i].first);
    }
    std::span<const u32> in(u32 i) const {
        return std::span<const u32>(incoming).subspan(inOffset[i], inOffset[i + 1] - inOffset[i]);
    }
    std::span<const u32> neighbours(u32 id) const {
        return turns.subspan(turnIndex[id], turnIndex[id + 1] - turnIndex[id]);
    }
    std::span<const P> points(const Span& arc) const { return line.subspan(arc.first, arc.count); }
    std::span<const Access> labels(u32 face, bool tail) const {
        const u32 i = face + (tail ? h.meshFaces : 0);
        return access.subspan(lookup[i], lookup[i + 1] - lookup[i]);
    }
};
// Include counts, payload, and environment bindings, excluding this checksum.
inline u64 networkDigest(std::span<std::byte> file) {
    return checksum(file.first(offsetof(NetworkHeader, payload))) ^
           checksum(file.subspan(offsetof(NetworkHeader, nodes)));
}
void buildNetwork(const Path& directory, const Path& raw, const Path& output);
std::vector<P> roundAccess(const std::vector<P>& pts, double amount);
bool planNetwork(Planner& planner);
} // namespace sc
