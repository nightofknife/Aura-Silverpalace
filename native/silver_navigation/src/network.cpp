#include "network.hpp"

namespace sc {
Network::Network(const Path& path, const World& w, const Streets& streets) : file(path) {
    Reader reader{file.bytes()};
    h = reader.take<NetworkHeader>(1)[0];
    ensure(std::memcmp(h.magic, "SCNWK003", 8) == 0 && !std::memcmp(h.inputs, w.meta.inputs, 32) &&
               h.world == w.hash && h.graph == graphDigest(w) && h.street == streets.header.payloadHash &&
               h.meshFaces == w.meta.faces && h.nodes && h.arcs && h.points && h.sockets == alternatives &&
               h.payload == networkDigest(file.bytes()),
           "network layout, checksum or map mismatch");
    nodes = reader.take<Socket>(h.nodes);
    arcs = reader.take<Span>(h.arcs);
    line = reader.take<P>(h.points);
    heights = reader.take<double>(h.heights);
    lanes = reader.take<Passage>(h.visits);
    offsets = reader.take<u32>(h.points);
    faces = reader.take<u32>(h.faces);
    turnIndex = reader.take<u32>(size_t(h.arcs) + 1);
    turns = reader.take<u32>(h.turns);
    lookup = reader.take<u32>(2ull * h.meshFaces + 1);
    access = reader.take<Access>(h.links);
    potentials = reader.take<Landmarks>(h.nodes);
    reachability = reader.take<uint8_t>(h.arcs);
    ensure(reader.left.empty() && nodes[0].first == 0 && lookup.front() == 0 && lookup.back() == h.links &&
               turnIndex.front() == 0 && turnIndex.back() == h.turns && offsets.front() == 0 &&
               offsets.back() == h.heights,
           "network array bounds");
    inOffset.resize(size_t(h.nodes) + 1);
    incoming.resize(h.arcs);
    for (u32 i = 0; i < h.nodes; i++) {
        auto n = nodes[i];
        ensure(valid(n.p) && n.face < h.meshFaces && n.first <= h.arcs &&
                   (!i || n.first >= nodes[i - 1].first),
               "network socket bounds");
        grid.put(i, n.p, n.p, 0.);
    }
    for (u32 i = 0; i < h.arcs; i++) {
        auto& a = arcs[i];
        ensure(a.from < h.nodes && a.to < h.nodes && a.from != a.to && nodes[a.from].first <= i &&
                   (a.from + 1 == h.nodes || nodes[a.from + 1].first > i) && a.kind <= RoadKind::link &&
                   a.count > 1 && size_t(a.first) + a.count <= h.points && a.faces &&
                   size_t(a.face) + a.faces <= h.faces && size_t(a.visit) + a.visits <= h.visits &&
                   turnIndex[i] <= turnIndex[i + 1] && turnIndex[i + 1] <= h.turns && a.length > 0. &&
                   std::isfinite(a.length) && a.room >= 0. && a.seconds > 0.,
               "network edge bounds");
        ensure(reachability[i] <= 3 && a.rotation >= 0. && a.price >= a.length / sprint - 1.e-8 &&
                   std::isfinite(a.price),
               "network price bounds");
        ++inOffset[a.to + 1];
        const auto p = points(a);
        ensure(dist(p.front(), nodes[a.from].p) < .01 && dist(p.back(), nodes[a.to].p) < .01 &&
                   faces[a.face] == w.faces[nodes[a.from].face].ref &&
                   faces[a.face + a.faces - 1] == w.faces[nodes[a.to].face].ref,
               "network edge terminals");
        for (u32 k = a.first; k + 1 < a.first + a.count; k++)
            ensure(offsets[k + 1] >= offsets[k] + 2 && offsets[k + 1] <= h.heights, "network profile length");
        for (u32 j : neighbours(i))
            ensure(j < h.arcs && arcs[j].from == a.to && arcs[j].to != a.from, "network transition");
    }
    for (u32 i = 0; i < h.nodes; ++i)
        inOffset[i + 1] += inOffset[i];
    auto head = inOffset;
    for (u32 i = 0; i < h.arcs; ++i)
        incoming[head[arcs[i].to]++] = i;
    for (u32 i = 0; i < 2 * h.meshFaces; ++i) {
        auto begin = lookup[i], end = lookup[i + 1];
        ensure(begin <= end && end <= h.links && end - begin <= alternatives, "network access offsets");
        for (u32 j = begin; j < end; ++j) {
            auto& a = access[j];
            bool tail = i >= h.meshFaces;
            u32 cur = i % h.meshFaces;
            ensure(a.node < h.nodes && std::isfinite(a.cost) && a.cost >= 0, "network label");
            if (a.next == nil) {
                ensure(a.gate == nil && nodes[a.node].face == cur, "network seed mismatch");
                continue;
            }
            ensure(a.next < h.links && a.gate < w.meta.arcs && access[a.next].node == a.node &&
                       access[a.next].cost < a.cost,
                   "network predecessor");
            u32 u = w.from[a.gate], v = w.edges[a.gate].to;
            u32 parent = tail ? u + h.meshFaces : v;
            ensure((tail ? v : u) == cur && a.next >= lookup[parent] && a.next < lookup[parent + 1],
                   "network wrong-way access");
        }
    }
}
} // namespace sc
