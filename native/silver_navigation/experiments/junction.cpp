// Experiment-only surface queries. Shares the P4 map and all static validation.
// No change to the exported planner, actor, or production route selection.
#include "nav.hpp"
namespace sc {
void rateSweptLine(PathLine&, const sc_request&);
}
using namespace sc;

extern "C" {
SC_API Planner* junction_open(const char* path, const char* expected) {
    try {
        auto p = std::make_unique<Planner>(std::filesystem::u8path(path));
        return p->w.revision == expected ? p.release() : nullptr;
    } catch (...) {
        return nullptr;
    }
}
SC_API void junction_close(Planner* p) {
    delete p;
}
// rows: snapped z, additional clearance, road cost, inside, face reference.
SC_API int junction_survey(Planner* p, const P* input, u32 count, double* output) {
    if (!p || !input || !output)
        return -1;
    try {
        p->field.reset();
        for (u32 k = 0; k < count; ++k) {
            auto point = input[k];
            auto out = output + 5 * size_t(k);
            Floor f;
            if (p->w.locate(point, 0, f) != SC_OK) {
                std::fill_n(out, 5, -1.);
                continue;
            }
            bool lane = false;
            out[0] = f.p.z;
            out[1] = p->field.room(f.id, f.p);
            out[2] = p->w.road(f.p, &lane);
            out[3] = lane;
            out[4] = p->w.faces[f.id].ref;
        }
        return 0;
    } catch (...) {
        return -2;
    }
}
// Borrowed arrays stay live until the next curve or close.
SC_API int junction_curve(Planner* p, const P* knots, u32 n, double yaw, sc_metrics* m,
                          const P** line, const u32** faces, const u32** offsets,
                          const double** heights, double* score) {
    if (!p || !knots || n < 2 || n > 100000 || !m || !line || !faces || !offsets || !heights || !score)
        return -1;
    try {
        p->field.reset();
        p->results.clear();
        if (p->w.locate(knots[0], 0, p->start) || p->w.locate(knots[n - 1], 0, p->goal))
            return 1;
        for (u32 k = 0; k < n; k++)
            if (!valid(knots[k]))
                return 1;
        p->request = {};
        p->request.start = p->start.p;
        p->request.goal = p->goal.p;
        p->request.yaw_deg = yaw;
        auto& r = p->results.emplace_back();
        r.line.assign(knots, knots + n);
        r.line.front() = p->start.p;
        r.line.back() = p->goal.p;
        if (!p->sweep(r))
            return 2;
        rateSweptLine(r, p->request);
        if (!p->profile(r))
            return 3;
        *score = r.score;
        *m = r.metrics;
        *line = r.line.data();
        *faces = r.corridor.data();
        *offsets = r.offsets.data();
        *heights = r.heights.data();
        return 0;
    } catch (...) {
        return -2;
    }
}
}
