"""Node hardware monitor: NVML (GPU) + psutil (CPU/RAM/disk).

NVML is initialized once (singleton) — repeated init/shutdown per cycle is an
anti-pattern (see docs/01 §5.1). On hosts without NVIDIA (dev laptops), GPU
collection degrades gracefully to zero GPUs while CPU/RAM/disk keep working.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any

import psutil

from gpuctl_common.models import GpuInfo, HardwareInfo
from gpuctl_common.timeutil import now_ms

log = logging.getLogger("gpuctl.agent.monitor")

try:
    import pynvml  # provided by nvidia-ml-py

    _HAS_NVML = True
except ImportError:  # pragma: no cover
    _HAS_NVML = False


class NodeMonitor:
    def __init__(self) -> None:
        self.nvml_ok = False
        self.gpu_count = 0
        self._handles: list[Any] = []
        if _HAS_NVML:
            try:
                pynvml.nvmlInit()
                self.gpu_count = pynvml.nvmlDeviceGetCount()
                self._handles = [pynvml.nvmlDeviceGetHandleByIndex(i) for i in range(self.gpu_count)]
                self.nvml_ok = True
                log.info("NVML ready: %d GPU(s)", self.gpu_count)
            except Exception as e:
                log.warning("NVML init failed (no NVIDIA GPU?): %s", e)

    def hardware_info(self) -> HardwareInfo:
        gpus: list[GpuInfo] = []
        driver = cuda = ""
        if self.nvml_ok:
            try:
                driver = pynvml.nvmlSystemGetDriverVersion()
                cuda = str(pynvml.nvmlSystemGetCudaDriverVersion_v2())
                for i, h in enumerate(self._handles):
                    name = pynvml.nvmlDeviceGetName(h)
                    if isinstance(name, bytes):
                        name = name.decode()
                    mem = pynvml.nvmlDeviceGetMemoryInfo(h)
                    uuid = pynvml.nvmlDeviceGetUUID(h)
                    if isinstance(uuid, bytes):
                        uuid = uuid.decode()
                    gpus.append(GpuInfo(index=i, model=name, vram_mb=mem.total // 1024**2, uuid=uuid))
            except Exception as e:
                log.warning("NVML hardware_info error: %s", e)
        cpu_model = ""
        try:
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("model name"):
                        cpu_model = line.split(":", 1)[1].strip()
                        break
        except OSError:
            import platform
            cpu_model = platform.processor() or platform.machine()
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        import platform
        return HardwareInfo(
            gpus=gpus, cpu_model=cpu_model, cpu_cores=psutil.cpu_count() or 0,
            mem_mb=vm.total // 1024**2, disk_total_mb=disk.total // 1024**2,
            cuda_version=cuda, driver_version=driver, os=platform.platform())

    def sample(self) -> list[tuple[int, str, float]]:
        """One sampling tick -> [(ts, metric_name, value)]."""
        ts = now_ms()
        out: list[tuple[int, str, float]] = []
        if self.nvml_ok:
            for i, h in enumerate(self._handles):
                try:
                    util = pynvml.nvmlDeviceGetUtilizationRates(h)
                    mem = pynvml.nvmlDeviceGetMemoryInfo(h)
                    out += [
                        (ts, f"gpu{i}.utilization", float(util.gpu)),
                        (ts, f"gpu{i}.mem_used_mb", mem.used / 1024**2),
                        (ts, f"gpu{i}.mem_total_mb", mem.total / 1024**2),
                        (ts, f"gpu{i}.temp_c", float(
                            pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU))),
                        (ts, f"gpu{i}.power_w", pynvml.nvmlDeviceGetPowerUsage(h) / 1000.0),
                        (ts, f"gpu{i}.clock_sm_mhz",
                         float(pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_SM))),
                    ]
                except Exception as e:
                    log.debug("NVML sample gpu%d failed: %s", i, e)
        try:
            vm = psutil.virtual_memory()
            disk = psutil.disk_usage("/")
            out += [
                (ts, "cpu.utilization", float(psutil.cpu_percent(interval=None))),
                (ts, "mem.used_mb", vm.used / 1024**2),
                (ts, "mem.percent", float(vm.percent)),
                (ts, "disk.used_mb", disk.used / 1024**2),
                (ts, "disk.free_mb", disk.free / 1024**2),
            ]
        except Exception as e:
            log.debug("psutil sample failed: %s", e)
        return out

    def disk_free_mb(self) -> int:
        return psutil.disk_usage("/").free // 1024**2

    def load_avg(self) -> float:
        try:
            return float(psutil.getloadavg()[0])
        except (AttributeError, OSError):
            return 0.0

    def shutdown(self) -> None:
        if self.nvml_ok:
            with contextlib.suppress(Exception):
                pynvml.nvmlShutdown()
            self.nvml_ok = False
