/*
 * cli.cpp — command-line front-end for libbusbar_solver.
 *
 * Usage:
 *   busbar-solve --json '{"grid":64,"slots":[0,1,1,1,1,1,1,0],
 *                         "drives":[{"omega":5.0,"I":1.0}]}'
 *   busbar-solve --file scenario.json
 *   cat scenario.json | busbar-solve
 *
 * Prints one JSON object with the requested grid result:
 *   {"ok":true,"grid":64,"p_total":...,"b_point":...,
 *    "per":[{"omega":5,"P":...,"u_re":...,"u_im":...}, ...]}
 */
#include "busbar/solver.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace {

/* ---- minimal recursive-descent JSON parser (numbers/bools/arrays/objects) ---- */
struct JVal {
    enum Type { NUL, BOOL, NUM, STR, ARR, OBJ } type = NUL;
    bool b = false;
    double num = 0.0;
    std::string str;
    std::vector<JVal> arr;
    std::vector<std::pair<std::string, JVal>> obj;

    const JVal* find(const std::string& key) const {
        if (type != OBJ) return nullptr;
        for (auto& kv : obj) if (kv.first == key) return &kv.second;
        return nullptr;
    }
};

struct JParser {
    const std::string& s;
    size_t p = 0;
    explicit JParser(const std::string& str) : s(str) {}

    void ws() { while (p < s.size() && (s[p] == ' ' || s[p] == '\t' || s[p] == '\n' || s[p] == '\r')) ++p; }
    [[noreturn]] void fail(const std::string& m) { throw std::runtime_error("JSON parse error: " + m + " at " + std::to_string(p)); }

    JVal parse() {
        ws();
        JVal v = parseVal();
        ws();
        if (p != s.size()) fail("trailing data");
        return v;
    }
    JVal parseVal() {
        ws();
        if (p >= s.size()) fail("unexpected end");
        char c = s[p];
        if (c == '{') return parseObj();
        if (c == '[') return parseArr();
        if (c == '"') { JVal v; v.type = JVal::STR; v.str = parseStr(); return v; }
        if (c == 't' || c == 'f') return parseBool();
        if (c == 'n') {
            if (s.compare(p, 4, "null") == 0) { p += 4; return JVal{}; }
            fail("bad token");
        }
        return parseNum();
    }
    std::string parseStr() {
        ++p; /* opening quote */
        std::string out;
        while (p < s.size()) {
            char c = s[p++];
            if (c == '"') return out;
            if (c == '\\') {
                if (p >= s.size()) fail("bad escape");
                char e = s[p++];
                switch (e) {
                    case '"': out.push_back('"'); break;
                    case '\\': out.push_back('\\'); break;
                    case '/': out.push_back('/'); break;
                    case 'n': out.push_back('\n'); break;
                    case 't': out.push_back('\t'); break;
                    case 'r': out.push_back('\r'); break;
                    case 'b': out.push_back('\b'); break;
                    case 'f': out.push_back('\f'); break;
                    case 'u': {
                        if (p + 4 > s.size()) fail("bad \\u");
                        unsigned code = (unsigned)strtoul(s.substr(p, 4).c_str(), nullptr, 16);
                        p += 4;
                        if (code < 0x80) out.push_back((char)code);
                        else if (code < 0x800) {
                            out.push_back((char)(0xC0 | (code >> 6)));
                            out.push_back((char)(0x80 | (code & 0x3F)));
                        } else {
                            out.push_back((char)(0xE0 | (code >> 12)));
                            out.push_back((char)(0x80 | ((code >> 6) & 0x3F)));
                            out.push_back((char)(0x80 | (code & 0x3F)));
                        }
                        break;
                    }
                    default: fail("bad escape");
                }
            } else out.push_back(c);
        }
        fail("unterminated string");
    }
    JVal parseBool() {
        if (s.compare(p, 4, "true") == 0) { p += 4; JVal v; v.type = JVal::BOOL; v.b = true; return v; }
        if (s.compare(p, 5, "false") == 0) { p += 5; JVal v; v.type = JVal::BOOL; v.b = false; return v; }
        fail("bad bool");
    }
    JVal parseNum() {
        size_t start = p;
        if (s[p] == '-' || s[p] == '+') ++p;
        while (p < s.size() && (isdigit((unsigned char)s[p]) || s[p] == '.' || s[p] == 'e' || s[p] == 'E' || s[p] == '+' || s[p] == '-')) ++p;
        JVal v; v.type = JVal::NUM;
        v.num = std::strtod(s.substr(start, p - start).c_str(), nullptr);
        return v;
    }
    JVal parseArr() {
        JVal v; v.type = JVal::ARR;
        ++p; ws();
        if (p < s.size() && s[p] == ']') { ++p; return v; }
        while (true) {
            v.arr.push_back(parseVal());
            ws();
            if (p >= s.size()) fail("unterminated array");
            if (s[p] == ',') { ++p; continue; }
            if (s[p] == ']') { ++p; return v; }
            fail("expected , or ]");
        }
    }
    JVal parseObj() {
        JVal v; v.type = JVal::OBJ;
        ++p; ws();
        if (p < s.size() && s[p] == '}') { ++p; return v; }
        while (true) {
            ws();
            if (p >= s.size() || s[p] != '"') fail("expected string key");
            std::string key = parseStr();
            ws();
            if (p >= s.size() || s[p] != ':') fail("expected :");
            ++p;
            JVal val = parseVal();
            v.obj.emplace_back(key, std::move(val));
            ws();
            if (p >= s.size()) fail("unterminated object");
            if (s[p] == ',') { ++p; continue; }
            if (s[p] == '}') { ++p; return v; }
            fail("expected , or }");
        }
    }
};

std::string readAll(std::istream& in) {
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

std::string fmt(double x) {
    char buf[64];
    std::snprintf(buf, sizeof(buf), "%.10g", x);
    return buf;
}

/* Peak resident set size in KiB from /proc/self/status (Linux). */
long peak_rss_kib() {
    std::ifstream f("/proc/self/status");
    std::string line;
    while (std::getline(f, line)) {
        if (line.rfind("VmHWM:", 0) == 0) {
            long kb = 0;
            if (std::sscanf(line.c_str(), "VmHWM: %ld kB", &kb) == 1) return kb;
        }
    }
    return -1;
}

void printJsonError(const std::string& msg) {
    std::cout << "{\"ok\":false,\"error\":\"";
    for (char c : msg) {
        if (c == '"' || c == '\\') std::cout << '\\';
        std::cout << c;
    }
    std::cout << "\"}\n";
}

} // namespace

int main(int argc, char** argv) {
    std::string input;
    const char* jsonArg = nullptr;
    const char* fileArg = nullptr;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--json" && i + 1 < argc) jsonArg = argv[++i];
        else if (a == "--file" && i + 1 < argc) fileArg = argv[++i];
        else if (a == "--fdm") { ::setenv("BUSBAR_FDM_ONLY", "1", 1); }
        else if (a == "--version") { std::cout << busbar_version() << "\n"; return 0; }
        else if (a == "--help" || a == "-h") {
            std::cout << "usage: busbar-solve (--json TEXT | --file PATH | stdin) [--fdm]\n";
            return 0;
        } else {
            std::cerr << "unknown argument: " << a << "\n";
            return 2;
        }
    }
    try {
        if (jsonArg) input = jsonArg;
        else if (fileArg) {
            std::ifstream f(fileArg);
            if (!f) { printJsonError("cannot open file"); return 2; }
            input = readAll(f);
        } else {
            input = readAll(std::cin);
        }
        if (input.empty()) { printJsonError("empty input"); return 2; }

        JParser parser(input);
        JVal root = parser.parse();
        const JVal* g = root.find("grid");
        const JVal* sl = root.find("slots");
        const JVal* dr = root.find("drives");
        if (!g || g->type != JVal::NUM) throw std::runtime_error("missing numeric 'grid'");
        if (!sl || sl->type != JVal::ARR || sl->arr.size() != 8)
            throw std::runtime_error("'slots' must be an array of 8 values");
        if (!dr || dr->type != JVal::ARR || dr->arr.empty())
            throw std::runtime_error("'drives' must be a non-empty array");

        int grid = (int)std::lround(g->num);
        int slots[8];
        for (int k = 0; k < 8; ++k) {
            const JVal& v = sl->arr[k];
            slots[k] = (v.type == JVal::BOOL) ? (v.b ? 1 : 0) : (v.type == JVal::NUM && v.num != 0.0 ? 1 : 0);
        }
        int nf = (int)dr->arr.size();
        std::vector<double> om(nf), cur(nf);
        for (int i = 0; i < nf; ++i) {
            const JVal& d = dr->arr[i];
            const JVal* wo = d.find("omega");
            const JVal* ic = d.find("I");
            if (!wo || wo->type != JVal::NUM || !ic || ic->type != JVal::NUM)
                throw std::runtime_error("each drive needs numeric omega and I");
            om[i] = wo->num;
            cur[i] = ic->num;
        }

        double pTotal = 0, bPoint = 0;
        std::vector<double> pPer(nf), uRe(nf), uIm(nf);
        int rc = busbar_solve(grid, slots, nf, om.data(), cur.data(),
                              &pTotal, &bPoint, pPer.data(), uRe.data(), uIm.data());
        if (rc != BUSBAR_OK) {
            printJsonError(std::string("solver: ") + busbar_last_error());
            return 1;
        }
        std::cout << "{\"ok\":true,\"version\":\"" << busbar_version()
                  << "\",\"grid\":" << grid
                  << ",\"p_total\":" << fmt(pTotal)
                  << ",\"b_point\":" << fmt(bPoint)
                  << ",\"peak_rss_kb\":" << peak_rss_kib() << ",\"per\":[";
        for (int i = 0; i < nf; ++i) {
            if (i) std::cout << ',';
            std::cout << "{\"omega\":" << fmt(om[i]) << ",\"I\":" << fmt(cur[i])
                      << ",\"P\":" << fmt(pPer[i])
                      << ",\"u_re\":" << fmt(uRe[i]) << ",\"u_im\":" << fmt(uIm[i]) << '}';
        }
        std::cout << "]}\n";
        return 0;
    } catch (const std::exception& e) {
        printJsonError(e.what());
        return 1;
    }
}
