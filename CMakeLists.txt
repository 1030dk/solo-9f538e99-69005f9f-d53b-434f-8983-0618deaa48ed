cmake_minimum_required(VERSION 3.16)
project(busbar_solver LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release)
endif()

add_library(busbar_solver STATIC cpp/solver.cpp)
target_include_directories(busbar_solver PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_compile_options(busbar_solver PRIVATE -Wall -Wextra)

add_library(busbar_solver_shared SHARED cpp/solver.cpp)
target_include_directories(busbar_solver_shared PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)
set_target_properties(busbar_solver_shared PROPERTIES OUTPUT_NAME busbar_solver)

add_executable(busbar-solve cpp/cli.cpp)
target_link_libraries(busbar-solve PRIVATE busbar_solver)

enable_testing()
add_executable(test_solver tests/test_solver.cpp)
target_link_libraries(test_solver PRIVATE busbar_solver)
add_test(NAME solver_anchors COMMAND test_solver)

install(TARGETS busbar_solver busbar_solver_shared busbar-solve
        ARCHIVE DESTINATION lib LIBRARY DESTINATION lib RUNTIME DESTINATION bin)
install(FILES include/busbar/solver.h DESTINATION include/busbar)
