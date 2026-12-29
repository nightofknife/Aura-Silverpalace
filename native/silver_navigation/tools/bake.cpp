#include "nav.hpp"
#include <iostream>
#include <thread>
#ifdef _WIN32
int wmain(int argc, wchar_t** argv)
#else
int main(int argc, char** argv)
#endif
    try {
    if (argc < 2 || argc > 3)
        throw std::runtime_error("sc_bake DIRECTORY [threads]");
    const auto jobs = argc == 3 ? std::stoi(argv[2]) : std::min(6, int(std::thread::hardware_concurrency()));
    sc::bake(sc::Path(argv[1]), unsigned(std::clamp(jobs, 1, 16)));
    return 0;
} catch (const std::exception& e) {
    std::cerr << "Bake failed: " << e.what() << '\n';
    return 1;
}
