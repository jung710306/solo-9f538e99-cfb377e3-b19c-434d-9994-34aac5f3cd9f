# 旋盖机超扭矩告警 → 复检瓶号匹配模块（`torque_tracker`）

单时钟、可综合 Verilog 模块 + Icarus Verilog 实测 + FastAPI/Docker Compose 服务 + Yosys 综合检查。

> 业务问题：旋盖机报超扭矩时，质检员必须知道该复检哪一只瓶。模块把**告警流**与**到位（瓶号）流**按发生拍对齐，按发生顺序回报「原告警拍号 + 当时在位的 8 位瓶号」。

## 1. 需求与实现对照

| 需求 | 实现 |
|---|---|
| 单时钟可综合 Verilog，每拍接收当前 8 位拍号 | `rtl/torque_tracker.v`，`clk` 单时钟；`tick[7:0]` 每拍采样，内部按 255→0 回绕扩展为 16 位时间 |
| 到位/告警两路都带发生拍，各路按发生顺序、每拍最多一条，可延迟 0～3 拍 | 接口 `pos_tick` / `alm_tick` 为**发生拍**；测试向量按 `到达行 = 发生行 + d (0..3)` 生成，每通道到达严格有序、每行至多一条 |
| 告警按发生顺序回报原拍号 + 当时在位 8 位瓶号 | 报告队列按扩展发生时间取最旧告警（最小 ext），输出 `rep_tick`（原拍号）、`rep_bottle`、`rep_has`，每拍最多一条 |
| 到位与告警同拍归新瓶 | 归因取 `pos_ext <= alm_ext` 中**最大**发生时间的到位记录；同拍（差值 0）的到位记录自然胜出（关键样例 255 拍 → `0xA5`） |
| 同步复位丢弃待报记录和原归属 | `rst` 高有效、同步；复位清空告警表、到位历史环、tip 归属与输出寄存器；复位窗口内到达的记录不被接受（`reset_discard` 场景验证） |
| 两路复位后重新送数；首瓶到位前告警报无归属 | 复位后首条告警（拍 50）前无到位记录，实测 `rep_has=0, rep_bottle=0` |
| 样例跨 255→0：255 拍告警先到，同拍瓶号晚 3 拍送达 | `wrap_tie_late3`：行 255 送 `alm_tick=255`；行 258（`tick=2`）送 `pos_tick=255, bottle=0xA5`（延迟 3） |
| 连续送数不漏报、重报、错配 | 5 个场景共 **333 条**告警逐条与独立参考模型比对，35 项检查全过；`continuous_fullrate` 81 条、`continuous_delayed` 101 条满速率 |
| 发生到回报最多 4 拍 | 全部 333 条实测延迟 ∈ {1,3,4}，**最大 4**；关键样例实测延迟 = 4 |
| Docker Compose 启动 FastAPI，`/docs` 调用仿真接口，返回 Icarus 实测逐拍信号与告警延迟 | `Dockerfile` + `docker-compose.yml` + `app/main.py`；`POST /api/simulate` 返回每拍信号行与每条告警 `latency_cycles` |
| Yosys 确认综合通过且无锁存器 | `POST /api/synth` / `scripts/run_synth.sh`：`synth -top` 通过，网表仅含 DFF/SDFF，**0 个 latch 单元**，527 个触发器单元 |

## 2. 目录结构

```
rtl/torque_tracker.v          # 交付的可综合单时钟模块（Verilog-2005 风格）
sim/tb_torque_tracker.v       # 数据驱动测试台：读向量 mem，输出逐拍 trace + VCD
sim/gen_scenarios.py          # 生成 5 个场景的向量 .mem 与 expected.json（纯标准库）
sim/check_traces.py           # 用独立参考模型核对 trace（shell 流程用）
app/scenarios.py              # 场景定义、向量打包、独立参考归因模型
app/sim_runner.py             # 调 iverilog/vvp、解析 trace、核对、组装 API 响应
app/synth_runner.py           # 调 Yosys、解析 JSON 网表、锁存器检查
app/main.py                   # FastAPI：/docs、/api/simulate、/api/synth、/api/wave/{sid}
app/sim_cli.py / synth_cli.py # 命令行入口
synth/torque_tracker.ys       # 规范 Yosys 脚本（相对路径，仓库根目录运行）
scripts/run_sim.sh            # 生成向量 → iverilog 编译 → vvp 跑 5 场景 → 核对
scripts/run_synth.sh          # Yosys 综合 + 锁存器 JSON 检查
scripts/verify_all.sh         # 上面两者全跑
Dockerfile                    # python:3.12-slim-bookworm + iverilog + yosys + FastAPI
docker-compose.yml            # 服务 torque-tracker-api，端口 8000
requirements.txt
DELIVERY.md                   # 已实现 / 已验证 / 待补（含本沙箱限制的诚实说明）
```

## 3. 接口定义

### 3.1 DUT 端口（`rtl/torque_tracker.v`）

| 端口 | 位宽 | 方向 | 含义 |
|---|---|---|---|
| `clk` | 1 | in | 单时钟，上升沿采样 |
| `rst` | 1 | in | 同步复位，高有效；清空全部待报记录与归属 |
| `tick` | 8 | in | 当前拍号，每拍 +1，255→0 回绕 |
| `pos_valid` | 1 | in | 到位记录有效（每拍至多一条） |
| `pos_tick` | 8 | in | 该到位事件的**发生拍号** |
| `pos_bottle` | 8 | in | 8 位瓶号 |
| `alm_valid` | 1 | in | 告警记录有效（每拍至多一条） |
| `alm_tick` | 8 | in | 该告警事件的**发生拍号** |
| `rep_valid` | 1 | out reg | 回报有效脉冲（每拍至多一条，按发生顺序） |
| `rep_tick` | 8 | out reg | 回报的**原告警拍号** |
| `rep_bottle` | 8 | out reg | 归因瓶号；无归属时为 0 |
| `rep_has` | 1 | out reg | 1=已归因；0=首瓶到位前的无归属告警 |
| `alm_overflow` | 1 | out | 告警表溢出粘滞标志（合规激励下恒 0） |

参数：`ALM_DEPTH=16`（待报告警槽）、`POS_DEPTH=8`（最近到位历史环）。在题设速率/延迟契约下待报量上界约 5，深度余量充足。

### 3.2 时序与延迟计量约定

- 测试向量第 `p` 行在上升沿序号 `p` 被 DUT 采样，该行 `tick = p & 0xFF`。
- 事件发生行 `o`（其发生拍 `o & 0xFF`），送达行 `a = o + d`，`d ∈ 0..3`。
- trace 监视器在上升沿**有效区**读取已寄存输出：在采样第 `d` 行时完成匹配并寄存器装载的回报，最早在第 `d+1` 行的 `rep_valid=1` 被采到。
- API 的 `latency_cycles = report_row - occ_row`，即从发生拍到回报在接口上被观测到的拍数；契约 `0 ≤ latency ≤ 4`。
- 关键样例：告警发生行 255；同拍瓶号送达行 258（晚 3 拍）；DUT 在边 258 完成匹配并寄存 `0xA5`；trace 第 259 行观测到回报 → **延迟 4**。

## 4. Docker Compose 启动（推荐交付方式）

```bash
# 仓库根目录
docker compose up --build
# 服务启动后打开：
#   http://localhost:8000/docs        # Swagger UI，可直接 Try it out
#   http://localhost:8000/           # 简易导航页
#   http://localhost:8000/api/health # 工具链版本
```

在 `/docs` 中找到 `POST /api/simulate` → **Try it out** → **Execute**（请求体可留 `{}`）。返回 JSON 中：

- `summary`：5 场景、333 条报告、35 项检查全过、`max_latency_cycles=4`；
- `scenarios[].cycles[]`：**逐拍信号**（row/tick/rst/两路 valid 与载荷/回报 valid 与载荷/overflow）；
- `scenarios[].reports[]`：每条告警的 `occ_row/occ_tick`、`report_row`、`latency_cycles`、实际瓶号/`rep_has`、`match`；
- `scenarios[].checks[]`：参考模型核对项（计数、顺序、拍号、瓶号、有无归属、延迟上限、复位丢弃、关键样例定点）。

命令行等价调用：

```bash
curl -s -X POST http://localhost:8000/api/simulate -H 'Content-Type: application/json' -d '{}' | python3 -m json.tool | less
curl -s -X POST http://localhost:8000/api/synth
curl -s -OJ http://localhost:8000/api/wave/wrap_tie_late3   # 下载关键样例 VCD
```

只跑单个场景：`POST /api/simulate` body `{"scenarios":["wrap_tie_late3"]}`。
`GET /api/simulate` 与 `GET /api/synth` 是免 body 的便捷入口。

容器内工具：Debian bookworm 的 `iverilog`（Icarus Verilog）与 `yosys`，Python 3.12 + FastAPI/uvicorn。生成的 trace/VCD/综合报告通过 bind mount 持久化到宿主 `sim/build/`、`synth/build/`。

## 5. 不使用 Docker 的本地验证

需要 `iverilog`/`vvp` 与 `yosys`（Debian/Ubuntu：`apt-get install -y iverilog yosys`；或 conda-forge：`micromamba create -p ./eda -c conda-forge iverilog yosys`）。Python 检查脚本仅用标准库；启动 Web 服务需要 `pip install -r requirements.txt`。

```bash
# 一键：仿真 + 综合（使用 PATH 上的 iverilog/vvp/yosys）
bash scripts/verify_all.sh

# 或分步
bash scripts/run_sim.sh      # 生成向量、编译、5 场景 vvp、参考核对
bash scripts/run_synth.sh    # Yosys 综合 + 锁存器检查

# 命令行直接看 API 同款结果（不需要 FastAPI）
python3 -m app.sim_cli
python3 -m app.synth_cli

# 启动 Web 服务（本地）
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

工具不在 PATH 时可用环境变量覆盖：`IVERILOG_BIN=/path/iverilog YOSYS_BIN=/path/yosys bash scripts/run_synth.sh`（shell 脚本用 `IVERILOG`/`VVP`/`YOSYS` 变量）。

## 6. 五个仿真场景与实测结果（Icarus Verilog 13.0 实测）

| sid | 内容 | 周期 | 告警数 | 实测延迟分布 | 结果 |
|---|---|---:|---:|---|---|
| `wrap_tie_late3` | **规定样例**：跨 255→0；拍 255 告警行 255 先到，同拍瓶 `0xA5` 行 258 晚 3 拍；拍 0 瓶 `0x03` 行 259；含同拍/跨拍配对 | 280 | 6 | 1×2、3×1、**4×3** | 全对 |
| `continuous_fullrate` | 两路每行一条、零延迟，行 20–100 共 81 对同拍事件 | 130 | 81 | 全部 1 | 全对 |
| `delayed_streams` | 到位每 2 拍（71 条）、告警每拍（141 条），LCG 确定性 0–3 拍延迟、保序不碰撞 | 190 | 141 | 全部 4（ Deadline 路径压满） | 全对 |
| `reset_discard` | 行 34–37 同步复位；拍 32 待报告警与其晚到瓶号在复位窗口被丢弃；复位后拍 50 告警无归属；拍 60 同拍新瓶 `0x88` | 100 | 4（另有 1 条被复位丢弃） | 1×2、4×2 | 全对 |
| `continuous_delayed` | 两路同时满速率 101 拍，各自独立 0–3 拍延迟与跨通道偏斜 | 170 | 101 | 全部 4 | 全对 |

合计 **333 条报告、35 项自动检查全部通过，最大延迟 4 拍，`alm_overflow` 全程为 0**。关键样例逐条实测：

```
tick 248 -> row 249 lat 1 bottle 0x11   (同拍新瓶)
tick 255 -> row 259 lat 4 bottle 0xA5   (规定样例：告警先到、瓶号晚 3 拍)
tick   0 -> row 260 lat 4 bottle 0x03   (跨 255->0，正确归到 wrap 后同拍新瓶)
tick   4 -> row 261 lat 1 bottle 0x04
tick   6 -> row 266 lat 4 bottle 0x04  (最新在位瓶为拍 4 的 0x04)
tick   9 -> row 268 lat 3 bottle 0x05
```

关键三行原始 trace（`sim/build/traces/wrap_tie_late3.txt`）：

```
C 255 255 0 0 0 0 1 255 0 248 17 1 0     # 行255：tick=255，alm_valid，alm_tick=255（告警先到）
C 258   2 0 1 255 165 0 0 0 248 17 1 0   # 行258：tick=2（已回绕），pos_tick=255,bottle=165=0xA5（晚3拍）
C 259   3 0 1   0   3 0 0 1 255 165 1 0  # 行259：rep_valid=1，rep_tick=255，rep_bottle=165=0xA5，rep_has=1
```

## 7. RTL 设计要点

1. **16 位扩展拍号**：`tick` 是 8 位回绕计数；内部用 `{epoch, tick}` 扩展，epoch 在检测到 `255→0` 时加一，并在回绕当拍做组合校正。收到的 8 位发生拍按「到达距发生 ≤3」映射到正确纪元，所有排序/期限比较用 16 位精确整数，跨回绕无歧义。
2. **有序最旧优先调度**：每拍组合选出告警表 + 当拍输入中扩展时间最小的告警作为 head，保证回报严格按发生顺序；把当拍输入作为「虚拟槽」参与选择，避免最大延迟告警因寄存入表多等一拍。
3. **归因扫描**：对 head 扫描到位历史环（`POS_DEPTH=8`）与当拍到位输入，取 `ext <= head_ext` 的最大 ext 瓶号；同拍即新瓶。
4. **安全完成条件（兼顾快路径与 4 拍上界）**：
   - `horizon_ok = now >= T+3`：延迟上界 3 保证发生拍 ≤ T 的到位记录到该拍已全部送达，结果完备；
   - `prefix_ok`：保序到位流的已送达前缀 tip 已达到 T 时可立即解析（零/短延迟常态路径，实测延迟 1–3）。
   - 两者满足其一即回报；无任何到位候选时以 `rep_has=0` 回报。
5. **复位**：同步复位清空两个存储数组、写指针、tip 归属、粘滞溢出与全部输出寄存器；复位分支不接收输入。
6. **可综合性**：纯 `always @(posedge clk)` 时序逻辑 + 全赋值组合块；无 latch、无异步复位、无 SystemVerilog 专属语法（仅测试台用 `-g2012`）。

## 8. Yosys 综合结果

`yosys -s synth/torque_tracker.ys` 实测通过两个版本：沙箱 conda 的 Yosys 0.71，以及 Docker 镜像将安装的 Debian bookworm **Yosys 0.23-6**（用官方 deb 解包实测，rc=0）：

- `synth -top torque_tracker` 与 `check` 通过，rc=0；
- 写出 `synth/build/torque_tracker_synth.v` 与 `torque_tracker_stat.json`；
- 网表单元仅 `$_DFF_P_`（8）、`$_SDFF_PP0_`（34）、`$_SDFFE_PP0P_`（293）、`$_SDFFCE_PN0P_`（192）及组合门；
- **latch 单元数 = 0**（`scripts/check_latch.py` 与 `/api/synth` 均判定 `latch_free=true`）。

仿真同样在两个 Icarus 版本上全过：conda **Icarus Verilog 13.0** 与 Debian bookworm **Icarus Verilog 11.0-1.1+b1**（Dockerfile 内的版本），5 场景 333 条报告结果一致。

## 9. 复现实验产物

运行后生成（已在 `.gitignore` 忽略，不入库）：

- `sim/build/scenarios/*.mem`、`expected.json`：向量与参考期望；
- `sim/build/torque_sim`：编译出的仿真可执行体；
- `sim/build/traces/*.txt`：逐拍 trace；`*.vcd`：波形（可用 GTKWave 打开）；
- `synth/build/torque_tracker_synth.v`、`torque_tracker_stat.json`、`yosys*.log`。

## 10. 验证状态与环境说明

详见 [DELIVERY.md](DELIVERY.md)。本开发沙箱内没有 Docker 守护进程（容器内非 root、无 `/var/run/docker.sock`、无 docker CLI），因此 **Docker Compose 未在本沙箱实际构建/启动**；等价验证已用沙箱内安装的 Icarus Verilog 13.0、Yosys 0.71 与独立 venv 中的 FastAPI/uvicorn 完成，HTTP 接口逐端点实测通过。Dockerfile/compose 按 Debian bookworm + 官方 Python 镜像编写，包名已核对存在。
