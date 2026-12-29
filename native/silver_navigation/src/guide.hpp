#pragma once
#include "cost.hpp"
namespace sc {
struct Guide {
    Planner& owner;
    const World& w;
    const Topology& topology;
    struct Point {
        P p;
        double gap, road;
        u32 gate;
    };
    struct Row {
        Floor start;
        Segment portal;
        u32 side;
        std::vector<Point> samples;
        std::span<const uint16_t> clearance;
    };
    std::vector<Row> rows;
    explicit Guide(Planner&, const Topology&);
    std::vector<P> solve(double lane, double inset, bool ridge = false);
    std::vector<P> templateLine() const;
    bool passage(const Point&, const Point&, double inset, double& tight) const;
    std::vector<P> pull(const std::vector<Point>& points, double lane, double inset) const;
};
} // namespace sc
