"""桌面端存储目录的选择与启动配置。"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from loguru import logger

from app import paths


def preference_file() -> Path:
    return paths.runtime_root() / "desktop-storage.txt"


def configured_directory() -> Path | None:
    try:
        value = preference_file().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    path = Path(value)
    return path if path.is_absolute() else None


def writable_directory(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("storage directory must be absolute")
    try:
        path = path.resolve()
    except RuntimeError as error:
        # Python 3.11 将循环符号链接报告为 RuntimeError。
        raise ValueError("storage directory cannot be resolved") from error
    path.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path, prefix=".mpt-write-"):
        pass
    return path


def configure_at_startup(default: str) -> None:
    configured = configured_directory()
    # 外置磁盘未连接或目录失效时优先启动应用，用户仍能在设置中修正路径。
    for candidate in (configured, default, paths.runtime_root() / "storage"):
        if not candidate:
            continue
        try:
            storage = writable_directory(candidate)
            temporary = writable_directory(storage / "temp")
        except (OSError, ValueError):
            logger.warning("桌面存储目录不可写，尝试下一个位置。")
            continue
        os.environ["MPT_DESKTOP_STORAGE_DIR"] = str(storage)
        tempfile.tempdir = str(temporary)
        return
    raise OSError("没有可写入的桌面存储目录")


def save_directory(value: str) -> Path:
    path = writable_directory(value.strip())
    writable_directory(path / "temp")
    destination = preference_file()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=destination.parent, prefix=".storage-", delete=False, mode="w", encoding="utf-8"
    ) as file:
        pending = Path(file.name)
        file.write(str(path))
    try:
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)
    return path


def open_directory(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(path)
    else:
        command = "/usr/bin/open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([command, str(path)])


def can_pick_directory() -> bool:
    return sys.platform in {"darwin", "win32"} or shutil.which("zenity") is not None


def pick_directory(current: Path) -> str:
    if sys.platform == "darwin":
        command = [
            "/usr/bin/osascript", "-e", "on run argv",
            "-e", 'return POSIX path of (choose folder with prompt "MoneyPrinterTurbo Storage" default location (POSIX file (item 1 of argv)))',
            "-e", "end run", str(current),
        ]
    elif sys.platform == "win32":
        script = """
        Add-Type -AssemblyName System.Windows.Forms
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
        $dialog = New-Object Windows.Forms.FolderBrowserDialog
        try {
            $dialog.Description = 'MoneyPrinterTurbo Storage'
            $dialog.SelectedPath = $env:MPT_FOLDER_PICKER_START
            if ($dialog.ShowDialog() -eq 'OK') { [Console]::WriteLine($dialog.SelectedPath) }
        } finally { $dialog.Dispose() }
        """
        command = ["powershell.exe", "-NoProfile", "-STA", "-Command", script]
    else:
        command = ["zenity", "--file-selection", "--directory", "--filename", str(current) + "/"]
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    result = subprocess.run(
        command, env={**os.environ, "MPT_FOLDER_PICKER_START": str(current)},
        capture_output=True, encoding="utf-8", **options,
    )
    return result.stdout.rstrip("\r\n") if result.returncode == 0 else ""


def pick_save_file(
    default_name: str,
    initial_dir: Path | None = None,
    file_filter: str = "JSON files (*.json)|*.json|All files (*.*)|*.*",
) -> str:
    """弹出系统原生「另存为」文件对话框，返回用户选择的完整保存路径；取消则返回空字符串。"""
    start_dir = str(initial_dir or Path.home() / "Desktop")
    if sys.platform == "darwin":
        command = [
            "/usr/bin/osascript", "-e", "on run argv",
            "-e", 'return POSIX path of (choose file name default name (item 1 of argv) default location (POSIX file (item 2 of argv)))',
            "-e", "end run", default_name, start_dir,
        ]
    elif sys.platform == "win32":
        script = """
        Add-Type -AssemblyName System.Windows.Forms
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
        $owner = New-Object Windows.Forms.Form
        $owner.TopMost = $true
        $owner.StartPosition = 'CenterScreen'
        $dialog = New-Object Windows.Forms.SaveFileDialog
        try {
            $dialog.FileName = $env:MPT_SAVE_FILE_NAME
            $dialog.Filter = $env:MPT_SAVE_FILE_FILTER
            $dialog.OverwritePrompt = $true
            if ($env:MPT_SAVE_START_DIR -and (Test-Path -LiteralPath $env:MPT_SAVE_START_DIR)) {
                $dialog.InitialDirectory = $env:MPT_SAVE_START_DIR
            }
            if ($dialog.ShowDialog($owner) -eq 'OK') { [Console]::WriteLine($dialog.FileName) }
        } finally {
            $dialog.Dispose()
            $owner.Dispose()
        }
        """
        command = ["powershell.exe", "-NoProfile", "-STA", "-Command", script]
    else:
        default_path = str((Path(start_dir) / default_name))
        command = [
            "zenity", "--file-selection", "--save", "--confirm-overwrite",
            f"--filename={default_path}",
        ]
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    env = {
        **os.environ,
        "MPT_SAVE_FILE_NAME": default_name,
        "MPT_SAVE_FILE_FILTER": file_filter,
        "MPT_SAVE_START_DIR": start_dir,
    }
    result = subprocess.run(
        command, env=env, capture_output=True, encoding="utf-8", **options,
    )
    return result.stdout.rstrip("\r\n") if result.returncode == 0 else ""
