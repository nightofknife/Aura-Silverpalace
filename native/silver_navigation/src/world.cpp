#include "nav.hpp"
#include <DetourCommon.h>
#include <cfloat>
#ifdef _WIN32
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <unistd.h>
#endif

namespace sc {
Mapping::Mapping(const Path& path) {
    size_ = std::filesystem::file_size(path);
    ensure(size_ > 0 && size_ < (1ull << 32), "invalid file size");
    // Detour builds private mutable links inside each tile on import.
#ifdef _WIN32
    HANDLE file =
        CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    ensure(file != INVALID_HANDLE_VALUE, "opening navigation file");
    HANDLE mapping = CreateFileMappingW(file, nullptr, PAGE_WRITECOPY, 0, 0, nullptr);
    CloseHandle(file);
    ensure(mapping != nullptr, "mapping navigation file");
    bytes_ = MapViewOfFile(mapping, FILE_MAP_COPY, 0, 0, size_);
    CloseHandle(mapping);
#else
    int fd = ::open(path.c_str(), O_RDONLY);
    ensure(fd >= 0, "opening navigation file");
    bytes_ = mmap(nullptr, size_, PROT_READ | PROT_WRITE, MAP_PRIVATE, fd, 0);
    ::close(fd);
    if (bytes_ == MAP_FAILED)
        bytes_ = nullptr;
#endif
    ensure(bytes_ != nullptr, "mapping navigation view");
}
Mapping::~Mapping() {
#ifdef _WIN32
    if (bytes_)
        UnmapViewOfFile(bytes_);
#else
    if (bytes_)
        munmap(bytes_, size_);
#endif
}
// Quick accidental corruption check on the locally generated caches.
// Provenance comes from the source map and terrain SHA-256 in the manifest.
u64 checksum(std::span<const std::byte> s) {
    u64 h = 0x9e3779b97f4a7c15ull ^ s.size();
    while (s.size() >= 8) {
        u64 v;
        std::memcpy(&v, s.data(), 8);
        h = std::rotl(h ^ v, 23) * 0x517cc1b727220a95ull;
        s = s.subspan(8);
    }
    for (auto b : s)
        h = h * 257 + unsigned(b);
    return h;
}
World::World(const Path& dir, bool withGraph) : data(dir / "world.bin") {
    Reader reader{data.bytes()};
    meta = reader.take<WorldHeader>(1)[0];
    ensure(!std::memcmp(meta.magic, "SCNAVV01", 8) && meta.faces && meta.arcs, "incompatible input");
    hash = checksum(data.bytes());
    constexpr char hex[] = "0123456789abcdef";
    for (auto b : meta.revision) {
        revision += hex[b >> 4];
        revision += hex[b & 15];
    }
    faces = reader.take<Face>(meta.faces);
    edges = reader.take<Arc>(meta.arcs);
    if (meta.faces % 2)
        reader.take<u32>(1);
    lanes = reader.take<Road>(meta.roads);
    lips = reader.take<Lip>(meta.lips);
    contacts = reader.take<Contact>(meta.contacts);
    ensure(reader.left.size() == meta.detour && meta.pad > 0 && meta.pad < 120, "world layout");
    if (withGraph)
        readGraph(dir);
    import(reader.left);
    for (u32 i = 0; i < lanes.size(); ++i)
        laneIndex.put(i, lanes[i].a, lanes[i].a + lanes[i].d, 410.);
    for (u32 i = 0; i < lips.size(); ++i) {
        const auto& e = lips[i];
        lipIndex.put(i, e.a, e.a + e.u * e.size, std::sqrt(2.) * meta.pad + 240.);
    }
}
void World::readGraph(const Path& dir) {
    storage = std::make_unique<Mapping>(dir / "graph.bin");
    Reader r{storage->bytes()};
    auto h = r.take<GraphHeader>(1)[0];
    ensure(!std::memcmp(h.magic, "SCGRPH05", 8) && h.gates == meta.arcs && h.regions == meta.regions &&
               !std::memcmp(h.inputs, meta.inputs, 32) && h.worldHash == hash &&
               h.graphHash ==
                   (checksum(r.left) ^ checksum(storage->bytes().first(offsetof(GraphHeader, graphHash)))),
           "invalid graph version, digest or map");
    graph.gate = r.take<BakedGate>(h.gates);
    graph.offsets = r.take<u32>(size_t(h.gates) + 1);
    graph.legs = r.take<Travel>(h.steps);
    graph.macro = r.take<u32>(size_t(h.gates) + 1);
    graph.links = r.take<Connection>(h.chains);
    graph.seq = r.take<u32>(h.sequence);
    graph.knots = r.take<Knot>(h.knots);
    graph.island = r.take<u32>(meta.faces);
    graph.field = r.take<uint16_t>(h.samples);
    ensure(r.left.empty() && graph.offsets.back() == h.steps && graph.macro.back() == h.chains &&
               graph.gate.back().first + 1 < h.samples,
           "graph layout");
}

void World::import(std::span<std::byte> payload) {
    struct Header {
        int magic, version, count;
        dtNavMeshParams params;
    };
    struct Tile {
        dtTileRef ref;
        int size;
    };
    static_assert(sizeof(Header) == 40 && sizeof(Tile) == 8);
    Reader stream{payload};
    const auto h = stream.take<Header>(1)[0];
    ensure(h.magic == 0x4d534554 && h.version == 1 && h.count > 0 && h.params.maxTiles <= 65536 &&
               h.count <= h.params.maxTiles && h.params.maxPolys > 0 && h.params.maxPolys <= 65536,
           "incompatible Detour set");
    ensure(mesh && query && dtStatusSucceed(mesh->init(&h.params)), "initializing Detour");
    tiles.resize(h.params.maxTiles);
    for (int i = 0; i < h.count; i++) {
        auto blob = stream.take<Tile>(1)[0];
        ensure(blob.ref && blob.size >= int(sizeof(dtMeshHeader)) && size_t(blob.size) <= stream.left.size(),
               "bad tile");
        auto* buf = reinterpret_cast<unsigned char*>(stream.left.data());
        auto* head = reinterpret_cast<dtMeshHeader*>(buf);
        ensure(head->magic == DT_NAVMESH_MAGIC && head->version == DT_NAVMESH_VERSION &&
                   head->polyCount > 0 && head->polyCount <= h.params.maxPolys && head->vertCount > 0 &&
                   head->maxLinkCount > 0,
               "tile format");
        const auto st = mesh->addTile(buf, blob.size, 0, blob.ref, nullptr);
        ensure(dtStatusSucceed(st), "Detour rejected tile");
        auto tile = mesh->decodePolyIdTile(blob.ref);
        tiles.at(tile).byPoly.assign(head->polyCount, nil);
        stream.left = stream.left.subspan(blob.size);
    }
    ensure(stream.left.empty() && dtStatusSucceed(query->init(mesh.get(), 65535)), "Detour query init");
    ensure(faces.front().begin == 0, "bad first face");
    from.resize(edges.size());
    for (u32 i = 0; i < faces.size(); ++i) {
        const auto& f = faces[i];
        ensure(mesh->isValidPolyRef(f.ref) && f.begin <= end(i) && end(i) <= edges.size(), "face index");
        auto& slot = tiles.at(mesh->decodePolyIdTile(f.ref)).byPoly.at(mesh->decodePolyIdPoly(f.ref));
        ensure(slot == nil, "duplicate face");
        slot = i;
        for (u32 j = f.begin; j < end(i); j++) {
            const auto& a = edges[j];
            ensure(a.to < faces.size() && a.lo < a.hi && a.side < DT_VERTS_PER_POLYGON, "bad directed gate");
            from[j] = i;
        }
    }
    wallOffsets.reserve(faces.size() + 1);
    walls.reserve(faces.size() * 2);
    for (u32 i = 0; i < faces.size(); ++i) {
        const dtMeshTile* tile;
        const dtPoly* poly;
        mesh->getTileAndPolyByRefUnsafe(faces[i].ref, &tile, &poly);
        // Match every native link against the V9 directed seam proof. Links absent
        // from that proof may never be used by raycast or moveAlongSurface.
        u32* head = &const_cast<dtPoly*>(poly)->firstLink;
        u32 validLinks = 0;
        while (*head != DT_NULL_LINK) {
            auto& link = tile->links[*head];
            const auto to = id(link.ref);
            bool keep = false;
            for (u32 j = faces[i].begin; j < end(i); ++j) {
                const auto& a = edges[j];
                if (a.to == to && a.side == link.edge &&
                    (link.side == 0xff || (link.bmin == a.lo && link.bmax == a.hi))) {
                    keep = true;
                    break;
                }
            }
            if (!keep)
                *head = link.next;
            else {
                head = &link.next;
                ++validLinks;
            }
        }
        ensure(validLinks == end(i) - faces[i].begin, "native and V9 shared edges differ");
        wallOffsets.push_back(u32(walls.size()));
        for (int j = 0; j < poly->vertCount; ++j) {
            P a = cm(tile->verts + 3 * poly->verts[j]),
              b = cm(tile->verts + 3 * poly->verts[(j + 1) % poly->vertCount]);
            auto emit = [&](int x, int y) {
                if (y <= x)
                    return;
                auto d = (b - a) * ((y - x) / 255.);
                auto p = lerp(a, b, x / 255.);
                if (len(d) > .001)
                    walls.push_back({float(p.x), float(p.y), float(d.x), float(d.y)});
            };
            int cur = 0;
            while (cur < 255) {
                int lo = 255, hi = cur;
                for (u32 j2 = faces[i].begin; j2 < end(i); j2++) {
                    auto& edge = edges[j2];
                    if (edge.side != j || edge.hi <= cur)
                        continue;
                    if (edge.lo < lo) {
                        lo = edge.lo;
                        hi = edge.hi;
                    }
                }
                emit(cur, lo);
                if (lo == 255)
                    break;
                cur = hi;
            }
        }
    }
    wallOffsets.push_back(u32(walls.size()));
}
u32 World::id(dtPolyRef ref) const {
    if (!ref)
        return nil;
    auto tile = mesh->decodePolyIdTile(ref), k = mesh->decodePolyIdPoly(ref);
    if (tile >= tiles.size() || k >= tiles[tile].byPoly.size())
        return nil;
    auto index = tiles[tile].byPoly[k];
    return index != nil && faces[index].ref == ref ? index : nil;
}
u32 World::arc(u32 i, u32 j) const {
    for (u32 k = faces[i].begin; k < end(i); ++k)
        if (edges[k].to == j)
            return k;
    return nil;
}
Segment World::portal(u32 k) const {
    const dtMeshTile* t;
    const dtPoly* p;
    mesh->getTileAndPolyByRefUnsafe(faces[from[k]].ref, &t, &p);
    auto e = edges[k];
    const auto a = cm(t->verts + 3 * p->verts[e.side]),
               b = cm(t->verts + 3 * p->verts[(e.side + 1) % p->vertCount]);
    return {lerp(a, b, e.lo / 255.), lerp(a, b, e.hi / 255.)};
}
P World::center(u32 i) const {
    const dtMeshTile* t;
    const dtPoly* p;
    mesh->getTileAndPolyByRefUnsafe(faces[i].ref, &t, &p);
    P a{};
    for (int j = 0; j < p->vertCount; j++)
        a = a + cm(t->verts + 3 * p->verts[j]);
    return a * (1. / p->vertCount);
}
bool World::height(u32 i, P& p) const {
    auto x = xyz(p);
    float h;
    const auto ref = faces[i].ref;
    if (dtStatusSucceed(query->getPolyHeight(ref, x.data(), &h))) {
        p.z = h * 100.;
        return true;
    }
    float q[3];
    if (dtStatusFailed(query->closestPointOnPoly(ref, x.data(), q, nullptr)) || dist(p, cm(q)) > .12)
        return false;
    p.z = 100. * q[1];
    return true;
}
int World::locate(P p, u32 prefer, Floor& out) const {
    if (!valid(p))
        return SC_INVALID;
    auto pos = xyz(p);
    const float extent[3] = {.01f, .45f, .01f};
    dtPolyRef refs[256];
    int n = 0;
    auto st = query->queryPolygons(pos.data(), extent, &filter, refs, &n, 256);
    if (dtStatusFailed(st) || dtStatusDetail(st, DT_BUFFER_TOO_SMALL) || n == 256)
        return SC_AMBIGUOUS;
    struct Hit {
        Floor floor;
        double error;
    };
    std::vector<Hit> hits;
    for (int i = 0; i < n; i++) {
        auto f = id(refs[i]);
        if (f == nil || (prefer && refs[i] != prefer))
            continue;
        float q[3];
        if (dtStatusFailed(query->closestPointOnPoly(refs[i], pos.data(), q, nullptr)))
            continue;
        auto v = cm(q);
        if (dist(v, p) > .50001 || std::abs(v.z - p.z) > step + .00001)
            continue;
        hits.push_back({{f, v}, std::hypot(dist(p, v), p.z - v.z)});
    }
    if (hits.empty())
        return SC_OUTSIDE;
    std::sort(hits.begin(), hits.end(), [](const Hit& a, const Hit& b) {
        return a.error == b.error ? a.floor.id < b.floor.id : a.error < b.error;
    });
    out = hits[0].floor;
    size_t k = 1;
    while (k < hits.size() && hits[k].error <= hits[0].error + .5)
        ++k;
    size_t seen = 1;
    for (size_t i = 0; i < seen; ++i)
        for (size_t j = seen; j < k; ++j)
            if (arc(hits[i].floor.id, hits[j].floor.id) != nil) {
                std::swap(hits[j], hits[seen]);
                ++seen;
            }
    return seen == k ? SC_OK : SC_AMBIGUOUS;
}
bool World::visible(Floor a, Floor b) const {
    auto x = xyz(a.p), y = xyz(b.p);
    float t = 0, normal[3];
    dtPolyRef visited[1024];
    int count = 0;
    auto st = query->raycast(faces[a.id].ref, x.data(), y.data(), &filter, &t, normal, visited, &count, 1024);
    if (dtStatusFailed(st) || count < 1 || dtStatusDetail(st, DT_BUFFER_TOO_SMALL) || t < .999999f)
        return false;
    auto last = id(visited[count - 1]);
    if (last == b.id)
        return true;
    P q = b.p;
    return last != nil && arc(last, b.id) != nil && height(last, q) && std::abs(q.z - b.p.z) <= .5;
}
} // namespace sc
