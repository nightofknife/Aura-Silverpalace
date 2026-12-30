#include "streets.hpp"
#include "network.hpp"

namespace sc {
Planner::Planner(const Path& path) : owned(std::make_unique<World>(path)), w(*owned), field(w) {
    ensure(dtStatusSucceed(scratch.init(w.mesh.get(), 256)), "worker pool init");
    if (std::filesystem::exists(path / "streets.bin"))
        streetMap = std::make_shared<Streets>(w, path / "streets.bin");
    if (std::filesystem::exists(path / "network.bin")) {
        ensure(bool(streetMap),"missing base street graph");
        network=std::make_shared<Network>(path/"network.bin",w,*streetMap);
    }
}
Streets::Streets(const World& w, const Path& path) : file(path) {
    Reader rd{file.bytes()};
    header = rd.take<StreetHeader>(1)[0];
    const auto& h = header;
    ensure(!std::memcmp(h.magic, "SCPATH01", 8) && !std::memcmp(h.inputs, w.meta.inputs, 32) &&
               h.worldHash == w.hash && h.graphHash == graphDigest(w),
           "street map revision mismatch");
    ensure(h.payloadHash ==
                   (checksum(rd.left) ^ checksum(file.bytes().first(offsetof(StreetHeader, payloadHash))) ^
                    checksum(file.bytes().subspan(offsetof(StreetHeader, nodes),
                                                  sizeof(h) - offsetof(StreetHeader, nodes)))) &&
               h.nodes > 0 && h.arcs > 0 && h.step == 1000 && h.early == 400,
           "street data or parameters invalid");
    nodes = rd.take<StreetNode>(h.nodes);
    arcs = rd.take<StreetArc>(h.arcs);
    points = rd.take<P>(h.points);
    witness = rd.take<u32>(h.faces);
    offsets = rd.take<u32>(size_t(h.nodes) + 1);
    ensure(rd.left.empty() && offsets[0] == 0 && offsets.back() == arcs.size(), "bad street layout");
    for (u32 i = 0; i < nodes.size(); i++) {
        const auto& n = nodes[i];
        ensure(valid(n.p) && n.face < w.faces.size() && offsets[i] <= offsets[i + 1] &&
                   offsets[i + 1] <= arcs.size(),
               "invalid street node");
        grid.put(i, n.p, n.p, 0.);
        for (const auto& a : out(i)) {
            ensure(a.from == i && a.to < nodes.size() && a.to != i && a.type < Track::count && a.length > 0 &&
                       size_t(a.first) + a.count <= points.size() && a.faces > 0 &&
                       size_t(a.witness) + a.faces <= witness.size(),
                   "invalid street edge");
            auto chain = witness.subspan(a.witness, a.faces);
            ensure(chain.front() == n.face && chain.back() == nodes[a.to].face, "bad street endpoints");
            for (size_t j = 1; j < chain.size(); j++)
                ensure(chain[j] < w.faces.size() && w.arc(chain[j - 1], chain[j]) != nil,
                       "street proof leaves ground");
        }
    }
    for (auto point : points)
        ensure(valid(point), "nonfinite street knot");
}
} // namespace sc
