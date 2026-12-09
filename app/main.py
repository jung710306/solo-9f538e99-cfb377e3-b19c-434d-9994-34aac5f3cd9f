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

from .scenarios import build_all
from .sim_runner import run_simulation, tool_versions, vcd_path
from .synth_runner import run_synthesis

app = FastAPI(
    title="旋盖机超扭矩告警 -> 瓶号匹配 仿真服务",
    description=(
        "单时钟可综合 Verilog 模块 `torque_tracker` 的实测接口。\n\n"
        "* `POST /api/simulate` 调用 Icarus Verilog 编译并运行全部场景，"
        "返回逐拍信号、每条告警的实测延迟与参考模型核对结果。\n"
        "* `POST /api/synth` 调用 Yosys 综合，确认通过且无锁存器。\n"
        "* `GET /api/wave/{sid}` 下载对应场景的 VCD 波形。\n\n"
        "关键样例 `wrap_tie_late3` 跨过 255->0：255 拍告警先到，"
        "同拍瓶号 0xA5 晚 3 拍送达，实测该告警从发生到回报为 4 拍。"
    ),
    version="1.0.0",
)


class SimRequest(BaseModel):
    scenarios: Optional[List[str]] = Field(
        default=None,
        description="只运行指定场景 sid；留空运行全部四个场景。",
    )
    keep_vcd: bool = Field(default=True, description="是否生成 VCD 波形文件。")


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
<title>torque_tracker 仿真服务</title>
<style>body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:860px;
margin:40px auto;padding:0 20px;line-height:1.6;color:#1a202c}
code{background:#edf2f7;padding:2px 6px;border-radius:4px}
a{color:#2b6cb0}</style></head><body>
<h1>旋盖机超扭矩告警 → 复检瓶号</h1>
<p>单时钟可综合 Verilog 模块 <code>rtl/torque_tracker.v</code> 的验证服务。</p>
<ul>
<li><a href="/docs">/docs</a> — Swagger 交互文档（可直接调用仿真/综合接口）</li>
<li><a href="/api/health">/api/health</a> — 工具链版本</li>
<li><a href="/api/scenarios">/api/scenarios</a> — 场景清单</li>
<li><a href="/api/simulate">/api/simulate</a> — 运行 Icarus 实测（GET 便捷方式）</li>
<li><a href="/api/synth">/api/synth</a> — Yosys 综合与锁存器检查（GET）</li>
</ul>
<p>推荐在 <a href="/docs">/docs</a> 中对 <code>POST /api/simulate</code> 点
“Try it out → Execute”，返回逐拍信号与告警延迟。</p>
</body></html>"""
