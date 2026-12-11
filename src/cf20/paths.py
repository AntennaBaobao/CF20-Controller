"""Paths for the portable app, source checkout, and the current SteamVR runtime."""

from pathlib import Path
import json
import os
import subprocess
import sys


def project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


ROOT = project_root()
DRIVER = ROOT / "driver" / "cf20vive"
APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
OPENVR_PATHS = APP_DATA / "openvr" / "openvrpaths.vrpath"
VIGEM_RELEASE = "https://github.com/nefarius/ViGEmBus/releases/latest"


def vr_paths() -> dict:
    try:
        data = json.loads(OPENVR_PATHS.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def normalized(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def driver_registered() -> bool:
    return any(
        isinstance(path, str) and normalized(path) == normalized(DRIVER)
        for path in vr_paths().get("external_drivers") or []
    )


def driver_ready() -> bool:
    return (DRIVER / "bin" / "win64" / "driver_cf20vive.dll").is_file()


def register_driver(remove: bool = False) -> str:
    if not remove and not driver_ready():
        raise RuntimeError("项目目录里缺少 x64 Vive 驱动，请检查 driver/cf20vive。")
    if driver_registered() != remove:
        return "Vive 驱动已登记。" if not remove else "Vive 驱动未登记。"

    executables = [
        Path(path) / "bin" / "win64" / "vrpathreg.exe"
        for path in vr_paths().get("runtime") or []
        if isinstance(path, str)
    ]
    cli = next((path for path in executables if path.is_file()), None)
    if cli is None:
        raise RuntimeError("没有找到 SteamVR 的 vrpathreg。请先正常启动一次 SteamVR。")
    result = subprocess.run(
        [str(cli), "removedriver" if remove else "adddriver", str(DRIVER)],
        capture_output=True,
        timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode or driver_registered() == remove:
        raise RuntimeError(f"SteamVR 驱动登记工具未完成操作，退出代码 {result.returncode}。")
    return "已取消登记，下次启动 SteamVR 生效。" if remove else "已登记。请重启 SteamVR，或正常启动 SteamVR。"
