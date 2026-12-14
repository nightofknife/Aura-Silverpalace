cmake_minimum_required(VERSION 3.23)
project(AuraInject VERSION 0.1.0 LANGUAGES CXX)
if(NOT WIN32 OR NOT MSVC OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(FATAL_ERROR "Use Visual Studio 2022 with the x64 Windows SDK")
endif()
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED YES)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
add_compile_definitions(UNICODE _UNICODE NOMINMAX WIN32_LEAN_AND_MEAN _WIN32_WINNT=0x0A00)
add_compile_options(/utf-8 /W4 /permissive- /EHsc)

include_directories(include src)

# Phase A: loader. Elevates through its own manifest, never silently.
add_executable(aurainject src/main.cpp src/privilege.cpp src/injector.cpp src/target.cpp)
target_compile_definitions(aurainject PRIVATE AURAINJECT_BUILD)
target_link_options(aurainject PRIVATE "/MANIFESTUAC:level='requireAdministrator'")
target_link_libraries(aurainject PRIVATE advapi32)

# Phase A: injected dumper. Reconstructs the decrypted image of the host module
# from inside the process and records the game window procedure.
add_library(auradump SHARED src/auradump.cpp)
target_compile_definitions(auradump PRIVATE AURADUMP_BUILD)
target_link_libraries(auradump PRIVATE user32)

set_target_properties(auradump PROPERTIES PREFIX "" OUTPUT_NAME "auradump")
