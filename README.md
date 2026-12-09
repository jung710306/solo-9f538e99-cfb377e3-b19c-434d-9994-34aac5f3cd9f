# 旋盖机超扭矩告警 → 复检瓶号匹配（`torque_tracker`）+ 出料口剔除控制（`reject_ctrl`）

单时钟、可综合 Verilog 模块 ×2 + Icarus Verilog 实测 + FastAPI/Docker Compose 服务 + Yosys 综合检查。

> 业务问题：旋盖机报超扭矩时，质检员必须知道该复检哪一只瓶（`torque_tracker`：把告警流与到位瓶号流按发生拍对齐回报）；出料口还要把那只瓶自动送去复检（`reject_ctrl`：转盘携带在途瓶，到出料口时对被告警命中的瓶触发气阀剔除）。

## 1. 需求与实现对照（剔除控制器 `reject_ctrl`，本次新增）

| 需求 | 实现 |
|---|---|
| 单时钟 Verilog 剔除控制器，综合后无锁存器 | `rtl/reject_ctrl.v`，`clk` 单时钟、纯同步时序 + 全赋值组合逻辑；Yosys 网表仅 DFF 类单元 + 组合门，**0 latch** |
| 步进请求获准时转盘才前移一格 | `step_grant = step_req & ~rst & (~slot7_bad \| valve_ready)`；只有 `step_grant=1` 的拍转盘移位 |
| 新瓶在步进拍入盘，再走满 8 格的那拍出料 | 8 级移位寄存器：grant 拍新槽入 `slot[0]`，该瓶在之后第 8 个 grant 拍从 `slot[7]` 出料（入盘 grant g → 出料 grant g+8，实测逐拍核对） |
| 沿用现有到位和告警输入，两路都可迟到 0～3 拍 | 同样的 `pos_valid/pos_tick/pos_bottle`、`alm_valid/alm_tick` 接口与 16 位扩展拍号纪元；记录按发生拍映射，0～3 拍送达 |
| 每瓶只在入盘当拍及随后 3 拍内可能告警，归属规则照旧 | 告警在其发生拍 T+3（完备期限，此前 ≤T 的到位记录已全部送达）归属到「入盘拍 ≤ T 的最晚**有瓶**槽」；同拍归新瓶 |
| 同号两只在途瓶只剔除被告警命中的那只；同一只瓶只触发一次 | 坏瓶标志是**逐槽**粘滞位（不按瓶号）；只在出料 grant 拍触发气阀一次。`same_number` 场景：8 只连号 0x77 瓶只有第 6、9 拍入盘的两只被剔除 |
| 气阀两次触发至少相隔 3 拍 | `valve_ready = now ≥ last_trigger + 3`；实测全部场景 `valve_min_gap = 3` |
| 良瓶或空格通过时步进请求当拍获准 | Mealy 组合输出：`slot[7]` 非坏瓶时 `step_req` 当拍即 `step_grant=1`（同拍可见） |
| 坏瓶须等气阀可用，持续请求时最多等 2 拍 | 坏瓶在出料口等待 `valve_ready`；气阀 3 拍间隔 ⇒ 最长等 2 拍。`valve_spacing` 场景实测连续坏瓶剔除于第 12/15/18/21 拍，每次恰停 2 拍 |
| 同步复位清空转盘和待剔除状态 | `rst` 高有效同步：清空 8 槽、待归属告警队列、气阀冷却计时、纪元与全部输出；复位窗口内到达的记录不接收 |
| `POST /api/reject/simulate` 接收最多 2048 拍的步进请求、到位、告警、复位信号，返回实测逐拍步进放行、出料及剔除信号 | FastAPI 端点：body `{"cycles":[{rst,step_req,pos_valid,pos_tick,pos_bottle,alm_valid,alm_tick}, ...]}`（≤2048 拍，拍号隐式 = 行号 & 0xFF）；返回 Icarus 实测逐拍 `step_grant/disch_valid/disch_bottle/rej_valid/rej_bottle` 及参考模型逐拍核对、规格属性检查 |
| 原仿真接口照常可用 | `POST /api/simulate`（torque_tracker 5 场景 333 条报告）未改动，实测仍全部通过 |
| 仿真服务可通过 Docker Compose 启动 | 同一 `docker-compose.yml`（单服务 8000 端口）同时暴露新旧接口，无需改动 |

## 2. 需求与实现对照（匹配模块 `torque_tracker`，原有）

| 需求 | 实现 |
|---|---|
| 单时钟可综合 Verilog，每拍接收当前 8 位拍号 | `rtl/torque_tracker.v`，`clk` 单时钟；`tick[7:0]` 每拍采样，内部按 255→0 回绕扩展为 16 位时间 |
| 到位/告警两路都带发生拍，各路按发生顺序、每拍最多一条，可延迟 0～3 拍 | 接口 `pos_tick` / `alm_tick` 为**发生拍**；测试向量按 `到达行 = 发生行 + d (0..3)` 生成 |
| 告警按发生顺序回报原拍号 + 当时在位 8 位瓶号 | 报告队列按扩展发生时间取最旧告警，输出 `rep_tick`/`rep_bottle`/`rep_has`，每拍最多一条 |
| 到位与告警同拍归新瓶 | 归因取 `pos_ext <= alm_ext` 中**最大**发生时间的到位记录 |
| 同步复位丢弃待报记录和原归属 | `rst` 高有效、同步；清空告警表、到位历史环、tip 归属与输出寄存器 |
| 两路复位后重新送数；首瓶到位前告警报无归属 | 复位后首条告警报 `rep_has=0, rep_bottle=0` |
| 样例跨 255→0：255 拍告警先到，同拍瓶号晚 3 拍送达 | `wrap_tie_late3`：行 255 送 `alm_tick=255`；行 258 送 `pos_tick=255, bottle=0xA5` |
| 连续送数不漏报、重报、错配 | 5 个场景共 **333 条**告警逐条与独立参考模型比对，35 项检查全过 |
| 发生到回报最多 4 拍 | 全部 333 条实测延迟 ∈ {1,3,4}，**最大 4** |
| Docker Compose 启动 FastAPI，`/docs` 调用仿真接口 | `Dockerfile` + `docker-compose.yml` + `app/main.py` |
| Yosys 确认综合通过且无锁存器 | `POST /api/synth`：527 个触发器单元，**0 个 latch 单元** |

## 3. 目录结构

```
rtl/torque_tracker.v          # 匹配模块：告警 -> 复检瓶号（原有）
rtl/reject_ctrl.v             # 剔除控制器：出料口气阀剔除（本次新增）
sim/tb_torque_tracker.v       # 匹配模块数据驱动测试台
sim/tb_reject_ctrl.v          # 剔除控制器数据驱动测试台（40 位向量，Mealy 输出同拍观测）
sim/gen_scenarios.py          # 匹配模块向量生成（shell 流程）
sim/check_traces.py           # 匹配模块 trace 核对（shell 流程）
sim/gen_reject_scenarios.py   # 剔除控制器向量生成（shell 流程）
sim/check_reject_traces.py    # 剔除控制器 trace 核对（shell 流程）
app/scenarios.py              # 匹配模块场景 + 独立参考归因模型
app/reject_model.py           # 剔除控制器逐拍参考模型（可执行规格）
app/reject_scenarios.py       # 剔除控制器 9 个内置场景 + 激励契约校验
app/sim_runner.py             # 匹配模块 Icarus 运行 + 核对
app/reject_runner.py          # 剔除控制器 Icarus 运行 + 逐拍/属性核对
app/synth_runner.py           # Yosys 综合 + 锁存器检查（两个模块）
app/main.py                   # FastAPI：/docs、/api/simulate、/api/reject/simulate、/api/synth、/api/reject/synth、波形下载
app/sim_cli.py / synth_cli.py / reject_cli.py   # 命令行入口
synth/torque_tracker.ys       # 匹配模块 Yosys 脚本
synth/reject_ctrl.ys          # 剔除控制器 Yosys 脚本
scripts/run_sim.sh            # 两个模块：生成向量 → 编译 → 全部场景 → 核对
scripts/run_synth.sh          # 两个模块：Yosys 综合 + 锁存器检查
scripts/check_latch.py        # 两个网表的 latch 判定
scripts/verify_all.sh         # 仿真 + 综合一键验证
Dockerfile / docker-compose.yml / requirements.txt
DELIVERY.md                   # 交付说明（含本沙箱验证记录）
```

## 4. 剔除控制器接口（`rtl/reject_ctrl.v`）

### 4.1 DUT 端口

| 端口 | 位宽 | 方向 | 含义 |
|---|---|---|---|
| `clk` | 1 | in | 单时钟，上升沿采样 |
| `rst` | 1 | in | 同步复位，高有效；清空转盘与待剔除状态 |
| `tick` | 8 | in | 当前拍号，每拍 +1，255→0 回绕（与匹配模块相同约定） |
| `step_req` | 1 | in | 步进请求：请求转盘前移一格 |
| `pos_valid` / `pos_tick` / `pos_bottle` | 1/8/8 | in | 到位记录：某瓶在 `pos_tick` 拍入盘，瓶号 `pos_bottle`；可迟到 0～3 拍 |
| `alm_valid` / `alm_tick` | 1/8 | in | 超扭矩告警：发生于 `alm_tick` 拍；可迟到 0～3 拍 |
| `step_grant` | 1 | out | **Mealy 同拍输出**：本拍请求获准，转盘前移一格 |
| `disch_valid` / `disch_bottle` | 1/8 | out | 本拍有瓶出料及其瓶号（空格出料时 `disch_valid=0`） |
| `rej_valid` / `rej_bottle` | 1/8 | out | 本拍气阀触发及被剔除瓶号 |
| `pend_overflow` | 1 | out | 待归属告警队列溢出粘滞标志（合规激励下恒 0） |

参数：`SLOTS=8`（入盘口到出料口的槽数）、`PQ_DEPTH=4`（待归属告警槽，合规激励下最多占 3）。

### 4.2 时序约定

- 测试向量第 `p` 行在上升沿序号 `p` 被采样，`tick = p & 0xFF`；事件发生行 `o` 携带发生拍 `o & 0xFF`，送达行 `a = o + d`，`d ∈ 0..3`。
- 输出为 Mealy 组合输出：第 `p` 行的 `step_grant/disch/rej` 由第 `p` 行输入与当前寄存状态决定，**同拍**出现在 trace 第 `p` 行——「当拍获准」可直接在 trace 上核对。
- 入盘 grant 序号 g 的瓶在 grant 序号 g+8 出料；坏瓶标志与瓶号在该瓶入盘后第 7 拍前必然就绪（到位 ≤ 入盘+3、告警归属 ≤ 发生拍+3 ≤ 入盘+6），出料决策永远使用已完备信息。

## 5. Docker Compose 启动（推荐交付方式）

```bash
# 仓库根目录
docker compose up --build
# 服务启动后打开：
#   http://localhost:8000/docs        # Swagger UI，可直接 Try it out
#   http://localhost:8000/           # 简易导航页
#   http://localhost:8000/api/health # 工具链版本
```

在 `/docs` 中找到 **`POST /api/reject/simulate`** → **Try it out** → **Execute**（body 留空 `{}` 即运行内置演示场景 `demo`）。返回 JSON 中：

- `runs[0].cycles[]`：**逐拍实测信号**（row/tick/rst/step_req/两路记录/`step_grant`/`disch_valid`/`disch_bottle`/`rej_valid`/`rej_bottle`/`pend_overflow`）；
- `runs[0].checks[]`：参考模型逐拍比对 + 规格属性检查（气阀间隔 ≥3、坏瓶等待 ≤2、良瓶/空格当拍获准、入盘 8 格出料、同瓶只剔一次、复位静默、无溢出）；
- `runs[0].summary`：grant/出料/剔除计数、最长停顿、气阀最小间隔。

自定义激励（最多 2048 拍）：

```bash
curl -s -X POST http://localhost:8000/api/reject/simulate \
  -H 'Content-Type: application/json' \
  -d '{"cycles":[
        {"rst":1},{"rst":1},{"rst":1},{"rst":1},
        {"step_req":1,"pos_valid":1,"pos_tick":4,"pos_bottle":66},
        {"step_req":1,"alm_valid":1,"alm_tick":4},
        {"step_req":1},{"step_req":1},{"step_req":1},{"step_req":1},
        {"step_req":1},{"step_req":1},{"step_req":1},{"step_req":1}
      ]}' | python3 -m json.tool | less
# 第 4 拍入盘的 0x42 号瓶被告警命中 -> 第 12 拍出料时 rej_valid=1, rej_bottle=0x42
```

激励契约（违反返回 422）：每路每拍至多一条记录；发生拍 = 到达拍 − d（d ∈ 0..3）且不早于第 0 拍；每路发生拍严格递增。复位拍内到达的记录被丢弃（合法激励，不报错）。

其他端点：

```bash
curl -s -X POST http://localhost:8000/api/reject/simulate -H 'Content-Type: application/json' -d '{"scenario":"valve_spacing"}'
curl -s http://localhost:8000/api/reject/scenarios          # 9 个内置场景清单
curl -s -X POST http://localhost:8000/api/reject/synth      # 剔除控制器 Yosys 综合 + 锁存器检查
curl -s -OJ http://localhost:8000/api/reject/wave/demo      # 下载剔除场景 VCD（需先 keep_vcd=true 运行）
curl -s -X POST http://localhost:8000/api/simulate -H 'Content-Type: application/json' -d '{}'   # 原匹配模块接口（照常可用）
curl -s -X POST http://localhost:8000/api/synth             # 原匹配模块综合检查
```

## 6. 不使用 Docker 的本地验证

需要 `iverilog`/`vvp` 与 `yosys`（Debian/Ubuntu：`apt-get install -y iverilog yosys`；或 conda-forge：`micromamba create -p ./eda -c conda-forge iverilog yosys`）。Python 检查脚本仅用标准库；启动 Web 服务需要 `pip install -r requirements.txt`。

```bash
# 一键：两个模块的仿真 + 综合
bash scripts/verify_all.sh

# 或分步
bash scripts/run_sim.sh      # torque_tracker 5 场景 + reject_ctrl 9 场景，全部参考核对
bash scripts/run_synth.sh    # 两个模块 Yosys 综合 + 锁存器检查

# 命令行直接看 API 同款结果（不需要 FastAPI）
python3 -m app.sim_cli       # 匹配模块
python3 -m app.reject_cli    # 剔除控制器
python3 -m app.synth_cli     # 综合（匹配模块）

# 启动 Web 服务（本地）
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

工具不在 PATH 时可用环境变量覆盖：`IVERILOG_BIN=/path/iverilog YOSYS_BIN=/path/yosys bash scripts/run_synth.sh`（shell 脚本用 `IVERILOG`/`VVP`/`YOSYS`/`PYTHON` 变量）。

## 7. 剔除控制器仿真场景与实测结果（Icarus Verilog 13.0 实测）

| sid | 内容 | 周期 | 剔除数 | 关键实测 | 结果 |
|---|---|---:|---:|---|---|
| `demo` | 默认演示：良瓶流、单只剔除、同号瓶对、连续坏瓶 pacing | 70 | 4 | 剔除于 18/32/44/47；45–46 停 2 拍 | 全对 |
| `good_flow` | 全良瓶 + 每 3 槽一空，连续请求 | 44 | 0 | 每拍获准；首瓶入盘(4)→出料(12) 恰 8 格 | 全对 |
| `valve_spacing` | 4 只连续坏瓶；0x52 瓶到位记录晚 3 拍恰落在归属期限拍 | 44 | 4 | 剔除于 **12/15/18/21**，每次恰停 2 拍，间隔恰 3 | 全对 |
| `same_number` | 8 只连号 0x77 瓶，仅第 6、9 拍入盘的两只有告警 | 36 | 2 | 仅 14、17 拍剔除；其余 0x77 瓶照常通过 | 全对 |
| `late_records` | 两路 0～3 拍延迟；窗口末拍告警且晚 3 拍送达；空槽归属 | 90 | 4 | 剔除于 28/38/41/57；空槽不错剔 | 全对 |
| `wrap_reset` | 跨 255→0 回绕 + 行 200–203 同步复位 | 290 | 4 | 复位清除在途坏瓶（195 号瓶不被剔除）；复位后首批 8 槽为空，212 拍才恢复出料 | 全对 |
| `stall_hold` | 请求间歇（11–15、31–33 停） | 64 | 2 | 无请求不前移；出料按 grant 计数恰 8 格 | 全对 |
| `fuzz_a` / `fuzz_b` | 种子随机激励：随机请求间隙/空槽/告警/延迟/中途复位 | 400×2 | 33 / 30 | 逐拍与参考模型一致；气阀间隔 ≥3 | 全对 |

合计 9 场景、**132 项自动检查全部通过**：参考模型逐拍一致（6 路输出 × 全部周期）、气阀最小间隔 = 3、坏瓶最长停 2 拍、良瓶/空格 0 等待、出料全部满足入盘 8 格、被告警瓶各剔一次、未告警瓶零误剔、复位拍无任何输出、`pend_overflow` 全程为 0。

关键 trace 行（`sim/build/traces/reject_valve_spacing.txt`，行 12–15）：

```
C 12 ... req=1 grant=1 disch=1 bottle=80 rej=1   # 0x50 坏瓶到出料口，当拍剔除
C 13 ... req=1 grant=0                            # 气阀冷却，请求暂拒（停 1）
C 14 ... req=1 grant=0                            # 停 2
C 15 ... req=1 grant=1 disch=1 bottle=81 rej=1   # 冷却结束，0x51 剔除（与上次恰隔 3 拍）
```

## 8. 匹配模块仿真场景与实测结果（原有，未改动）

| sid | 内容 | 周期 | 告警数 | 实测延迟分布 | 结果 |
|---|---|---:|---:|---|---|
| `wrap_tie_late3` | **规定样例**：跨 255→0；拍 255 告警行 255 先到，同拍瓶 `0xA5` 行 258 晚 3 拍 | 280 | 6 | 1×2、3×1、**4×3** | 全对 |
| `continuous_fullrate` | 两路每行一条、零延迟，行 20–100 共 81 对同拍事件 | 130 | 81 | 全部 1 | 全对 |
| `delayed_streams` | 到位每 2 拍（71 条）、告警每拍（141 条），LCG 确定性 0–3 拍延迟 | 190 | 141 | 全部 4 | 全对 |
| `reset_discard` | 行 34–37 同步复位；复位窗口丢弃待报记录 | 100 | 4（另 1 条被复位丢弃） | 1×2、4×2 | 全对 |
| `continuous_delayed` | 两路同时满速率 101 拍，各自独立 0–3 拍延迟 | 170 | 101 | 全部 4 | 全对 |

合计 **333 条报告、35 项检查全部通过，最大延迟 4 拍，`alm_overflow` 全程为 0**。

## 9. RTL 设计要点（剔除控制器）

1. **转盘即 8 级移位寄存器**：每槽 `{有效, 入盘拍(16 位扩展), 有瓶, 瓶号, 坏瓶}`；仅 `step_grant` 拍移位，新槽以当前扩展拍号入 `slot[0]`，`slot[7]` 为出料口。
2. **16 位扩展拍号**：与 `torque_tracker` 相同的纪元方案（255→0 时 epoch+1，回绕当拍组合校正），到位/告警发生拍按「到达距发生 ≤3」映射，跨回绕无歧义。
3. **延迟归属（完备期限）**：告警先入 4 槽待归属队列，到其发生拍 T+3 才归属——此时 ≤T 的到位记录已全部送达，「有瓶」标志完备，归属 = 入盘拍 ≤ T 的最晚有瓶槽；恰在期限拍送达的告警（延迟 3）走组合旁路当拍归属，不寄存。归属结果（坏瓶标志）最迟于入盘+7 拍可见，早于该瓶到达出料口的入盘+8 拍，决策信息必然完备。
4. **Mealy 放行决策**：`step_grant = step_req & ~rst & (~slot7_bad | valve_ready)`，同拍响应；`valve_ready = now ≥ last_trigger + 3` 保证气阀间隔 ≥3，坏瓶最长等 2 拍（数学上由间隔约束直接推出）。
5. **逐槽坏瓶标志**：同号瓶互不影响；坏瓶标志粘滞但每槽只在出料时触发一次气阀。
6. **同步复位**：清空 8 槽、待归属队列、气阀冷却、纪元与全部输出；复位窗口内记录不接收。
7. **可综合性**：纯 `always @(posedge clk)` 时序 + 全赋值组合块（next-state 三段式：移位 → 到位填号 → 告警归属）；无 latch、无异步复位、Verilog-2005 风格（测试台用 `-g2012`）。

## 10. Yosys 综合结果

两个模块均通过 `synth -top` + `check`，网表 **0 latch**（`scripts/check_latch.py` 与 `/api/synth`、`/api/reject/synth` 均判定 `latch_free=true`）：

| 模块 | 触发器单元 | latch | 结论 |
|---|---:|---:|---|
| `torque_tracker` | 527（`$_DFF_P_`/`$_SDFF_PP0_`/`$_SDFFE_PP0P_`/`$_SDFFCE_PN0P_`） | 0 | 通过 |
| `reject_ctrl` | 318（`$_SDFF_PP0_`×227、`$_SDFFE_PP0P_`×91） | 0 | 通过 |

仿真与综合均在沙箱内 conda 的 **Icarus Verilog 13.0** 与 **Yosys 0.71** 上实测通过。

## 11. 复现实验产物

运行后生成（已在 `.gitignore` 忽略，不入库）：

- `sim/build/scenarios/*.mem`、`sim/build/reject_scenarios/*.mem`：向量；
- `sim/build/torque_sim`、`sim/build/reject_sim`：仿真可执行体；
- `sim/build/traces/*.txt`、`reject_*.txt`：逐拍 trace；`*.vcd`：波形（GTKWave 可开）；
- `synth/build/*_synth.v`、`*_stat.json`、`yosys*.log`：综合网表与报告。

## 12. 验证状态与环境说明

详见 [DELIVERY.md](DELIVERY.md)。本开发沙箱内没有 Docker 守护进程，因此 **Docker Compose 未在本沙箱实际构建/启动**；等价验证已用沙箱内安装的 Icarus Verilog 13.0、Yosys 0.71 与独立 Python 环境中的 FastAPI/uvicorn 完成，HTTP 接口逐端点实测通过。Dockerfile/compose 按 Debian bookworm + 官方 Python 镜像编写，所装 `iverilog`/`yosys` 包名已核对存在。
