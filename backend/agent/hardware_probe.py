"""Hardware Probe: inspects this machine's CPU, RAM, disk and NVIDIA GPU (stdlib only, no new dependencies) and selects
the safest local execution tier for the air-gapped accountant workstation:

- level_0_zero_llm: deterministic Python only (always works, even on low-RAM CPU laptops).
- level_1_small_cpu: small local CPU model (enabled ONLY after Golden Eval Set passes; otherwise falls back to level 0).
- level_2_local_7b: qwen2.5:7b (GPU >= 6 GB VRAM, or CPU RAM >= 24 GB with a speed warning).
- level_3_local_14b: qwen2.5:14b (GPU >= 12 GB VRAM and RAM >= 16 GB).

Cloud/remote LLM endpoints are never probed: `check_local_ollama` refuses non-local URLs with `RemoteModelRefused`.
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Literal

import httpx

from agent.config import RemoteModelRefused, is_local_url

TierName = Literal[
    "level_0_zero_llm",
    "level_1_small_cpu",
    "level_2_local_7b",
    "level_3_local_14b",
]
AgentMode = Literal["auto", "zero_llm", "llm"]

MODEL_BY_TIER: dict[TierName, str | None] = {
    "level_0_zero_llm": None,
    "level_1_small_cpu": "qwen2.5:3b",
    "level_2_local_7b": "qwen2.5:7b",
    "level_3_local_14b": "qwen2.5:14b",
}

MIN_DISK_GB_BY_TIER: dict[TierName, float] = {
    "level_0_zero_llm": 0.0,
    "level_1_small_cpu": 4.0,
    "level_2_local_7b": 8.0,
    "level_3_local_14b": 14.0,
}

GIB = 1024 ** 3


@dataclass(frozen=True)
class HardwareProfile:
    cpu_count: int
    ram_total_gb: float
    ram_available_gb: float
    disk_free_gb: float
    gpu_name: str | None = None
    gpu_vram_gb: float = 0.0
    os_name: str = ""


@dataclass(frozen=True)
class TierRecommendation:
    tier: TierName
    use_llm: bool
    recommended_model: str | None
    reason_ar: str
    profile: HardwareProfile
    warnings_ar: list[str] = field(default_factory=list)
    ollama_reachable: bool | None = None
    installed_models: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------- hardware readers (stdlib only)
class _WindowsMemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _read_ram_gb() -> tuple[float, float]:
    """Returns (total_gb, available_gb). Never raises; returns (0.0, 0.0) on unsupported platforms."""
    system = platform.system()
    if system == "Windows":
        try:
            status = _WindowsMemoryStatusEx()
            status.dwLength = ctypes.sizeof(_WindowsMemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return round(status.ullTotalPhys / GIB, 2), round(status.ullAvailPhys / GIB, 2)
        except Exception:
            return 0.0, 0.0
    proc_meminfo = Path("/proc/meminfo")
    if proc_meminfo.is_file():
        try:
            values: dict[str, int] = {}
            for line in proc_meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    values[parts[0].rstrip(":")] = int(parts[1])  # KiB
            total_kib = values.get("MemTotal", 0)
            avail_kib = values.get("MemAvailable", values.get("MemFree", 0))
            return round(total_kib / (1024 ** 2), 2), round(avail_kib / (1024 ** 2), 2)
        except Exception:
            return 0.0, 0.0
    return 0.0, 0.0


def _default_nvidia_smi() -> str | None:
    if shutil.which("nvidia-smi") is None:
        return None
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def _parse_nvidia_smi(output: str | None) -> tuple[str | None, float]:
    """Parses `name, memory_mib` lines and returns the GPU with the largest VRAM."""
    if not output:
        return None, 0.0
    best_name: str | None = None
    best_mib = 0.0
    for line in output.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            mib = float(parts[1])
        except ValueError:
            continue
        if mib > best_mib:
            best_name, best_mib = parts[0] or "NVIDIA GPU", mib
    return best_name, round(best_mib / 1024.0, 2)


def probe_hardware(
    disk_path: Path | str = ".",
    gpu_reader: Callable[[], str | None] | None = None,
) -> HardwareProfile:
    cpu_count = os.cpu_count() or 1
    ram_total_gb, ram_available_gb = _read_ram_gb()
    try:
        disk_free_gb = round(shutil.disk_usage(str(disk_path)).free / GIB, 2)
    except OSError:
        disk_free_gb = 0.0
    raw_gpu = (gpu_reader or _default_nvidia_smi)()
    gpu_name, gpu_vram_gb = _parse_nvidia_smi(raw_gpu)
    return HardwareProfile(
        cpu_count=cpu_count,
        ram_total_gb=ram_total_gb,
        ram_available_gb=ram_available_gb,
        disk_free_gb=disk_free_gb,
        gpu_name=gpu_name,
        gpu_vram_gb=gpu_vram_gb,
        os_name=f"{platform.system()} {platform.release()}".strip(),
    )


# ---------------------------------------------------------------------- tier selection
def _apply_disk_guard(tier: TierName, profile: HardwareProfile, warnings: list[str]) -> TierName:
    order: list[TierName] = ["level_3_local_14b", "level_2_local_7b", "level_1_small_cpu", "level_0_zero_llm"]
    start = order.index(tier)
    for candidate in order[start:]:
        needed = MIN_DISK_GB_BY_TIER[candidate]
        if profile.disk_free_gb >= needed:
            if candidate != tier:
                warnings.append(
                    f"المساحة الحرة ({profile.disk_free_gb:.1f} GB) غير كافية للمستوى {tier} "
                    f"(يتطلب {needed:.0f} GB)، فتم التخفيض إلى {candidate}."
                )
            return candidate
    return "level_0_zero_llm"


def select_tier(
    profile: HardwareProfile,
    *,
    cpu_eval_passed: bool = False,
    agent_mode: str = "auto",
    configured_model: str | None = None,
) -> TierRecommendation:
    """Deterministically picks the safest local tier for `profile`."""
    mode = (agent_mode or "auto").strip().lower()
    if mode not in ("auto", "zero_llm", "llm"):
        raise ValueError(f"AGENT_MODE must be one of auto, zero_llm, llm; got {agent_mode!r}")

    warnings: list[str] = []

    if mode == "zero_llm":
        return TierRecommendation(
            tier="level_0_zero_llm",
            use_llm=False,
            recommended_model=None,
            reason_ar="تم تفعيل الوضع الكودي الصريح (Zero-LLM): كل الفحوصات والتنظيف والتدقيق تعمل بـ Python فقط.",
            profile=profile,
            warnings_ar=warnings,
        )

    # Compute raw hardware tier
    if profile.gpu_vram_gb >= 12.0 and profile.ram_total_gb >= 16.0:
        tier: TierName = "level_3_local_14b"
        reason = (
            f"تتوفر بطاقة رسومية بذاكرة كافية ({profile.gpu_name or 'GPU'}، {profile.gpu_vram_gb:.1f} GB VRAM) "
            f"وذاكرة نظام {profile.ram_total_gb:.1f} GB لتشغيل نموذج محلي كبير."
        )
    elif profile.gpu_vram_gb >= 6.0:
        tier = "level_2_local_7b"
        reason = (
            f"تتوفر بطاقة رسومية ({profile.gpu_name or 'GPU'}، {profile.gpu_vram_gb:.1f} GB VRAM) "
            "مناسبة لتشغيل qwen2.5:7b محلياً بسرعة عملية."
        )
    elif profile.ram_total_gb >= 24.0 and profile.cpu_count >= 4:
        tier = "level_2_local_7b"
        reason = (
            f"لا توجد GPU كافية، لكن الذاكرة ({profile.ram_total_gb:.1f} GB) والمعالج ({profile.cpu_count} أنوية) "
            "تسمحان بتشغيل qwen2.5:7b محلياً على CPU."
        )
        warnings.append("التشغيل على CPU أبطأ بكثير من GPU؛ يُفضّل إبقاء المسار الأساسي Zero-LLM.")
    elif profile.ram_total_gb >= 12.0 and profile.cpu_count >= 4:
        if cpu_eval_passed:
            tier = "level_1_small_cpu"
            reason = (
                f"العتاد متوسط ({profile.ram_total_gb:.1f} GB RAM، بدون GPU) وقد اجتاز النموذج الصغير "
                "مجموعة التقييم المرجعية Golden Eval Set."
            )
            warnings.append("المستوى 1 مناسب للمساعدة في الصياغة وتفسير الأسئلة فقط؛ الحسابات دائماً بالكود.")
        else:
            tier = "level_0_zero_llm"
            reason = (
                f"العتاد متوسط ({profile.ram_total_gb:.1f} GB RAM، بدون GPU)، وبقي الوضع Zero-LLM لأن "
                "النموذج الصغير لم يجتز بعد اختبار Golden Eval Set."
            )
            warnings.append("لتفعيل المستوى 1، اختبر النموذج المحلي أولاً عبر golden_eval --live.")
    else:
        tier = "level_0_zero_llm"
        reason = (
            f"الموارد محدودة ({profile.ram_total_gb:.1f} GB RAM، GPU: {profile.gpu_vram_gb:.1f} GB VRAM)؛ "
            "الوضع الكودي Zero-LLM هو الأسرع والأضمن لهذا الجهاز."
        )

    guarded = _apply_disk_guard(tier, profile, warnings)
    # Downgrading to level_1_small_cpu by disk guard still requires cpu_eval_passed.
    if guarded == "level_1_small_cpu" and not cpu_eval_passed:
        guarded = "level_0_zero_llm"
        warnings.append("تم الانتقال إلى Zero-LLM لأن النموذج الصغير لم يجتز بعد اختبار Golden Eval Set.")

    if mode == "llm" and guarded == "level_0_zero_llm":
        model = (configured_model or MODEL_BY_TIER["level_2_local_7b"] or "qwen2.5:7b").strip()
        warnings.append("تم إجبار وضع LLM محلي رغم أن مواصفات الجهاز لا تحقق الحد الموصى به؛ قد يكون الأداء بطيئاً.")
        return TierRecommendation(
            tier="level_0_zero_llm",
            use_llm=True,
            recommended_model=model,
            reason_ar="تم تفعيل النموذج المحلي بطلب صريح (AGENT_MODE=llm) مع إبقاء الحسابات وبوابات الجودة بالكود.",
            profile=profile,
            warnings_ar=warnings,
        )

    use_llm = guarded != "level_0_zero_llm"
    model = MODEL_BY_TIER[guarded]
    if use_llm and configured_model and configured_model.strip():
        model = configured_model.strip()
    return TierRecommendation(
        tier=guarded,
        use_llm=use_llm,
        recommended_model=model,
        reason_ar=reason if guarded == tier else f"{reason} (جرى التخفيض بسبب المساحة أو بوابة التقييم).",
        profile=profile,
        warnings_ar=warnings,
    )


# ---------------------------------------------------------------------- local Ollama probe
def check_local_ollama(base_url: str, timeout: float = 2.0) -> tuple[bool, list[str]]:
    """Checks whether a LOCAL Ollama endpoint answers `/api/tags`. Refuses any non-local URL."""
    if not is_local_url(base_url):
        raise RemoteModelRefused(
            "Hardware probe only talks to a local Ollama endpoint (localhost, private IP, or single-label host)."
        )
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    try:
        response = httpx.get(f"{root}/api/tags", timeout=timeout, follow_redirects=False)
    except httpx.HTTPError:
        return False, []
    if response.status_code != 200:
        return False, []
    try:
        payload = response.json()
    except ValueError:
        return False, []
    models = payload.get("models") if isinstance(payload, dict) else None
    names = [str(m.get("name")) for m in models if isinstance(m, dict) and m.get("name")] if isinstance(models, list) else []
    return True, sorted(names)


def resolve_runtime_tier(
    *,
    disk_path: Path | str = ".",
    cpu_eval_passed: bool = False,
    agent_mode: str | None = None,
    llm_base_url: str = "",
    configured_model: str | None = None,
    check_ollama: bool = True,
    gpu_reader: Callable[[], str | None] | None = None,
) -> TierRecommendation:
    profile = probe_hardware(disk_path=disk_path, gpu_reader=gpu_reader)
    mode = agent_mode if agent_mode is not None else os.environ.get("AGENT_MODE", "auto")
    rec = select_tier(
        profile,
        cpu_eval_passed=cpu_eval_passed,
        agent_mode=mode,
        configured_model=configured_model,
    )
    if not check_ollama or not llm_base_url.strip():
        return rec
    reachable, installed = check_local_ollama(llm_base_url)
    warnings = list(rec.warnings_ar)
    if rec.use_llm and not reachable:
        warnings.append("خادم Ollama المحلي غير متاح حالياً؛ يعمل النظام تلقائياً بالوضع الكودي Zero-LLM.")
        return TierRecommendation(
            tier="level_0_zero_llm",
            use_llm=False,
            recommended_model=None,
            reason_ar=f"{rec.reason_ar} (تعذر الوصول إلى Ollama المحلي، فتم التحويل الآمن إلى Zero-LLM).",
            profile=profile,
            warnings_ar=warnings,
            ollama_reachable=False,
            installed_models=[],
        )
    if rec.use_llm and rec.recommended_model and installed and rec.recommended_model not in installed:
        warnings.append(
            f"النموذج الموصى به ({rec.recommended_model}) غير منزَّل محلياً بعد؛ النماذج المتوفرة: {', '.join(installed)}."
        )
    return TierRecommendation(
        tier=rec.tier,
        use_llm=rec.use_llm,
        recommended_model=rec.recommended_model,
        reason_ar=rec.reason_ar,
        profile=profile,
        warnings_ar=warnings,
        ollama_reachable=reachable,
        installed_models=installed,
    )


def main(argv: list[str]) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    rec = resolve_runtime_tier(
        llm_base_url=os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1"),
        configured_model=os.environ.get("LLM_MODEL") or None,
        cpu_eval_passed=os.environ.get("CPU_SMALL_MODEL_EVAL_PASSED", "0").strip() in ("1", "true", "yes"),
    )
    if "--json" in argv:
        print(json.dumps(asdict(rec), ensure_ascii=False, indent=2))
        return
    p = rec.profile
    print(f"النظام: {p.os_name} | المعالج: {p.cpu_count} أنوية")
    print(f"الذاكرة: {p.ram_total_gb:.1f} GB (المتاح: {p.ram_available_gb:.1f} GB) | القرص الحر: {p.disk_free_gb:.1f} GB")
    print(f"البطاقة الرسومية: {p.gpu_name or 'لا توجد NVIDIA GPU'} ({p.gpu_vram_gb:.1f} GB VRAM)")
    print(f"المستوى المختار: {rec.tier} | استخدام LLM: {rec.use_llm} | النموذج: {rec.recommended_model or 'بدون'}")
    print(f"السبب: {rec.reason_ar}")
    if rec.ollama_reachable is not None:
        print(f"Ollama المحلي متاح: {rec.ollama_reachable} | النماذج: {', '.join(rec.installed_models) or 'لا يوجد'}")
    for warning in rec.warnings_ar:
        print(f"تنبيه: {warning}")


if __name__ == "__main__":
    main(sys.argv[1:])
