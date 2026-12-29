"""What the Apple Vision requests of the service and the pipeline share."""
from __future__ import annotations

from typing import Any


def bind_to_cpu(request: Any) -> None:
    """Run a request on the CPU instead of letting Vision pick the Neural Engine or the GPU."""
    devices, error = request.supportedComputeStageDevicesAndReturnError_(None)
    if error:
        raise RuntimeError(f"Apple Vision has no compute device list: {error}")
    for stage, available in devices.items():
        cpu = next((d for d in available if type(d).__name__ == "MLCPUComputeDevice"), None)
        if cpu is None:
            raise RuntimeError(f"Apple Vision cannot run stage {stage} on the CPU")
        request.setComputeDevice_forComputeStage_(cpu, stage)
