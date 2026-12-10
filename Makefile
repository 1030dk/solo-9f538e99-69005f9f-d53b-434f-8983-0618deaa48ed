# Busbar protection console — C++ solver library build.
# Dependency-free C++17.  Builds the shared library (ctypes / bench link),
# the static library, the JSON CLI and the native unit tests.

CXX      ?= g++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Wpedantic -D_GLIBCXX_ASSERTIONS
PICFLAGS  = -fPIC
LDFLAGS  ?=

ROOT     := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
BUILD    := $(ROOT)build
INC      := -I$(ROOT)include

LIB_SO   := $(BUILD)/libbusbar_solver.so
LIB_A    := $(BUILD)/libbusbar_solver.a
CLI      := $(BUILD)/busbar-solve
TEST     := $(BUILD)/test_solver
SOLVER_OBJ := $(BUILD)/solver.o

.PHONY: all lib cli test check clean install

all: lib cli test

$(BUILD):
	mkdir -p $(BUILD)

$(SOLVER_OBJ): $(ROOT)cpp/solver.cpp $(ROOT)include/busbar/solver.h | $(BUILD)
	$(CXX) $(CXXFLAGS) $(PICFLAGS) $(INC) -c $(ROOT)cpp/solver.cpp -o $@

$(LIB_SO): $(SOLVER_OBJ)
	$(CXX) -shared -Wl,-soname,libbusbar_solver.so $(SOLVER_OBJ) -o $@

$(LIB_A): $(SOLVER_OBJ)
	ar rcs $@ $(SOLVER_OBJ)

lib: $(LIB_SO) $(LIB_A)

$(CLI): $(ROOT)cpp/cli.cpp $(SOLVER_OBJ) $(ROOT)include/busbar/solver.h
	$(CXX) $(CXXFLAGS) $(INC) $(ROOT)cpp/cli.cpp $(SOLVER_OBJ) $(LDFLAGS) -o $@

cli: $(CLI)

$(TEST): $(ROOT)tests/test_solver.cpp $(SOLVER_OBJ) $(ROOT)include/busbar/solver.h
	$(CXX) $(CXXFLAGS) $(INC) $(ROOT)tests/test_solver.cpp $(SOLVER_OBJ) $(LDFLAGS) -o $@

test: $(TEST)
	$(TEST)

check: test
	$(CLI) --version
	@echo "C++ unit/anchor tests passed."

clean:
	rm -rf $(BUILD)

install: $(LIB_SO) $(LIB_A) $(CLI)
	install -d $(DESTDIR)$(PREFIX)/lib $(DESTDIR)$(PREFIX)/bin $(DESTDIR)$(PREFIX)/include/busbar
	install -m 0755 $(LIB_SO) $(DESTDIR)$(PREFIX)/lib/
	install -m 0644 $(LIB_A)  $(DESTDIR)$(PREFIX)/lib/
	install -m 0755 $(CLI)    $(DESTDIR)$(PREFIX)/bin/busbar-solve
	install -m 0644 $(ROOT)include/busbar/solver.h $(DESTDIR)$(PREFIX)/include/busbar/solver.h
