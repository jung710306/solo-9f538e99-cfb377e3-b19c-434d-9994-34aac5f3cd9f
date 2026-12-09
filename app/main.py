"""FastAPI service: run the Icarus Verilog simulation and Yosys synthesis.

Start locally:
    uvicorn app.main:app --host 0.0.0.0 --port 8000
or via Docker Compose (see docker-compose.yml).

Interactive docs: http://localhost:8000/docs
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from .reject_runner import PROJECT_ROOT, run_reject_simulation
from .reject_scenarios import build_all as build_reject_all
from .scenarios import build_all
from .sim_runner import run_simulation, tool_versions, vcd_path
from .synth_runner import run_reject_synthesis, run_synthesis

app = FastAPI(
    title="旋盖机超扭矩告警 -> 瓶号匹配 + 出料口剔除 仿真服务",
    description=(
        "单时钟可综合 Verilog 模块的实测接口。\n\n"
        "* `POST /api/simulate` 运行 `torque_tracker`（告警→瓶号匹配）全部场景，"
        "返回逐拍信号、每条告警的实测延迟与参考模型核对结果。\n"
        "* `POST /api/reject/simulate` 运行 `reject_ctrl`（出料口剔除控制器）："
        "接收最多 2048 拍的步进请求/到位/告警/复位信号，返回 Icarus 实测的"
        "逐拍步进放行、出料及剔除信号；留空则运行内置演示场景。\n"
        "* `POST /api/synth` / `POST /api/reject/synth` 调用 Yosys 综合，"
        "确认通过且无锁存器。\n"
        "* `GET /api/wave/{sid}` 下载对应场景的 VCD 波形。\n\n"
        "关键样例 `wrap_tie_late3` 跨过 255->0：255 拍告警先到，"
        "同拍瓶号 0xA5 晚 3 拍送达，实测该告警从发生到回报为 4 拍。"
    ),
    version="1.1.0",
)


class SimRequest(BaseModel):
    scenarios: Optional[List[str]] = Field(
        default=None,
        description="只运行指定场景 sid；留空运行全部四个场景。",
    )
    keep_vcd: bool = Field(default=True, description="是否生成 VCD 波形文件。")


class RejectCycle(BaseModel):
    """One input beat for the reject controller (tick is implicit: row & 0xFF)."""

    rst: int = Field(default=0, ge=0, le=1, description="同步复位，高有效")
    step_req: int = Field(default=0, ge=0, le=1, description="步进请求")
    pos_valid: int = Field(default=0, ge=0, le=1, description="到位记录有效")
    pos_tick: int = Field(default=0, ge=0, le=255, description="到位发生拍号")
    pos_bottle: int = Field(default=0, ge=0, le=255, description="8 位瓶号")
    alm_valid: int = Field(default=0, ge=0, le=1, description="告警记录有效")
    alm_tick: int = Field(default=0, ge=0, le=255, description="告警发生拍号")


class RejectSimRequest(BaseModel):
    """Payload for POST /api/reject/simulate.

    * ``cycles``: custom per-beat stimulus, at most 2048 rows.  Occurrence
      ticks must lie 0..3 beats before their arrival row and be strictly
      increasing per channel.
    * ``scenario``: run a built-in scenario by sid instead.
    * both omitted -> run the built-in ``demo`` scenario.
    """

    cycles: Optional[List[RejectCycle]] = Field(
        default=None,
        description="自定义逐拍输入（最多 2048 拍）；与 scenario 二选一。",
    )
    scenario: Optional[str] = Field(
        default=None, description="运行指定内置场景 sid。"
    )
    keep_vcd: bool = Field(default=False, description="是否生成 VCD 波形文件。")


@app.get("/api/health", tags=["meta"])
def health() -> dict:
    return {"status": "ok", "tools": tool_versions()}


@app.get("/api/scenarios", tags=["simulation"])
def list_scenarios() -> dict:
    out = []
    for sid, sc in build_all().items():
        out.append(
            {
                "sid": sid,
                "title": sc.title,
                "description": sc.description,
                "cycles": sc.ncyc,
                "positions": len(sc.positions),
                "alarms": len(sc.alarms),
                "expected_reports": len(sc.expected_reports())
                - len(sc.discarded_alarms),
                "discarded_alarms": len(sc.discarded_alarms),
                "spot_checks": sc.spot_checks,
            }
        )
    return {"scenarios": out}


@app.post("/api/simulate", tags=["simulation"])
def simulate(req: SimRequest = SimRequest()) -> dict:
    return run_simulation(selected=req.scenarios, keep_vcd=req.keep_vcd)


@app.get("/api/simulate", tags=["simulation"], include_in_schema=True)
def simulate_get() -> dict:
    """GET convenience wrapper: runs the full suite (same as POST with {})."""
    return run_simulation()


@app.post("/api/synth", tags=["synthesis"])
def synth() -> dict:
    return run_synthesis()


@app.get("/api/synth", tags=["synthesis"])
def synth_get() -> dict:
    """GET convenience wrapper for the Yosys synthesis check."""
    return run_synthesis()


# ---------------------------------------------------------------------------
# Reject controller (reject_ctrl) endpoints
# ---------------------------------------------------------------------------
@app.get("/api/reject/scenarios", tags=["reject"])
def list_reject_scenarios() -> dict:
    out = []
    for sid, sc in build_reject_all().items():
        out.append(
            {
                "sid": sid,
                "title": sc.title,
                "description": sc.description,
                "cycles": sc.ncyc,
                "positions": len(sc.gen.pos_events),
                "alarms": len(sc.gen.alm_events),
                "spot_checks": sc.spot_checks,
            }
        )
    return {"scenarios": out}


@app.post("/api/reject/simulate", tags=["reject"])
def reject_simulate(req: RejectSimRequest = RejectSimRequest()) -> dict:
    """Simulate the discharge-port reject controller.

    Returns the measured per-beat step-grant / discharge / reject signals
    from Icarus Verilog, checked row by row against the independent
    reference model plus spec-level properties (valve spacing, <=2-beat
    wait for bad bottles, grant-count discharge timing, reset behaviour).
    """
    if req.cycles is not None and req.scenario is not None:
        raise HTTPException(
            status_code=422,
            detail="provide either 'cycles' or 'scenario', not both",
        )
    if req.cycles is not None:
        rows = [c.model_dump() for c in req.cycles]
        result = run_reject_simulation(rows=rows, keep_vcd=req.keep_vcd)
    elif req.scenario is not None:
        result = run_reject_simulation(scenario=req.scenario,
                                       keep_vcd=req.keep_vcd)
    else:
        result = run_reject_simulation(keep_vcd=req.keep_vcd)
    if not result.get("ok") and "violations" in result:
        raise HTTPException(status_code=422, detail=result)
    if not result.get("ok") and result.get("error") and "available" in result:
        raise HTTPException(status_code=404, detail=result)
    return result


@app.get("/api/reject/simulate", tags=["reject"], include_in_schema=True)
def reject_simulate_get() -> dict:
    """GET convenience wrapper: runs the built-in demo scenario."""
    return run_reject_simulation()


@app.post("/api/reject/synth", tags=["reject"])
def reject_synth() -> dict:
    """Yosys synthesis of reject_ctrl: proves it builds latch-free."""
    return run_reject_synthesis()


@app.get("/api/reject/synth", tags=["reject"])
def reject_synth_get() -> dict:
    """GET convenience wrapper for the reject_ctrl synthesis check."""
    return run_reject_synthesis()


@app.get("/api/reject/wave/{sid}", tags=["reject"])
def reject_wave(sid: str):
    path = PROJECT_ROOT / "sim" / "build" / "traces" / f"reject_{sid}.vcd"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"VCD for reject scenario '{sid}' not found; call "
            "POST /api/reject/simulate with keep_vcd=true first.",
        )
    return FileResponse(
        str(path),
        media_type="application/octet-stream",
        filename=f"reject_{sid}.vcd",
    )


@app.get("/api/wave/{sid}", tags=["simulation"])
def wave(sid: str):
    path = vcd_path(sid)
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"VCD for scenario '{sid}' not found; call POST /api/simulate first.",
        )
    return FileResponse(
        str(path),
        media_type="application/octet-stream",
        filename=f"{sid}.vcd",
    )


@app.get("/", response_class=HTMLResponse, tags=["meta"])
def index() -> str:
    return """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>torque_tracker + reject_ctrl 仿真服务</title>
<style>body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:860px;
margin:40px auto;padding:0 20px;line-height:1.6;color:#1a202c}
code{background:#edf2f7;padding:2px 6px;border-radius:4px}
a{color:#2b6cb0}</style></head><body>
<h1>旋盖机超扭矩告警 → 复检瓶号 + 出料口剔除</h1>
<p>单时钟可综合 Verilog 模块 <code>rtl/torque_tracker.v</code>（告警→瓶号匹配）
与 <code>rtl/reject_ctrl.v</code>（出料口气阀剔除控制器）的验证服务。</p>
<ul>
<li><a href="/docs">/docs</a> — Swagger 交互文档（可直接调用仿真/综合接口）</li>
<li><a href="/api/health">/api/health</a> — 工具链版本</li>
<li><a href="/api/scenarios">/api/scenarios</a> — 匹配模块场景清单</li>
<li><a href="/api/simulate">/api/simulate</a> — 匹配模块 Icarus 实测（GET）</li>
<li><a href="/api/reject/scenarios">/api/reject/scenarios</a> — 剔除控制器场景清单</li>
<li><a href="/api/reject/simulate">/api/reject/simulate</a> — 剔除控制器实测（GET 跑演示场景）</li>
<li><a href="/api/synth">/api/synth</a> — 匹配模块 Yosys 综合与锁存器检查</li>
<li><a href="/api/reject/synth">/api/reject/synth</a> — 剔除控制器综合与锁存器检查</li>
</ul>
<p>推荐在 <a href="/docs">/docs</a> 中对 <code>POST /api/reject/simulate</code>
点 “Try it out → Execute”（body 留空 <code>{}</code> 即运行演示场景），
返回逐拍步进放行、出料与剔除信号。</p>
</body></html>"""
