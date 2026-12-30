#include "streets.hpp"
#include <iostream>
int main(int argc, char** argv) try {
    sc::ensure(argc >= 2 && argc <= 4, "sc_streets <map directory> [workers] [motion review]");
    const int jobs = argc >= 3 ? std::stoi(argv[2]) : 4;
    sc::ensure(jobs >= 1 && jobs <= 16, "workers must be in 1..16");
    sc::bakeStreets(std::filesystem::path(argv[1]), jobs, argc == 4 ? argv[3] : "");
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
