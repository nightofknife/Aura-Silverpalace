#include "nav.hpp"
#include "streets.hpp"
#include "network.hpp"

struct sc_context : sc::Planner {
    using sc::Planner::Planner;
};

template <class Body> static int dispatch(sc_context* ctx, Body f) noexcept {
    if (!ctx)
        return SC_INVALID;
    try {
        return f();
    } catch (const std::exception& e) {
        ctx->error = e.what();
        return SC_INTERNAL;
    } catch (...) {
        ctx->error = "native planner failure";
        return SC_INTERNAL;
    }
}
extern "C" {
int sc_network_report(sc_context* c, sc_network_stats* stats) {
    if (!c || !stats) return SC_INVALID;
    *stats=c->networkStats;
    stats->loaded=c->network?1:0;
    return SC_OK;
}
int sc_street_policy(sc_context* c, uint32_t mode) {
    if (!c || mode > SC_STREET_EARLY || (mode && !c->streetMap))
        return SC_INVALID;
    c->streetMode = mode;
    return SC_OK;
}
int sc_street_report(
    sc_context* c, uint32_t index, sc_street_stats* stats, const uint32_t** path, uint32_t* count) {
    if (!c || !stats || !path || !count)
        return SC_INVALID;
    if (index && index >= c->results.size())
        return SC_INVALID;
    *stats = c->street;
    stats->loaded = c->streetMap ? 1 : 0;
    stats->mode = c->streetMap ? c->streetMode : 0;
    if (c->streetMap) {
        stats->nodes = c->streetMap->header.nodes;
        stats->edges = c->streetMap->header.arcs;
    }
    if (c->network) {
        stats->nodes=c->network->h.nodes;
        stats->edges=c->network->h.arcs;
    }
    *path = nullptr;
    *count = 0;
    if (index < c->streetUses.size()) {
        const auto& r = c->streetUses[index];
        *path = r.ids.data();
        *count = uint32_t(r.ids.size());
        stats->retained_cm = r.retained;
        stats->span_cm = r.span;
    }
    return SC_OK;
}
uint32_t sc_version() {
    return 2;
}
sc_context* sc_open(const char* path, const char* expected, char* msg, uint32_t size) {
    if (msg && size)
        *msg = 0;
    try {
        sc::ensure(path && expected && std::strlen(expected) == 64, "expected path and mesh revision");
        auto ctx = std::make_unique<sc_context>(std::filesystem::u8path(path));
        sc::ensure(ctx->w.revision == expected, "wrong mesh revision");
        return ctx.release();
    } catch (const std::exception& e) {
        if (msg && size) {
            size_t n = std::min(size_t(size - 1), std::strlen(e.what()));
            std::memcpy(msg, e.what(), n);
            msg[n] = 0;
        }
        return nullptr;
    } catch (...) {
        return nullptr;
    }
}
void sc_close(sc_context* c) {
    delete c;
}
const char* sc_error(const sc_context* c) {
    return c ? c->error.c_str() : "closed planner";
}
int sc_locate(sc_context* c, sc_point input, uint32_t prefer, sc_point* snapped, uint32_t* ref) {
    return dispatch(c, [&]() -> int {
        if (!snapped || !ref)
            return SC_INVALID;
        sc::Floor f;
        auto rc = c->w.locate(input, prefer, f);
        if (rc == SC_OK) {
            *snapped = f.p;
            *ref = c->w.faces[f.id].ref;
        }
        return rc;
    });
}
int sc_portal(sc_context* c,
              uint32_t from,
              uint32_t to,
              sc_point* a,
              sc_point* b,
              sc_point* anchor,
              double* gap,
              uint32_t* region) {
    return dispatch(c, [&]() -> int {
        if (!a || !b || !anchor || !gap || !region)
            return SC_INVALID;
        auto i = c->w.id(from), j = c->w.id(to);
        if (i == sc::nil || j == sc::nil)
            return SC_INVALID;
        auto k = c->w.arc(i, j);
        if (k == sc::nil)
            return SC_NO_PATH;
        auto v = c->w.portal(k);
        *a = v.a;
        *b = v.b;
        *anchor = c->w.graph.gate[k].point();
        *gap = c->w.graph.gate[k].room;
        *region = c->w.faces[i].region;
        return SC_OK;
    });
}
int sc_plan(sc_context* c, const sc_request* r, sc_stats* out) {
    return dispatch(c, [&]() -> int {
        if (!r || !out) {
            c->results.clear();
            return SC_INVALID;
        }
        int rc = c->plan(*r);
        *out = c->stats;
        return rc;
    });
}
int sc_candidate(sc_context* c,
                 uint32_t i,
                 sc_metrics* m,
                 const sc_point** line,
                 const uint32_t** corridor,
                 const uint32_t** offsets,
                 const double** heights) {
    return dispatch(c, [&]() -> int {
        if (i >= c->results.size() || !m || !line || !corridor || !offsets || !heights)
            return SC_INVALID;
        const auto& r = c->results[i];
        *m = r.metrics;
        *line = r.line.data();
        *corridor = r.corridor.data();
        *offsets = r.offsets.data();
        *heights = r.heights.data();
        return SC_OK;
    });
}
int sc_validate(sc_context* c, uint32_t i, const sc_point* samples, uint32_t n, sc_audit* audit) {
    return dispatch(c, [&]() -> int {
        if (i >= c->results.size() || !samples || !n || n > 1000000 || !audit)
            return SC_INVALID;
        return c->validate(c->results[i], {samples, n}, *audit) ? SC_OK : SC_BAD_TRACE;
    });
}
}
