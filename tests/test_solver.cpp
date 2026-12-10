/*
 * test_solver.cpp — native checks for libbusbar_solver.
 *
 * Runs the task's scripted anchor states through the public C ABI and checks
 * the published tolerances (P +-1e-3, B +-5e-3 on the 64x64 fine grid),
 * plus input validation and linear scaling in current.
 */
#include "busbar/solver.h"

#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

static int g_failures = 0;
static int g_checks = 0;

static void check(bool cond, const std::string& name, const std::string& detail = "") {
    ++g_checks;
    if (cond) {
        std::printf("[PASS] %s %s\n", name.c_str(), detail.c_str());
    } else {
        ++g_failures;
        std::printf("[FAIL] %s %s\n", name.c_str(), detail.c_str());
    }
}

struct Anchor {
    const char* name;
    int slots[8];
    std::vector<double> omega;
    std::vector<double> cur;
    double P, B;
};

static int run_anchor(const Anchor& a, int grid, double& P, double& B,
                     std::vector<double>* pp = nullptr,
                     std::vector<double>* ure = nullptr,
                     std::vector<double>* uim = nullptr) {
    int nf = (int)a.omega.size();
    std::vector<double> p(nf), re(nf), im(nf);
    double pt = 0, bt = 0;
    int rc = busbar_solve(grid, a.slots, nf, a.omega.data(), a.cur.data(),
                          &pt, &bt, p.data(), re.data(), im.data());
    P = pt; B = bt;
    if (pp) *pp = p;
    if (ure) *ure = re;
    if (uim) *uim = im;
    return rc;
}

int main() {
    std::printf("busbar solver %s\n", busbar_version());
    check(std::string(busbar_version()).size() > 0, "version");

    Anchor A1{"S1 slots1-6 w5+w2", {0,1,1,1,1,1,1,0}, {5.0, 2.0}, {1.0, 1.0}, 0.1453, 0.5262};
    Anchor A2{"S2 slots1,2,5,6 w5", {0,1,1,0,0,1,1,0}, {5.0}, {1.0}, 0.1027, 0.2356};

    for (const Anchor* a : {&A1, &A2}) {
        double P64 = 0, B64 = 0, P32 = 0, B32 = 0;
        int rc64 = run_anchor(*a, 64, P64, B64);
        int rc32 = run_anchor(*a, 32, P32, B32);
        check(rc64 == BUSBAR_OK, std::string(a->name) + " rc64",
              std::string("rc=") + std::to_string(rc64) + " err=" + busbar_last_error());
        check(rc32 == BUSBAR_OK, std::string(a->name) + " rc32", "");
        std::printf("       g64 P=%.4f (target %.4f) B=%.4f (target %.4f) | g32 P=%.4f B=%.4f\n",
                    P64, a->P, B64, a->B, P32, B32);
        check(std::fabs(P64 - a->P) <= 1e-3, std::string(a->name) + " P anchor (+-1e-3)",
              "err=" + std::to_string(std::fabs(P64 - a->P)));
        check(std::fabs(B64 - a->B) <= 5e-3, std::string(a->name) + " B anchor (+-5e-3)",
              "err=" + std::to_string(std::fabs(B64 - a->B)));
        check(std::isfinite(P32) && std::isfinite(B32) && P32 >= 0 && B32 >= 0,
              std::string(a->name) + " g32 finite/nonnegative", "");
    }

    // Linearity in current: single frequency S2 w5, I=2 vs I=1.
    {
        double P1, B1, P2, B2;
        Anchor a1{"lin1", {0,1,1,0,0,1,1,0}, {5.0}, {1.0}, 0, 0};
        Anchor a2{"lin2", {0,1,1,0,0,1,1,0}, {5.0}, {2.0}, 0, 0};
        run_anchor(a1, 64, P1, B1);
        run_anchor(a2, 64, P2, B2);
        double pRatio = P2 / P1, bRatio = B2 / B1;
        std::printf("       linearity I x2: P ratio %.4f (expect 4), B ratio %.4f (expect 2)\n",
                    pRatio, bRatio);
        check(std::fabs(pRatio - 4.0) < 1e-6, "P scales as I^2");
        check(std::fabs(bRatio - 2.0) < 1e-6, "B scales as I");
    }

    // Input validation through the C ABI.
    {
        double P, B;
        int slots[8] = {0,1,1,0,0,1,1,0};
        double wBad = 60.0, i = 1.0;
        int rc = busbar_solve(64, slots, 1, &wBad, &i, &P, &B, nullptr, nullptr, nullptr);
        check(rc == BUSBAR_ERR_ARG, "reject omega>50", std::string("rc=") + std::to_string(rc));
        double wOk = 5.0, iBad = 0.0;
        rc = busbar_solve(64, slots, 1, &wOk, &iBad, &P, &B, nullptr, nullptr, nullptr);
        check(rc == BUSBAR_ERR_ARG, "reject I<=0", "");
        rc = busbar_solve(63, slots, 1, &wOk, &i, &P, &B, nullptr, nullptr, nullptr);
        check(rc == BUSBAR_ERR_ARG, "reject grid not divisible by 8", "");
        rc = busbar_solve(64, nullptr, 1, &wOk, &i, &P, &B, nullptr, nullptr, nullptr);
        check(rc == BUSBAR_ERR_ARG, "reject null slots", "");
    }

    std::printf("\n%d/%d checks passed, %d failures\n", g_checks - g_failures, g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}
