# 交付说明（DELIVERY）

任务：为旋盖机超扭矩复检问题交付一个单时钟可综合 Verilog 匹配模块，并用 Docker Compose + FastAPI 暴露 Icarus Verilog 实测接口，Yosys 确认综合无锁存器；交付前核对改动、试跑回绕与复位。

日期：2026-12-08。分支：`main`（仓库初始提交为空树，全部内容为本次新增，**尚未 git commit**——按约定仅在用户要求时提交）。

## 一、已实现（交付物清单）

### RTL（核心需求）
- `rtl/torque_tracker.v`（303 行，Verilog-2005 风格，Icarus `-g2012` 与 Yosys 均通过）：
  - 单时钟 `clk`、同步高有效 `rst`；每拍接收 8 位 `tick`。
  - 两路输入：`pos_valid/pos_tick/pos_bottle`（到位+瓶号）、`alm_valid/alm_tick`（告警），均带**发生拍**；每通道每拍至多一条。
  - 报告输出 `rep_valid/rep_tick/rep_bottle/rep_has`（寄存输出，每拍至多一条，按告警发生顺序），另有 `alm_overflow` 粘滞状态。
  - 8 位拍号跨 255→0 的 16 位扩展时间与纪元校正；同拍归新瓶（`ext <= T` 取最大 ext）；无到位时 `rep_has=0`。
  - 0～3 拍送达延迟的正确性靠 `now >= T+3` 完备期限保证，保序前缀 tip 作快路径；关键最坏路径实测 4 拍。
  - 同步复位清空告警表、到位历史环、归属 tip、输出与溢出标志。
  - 小队列：告警表 16 槽、到位历史环 8 槽（题设契约下待报量上界约 5）。

### 仿真与独立核对
- `sim/tb_torque_tracker.v`（197 行）：数据驱动测试台，`$readmemh` 读向量、negedge 无竞争驱动、posedge 逐拍写 trace（13 个信号字段 + overflow）、可选 VCD；支持 `+VEC/+TRACE/+VCD/+N` plusargs。
- `app/scenarios.py`（516 行，纯标准库）：5 个确定性场景 + 向量打包 + **独立参考归因模型**（按复位 epoch、精确整数行坐标、同拍 tie→新瓶）：
  1. `wrap_tie_late3`（280 行）——**题目规定样例**：行 255 送拍 255 告警；行 258（tick=2）送同拍瓶 `0xA5`（晚 3 拍）；行 259 送 wrap 后拍 0 瓶 `0x03`；另含拍 248/260/262/265 配对。
  2. `continuous_fullrate`（130 行）——两路满速率零延迟 81 对。
  3. `delayed_streams`（190 行）——71 到位（隔拍）+141 告警（每拍），LCG 确定性 0–3 拍保序延迟。
  4. `reset_discard`（100 行）——行 34–37 同步复位；拍 32 待报告警与行 35 落在复位窗口的瓶号被丢弃；复位后拍 50 告警无归属；拍 60 新瓶 `0x88`、拍 62 归 `0x88`。
  5. `continuous_delayed`（170 行）——两路同时满速率 101 拍 + 各自独立 0–3 拍延迟/跨通道偏斜。
- `sim/gen_scenarios.py`、`sim/check_traces.py`：生成 `.mem/expected.json` 与 trace 核对（退出码语义）。

### 服务与综合
- `app/main.py`：FastAPI 应用，`/docs`（Swagger）、`/` 导航、`/api/health`、`/api/scenarios`、`POST|GET /api/simulate`（可选 `{"scenarios":[...]}`）、`POST|GET /api/synth`、`GET /api/wave/{sid}`（VCD 下载）。
- `app/sim_runner.py`：真实调用 `iverilog` 编译、`vvp` 逐场景运行，解析逐拍 trace，按参考模型产出 29→35 项检查与每条告警延迟；返回完整逐拍信号。
- `app/synth_runner.py`：生成绝对路径 Yosys 脚本、运行 `synth/check/stat/write_json`，统计单元、判定 latch。
- `app/sim_cli.py`、`app/synth_cli.py`：无 Web 的命令行入口。
- `synth/torque_tracker.ys`：规范综合脚本。
- `scripts/run_sim.sh`、`scripts/run_synth.sh`、`scripts/verify_all.sh`、`scripts/check_latch.py`：可复现命令行流程（支持 `IVERILOG/VVP/YOSYS/PYTHON` 覆盖）。
- 容器化：`Dockerfile`（`python:3.12-slim-bookworm` + `apt iverilog yosys` + `requirements.txt`）、`docker-compose.yml`（8000 端口、健康检查、`sim/build` 与 `synth/build` bind mount）、`.dockerignore`、`.gitignore`、`requirements.txt`。
- 文档：`README.md`（用法/协议/结果/设计）、本文件。

## 二、已验证（本沙箱真实执行，非推断）

工具：沙箱无 root/无 Docker，通过 micromamba 在 `/home/node/tools/eda` 安装 **Icarus Verilog 13.0** 与 **Yosys 0.71**；用 uv 建 venv 安装 FastAPI 0.165 / uvicorn 0.56。此外，为预演 Docker 镜像内的工具版本，又从 `deb.debian.org` 下载 bookworm 官方 `.deb` 解包到用户目录实测：**Icarus Verilog 11.0-1.1+b1**（`iverilog_11.0-1.1+b1_amd64.deb`）与 **Yosys 0.23-6**（含 `berkeley-abc`）——最终版 TB/RTL 在 Icarus 11 下编译 rc=0，5 场景 333 条报告全部核对通过（延迟分布与 Icarus 13 完全一致）；Yosys 0.23 运行 `synth/torque_tracker.ys` rc=0，JSON 网表同样为 527 个触发器单元、**0 latch**。`docker-compose.yml` 另用 Docker Compose v2.32.4 二进制执行 `config --quiet` 校验通过（`COMPOSE CONFIG VALID`）。

1. **RTL 编译**：`iverilog -g2012 -Wall rtl/torque_tracker.v sim/tb_torque_tracker.v` rc=0（仅数组 `@*` 敏感列表提示，无错误）。
2. **回绕样例实测**（`wrap_tie_late3/traces/wrap_tie_late3.txt`）：
   - `C 255 ... alm_valid=1 alm_tick=255`（告警先到）；
   - `C 258 tick=2 pos_valid=1 pos_tick=255 pos_bottle=165(0xA5)`（同拍瓶晚 3 拍）；
   - `C 259 ... rep_valid=1 rep_tick=255 rep_bottle=165 rep_has=1` → `latency_cycles=4`，定点检查 `row=259/lat=4/bottle=0xA5` 通过；
   - 拍 0 告警正确归 `0x03`（row260，lat4），未错配给旧瓶 `0x11` 或 wrap 后瓶。
3. **复位试跑**：`reset_discard` 4 条应报全部正确（拍 20→0x10 lat1；拍 50→无归属 `has=0` lat4；拍 60→0x88 lat1；拍 62→0x88 lat4）；被复位丢弃的拍 32 告警**无任何报告**；`alm_overflow` 全行为 0。
4. **全量仿真核对**：`bash scripts/verify_all.sh` 与 HTTP `POST /api/simulate` 均得到 **5 场景 / 333 条报告 / 35 项检查全部通过 / `summary.all_pass=true` / `max_latency_cycles=4`**；各场景延迟直方图：wrap `{1:2,3:1,4:3}`、fullrate `{1:81}`、delayed `{4:141}`、reset `{1:2,4:2}`、fullrate-delayed `{4:101}`。无漏报/重报/错配。
5. **Yosys 综合与锁存器**：`yosys -s synth/torque_tracker.ys` rc=0，`check` 通过；JSON 网表单元统计含 527 个触发器类单元（`$_DFF_P_`×8、`$_SDFF_PP0_`×34、`$_SDFFE_PP0P_`×293、`$_SDFFCE_PN0P_`×192），**`LATCH` 单元 0 个**；`scripts/check_latch.py` 与 `POST /api/synth` 均返回 `latch_free=true`。
6. **FastAPI 实测**：uvicorn 起在 127.0.0.1:8000；`GET /docs` 与 `/openapi.json` 返回 200（6 个路径）；`GET /api/health` 返回工具版本；`POST /api/simulate`（空 body 与 `{}` 均测）返回完整逐拍 JSON（约 170KB）；`POST /api/synth` 返回综合结论；`GET /api/wave/wrap_tie_late3` 下载到有效 Icarus VCD（52KB，含 `$date/$version Icarus Verilog`）；非法 sid 返回结构化错误。
7. **Compose 文件**：用 PyYAML 解析 `docker-compose.yml` 通过；所用 `iverilog`/`yosys` 包已在 `packages.debian.org/bookworm` 核对存在；Dockerfile 指令按官方 Python 镜像常规写法审查。

## 三、待补 / 环境限制（如实说明）

1. **Docker Compose 未在本沙箱实际 `up`**：本环境本身是容器（`/.dockerenv` 存在），但用户 `node` 无 sudo、无 `docker`/`docker-compose` 守护进程、无 `/var/run/docker.sock`；下载到的 Compose v2 二进制只能做 `config` 校验，无法构建/运行镜像（无 dockerd）。因此 **`docker compose up --build` 留给有 Docker 的环境执行**，预期命令：
   ```bash
   docker compose up --build        # 然后访问 http://localhost:8000/docs
   ```
   已做的等价预验证：Compose 文件经真实 Compose 解析器校验；Dockerfile 安装的 Icarus 11 / Yosys 0.23 用同一批 bookworm 官方 deb 在用户目录解包跑通了全部仿真与综合；FastAPI 应用用同版本依赖栈（FastAPI 0.165）以 `python -m uvicorn app.main:app` 实测全部 HTTP 端点。若构建中 Debian/pip 源在评估网络下较慢，可在 `Dockerfile` 中加镜像源；应用本身不依赖任何外部服务。
2. **未做 git 提交/推送**：用户未要求提交；所有改动在工作区（`git status` 可见新增 `rtl/ sim/ app/ scripts/ synth/` 与 Docker/文档文件）。需要时可按规范提交（提交信息会带 Co-Authored-By 行）。
3. **未接真实硬件/真实瓶号协议**：瓶号为 8 位测试值，场景为题目契约下的确定性激励；模块接口可直接对接现有 PLC/上位机的 valid/拍号流，若实际系统的拍号不是每拍 +1（例如使能式节拍），需要在 TB/接口侧确认 `tick` 语义；RTL 的时间排序实际以内部周期与事件携带拍号的映射为准，当前按题述「每拍当前 8 位拍号、255→0」建模。
4. **队列深度为固定参数**：`ALM_DEPTH=16/POS_DEPTH=8` 依据题设「每通道每拍≤1 条、延迟≤3、回报≤4」的上界设计（待报量上界约 5、到位历史保留需求 ≤4），并提供 `alm_overflow` 粘滞标志；若未来放宽速率/延迟契约，应加大参数并在 `sim` 中补溢出场景。
5. **可选增强（非题设必需）**：API 目前运行内置 5 场景；已预留 `scenarios` 选择参数，后续可加 `POST /api/simulate/custom` 接收自定义事件表（`app/scenarios.py` 的 `RowBuilder` 已支持）；可加 GTKWave 静态截图或 CI workflow（`scripts/verify_all.sh` 已可直接作为 CI 步骤）。

## 四、评审快速入口

```bash
cd /workspace
bash scripts/verify_all.sh          # 仿真 333 报告全对 + 综合无锁存
python3 -m app.sim_cli             # 同上逻辑的 JSON 摘要
python3 -m uvicorn app.main:app --port 8000   # 然后浏览器开 /docs
docker compose up --build           # 有 Docker 的环境：等价容器化服务
```
