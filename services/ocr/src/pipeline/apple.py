"""服務與流程的 Apple Vision 請求共用的部分。"""
from __future__ import annotations

from typing import Any


def bind_to_cpu(request: Any) -> None:
    """讓請求在 CPU 上執行，而非讓 Vision 挑 Neural Engine 或 GPU。"""
    devices, error = request.supportedComputeStageDevicesAndReturnError_(None)
    if error:
        raise RuntimeError(f"Apple Vision has no compute device list: {error}")
    for stage, available in devices.items():
        cpu = next((d for d in available if type(d).__name__ == "MLCPUComputeDevice"), None)
        if cpu is None:
            raise RuntimeError(f"Apple Vision cannot run stage {stage} on the CPU")
        request.setComputeDevice_forComputeStage_(cpu, stage)
