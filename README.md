# 母排柜涡流热耗 / 漏磁保护台（Busbar Protection Console）

面向母排柜送电与抽板穿线场景的网页保护台：在方腔 `[0,1]²` 上求解
涡流复场方程，核算各路馈线的涡流热耗 `P_ω` 与 `(0.5,0.5)` 处漏磁场幅，
并与装槽配置、热耗/场幅限值联动完成合闸拒合与逆序跳开；状态持久化、
重启保留；提供 **32×32 与 64×64 双网格并列结果，按 64×64 细格判定**。

数值核心是一个**零第三方依赖的 C++17 求解库**（带带复数 LU，峰值内存
远低于 32 MiB），Web 后端通过 `ctypes` 直接链接调用；台架也可直接链接
`libbusbar_solver.so/.a` 或使用 `busbar-solve` CLI。

## 物理与数值模型

方腔 `[0,1]²`；竖直条带 `x∈[1/4,3/8]` 沿 `y` 均分为 8 个槽
（0～7 号，槽 `k` 对应 `y∈[k/8,(k+1)/8]`）。装板槽取 `σ=40`，其余 `σ=0`。

对每个**不同频率** `ω`（同频合闸电流先求和为 `I_ω`）求解

```
−∇²u + i·ω·σ·u = 0            in [0,1]²
u(0,y) = I_ω·sin(π y)         （x=0 驱动壁）
u = 0                          （其余三壁）
```

节点中心五点差分（`N` 为每边等分数，`N+1` 个节点；32/64 时槽边与条带边
恰好落在网格线上），h² 缩放后形成带宽 `N−1` 的复对称线性系统，带带 LU
直接求解（实部为对称正定 Dirichlet Laplacian，无需选主元）。

指标：

```
P_ω = ω · ∬ σ |u|² dxdy          （h² 节点求积）
P   = Σ_ω P_ω
B   = sqrt( Σ_ω |u_ω(0.5,0.5)|² )
```

`(0.5,0.5)` 在 32/64 网格上均为精确节点。

## 脚本化验收场景（题目给定）

装 1～6 槽、限值 `P_max=0.16`、`B_max=0.65`：

| 步骤 | 操作 | 细格结果 / 保护动作 |
|---|---|---|
| 1 | 合闸 `(ω=5,I=1)` | 接受 |
| 2 | 合闸 `(ω=2,I=1)` | `P=0.1453`，`B=0.5262`（达标） |
| 3 | 合闸 `(ω=5,I=0.5)`（与 #1 同频，`I_5→1.5`） | **拒合**（投影超限），状态不变 |
| 4 | 抽 3、4 槽（剩余 {1,2,5,6}） | 细格超限 → 按合闸逆序跳开最后合上的 `(2,1)` |
| 5 | 仅剩 `(5,1)` | `P=0.1027`（±1e-3），`B=0.2356`（±5e-3），达标 |

非法 `ω∉(0,50]`、`I≤0`、限值非正、槽位非 0/1、超过 8 路馈线均返回
HTTP 400 且不改变状态。所有配置/馈线/事件原子写入状态文件，重启后恢复。

## 目录结构

```
include/busbar/solver.h   稳定 C ABI + C++ API（台架链接入口）
cpp/solver.cpp            有限差分 + 带带复 LU 求解库
cpp/cli.cpp               busbar-solve JSON CLI
tests/test_solver.cpp     锚点/线性/校验 C++ 测试（make test）
web/server.py             Python 标准库 HTTP 服务 + JSON API
web/solver_ffi.py         ctypes 绑定（Web 调用 C++ 库）
web/protect.py            状态机：校验/同频求和/细格判定/逆序跳闸/持久化
web/static/               原生 HTML/CSS/JS 网页保护台
scripts/selfcheck.py      复现+验收自测（支持 --output-dir，默认 mktemp 私有目录）
samples/                  场景输入样本
Dockerfile                多阶段构建（g++ 编译库 + python:3.11-slim 运行）
docker-compose.yml       一键启动 + 状态卷 + 健康检查
```

## 构建与运行

### 方式 A：Docker Compose（推荐）

```bash
docker compose up --build        # http://localhost:8080
```

状态保存在命名卷 `busbar-data:/data/state.json`，重启容器状态保留。
可用 `BUSBAR_PORT=9000 docker compose up --build` 改端口。

### 方式 B：本机直接运行（只需 g++/make 与 Python 3.11 标准库）

```bash
make lib cli                     # 产出 build/libbusbar_solver.{so,a} 与 build/busbar-solve
python3 web/server.py            # http://127.0.0.1:8080
# 可选环境变量：BUSBAR_PORT BUSBAR_HOST BUSBAR_DATA_DIR BUSBAR_STATE_FILE BUSBAR_LIB
```

### 台架链接 C++ 库

```bash
make lib                         # build/libbusbar_solver.so / .a
# C ABI：
int busbar_solve(int grid, const int* slots8, int nf,
                 const double* omega, const double* current,
                 double* p_total, double* b_point,
                 double* p_per, double* u_re, double* u_im);
# 链接：-Iinclude -Lbuild -lbusbar_solver   （或直接用 build/libbusbar_solver.a）
```

CLI 示例：

```bash
./build/busbar-solve --json '{"grid":64,"slots":[0,1,1,1,1,1,1,0],
  "drives":[{"omega":5,"I":1},{"omega":2,"I":1}]}'
```

## 自测 / 复现

```bash
python3 scripts/selfcheck.py                      # 自动构建、跑全部检查
python3 scripts/selfcheck.py --output-dir /tmp/solo-check.xxx --keep
```

脚本会：构建 C++ 库；用 ctypes 与 CLI 两条路径核对两个锚点的 32/64 网格
数值与容差；检查 CLI 峰值 RSS < 32 MiB；启动真实 HTTP 服务回放完整
合分闸/拒合/抽槽跳闸流程；校验非法值 400；杀掉服务并以同一状态目录重启
验证持久化；最后把机器可读结果写入 `docs/selfcheck-result.json`。
默认临时目录 `mktemp -d /tmp/solo-check.XXXXXXXX`，成功后清理。

## HTTP API 摘要

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 服务、求解库路径/版本、状态文件 |
| GET | `/api/state` | 槽位/限值/馈线/事件 + 32&64 网格结果 |
| POST | `/api/close` | `{omega,I}` 合闸；返回 `accepted` 与投影/当前结果 |
| POST | `/api/open` | `{id}` 手动分闸 |
| PUT | `/api/slots` | `{slots:[8×0/1]}` 装槽变更并联动跳闸 |
| PUT | `/api/limits` | `{p_limit,b_limit}` 限值变更并联动跳闸 |
| POST | `/api/reset` | 恢复默认 |
| POST | `/api/solve` | 无状态求解 `{grid|grids,slots,drives}` |

## 验证结果

见 [`docs/VERIFICATION.md`](docs/VERIFICATION.md) 与
[`docs/selfcheck-result.json`](docs/selfcheck-result.json)（由
`scripts/selfcheck.py` 生成）。
