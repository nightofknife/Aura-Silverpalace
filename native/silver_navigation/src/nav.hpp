#pragma once
#include "silver_nav.h"
#include <DetourNavMesh.h>
#include <DetourNavMeshQuery.h>
#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <limits>
#include <memory>
#include <numbers>
#include <optional>
#include <queue>
#include <span>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace sc {
using u32 = uint32_t;
using u64 = uint64_t;
using P = sc_point;
using Clock = std::chrono::steady_clock;
using Path = std::filesystem::path;
constexpr u32 nil = UINT32_MAX;
constexpr double inf = std::numeric_limits<double>::infinity();
constexpr double pi = std::numbers::pi;
constexpr double rad = pi / 180.;
constexpr double omega = 100 * rad;
constexpr double sprint = 701., run = 450., walk = 150., step = 45., reach = 550.;
inline void ensure(bool ok, const char* reason) {
    if (!ok)
        throw std::runtime_error(reason);
}
inline double ms(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}
inline double sqr(double x) {
    return x * x;
}
inline double sat(double x) {
    return std::clamp(x, 0., 1.);
}
inline P operator+(P a, P b) {
    return {a.x + b.x, a.y + b.y, a.z + b.z};
}
inline P operator-(P a, P b) {
    return {a.x - b.x, a.y - b.y, a.z - b.z};
}
inline P operator*(P a, double x) {
    return {a.x * x, a.y * x, a.z * x};
}
inline P lerp(P a, P b, double t) {
    return a + (b - a) * t;
}
inline double dot(P a, P b) {
    return a.x * b.x + a.y * b.y;
}
inline double cross(P a, P b) {
    return a.x * b.y - a.y * b.x;
}
inline double len(P a) {
    return std::sqrt(dot(a, a));
}
inline double dist(P a, P b) {
    return len(a - b);
}
inline P unit(P p) {
    double m = len(p);
    return m > .00001 ? P{p.x / m, p.y / m, 0} : P{};
}
inline P normal(P p) {
    return {-p.y, p.x, 0};
}
inline double bearing(P a, P b) {
    return std::atan2(b.y - a.y, b.x - a.x);
}
inline double bend(double a, double b) {
    return std::abs(std::remainder(a - b, 2 * pi));
}
inline double angle(P a, P b) {
    return std::abs(std::atan2(cross(a, b), dot(a, b)));
}
inline bool valid(P a) {
    return std::abs(a.x) < 1e6 && std::abs(a.y) < 1e6 && std::abs(a.z) < 1e6;
}
inline auto xyz(P p) {
    return std::array<float, 3>{float(p.x * .01), float(p.z * .01), float(-p.y * .01)};
}
inline P cm(const float* p) {
    return {100. * p[0], -100. * p[2], 100. * p[1]};
}
struct Segment {
    P a, b;
};
struct Floor {
    u32 id = nil;
    P p{};
};
struct Wall {
    float x, y, dx, dy;
    double distance2(P p) const {
        const double u = p.x - x, v = p.y - y;
        const double t = sat((u * dx + v * dy) / (sqr(dx) + sqr(dy)));
        return sqr(u - t * dx) + sqr(v - t * dy);
    }
};
struct Road {
    P a, d;
};
struct Lip {
    P a, u;
    double size, rise, compound, face;
};
struct Contact {
    P a;
    double nx, ny, size, slope, lo, hi, face;
};
struct Face {
    u32 ref, region, begin;
};
struct Arc {
    u32 to;
    uint8_t side, lo, hi, pad;
};
struct BakedGate {
    float x, y, z, room, span, road;
    u32 first;
    P point() const { return {x, y, z}; }
};
// A graph node is a directed crossing. A transition walks across one face.
// The incoming edge determines the entry heading. No heading bins on open floors.
struct Travel {
    u32 exit;
    float length, yaw, room, road, terrain, skew;
};
struct Connection {
    u32 exit, first, count;
    float length, headingIn, headingOut, road, terrain, gap, seconds, radius;
    u32 curveFirst, curveCount;
};
struct Knot {
    float x, y, z;
    P point() const { return {x, y, z}; }
};
struct WorldHeader {
    char magic[8];
    uint8_t revision[32], inputs[32];
    u32 faces, arcs, roads, lips, contacts, detour, regions;
    float pad;
    uint8_t unused[24];
};
struct GraphHeader {
    char magic[8];
    uint8_t inputs[32];
    u32 gates, steps, chains, sequence, knots, regions;
    u32 samples, components;
    u64 worldHash, graphHash;
};
static_assert(sizeof(WorldHeader) == 128 && sizeof(GraphHeader) == 88 && sizeof(Face) == 12 &&
              sizeof(Arc) == 8 && sizeof(Road) == 48 && sizeof(Lip) == 80 && sizeof(Contact) == 80 &&
              sizeof(dtPolyRef) == 4 && std::endian::native == std::endian::little);
class Mapping {
    void* bytes_ = nullptr;
    size_t size_ = 0;

  public:
    explicit Mapping(const Path&);
    ~Mapping();
    Mapping(const Mapping&) = delete;
    Mapping& operator=(const Mapping&) = delete;
    std::span<std::byte> bytes() const { return {static_cast<std::byte*>(bytes_), size_}; }
};
struct Reader {
    std::span<std::byte> left;
    template <class T> std::span<const T> take(size_t n) {
        ensure(n <= left.size() / sizeof(T) && reinterpret_cast<uintptr_t>(left.data()) % alignof(T) == 0,
               "truncated or unaligned bundle");
        auto p = reinterpret_cast<const T*>(left.data());
        left = left.subspan(n * sizeof(T));
        return {p, n};
    }
};
u64 checksum(std::span<const std::byte>);
struct Lookup {
    double size;
    std::unordered_map<u64, std::vector<u32>> cells;
    int cell(double x) const { return int(std::floor(x / size)); }
    static u64 key(int i, int j) { return (u64(u32(i)) << 32) | u32(j); }
    void put(u32 i, P a, P b, double pad);
    std::span<const u32> at(P x) const;
};
struct Cost {
    double lane = 0, road = 0, terrain = 0, skew = 0, parallel = 0, across = 0;
    P tangent{};
};
struct Graph {
    std::span<const BakedGate> gate;
    std::span<const u32> offsets, macro, seq, island;
    std::span<const Travel> legs;
    std::span<const Connection> links;
    std::span<const Knot> knots;
    std::span<const uint16_t> field;
    auto profile(u32 i) const {
        u32 next = i + 1 < gate.size() ? gate[i + 1].first : u32(field.size());
        return field.subspan(gate[i].first, next - gate[i].first);
    }
    auto steps(u32 i) const { return legs.subspan(offsets[i], offsets[i + 1] - offsets[i]); }
    auto connections(u32 i) const { return links.subspan(macro[i], macro[i + 1] - macro[i]); }
};
struct SurfaceIndex {
    std::vector<u32> byPoly;
};
struct World {
    Mapping data;
    std::unique_ptr<Mapping> storage;
    std::unique_ptr<dtNavMesh, decltype(&dtFreeNavMesh)> mesh{dtAllocNavMesh(), dtFreeNavMesh};
    std::unique_ptr<dtNavMeshQuery, decltype(&dtFreeNavMeshQuery)> query{dtAllocNavMeshQuery(),
                                                                         dtFreeNavMeshQuery};
    dtQueryFilter filter;
    std::string revision;
    WorldHeader meta{};
    u64 hash = 0;
    std::span<const Face> faces;
    std::span<const Arc> edges;
    std::span<const Road> lanes;
    std::span<const Lip> lips;
    std::span<const Contact> contacts;
    Lookup laneIndex{500, {}}, lipIndex{480, {}};
    std::vector<SurfaceIndex> tiles;
    std::vector<u32> from, wallOffsets;
    std::vector<Wall> walls;
    Graph graph;
    explicit World(const Path&, bool withGraph = true);
    void import(std::span<std::byte>);
    void readGraph(const Path&);
    u32 id(dtPolyRef ref) const;
    u32 end(u32 i) const { return i + 1 < faces.size() ? faces[i + 1].begin : meta.arcs; }
    u32 arc(u32 i, u32 j) const;
    Segment portal(u32 k) const;
    P center(u32 i) const;
    int locate(P p, u32 prefer, Floor& out) const;
    bool height(u32 id, P& p) const;
    bool visible(Floor a, Floor b) const;
    double road(P p, bool* inside = nullptr, P* axis = nullptr) const;
    double terrain(P a, P b) const;
    Cost price(P a, P b, double stride = 60.) const;
    bool contact(P a, P b, std::span<const P> history) const;
};
struct Neighbours {
    std::vector<u32> marks, todo;
    std::vector<Wall> nearby;
    u32 generation = 0;
    explicit Neighbours(const World& w) : marks(w.faces.size()) {}
    void collect(const World&, u32 id);
};
struct Field {
    const World& w;
    Neighbours work;
    std::unordered_map<u32, std::vector<Wall>> local;
    explicit Field(const World& v) : w(v), work(v) {}
    std::span<const Wall> nearWalls(u32 id);
    static double room(std::span<const Wall>, P p, double limit = reach);
    double room(u32 id, P p, double limit = reach) { return room(nearWalls(id), p, limit); }
    void reset() { local.clear(); }
};
struct History {
    std::vector<P> prev;
    std::vector<double> stations;
    double along = 0;
    explicit History(P p) : prev{p}, stations{0.} {}
    bool advance(const World&, P p);
};
struct Focus {
    P delta;
    double station, gap;
    u32 face;
    P p;
};
struct LanePass {
    double first, last;
    P axis;
};
struct PathLine {
    std::vector<P> line;
    std::vector<Focus> tight;
    std::vector<LanePass> occupancy;
    std::vector<u32> corridor, offsets;
    std::vector<double> heights;
    sc_metrics metrics{};
    double lowInLane = 0;
    double score = inf;
};
struct Topology {
    std::vector<u32> edges;
    std::vector<u32> shortcuts;
    double weight = 0;
    u32 kind = 0;
};
struct Turn {
    double speed, radius, delay;
    uint8_t band;
};
void bake(const Path&, u32 jobs);
struct Streets;
struct Network;
struct StreetUse {
    std::vector<u32> ids;
    double span, retained;
};
struct Planner {
    std::unique_ptr<World> owned;
    const World& w;
    Field field;
    // Detour's moveAlongSurface uses a mutable node pool even on a const
    // query. Only share the immutable mesh, never this per-worker scratch.
    dtNavMeshQuery scratch;
    Floor start, goal;
    sc_request request{};
    std::vector<PathLine> results;
    sc_stats stats{};
    std::shared_ptr<const Streets> streetMap;
    std::shared_ptr<const Network> network;
    sc_network_stats networkStats{};
    sc_street_stats street{};
    std::vector<u32> streetPath;
    std::vector<StreetUse> streetUses;
    u32 streetMode = SC_STREET_CROSS;
    std::string error;
    explicit Planner(const Path& path);
    struct Worker {};
    Planner(const Planner& source, Worker)
        : w(source.w), field(w), start(source.start), goal(source.goal), request(source.request) {
        ensure(dtStatusSucceed(scratch.init(w.mesh.get(), 256)), "worker pool init");
    }
    int plan(const sc_request&);
    std::optional<Topology> search(u32 mode, u32 budget = 175000);
    void shape(const Topology& path);
    void polish(bool local = false);
    bool sweep(PathLine&);
    bool profile(const PathLine&) const;
    bool validate(const PathLine&, std::span<const P>, sc_audit&);
};
} // namespace sc
