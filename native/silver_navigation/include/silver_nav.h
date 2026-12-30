#pragma once
#include <stdint.h>
#if defined(_WIN32)
#if defined(SC_EXPORTS)
#define SC_API __declspec(dllexport)
#else
#define SC_API __declspec(dllimport)
#endif
#else
#define SC_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* Offline, no device actuation. Coordinates in world cm (Z up), yaw in degrees,
   durations in seconds. One context per concurrent caller. */
typedef struct sc_context sc_context;
typedef struct {
    double x, y, z;
} sc_point;
typedef struct {
    sc_point start, goal;
    double yaw_deg, velocity_cm_s;
    uint32_t from_surface, to_surface; /* 0: resolve on the mesh */
    uint32_t limit, workers;           /* 0: auto, 1: serial, up to 4 */
} sc_request;
typedef struct {
    double length_cm, estimate_s, road_cm, road_cost_cm, terrain_cost_cm;
    double margin_cm, peak_turn_deg, min_radius_cm, heading_change_deg;
    double along_cm, across_cm, skew_cm, lane_seconds, slow_seconds;
    uint32_t vertices, faces, samples, curves, kind;
} sc_metrics;
typedef struct {
    double locate_ms, search_ms, shape_ms, total_ms, anchors_ms, sweep_ms, refine_ms;
    uint32_t expansions, topologies, candidates, shortcuts, rejected, inspected;
} sc_stats;
typedef struct {
    double clearance_cm, slack_cm, lane_cm, terrain_cm, length_cm;
    double along_cm, across_cm, skew_cm, road_cost_cm;
    uint32_t samples, fault_sample;
} sc_audit;
/* Optional accelerator on the same directed V9 ground. Never changes the
   actor's speed. A skipped or rejected request uses ordinary planning. */
typedef enum { SC_STREET_OFF = 0, SC_STREET_CROSS = 1, SC_STREET_EARLY = 2 } sc_street_mode;
typedef struct {
    double elapsed_ms, join_ms, search_ms, shape_ms, span_cm, retained_cm;
    uint32_t loaded, mode, nodes, edges, entrances, exits, expansions, proposals, sweeps;
    uint32_t hit, rejected_geometry, rejected_radius, rejected_road, rejected_margin, rejected_detour;
} sc_street_stats;
SC_API int sc_street_policy(sc_context*, uint32_t mode);
/* The sequence for this candidate is borrowed until the next plan or close. */
SC_API int
sc_street_report(sc_context*, uint32_t index, sc_street_stats*, const uint32_t** sequence, uint32_t* count);
/* Optional joined street index. cached_cm excludes both end blends.
   mode: 0 base, 1 direct, 2 cached, 3 local, 4 ground fallback. */
typedef struct {
    double cached_cm, primary_cm, secondary_cm, lead_cm, tail_cm;
    double label_ms, connector_ms, graph_ms, assemble_ms, link_cm;
    uint32_t loaded, mode, head_labels, tail_labels, head_options, tail_options;
    uint32_t searches, expanded, cached_edges, patches, checks, alternatives;
    uint32_t fallback, labels_used, intervals, crossings, link_edges;
} sc_network_stats;
SC_API int sc_network_report(sc_context*, sc_network_stats*);
typedef enum {
    SC_OK = 0,
    SC_INVALID = 1,
    SC_OUTSIDE = 2,
    SC_AMBIGUOUS = 3,
    SC_NO_PATH = 4,
    SC_NO_GEOMETRY = 5,
    SC_BAD_TRACE = 6,
    SC_BUDGET = 7,
    SC_INTERNAL = 8
} sc_status;
SC_API uint32_t sc_version(void);
SC_API sc_context* sc_open(const char* directory_utf8, const char* expected_mesh, char* error, uint32_t size);
SC_API void sc_close(sc_context*);
SC_API const char* sc_error(const sc_context*);
SC_API int sc_locate(sc_context*, sc_point input, uint32_t surface, sc_point* snapped, uint32_t* ref);
/* Return the shared interval, clearance-weighted anchor and input region of
   a directed mesh edge. A wall or disconnected pair has no portal. */
SC_API int sc_portal(sc_context*,
                     uint32_t from,
                     uint32_t to,
                     sc_point* a,
                     sc_point* b,
                     sc_point* anchor,
                     double* gap,
                     uint32_t* region);
SC_API int sc_plan(sc_context*, const sc_request*, sc_stats*);
/* All returned arrays are borrowed until the next sc_plan or sc_close.
   offsets has vertices entries delimiting the per-segment height arrays. */
SC_API int sc_candidate(sc_context*,
                        uint32_t index,
                        sc_metrics*,
                        const sc_point** line,
                        const uint32_t** corridor,
                        const uint32_t** offsets,
                        const double** heights);
SC_API int sc_validate(sc_context*, uint32_t index, const sc_point* feet, uint32_t count, sc_audit*);
#ifdef __cplusplus
}
#endif
