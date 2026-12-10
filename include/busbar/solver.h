/*
 * busbar_solver.h — C++ solver library for the busbar-cabinet eddy-current
 * protection console.
 *
 * Model (see task spec):
 *   Square cavity [0,1]^2.  A vertical strip x in [1/4,3/8] is split along y
 *   into eight equal slots k = 0..7 (y in [k/8,(k+1)/8]).  An installed
 *   board in slot k has conductivity sigma = 40; every other point has
 *   sigma = 0.
 *
 *   For each distinct angular frequency omega with the summed closed-feeder
 *   current I_omega, solve the complex elliptic problem
 *
 *       -laplacian(u) + i*omega*sigma*u = 0      in [0,1]^2
 *       u(0,y) = I_omega * sin(pi*y)              at x = 0
 *       u = 0                                    on the other three walls
 *
 *   with a node-centred finite-difference scheme on an N x N interval grid
 *   (N+1 nodes per axis; slot and strip edges are grid lines for N in
 *   {32,64}).  The eddy heat of one frequency is
 *
 *       P_omega = omega * integral sigma |u|^2 dxdy
 *
 *   and the leakage field amplitude at the probe point (1/2,1/2) is
 *
 *       B = sqrt( sum_omega |u_omega(1/2,1/2)|^2 ).
 *
 *   The library is dependency-free C++17 and uses a banded complex LU
 *   factorization; peak resident memory at N=64 is well below 32 MiB.
 *
 * The C ABI below is stable and intended for the test bench to link
 * (libbusbar_solver.so / libbusbar_solver.a) and for the web backend to
 * call through ctypes.  The C++ API in namespace busbar is the native
 * equivalent.
 */
#ifndef BUSBAR_SOLVER_H
#define BUSBAR_SOLVER_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define BUSBAR_API_VERSION 1

/* Return codes. */
typedef enum busbar_status {
    BUSBAR_OK = 0,
    BUSBAR_ERR_ARG = 1,     /* null pointer / out-of-range parameter      */
    BUSBAR_ERR_GRID = 2,    /* unsupported grid size                       */
    BUSBAR_ERR_SOLVE = 3,   /* factorization/solve failure                 */
    BUSBAR_ERR_MEM = 4      /* allocation failure                          */
} busbar_status_t;

/*
 * Solve the full protection scenario for one grid resolution.
 *
 *   grid        : intervals per side, e.g. 32 or 64 (must be >= 8 and <= 256;
 *                 slot edges k*N/8 require N divisible by 8 for exact alignment).
 *   slots[8]    : slot installation flags (0/1), index k = 0..7 bottom->top.
 *   freq_count  : number of DISTINCT frequencies (same-frequency feeders must
 *                 already be summed into current[] by the caller).
 *   omega[]     : freq_count angular frequencies, each in (0, 50].
 *   current[]   : freq_count total currents I_omega, each > 0.
 *
 * Outputs (all may be NULL except p_total and b_point):
 *   p_total     : sum_omega P_omega.
 *   b_point     : sqrt(sum_omega |u_omega(0.5,0.5)|^2).
 *   p_per       : if non-NULL, freq_count doubles receiving P_omega.
 *   u_re/u_im   : if non-NULL, freq_count doubles receiving the real/imag
 *                 parts of u_omega(0.5,0.5).
 *
 * Returns BUSBAR_OK on success.  The call is reentrant and uses no global
 * mutable state.  Thread-safe for distinct calls.
 */
int busbar_solve(int grid,
                 const int* slots,
                 int freq_count,
                 const double* omega,
                 const double* current,
                 double* p_total,
                 double* b_point,
                 double* p_per,
                 double* u_re,
                 double* u_im);

/*
 * Same as busbar_solve but additionally returns the complex field of one
 * frequency on the full node grid.
 *
 *   field_re/field_im : arrays of (grid+1)*(grid+1) doubles.  Element
 *                       [i*(grid+1) + j] is u at (x=i/grid, y=j/grid),
 *                       i is the x index (fast outer axis in storage),
 *                       j is the y index.
 *   freq_index        : which frequency (0..freq_count-1) to return.
 */
int busbar_solve_field(int grid,
                       const int* slots,
                       int freq_count,
                       const double* omega,
                       const double* current,
                       int freq_index,
                       double* p_total,
                       double* b_point,
                       double* p_per,
                       double* u_re,
                       double* u_im,
                       double* field_re,
                       double* field_im);

/* Human-readable last-error string for the calling thread (never NULL). */
const char* busbar_last_error(void);

/* Library version string, e.g. "1.0.0". */
const char* busbar_version(void);

#ifdef __cplusplus
} /* extern "C" */
#endif

/* ------------------------------------------------------------------ */
/* Native C++ API                                                      */
/* ------------------------------------------------------------------ */
#ifdef __cplusplus
#include <array>
#include <complex>
#include <string>
#include <vector>

namespace busbar {

struct Drive {
    double omega = 0.0;   /* angular frequency in (0, 50] */
    double current = 0.0; /* summed I_omega, > 0          */
};

struct Config {
    int grid = 64;                       /* N intervals per side */
    std::array<bool, 8> slots{};         /* true = board installed */
    std::vector<Drive> drives;           /* distinct frequencies */
};

struct FrequencyResult {
    double omega = 0.0;
    double current = 0.0;
    double power = 0.0;                    /* P_omega */
    std::complex<double> u_point{0, 0};   /* u_omega(0.5,0.5) */
};

struct Result {
    double p_total = 0.0;                 /* sum P_omega */
    double b_point = 0.0;                 /* sqrt(sum |u|^2) */
    std::vector<FrequencyResult> per;
    int grid = 0;
};

/* Solve; throws std::invalid_argument / std::runtime_error on failure. */
Result solve(const Config& cfg);

/* Solve one frequency and return the full node field (size (N+1)^2),
 * stored as field[i*(N+1)+j] for (x=i/N, y=j/N). */
std::vector<std::complex<double>> solve_field(int grid,
                                              const std::array<bool,8>& slots,
                                              double omega,
                                              double current);

/* Validate a config without solving; returns empty string when valid. */
std::string validate(const Config& cfg);

} // namespace busbar
#endif

#endif /* BUSBAR_SOLVER_H */
