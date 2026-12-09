# 交付说明（DELIVERY）

任务（第二阶段，本次）：旋盖机已能报出超扭矩瓶号（`torque_tracker`，第一阶段已交付），出料口还需把那只瓶送去复检——**新增单时钟 Verilog 剔除控制器 `reject_ctrl`**，综合后无锁存器；新增 `POST /api/reject/simulate` 接收最多 2048 拍的步进请求/到位/告警/复位信号并返回 Icarus 实测的逐拍步进放行、出料及剔除信号；原仿真接口照常可用；仿真服务可通过 Docker Compose 启动。

日期：2026-12-09。分支：`main`（**尚未 git commit**——按约定仅在用户要求时提交）。

## 一、本次新增（交付物清单）

### RTL
- `rtl/reject_ctrl.v`（约 300 行，Verilog-2005 风格，Icarus `-g2012` 与 Yosys 均通过）：
  - 单时钟 `clk`、同步高有效 `rst`；每拍接收 8 位 `tick`（与 `torque_tracker` 相同的 16 位扩展拍号纪元方案）。
  - 8 级移位寄存器转盘：仅 `step_grant` 拍前移一格；新槽在 grant 拍入 `slot[0]`，走满 8 格（grant g → g+8）那拍从 `slot[7]` 出料。
  - 沿用 `pos_valid/pos_tick/pos_bottle`、`alm_valid/alm_tick` 输入，两路均可迟到 0～3 拍；每瓶只在入盘当拍及随后 3 拍内可告警，归属规则照旧（最晚入盘 ≤ 告警发生拍，同拍归新瓶）。
  - 延迟归属：告警在其发生拍 T+3（完备期限）归属到「入盘拍 ≤ T 的最晚**有瓶**槽」；恰在期限拍送达的告警走组合旁路当拍归属。坏瓶标志最迟入盘+7 拍就绪，早于出料（入盘+8 拍）。
  - 逐槽粘滞坏瓶标志：同号两只在途瓶只剔除被告警命中的那只；同一只瓶只在出料拍触发气阀一次。
  - 气阀冷却 `valve_ready = now ≥ last_trigger + 3`：两次触发至少相隔 3 拍；良瓶/空格当拍获准（Mealy 同拍输出）；坏瓶等气阀，持续请求最多等 2 拍（由 3 拍间隔直接推出）。
  - 同步复位清空转盘 8 槽、待归属告警队列、气阀冷却与全部输出；复位窗口内到达的记录不接收。
  - `pend_overflow` 粘滞状态（合规激励下恒 0）。

### 仿真与独立核对
- `sim/tb_reject_ctrl.v`：数据驱动测试台，40 位向量（rst/tick/step_req/pos/alm），`+VEC/+TRACE/+VCD/+N` plusargs；Mealy 输出同拍观测（trace 第 p 行 = 第 p 拍决策）。
- `app/reject_model.py`：**逐拍参考模型**（可执行规格，与 RTL 同构的独立实现）：next-state 三段式（移位 → 到位填号 → 告警归属）+ 寄存状态 + Mealy 输出。
- `app/reject_scenarios.py`：9 个内置场景（生成时模型在环，保证入盘皆落在真实 grant 拍、告警皆落在窗口内；`predict_grant` 自校验）+ 激励契约校验器（延迟 0–3、发生拍严格递增、不早于第 0 拍）。
- `app/reject_runner.py`：Icarus 编译/运行、trace 解析、**逐拍比对参考模型** + 规格属性检查（气阀间隔 ≥3、坏瓶等待 ≤2、良瓶/空格当拍获准、入盘 8 格出料、同瓶只剔一次、未告警零误剔、复位静默、无溢出）。
- `sim/gen_reject_scenarios.py`、`sim/check_reject_traces.py`：shell 流程生成与核对。
- `app/reject_cli.py`：命令行入口。

### 服务与综合
- `app/main.py`：新增 `POST /api/reject/simulate`（自定义 ≤2048 拍 / 指定场景 / 留空跑 demo）、`GET /api/reject/simulate`、`GET /api/reject/scenarios`、`POST|GET /api/reject/synth`、`GET /api/reject/wave/{sid}`；原 `/api/simulate`、`/api/synth`、`/api/scenarios`、`/api/wave/{sid}` 未改动。
- `app/synth_runner.py`：泛化为按模块综合（`run_synthesis` 行为不变，新增 `run_reject_synthesis`）。
- `synth/reject_ctrl.ys`：剔除控制器 Yosys 脚本。
- `scripts/run_sim.sh`（两个模块仿真）、`scripts/run_synth.sh`（两个模块综合）、`scripts/check_latch.py`（两个网表判定）、`scripts/verify_all.sh`（不变，一键）。
- `Dockerfile`/`docker-compose.yml`/`requirements.txt` **无需改动**（均按目录复制，新文件自动纳入；同一服务暴露全部新旧接口）。

## 二、已验证（本沙箱真实执行，非推断）

工具：沙箱无 root/无 Docker， micromamba 安装于 `/home/node/tools/eda`（**Icarus Verilog 13.0**、**Yosys 0.71**）与 `/home/node/tools/py`（Python 3.12 + FastAPI 0.165 + uvicorn 0.55）。

1. **RTL 编译**：`iverilog -g2012 -Wall rtl/reject_ctrl.v sim/tb_reject_ctrl.v` rc=0（仅数组 `@*` 敏感列表提示，与原有模块同类，无错误）。
2. **全量仿真核对**：`bash scripts/verify_all.sh` 实测——
   - `torque_tracker`：5 场景、**333 条报告、35 项检查全过**、最大延迟 4（与原交付一致，回归无损）；
   - `reject_ctrl`：9 场景（demo/good_flow/valve_spacing/same_number/late_records/wrap_reset/stall_hold/fuzz_a/fuzz_b，共 1438 拍）、**132 项检查全过**：参考模型逐拍一致（6 路输出 × 全部周期）、气阀最小间隔实测 = 3、坏瓶最长停 2 拍、良瓶/空格零等待、出料全部满足入盘 8 格、被告警瓶各剔一次、未告警瓶零误剔、复位拍无任何输出、`pend_overflow` 全程 0。
   - 定点实测：`valve_spacing` 剔除于 12/15/18/21（每次恰停 2 拍、间隔恰 3）；`same_number` 8 只 0x77 瓶仅第 6、9 拍入盘者于 14、17 拍被剔；`wrap_reset` 复位清除在途坏瓶（195 号瓶不出料不剔除），复位后 212 拍恢复出料；`late_records` 窗口末拍（入盘+3）告警且晚 3 拍送达仍正确归属（28 拍剔除），空槽归属正确（51 拍告警归 49 号瓶、57 拍剔除）。
   - 另做 **40 个种子 × 400 拍随机对拍**（随机请求间隙/空槽/告警/0–3 拍延迟/中途复位）：DUT 与参考模型逐拍全部一致，气阀间隔全部 ≥3、坏瓶停顿全部 ≤2。
3. **Yosys 综合与锁存器**：`yosys -s synth/reject_ctrl.ys` rc=0、`check` 通过；网表 318 个触发器单元（`$_SDFF_PP0_`×227、`$_SDFFE_PP0P_`×91）+ 组合门，**latch 单元 0 个**；`scripts/check_latch.py` 对两个网表均判 `LATCH CHECK: PASS`。
4. **FastAPI 实测**（uvicorn @127.0.0.1:8000）：
   - `POST /api/reject/simulate` 空 body → 跑 demo，200，`all_pass=true`，剔除行 18/32/44/47；
   - 自定义 14 拍激励（第 4 拍入盘 0x42 并告警）→ 实测第 12 拍 `rej_valid=1, rej_bottle=0x42`；
   - 自定义 **2048 拍**满负载激励 → 200，`all_pass=true`（2044 次 grant、185 次剔除、气阀间隔合规）；**2049 拍 → 422**；
   - 契约违反（延迟 >3、发生拍不递增）→ 422 并返回违规明细；未知场景 → 404；
   - `GET /api/reject/simulate`（demo）、`GET /api/reject/scenarios`（9 场景）、`POST|GET /api/reject/synth`（`latch_free=true`）、`GET /api/reject/wave/demo`（下载到有效 Icarus VCD）；
   - 原接口回归：`POST /api/simulate`（333 报告、`max_latency_cycles=4`）、`POST /api/synth`（`latch_free=true`）、`GET /api/scenarios`、`GET /docs`（200，11 个路径）。
5. **CLI**：`python3 -m app.reject_cli`（9 场景 132 检查全过）、`python3 -m app.sim_cli`、`python3 -m app.synth_cli` 均实测通过。

## 三、待补 / 环境限制（如实说明）

1. **Docker Compose 未在本沙箱实际 `up`**：本环境无 docker 守护进程/CLI。`docker-compose.yml` 与 `Dockerfile` 未改动（第一阶段已用 Compose v2 二进制 `config` 校验通过、并按 bookworm 官方 deb 预演过镜像内 Icarus 11 / Yosys 0.23 跑通全部仿真综合）；新文件均在 `Dockerfile` 已 `COPY` 的目录内，镜像内容自动包含。在有 Docker 的环境执行：
   ```bash
   docker compose up --build        # 然后访问 http://localhost:8000/docs
   ```
2. **未做 git 提交/推送**：用户未要求提交；所有改动在工作区。需要时可按规范提交（提交信息会带 Co-Authored-By 行）。
3. **激励契约由服务端校验**：`POST /api/reject/simulate` 对自定义激励先校验（≤2048 拍、发生拍延迟 0–3、每路发生拍严格递增），违反返回 422；契约内但语义异常的记录（无槽可配的到位、无瓶可归的告警、复位窗口内到达）不报错，在响应 `warnings` 中逐条列出，DUT 与参考模型行为一致（忽略）。
4. **拍号语义**：`tick` 沿用匹配模块约定（每拍 +1、255→0，测试向量行号 & 0xFF）；若实际产线的节拍不是自由运行计数，需在接口侧确认 `tick` 语义（模块内部排序实际以扩展拍号为准）。
5. **参数固定**：`SLOTS=8`（题设「走满 8 格」）、`PQ_DEPTH=4`（合规激励下待归属告警最多 3 条，已证）；`pend_overflow` 供契约外激励诊断。

## 四、评审快速入口

```bash
cd /workspace
bash scripts/verify_all.sh            # 两个模块：仿真全过 + 综合无锁存
python3 -m app.reject_cli             # 剔除控制器 9 场景 JSON 摘要
python3 -m uvicorn app.main:app --port 8000   # 然后浏览器开 /docs
docker compose up --build             # 有 Docker 的环境：等价容器化服务
```
