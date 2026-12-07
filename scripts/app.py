#!/usr/bin/env python3
"""简谱助手 · 音频转谱工作台

向导式桌面工具：首次启动下载模型（带进度），模型就绪后选择音频转谱（带进度），
导出 MusicXML。界面基于 PySide6，转谱流程由项目自带的 jianpu 模块实现。
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BRAND = "简谱助手"
MODEL_KEYS = ("score_analysis", "beat", "separate")
# 只有这两个是转谱必需；人声分离模型仅在开启「分离人声」时才会用到
REQUIRED_MODELS = ("score_analysis", "beat")
MODEL_LABELS = {
    "score_analysis": "谱面分析模型",
    "beat": "节拍分析模型",
    "separate": "人声分离模型",
}
MODEL_HINTS = {
    "score_analysis": "识别音符、和弦与调性（约 2.6 GB）",
    "beat": "识别拍点与小节线（约 77 MB）",
    "separate": "分离歌声与伴奏，旋律更干净（可选，约 334 MB）",
}
MODE_FILE = "analysis_mode.json"

# 在线获取音频：可选组件，装好 Playwright 与浏览器内核后才能用
ONLINE_LABEL = "Playwright 组件"
ONLINE_HINT = "在线获取音频（抖音 / 快手 / 小红书）用 · 可选，约 150 MB"

BG = "#F7F6F1"
CARD = "#FFFFFF"
ACCENT = "#3A6B5C"
ACCENT_DARK = "#2C5448"
TEXT = "#2C2C2A"
MUTED = "#75746E"
LINE = "#E5E3DA"

# 两个平台用各自的系统字体，字形宽度不同，字号与间距按同一套数值对齐
if sys.platform == "win32":
    UI_FONT = "Microsoft YaHei UI"
    MONO_FONT = "Consolas"
elif sys.platform == "darwin":
    UI_FONT = "PingFang SC"
    MONO_FONT = "Menlo"
else:
    UI_FONT = "Noto Sans CJK SC"
    MONO_FONT = "DejaVu Sans Mono"


RUNTIME_DEPS = [
    "numpy<2", "scipy==1.13.1",
    "torch<3", "torchaudio<3",
    "transformers>=4.45,<5",
    "mir-eval", "beat-this==1.1.0", "soxr",
    "pretty-midi", "mido",
    "pydantic", "opencc", "huggingface-hub",
    "av", "sounddevice", "qrcode", "imageio-ffmpeg",
]
PIP_INDEX = "https://mirrors.cloud.tencent.com/pypi/simple/"


def src_root() -> Path:
    """打包后源码位于 _MEIPASS/src；开发态位于项目 src/。"""
    for base in (resource_root(), ROOT):
        candidate = base / "src"
        if (candidate / "jianpu" / "__init__.py").is_file():
            return candidate
    return ROOT / "src"


def resource_root() -> Path:
    """打包后指向 _MEIPASS，开发态指向项目 resources/。"""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return ROOT / "resources"


def platform_key() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux"


def runtime_spec() -> dict | None:
    """读取运行环境下载清单；可用环境变量覆盖，便于临时换镜像。"""
    override = os.environ.get("JIANPU_RUNTIME_URL") or os.environ.get("MANMANTAN_RUNTIME_URL")
    if override:
        default_name = "runtime_win.zip" if platform_key() == "windows" else "runtime-macos.tar.gz"
        return {
            "urls": [u.strip() for u in override.split(",") if u.strip()],
            "sha256": (os.environ.get("JIANPU_RUNTIME_SHA256") or os.environ.get("MANMANTAN_RUNTIME_SHA256") or "").lower() or None,
            "size": int(os.environ.get("JIANPU_RUNTIME_SIZE") or os.environ.get("MANMANTAN_RUNTIME_SIZE") or 0) or None,
            "name": default_name,
        }

    for name in ("runtime_manifest.json",):
        path = resource_root() / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        spec = (data.get("archives") or {}).get(platform_key())
        if not spec:
            continue
        urls = [u for u in spec.get("urls", []) if u]
        if not urls:
            fallback = spec.get("base_url")
            suffix = "runtime_win.zip" if platform_key() == "windows" else "runtime-macos.tar.gz"
            if not fallback:
                continue
            urls = [fallback.rstrip("/") + "/" + suffix]
        return {
            "urls": urls,
            "sha256": (spec.get("sha256") or "").lower() or None,
            "size": spec.get("size") or None,
            "name": spec.get("name")
            or ("runtime_win.zip" if platform_key() == "windows" else "runtime-macos.tar.gz"),
        }
    return None


class _Cancelled(Exception):
    pass


_ACTIVE_PROCS: list[subprocess.Popen] = []


def spawn_kwargs() -> dict:
    """子进程启动参数。

    Windows 打包版是无控制台的 GUI 程序，直接起 python.exe 会弹一个黑窗，
    所以统一加 CREATE_NO_WINDOW；POSIX 下用独立会话，便于整组终止。
    """
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {"start_new_session": True}


def _terminate_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, 15)
        else:
            proc.terminate()
    except (ProcessLookupError, PermissionError):
        try:
            proc.terminate()
        except Exception:
            pass


def terminate_active_processes() -> None:
    """窗口关闭时终止仍在跑的子进程，避免后台继续下载。"""
    for proc in list(_ACTIVE_PROCS):
        _terminate_process(proc)


def _human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit != "GB" else f"{num:.1f} GB"
        num /= 1024
    return f"{num:.1f} GB"


def _fmt_eta(seconds: float) -> str:
    """把秒数说成人话：45 秒 / 6 分 20 秒 / 1 小时 05 分。"""
    total = max(0, int(round(seconds)))
    if total < 60:
        return f"{total} 秒"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes:02d} 分"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _analysis_cache_dir(audio: Path) -> Path:
    """与转谱流程一致：音频同目录下的隐藏目录，存放谱面与拍点分析结果。"""
    return audio.parent / f".{audio.stem}-raw-analysis"


def _analysis_caches(parent: Path) -> list[Path]:
    """列出某目录下所有曲子的分析缓存目录（.xxx-raw-analysis）。"""
    try:
        return sorted(
            item for item in parent.iterdir()
            if item.is_dir() and item.name.startswith(".") and item.name.endswith("-raw-analysis")
        )
    except OSError:
        return []


def _cache_separate(folder: Path) -> bool:
    """读取分析缓存里记录的转谱方式（人声分离开关）。"""
    try:
        payload = json.loads((folder / MODE_FILE).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return bool(payload.get("separate"))


def _dir_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _stream_to_part(url: str, part: Path, offset: int, expect: int | None,
                    emit, cancel: threading.Event) -> None:
    """把 url 从 offset 起写进 part 文件，期间回流进度。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": "JianpuAssistant/1.0",
        "Accept": "*/*",
    })
    if offset:
        req.add_header("Range", f"bytes={offset}-")
    with urllib.request.urlopen(req, timeout=45) as resp:
        if offset and resp.status != 206:
            offset = 0
            part.unlink(missing_ok=True)
        length = int(resp.headers.get("Content-Length") or 0)
        total = expect or (length + offset) or None
        done = offset
        started = time.time()
        tick = 0.0
        with part.open("ab" if offset else "wb") as fh:
            while True:
                if cancel.is_set():
                    raise _Cancelled()
                block = resp.read(1 << 20)
                if not block:
                    break
                fh.write(block)
                done += len(block)
                now = time.time()
                if now - tick >= 0.3:
                    tick = now
                    speed = (done - offset) / max(1e-6, now - started)
                    shown = _human_size(done)
                    if total:
                        emit("rt_progress",
                             f"正在下载运行环境 {shown} / {_human_size(total)}"
                             f" · {_human_size(speed)}/s",
                             done / total)
                    else:
                        emit("rt_progress",
                             f"正在下载运行环境 {shown} · {_human_size(speed)}/s", None)


def download_runtime_archive(spec: dict, dest: Path, emit, cancel: threading.Event) -> bool:
    """带断点续传与多镜像回退地下载运行时归档，回流进度。"""
    urls = spec.get("urls") or []
    expect = spec.get("size")
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)

    for url in urls:
        offset = part.stat().st_size if part.is_file() else 0
        if expect and offset >= expect:
            break
        try:
            try:
                _stream_to_part(url, part, offset, expect, emit, cancel)
            except _Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                if offset:
                    # 有些 CDN 不支持 Range，续传会直接报错；丢掉半截文件从头再试一次
                    emit("log", f"续传失败（{exc}），改为从头下载")
                    part.unlink(missing_ok=True)
                    _stream_to_part(url, part, 0, expect, emit, cancel)
                else:
                    raise
            got = part.stat().st_size if part.is_file() else 0
            if expect and got != expect:
                emit("log", f"文件不完整（{_human_size(got)} / {_human_size(expect)}），继续尝试其他镜像")
                continue
            part.replace(dest)
            if spec.get("sha256"):
                emit("rt_progress", "正在校验运行环境…", None)
                if _sha256(dest) != spec["sha256"]:
                    dest.unlink(missing_ok=True)
                    emit("log", f"校验失败：{url}")
                    continue
            return True
        except _Cancelled:
            raise
        except Exception as exc:
            emit("log", f"下载失败（{url}）：{exc}")
            continue
    return False


def extract_runtime(archive: Path, emit) -> bool:
    """解包运行时到用户数据目录，保持可执行权限与软链。"""
    emit("rt_progress", "正在安装运行环境（首次约需 1–2 分钟）…", None)
    if archive.name.startswith("runtime_win"):
        dest = user_data_root() / "runtime"
        dest.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(dest)
            return True
        except Exception as exc:
            emit("rt_error", f"解压运行环境失败：{exc}")
            return False

    dest = user_data_root()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(["tar", "xzf", str(archive), "-C", str(dest)], check=True)
        return True
    except Exception as exc:
        emit("rt_error", f"解压运行环境失败：{exc}")
        return False


def ensure_runtime(emit, cancel: threading.Event) -> bool:
    """确保运行时 venv 存在：已装 → 随包归档 → 按清单下载。"""
    target = runtime_python()  # .../runtime/bin/python
    ensure_backend_import_path()
    if target.is_file():
        emit("rt_progress", "运行环境已就绪", 1.0)
        return True

    if getattr(sys, "frozen", False):
        base = resource_root()
        # ① 完整版安装包：运行时随 app 附带
        for name in ("runtime_win.zip", "runtime_win.tar.gz", "runtime.tar.gz"):
            bundled = base / name
            if bundled.is_file():
                if not extract_runtime(bundled, emit):
                    return False
                if target.is_file():
                    ensure_backend_import_path()
                    emit("rt_progress", "运行环境安装完成", 1.0)
                    return True
                emit("rt_error", "运行环境解压后仍不完整，请重新安装")
                return False

        # ② 瘦身版安装包：首次启动从镜像下载
        spec = runtime_spec()
        if not spec:
            emit("rt_error", "安装包缺少运行环境组件，请重新下载完整安装包")
            return False

        data_root = user_data_root()
        data_root.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(data_root).free
        needed = int(spec.get("size") or 0) * 2
        if needed and free < needed:
            emit("rt_error",
                 f"磁盘空间不足：安装运行环境还需要约 {_human_size(needed)}，"
                 f"当前可用 {_human_size(free)}")
            return False

        stage = user_data_root() / "downloads" / spec["name"]
        if not stage.is_file():
            emit("rt_progress", "正在连接下载服务器…", None)
            try:
                ok = download_runtime_archive(spec, stage, emit, cancel)
            except _Cancelled:
                emit("rt_progress", "已取消下载", None)
                return False
            if not ok:
                emit("rt_error", "运行环境下载失败，请检查网络后重试")
                return False
        if not extract_runtime(stage, emit):
            return False
        if not target.is_file():
            emit("rt_error", "运行环境安装不完整，请重试")
            return False
        stage.unlink(missing_ok=True)
        ensure_backend_import_path()
        emit("rt_progress", "运行环境安装完成", 1.0)
        return True

    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    if shutil.which("uv") is None and not Path(uv).is_file():
        emit("rt_error", "未找到 uv 包管理器，请先安装 uv")
        return False
    runtime_dir = target.parent.parent
    runtime_dir.mkdir(parents=True, exist_ok=True)
    if not (runtime_dir / "pyvenv.cfg").is_file():
        emit("rt_progress", "正在创建运行环境…", None)
        result = subprocess.run([uv, "venv", str(runtime_dir)],
                                capture_output=True, text=True,
                                encoding="utf-8", errors="replace", **spawn_kwargs())
        if result.returncode != 0:
            emit("rt_error", result.stderr[-400:])
            return False
    env = os.environ.copy()
    env["UV_INDEX_URL"] = PIP_INDEX
    emit("rt_progress", "正在安装依赖（首次约需几分钟）…", None)
    ok = stream_command([uv, "pip", "install", "--python", str(target)] + RUNTIME_DEPS,
                        env, emit, cancel)
    if ok is None:
        return False
    if ok != 0:
        emit("rt_error", "依赖安装失败，请查看日志")
        return False
    ensure_backend_import_path()
    emit("rt_progress", "运行环境安装完成", 1.0)
    return True


def base_env() -> dict[str, str]:
    ensure_backend_import_path()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(src_root()) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["JIANPU_DATA_DIR"] = str(user_data_root())
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if sys.platform == "win32":
        runtime_dir = runtime_python().parent
        env["PATH"] = str(runtime_dir) + os.pathsep + env.get("PATH", "")
    return env


def user_data_root() -> Path:
    """简谱助手用户数据目录（与底层 paths.py 保持一致）。"""
    override = os.environ.get("JIANPU_DATA_DIR") or os.environ.get("MANMANTAN_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support" / "JianpuAssistant"
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        root = base / "JianpuAssistant"
    else:
        base = os.environ.get("XDG_DATA_HOME")
        root = (Path(base).expanduser() if base else Path.home() / ".local" / "share") / "jianpu"

    # 老版本目录改名，避免已装模型的用户重新下载 3 GB
    legacy = root.with_name("ManManTan")
    if not os.path.lexists(root) and os.path.lexists(legacy):
        try:
            legacy.rename(root)
        except OSError:
            pass
    return root


def settings_file() -> Path:
    return user_data_root() / "settings.json"


def load_settings() -> dict:
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_settings(data: dict) -> None:
    try:
        settings_file().parent.mkdir(parents=True, exist_ok=True)
        settings_file().write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def runtime_python() -> Path:
    """后端解释器路径。

    打包版把 venv 放在用户数据目录（app 只读）；开发版用项目 .venv。
    """
    exe_name = "python.exe" if sys.platform == "win32" else "bin/python"
    if getattr(sys, "frozen", False):
        candidates = [user_data_root() / "runtime" / exe_name]
    else:
        candidates = [ROOT / ".venv" / exe_name, user_data_root() / "runtime" / exe_name]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def ensure_backend_import_path() -> None:
    """让 Windows 嵌入式 Python 也能找到随 app 打包的 jianpu 源码。

    runtime_win.zip 里的 python.exe 带 python3xx._pth，该机制会让解释器
    忽略 PYTHONPATH；但 site-packages 下的 .pth 仍会被 site 处理，因此
    把源码目录写成 .pth，避免重打/重传 480 MB 的运行时包。
    """
    if sys.platform != "win32":
        return
    site_dir = runtime_python().parent / "Lib" / "site-packages"
    if not site_dir.is_dir():
        return
    pth = site_dir / "jianpu_src.pth"
    source = str(src_root())
    try:
        if not pth.is_file() or pth.read_text(encoding="utf-8").strip() != source:
            pth.write_text(source + "\n", encoding="utf-8")
    except OSError:
        pass


def python_exe() -> str:
    """返回可用于后端子进程的解释器：优先运行时 venv，其次当前解释器。"""
    candidate = runtime_python()
    return str(candidate) if candidate.is_file() else sys.executable


def stream_command(cmd: list[str], env: dict[str, str], emit, cancel: threading.Event) -> int | None:
    """运行子进程并逐行回流输出；取消时终止。返回退出码，取消返回 None。"""
    emit("log", "$ " + " ".join(str(c) for c in cmd))
    proc = subprocess.Popen(
        [str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", env=env, bufsize=1,
        **spawn_kwargs(),
    )
    _ACTIVE_PROCS.append(proc)
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel.is_set():
            if hasattr(os, "killpg"):
                try:
                    os.killpg(proc.pid, 15)
                except (ProcessLookupError, PermissionError):
                    proc.terminate()
            else:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            return None
        line = line.rstrip()
        if not line:
            continue
        # 分析子进程会把阶段写成 JSON；有 stage 的当作进度文案显示，
        # 单窗口的细碎进度（带 elapsed）仍留在日志里
        if line.startswith("{"):
            try:
                payload = json.loads(line)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and payload.get("stage") and "elapsed" not in payload:
                overall = payload.get("overall")
                if isinstance(overall, (int, float)):
                    emit("tx_progress", str(payload["stage"]), float(overall))
                else:
                    emit("status", str(payload["stage"]))
                continue
        emit("log", line)
    try:
        return proc.wait()
    finally:
        if proc in _ACTIVE_PROCS:
            _ACTIVE_PROCS.remove(proc)


def model_status(env: dict[str, str]) -> dict[str, bool]:
    result = subprocess.run([python_exe(), "-m", "jianpu.models", "status"], env=env,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=180, **spawn_kwargs())
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-500:])
    return json.loads(result.stdout.strip().splitlines()[-1])


def download_models(keys: list[str], env: dict[str, str], emit, cancel: threading.Event) -> bool:
    """逐个下载模型，解析进度回调并回流。"""
    proc = subprocess.Popen(
        [python_exe(), "-m", "jianpu.models", "download", *keys],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", env=env, bufsize=1, **spawn_kwargs(),
    )
    _ACTIVE_PROCS.append(proc)
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel.is_set():
            if hasattr(os, "killpg"):
                try:
                    os.killpg(proc.pid, 15)
                except (ProcessLookupError, PermissionError):
                    proc.terminate()
            else:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            emit("status", "已取消下载")
            return False
        line = line.rstrip()
        if any(noise in line for noise in (
                "FSPMakeRefWithOptions", ".gitignore.lock", "safe-delete",
                "SAFE_DELETE", "leaked semaphore", "resource_tracker")):
            continue
        if line.startswith("PROGRESS"):
            try:
                data = json.loads(line[len("PROGRESS"):])
                emit("dl_progress", data.get("stage", ""), data.get("ratio"))
            except Exception:
                emit("log", line)
        else:
            emit("log", line)
    try:
        return proc.wait() == 0
    finally:
        if proc in _ACTIVE_PROCS:
            _ACTIVE_PROCS.remove(proc)


def online_status(env: dict[str, str]) -> dict:
    """查询在线获取组件是否装好（Playwright 包 + 对应版本的浏览器内核）。"""
    result = subprocess.run([python_exe(), "-m", "jianpu.online", "status"], env=env,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=120, **spawn_kwargs())
    for line in reversed((result.stdout or "").strip().splitlines()):
        if not line.startswith("{"):
            continue
        try:
            return json.loads(line)
        except ValueError:
            continue
    raise RuntimeError((result.stderr or result.stdout or "状态检测失败")[-300:])


def run_online(args: list[str], env: dict[str, str], emit, cancel: threading.Event) -> dict:
    """跑 jianpu.online 的子命令，把 JSON 进度回流；返回最后一条结果。"""
    proc = subprocess.Popen([python_exe(), "-m", "jianpu.online", *args],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace",
                            env=env, bufsize=1, **spawn_kwargs())
    _ACTIVE_PROCS.append(proc)
    payload: dict = {}
    rc = 0
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if cancel.is_set():
                _terminate_process(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                emit("ol_stop", "", None)
                return {}
            line = line.rstrip()
            if not line:
                continue
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    if data.get("error"):
                        payload["error"] = str(data["error"])
                        continue
                    if data.get("stage"):
                        emit("ol_stage", str(data["stage"]), data.get("ratio"))
                        continue
                    payload.update(data)
                    continue
            emit("log", line)
        rc = proc.wait()
    finally:
        if proc in _ACTIVE_PROCS:
            _ACTIVE_PROCS.remove(proc)
    if rc != 0 and not payload.get("error"):
        payload["error"] = f"在线获取失败（退出码 {rc}），请查看日志"
    return payload


def transcribe(audio: Path, bpm: float | None, meter: str, output: Path,
               analysis_dir: Path, env: dict[str, str], emit, cancel: threading.Event,
               separate: bool = False, merge_repeats: bool = False) -> Path | None:
    # 阶段 1：调用独立分析流程
    cmd1 = [python_exe(), "-m", "jianpu.pipeline", str(audio), str(analysis_dir)]
    if separate:
        cmd1.append("--separate")
    emit("phase", "阶段 1 / 2")
    if separate:
        emit("status", "正在分离人声并分别转谱（人声分离较慢，请耐心等待）…")
    else:
        emit("status", "正在分析音频与转谱（首次加载模型约需数分钟）…")
    rc = stream_command(cmd1, env, emit, cancel)
    if rc is None:
        return None
    if rc != 0:
        emit("error", f"转谱失败（退出码 {rc}），请查看日志")
        return None

    abc = analysis_dir / "sheetsage2" / "score.abc"
    if not abc.exists():
        emit("error", f"未找到谱面文件：{abc}")
        return None
    events = analysis_dir / "sheetsage2" / "events.json"
    beats = analysis_dir / "beat_this" / "beat_this.json"

    # 阶段 2：导出 MusicXML
    emit("phase", "阶段 2 / 2")
    emit("status", "正在按真实拍点重排小节并导出 MusicXML…")
    cmd2 = [python_exe(), "-m", "jianpu.musicxml", str(abc),
            "--output", str(output), "--title", audio.stem]
    if events.is_file() and beats.is_file():
        cmd2.extend(["--events", str(events), "--beats", str(beats)])
        if merge_repeats:
            cmd2.append("--merge-repeats")
    elif merge_repeats:
        emit("log", "没有可用的拍点网格，同音合并这次不会生效")
    if bpm is not None:
        cmd2.extend(["--bpm", str(bpm)])
    if meter and meter != "自动":
        cmd2.extend(["--meter", meter])
    rc = stream_command(cmd2, env, emit, cancel)
    if rc is None:
        return None
    if rc != 0 or not output.exists():
        emit("error", f"导出失败（退出码 {rc}），请查看日志")
        return None
    emit("status", "完成")
    return output


def run_selftest(target: Path) -> None:
    """无界面自检：把运行环境与模型状态写成 JSON，便于验证打包产物。

    设 JIANPU_SELFTEST_PREPARE=1 时会先走一遍真实的下载安装流程。
    """
    if os.environ.get("JIANPU_SELFTEST_PREPARE") == "1" and not runtime_python().is_file():
        def _log(kind: str, *args) -> None:
            print(f"[{kind}] {args[0] if args else ''}", flush=True)
        ensure_runtime(_log, threading.Event())

    info = {
        "frozen": bool(getattr(sys, "frozen", False)),
        "platform": platform_key(),
        "data_root": str(user_data_root()),
        "src_root": str(src_root()),
        "src_root": str(src_root()),
        "runtime_installed": runtime_python().is_file(),
        "manifest": runtime_spec(),
    }
    if info["runtime_installed"]:
        env = base_env()
        try:
            proc = subprocess.run(
                [python_exe(), "-c",
                 "import sys, torch, transformers;"
                 "print(sys.version.split()[0], 'torch', torch.__version__,"
                 "'transformers', transformers.__version__)"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=180, env=env, **spawn_kwargs())
            info["runtime_versions"] = (proc.stdout or proc.stderr).strip()[-300:]
        except Exception as exc:
            info["runtime_versions"] = f"error: {exc}"
        try:
            info["models"] = model_status(env)
        except Exception as exc:
            info["models"] = f"error: {exc}"
    target.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    if "--selftest" in sys.argv:
        idx = sys.argv.index("--selftest")
        out = Path(sys.argv[idx + 1]) if len(sys.argv) > idx + 1 else Path("/tmp/jianpu-selftest.json")
        run_selftest(out)
        return

    from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter,
                               QPainterPath, QPen)
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QFileDialog, QFrame, QGraphicsOpacityEffect,
        QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
        QScrollArea, QSizePolicy, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
    )

    STEPS = ("运行环境", "转谱模型", "选择音频", "导出 MusicXML")

    class Signals(QObject):
        message = Signal(str, str, object)

    class Hero(QWidget):
        """首屏封面：深绿渐变 + 声波 + 简谱数字。"""

        def __init__(self, parent=None, compact: bool = False) -> None:
            super().__init__(parent)
            height = 106 if compact else 120
            self.setMinimumHeight(height)
            self.setMaximumHeight(height)

            lay = QVBoxLayout(self)
            lay.setContentsMargins(28, 16 if compact else 22, 28, 16 if compact else 22)
            lay.setSpacing(4)
            lay.addStretch(1)
            name = QLabel(BRAND)
            name.setStyleSheet("background: transparent; color: #FFFFFF;"
                               "font-size: 28px; font-weight: bold; letter-spacing: 1px;")
            lay.addWidget(name)
            tag = QLabel("把一段音频，变成可编辑的 MusicXML 曲谱")
            tag.setStyleSheet("background: transparent; color: rgba(255,255,255,0.74); font-size: 13px;")
            lay.addWidget(tag)
            lay.addStretch(1)

        def paintEvent(self, event) -> None:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            rect = QRectF(self.rect()).adjusted(0, 0, -1, -1)
            path = QPainterPath()
            path.addRoundedRect(rect, 16, 16)
            p.setClipPath(path)

            grad = QLinearGradient(0, 0, self.width(), self.height())
            grad.setColorAt(0.0, QColor("#2A5145"))
            grad.setColorAt(0.52, QColor("#3C6E5E"))
            grad.setColorAt(1.0, QColor("#1C3931"))
            p.fillPath(path, QBrush(grad))

            # 右侧声波
            import math

            bars, width, gap = 30, 5.0, 9.0
            x0 = self.width() - bars * (width + gap) - 4
            base = self.height() - 20.0
            for i in range(bars):
                h = 12 + abs(math.sin(i * 0.52)) * 70 + (14 if i % 4 == 0 else 0)
                alpha = 20 + int(26 * abs(math.sin(i * 0.37)))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, alpha))
                p.drawRoundedRect(QRectF(x0 + i * (width + gap), base - h, width, h), 2.4, 2.4)

            # 右上角简谱数字水印
            font = QFont(UI_FONT)
            font.setPointSize(78)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(255, 255, 255, 17))
            p.drawText(QRectF(self.width() - 330, -26, 310, 120),
                       int(Qt.AlignRight | Qt.AlignVCenter), "1 2 3 5 6")

    class StepBar(QWidget):
        """四步进度条：已完成打勾，当前步高亮。"""

        def __init__(self, steps, parent=None, compact: bool = False) -> None:
            super().__init__(parent)
            self.steps = list(steps)
            self.current = 0
            self.compact = compact
            self.setFixedHeight(52 if compact else 58)

        def set_current(self, index: int) -> None:
            index = max(0, min(len(self.steps) - 1, index))
            self.current = index
            self.update()

        def paintEvent(self, event) -> None:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            n = len(self.steps)
            margin = 80.0
            usable = self.width() - margin * 2
            step = usable / (n - 1) if n > 1 else 0.0
            xs = [margin + i * step for i in range(n)]
            y = 15.0 if self.compact else 19.0

            for i in range(n - 1):
                done = i < self.current
                p.setPen(QPen(QColor(ACCENT) if done else QColor("#DCD9CE"), 2))
                p.drawLine(int(xs[i] + 13), int(y), int(xs[i + 1] - 13), int(y))

            for i in range(n):
                if i < self.current:
                    fill, mark, color = QColor(ACCENT), "✓", QColor("#FFFFFF")
                elif i == self.current:
                    fill, mark, color = QColor(ACCENT), str(i + 1), QColor("#FFFFFF")
                else:
                    fill, mark, color = QColor("#E8E6DE"), str(i + 1), QColor(MUTED)
                p.setPen(Qt.NoPen)
                p.setBrush(fill)
                p.drawEllipse(QPointF(xs[i], y), 12.5, 12.5)

                font = QFont(UI_FONT)
                font.setPointSize(10)
                font.setBold(True)
                p.setFont(font)
                p.setPen(color)
                p.drawText(QRectF(xs[i] - 13, y - 13, 26, 26), int(Qt.AlignCenter), mark)

                font.setPointSize(11)
                font.setBold(i == self.current)
                p.setFont(font)
                p.setPen(QColor(TEXT) if i <= self.current else QColor(MUTED))
                p.drawText(QRectF(xs[i] - 80, y + 16, 160, 20),
                           int(Qt.AlignCenter), self.steps[i])

    class DropArea(QFrame):
        """可点击、可拖拽的音频投放区。"""

        dropped = Signal(str)
        clicked = Signal()

        def __init__(self, parent=None, compact: bool = False) -> None:
            super().__init__(parent)
            self.setObjectName("drop")
            self.setAcceptDrops(True)
            self.setFixedHeight(108 if compact else 124)
            self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            self.setCursor(Qt.PointingHandCursor)
            lay = QVBoxLayout(self)
            lay.setAlignment(Qt.AlignCenter)
            lay.setSpacing(4)
            self.icon = QLabel("♫")
            self.icon.setStyleSheet(f"color: {ACCENT}; font-size: 26px; background: transparent;")
            self.icon.setAlignment(Qt.AlignCenter)
            self.text = QLabel("把音频拖到这里，或点击选择文件")
            self.text.setStyleSheet("background: transparent; font-weight: bold;")
            self.text.setAlignment(Qt.AlignCenter)
            self.hint = QLabel("支持 MP3 / WAV / M4A / FLAC")
            self.hint.setStyleSheet(f"color: {MUTED}; font-size: 12px; background: transparent;")
            self.hint.setAlignment(Qt.AlignCenter)
            for w in (self.icon, self.text, self.hint):
                lay.addWidget(w)

        def _audio_of(self, event):
            if not event.mimeData().hasUrls():
                return None
            for url in event.mimeData().urls():
                path = Path(url.toLocalFile())
                if path.is_file() and path.suffix.lower() in {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}:
                    return str(path)
            return None

        def dragEnterEvent(self, event) -> None:
            if self._audio_of(event):
                self.setProperty("drag", True)
                self.setStyleSheet("QFrame#drop { border: 2px dashed %s; background: #F1F5F2; }" % ACCENT)
                event.acceptProposedAction()

        def dragLeaveEvent(self, event) -> None:
            self.setStyleSheet("")

        def dropEvent(self, event) -> None:
            path = self._audio_of(event)
            self.setStyleSheet("")
            if path:
                self.dropped.emit(path)
                event.acceptProposedAction()

        def mousePressEvent(self, event) -> None:
            if event.button() == Qt.LeftButton:
                self.clicked.emit()

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(BRAND)
    app.aboutToQuit.connect(terminate_active_processes)
    if sys.platform == "win32":
        # 让任务栏用 exe 自带的图标并把窗口归到同一个应用下，否则会显示 Python 图标
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "com.jianpu.transcriber")
        except Exception:  # noqa: BLE001
            pass

    window = QWidget()
    window.setWindowTitle(BRAND)
    # JIANPU_WIN_H 只用于布局自检（模拟小屏把窗口压扁的情况）
    win_w, win_h = 960, 900
    screen = app.primaryScreen()
    if screen is not None:
        # Windows 上常见 125%/150% 缩放，逻辑分辨率比 mac 小，
        # 默认高度按可用桌面收缩，避免窗口下缘跑到屏幕外
        avail = screen.availableGeometry()
        win_w = min(win_w, max(820, avail.width() - 80))
        win_h = min(win_h, max(600, avail.height() - 64))
    override_h = os.environ.get("JIANPU_WIN_H") or ""
    if override_h.isdigit():
        win_h = int(override_h)
    window.resize(win_w, win_h)
    window.setMinimumSize(780, 560)
    if screen is not None:
        geo = screen.availableGeometry()
        window.move(geo.center() - window.rect().center())

    # 窗口偏矮时收一点封面与拖放区，保证第 3 步的主按钮不用滚动就能看到
    compact = win_h < 820

    # 窗口图标：macOS/Windows 的包图标由 icns/ico 决定，这里给未打包运行与任务栏兜底
    icon_file = resource_root() / "icon.png"
    if icon_file.is_file():
        from PySide6.QtGui import QIcon

        app.setWindowIcon(QIcon(str(icon_file)))
        window.setWindowIcon(QIcon(str(icon_file)))
    window.setStyleSheet(f"""
        QWidget {{ background: {BG}; color: {TEXT};
                  font-family: '{UI_FONT}', 'PingFang SC', 'Microsoft YaHei', sans-serif;
                  font-size: 13px; }}
        QLabel {{ background: transparent; }}
        QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 10px; }}
        QFrame#drop {{ background: #FCFBF7; border: 2px dashed #D9D6C8; border-radius: 12px; }}
        QFrame#drop:hover {{ border-color: {ACCENT}; background: #F6F9F7; }}
        QLabel#h2 {{ font-size: 17px; font-weight: bold; }}
        QLabel#sub {{ color: {MUTED}; }}
        QLabel#status {{ color: {ACCENT}; }}
        QLabel#path {{ background: #F4F2EA; border-radius: 6px; padding: 8px 10px;
                       font-family: '{MONO_FONT}', 'Menlo', 'Consolas', monospace; font-size: 11.5px; }}
        QLineEdit, QComboBox {{ background: #FCFBF7; border: 1px solid {LINE};
                               border-radius: 6px; padding: 7px 9px; }}
        QPushButton {{ background: #EAE7DE; border: none; border-radius: 6px; padding: 8px 16px; }}
        QPushButton:hover {{ background: #DFDCCF; }}
        QPushButton:disabled {{ background: #EFEDE6; color: #B0AEA6; }}
        QPushButton#primary {{ background: {ACCENT}; color: white; font-weight: bold; padding: 10px 22px; }}
        QPushButton#primary:hover {{ background: {ACCENT_DARK}; }}
        QPushButton#primary:disabled {{ background: #C3D2CB; color: #F0F4F2; }}
        QPushButton#small {{ padding: 5px 12px; font-size: 12px; background: #E4EFE9; color: {ACCENT_DARK}; }}
        QPushButton#small:hover {{ background: #D6E6DE; }}
        QPushButton#small:disabled {{ background: #F0EFE9; color: #B9B7AE; }}
        QPushButton#toggle {{ background: #FCFBF7; border: 1px solid {LINE}; border-radius: 6px;
                             padding: 6px 12px; color: {TEXT}; }}
        QPushButton#toggle:hover {{ background: #F4F2EA; }}
        QPushButton#toggle:checked {{ background: #E4EFE9; border-color: {ACCENT};
                                     color: {ACCENT_DARK}; font-weight: bold; }}
        QPushButton#loghead {{ background: transparent; border: none; text-align: left;
                              padding: 2px 2px; color: {MUTED}; font-size: 11.5px; }}
        QPushButton#loghead:hover {{ background: transparent; color: {TEXT}; }}
        QPushButton#loghead:checked {{ background: transparent; color: {TEXT}; }}
        QTextEdit {{ background: #FBFAF5; border: 1px solid {LINE}; border-radius: 6px;
                     font-family: '{MONO_FONT}', 'Menlo', 'Consolas', monospace; font-size: 10.5px; color: {MUTED}; }}
        QProgressBar {{ border: none; background: #E8E6DE; border-radius: 5px; height: 9px; }}
        QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}
        QScrollArea {{ background: transparent; border: none; }}
        QScrollArea > QWidget > QWidget {{ background: transparent; }}
        QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0; }}
        QScrollBar::handle:vertical {{ background: #D8D5C8; border-radius: 4px; min-height: 28px; }}
        QScrollBar::handle:vertical:hover {{ background: #C4C0B0; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    """)

    outer = QVBoxLayout(window)
    outer.setContentsMargins(24, 14 if compact else 18, 24, 10)
    outer.setSpacing(8 if compact else 10)

    outer.addWidget(Hero(compact=compact))
    stepbar = StepBar(STEPS, compact=compact)
    outer.addWidget(stepbar)

    stack = QStackedWidget()
    # 页面内容可能比窗口高（第 3 步卡片较多），让 stack 占据剩余空间，
    # 每页自身放在滚动区里，小屏时不挤压、不遮挡。
    stack.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
    outer.addWidget(stack, 1)

    # 第 3 步的主按钮钉在滚动区外面（按钮本身在下面创建后挂进来），
    # 窗口再矮也不用滚才能点到「开始转谱」
    start_footer = QWidget()
    foot_lay = QVBoxLayout(start_footer)
    foot_lay.setContentsMargins(0, 0, 0, 0)
    foot_lay.setSpacing(8)
    foot_divider = QFrame()
    foot_divider.setFrameShape(QFrame.HLine)
    foot_divider.setFixedHeight(1)
    foot_divider.setStyleSheet(f"background: {LINE}; border: none;")
    foot_lay.addWidget(foot_divider)
    start_row = QHBoxLayout()
    foot_lay.addLayout(start_row)
    start_footer.hide()
    outer.addWidget(start_footer, 0)

    sig = Signals()
    q: queue.Queue[tuple] = queue.Queue()
    cancel = threading.Event()
    env = base_env()
    _saved = load_settings().get("threads")
    if isinstance(_saved, int) and _saved > 0:
        env["JIANPU_THREADS"] = str(_saved)

    def emit(kind: str, *args) -> None:
        q.put((kind, *args))

    def show_progress(bar, label, stage, ratio) -> None:
        if ratio is None:
            bar.setRange(0, 0)
        else:
            bar.setRange(0, 100)
            bar.setValue(int(max(0.0, min(1.0, float(ratio))) * 100))
        label.setStyleSheet(f"color: {ACCENT};")
        text = str(stage)
        if ratio is not None and text:
            pct = max(0.0, min(1.0, float(ratio))) * 100
            text = f"{text} · {('<1' if 0 < pct < 1 else int(pct))}%"
        label.setText(text)

    def goto(index: int) -> None:
        stepbar.set_current(index)
        stack.setCurrentIndex(index)
        start_footer.setVisible(index == 2)

    # ---------- 第 1 步：运行环境 ----------
    rt_page = QWidget()
    rl = QVBoxLayout(rt_page)
    rl.setContentsMargins(0, 4, 0, 0)
    rl.setSpacing(10)

    rt_title = QLabel("第 1 步 · 准备运行环境")
    rt_title.setObjectName("h2")
    rl.addWidget(rt_title)
    rt_desc = QLabel("转谱引擎运行在独立的 Python 环境中（含 PyTorch）。"
                     "只需安装一次，之后可离线使用。")
    rt_desc.setObjectName("sub")
    rt_desc.setWordWrap(True)
    rl.addWidget(rt_desc)

    rt_card = QFrame()
    rt_card.setObjectName("card")
    rt_cl = QVBoxLayout(rt_card)
    rt_cl.setContentsMargins(18, 16, 18, 16)
    rt_cl.setSpacing(7)
    rt_size = QLabel("下载体积 · 正在读取…")
    rt_size.setStyleSheet("font-weight: bold;")
    rt_cl.addWidget(rt_size)
    rt_loc = QLabel(f"安装位置 · {user_data_root() / 'runtime'}")
    rt_loc.setObjectName("sub")
    rt_loc.setWordWrap(True)
    rt_cl.addWidget(rt_loc)
    rt_cl.addWidget(QLabel("安装后约占用 1.0 GB 磁盘空间。"))
    rl.addWidget(rt_card)

    rt_bar = QProgressBar()
    rt_bar.setTextVisible(False)
    rt_bar.setRange(0, 100)
    rt_bar.setValue(0)
    rl.addWidget(rt_bar)
    rt_state = QLabel("检查中…")
    rt_state.setObjectName("status")
    rl.addWidget(rt_state)

    rt_row = QHBoxLayout()
    btn_rt = QPushButton("下载并安装运行环境")
    btn_rt.setObjectName("primary")
    btn_rt_next = QPushButton("已完成，下一步")
    btn_rt_next.setEnabled(False)
    rt_row.addWidget(btn_rt)
    rt_row.addWidget(btn_rt_next)
    rt_row.addStretch(1)
    rl.addLayout(rt_row)
    rl.addStretch(1)

    # ---------- 第 2 步：模型 ----------
    md_page = QWidget()
    mdl = QVBoxLayout(md_page)
    mdl.setContentsMargins(0, 4, 0, 0)
    mdl.setSpacing(10)

    md_title = QLabel("第 2 步 · 下载转谱模型")
    md_title.setObjectName("h2")
    mdl.addWidget(md_title)
    md_desc = QLabel("谱面与节拍两个模型必须就绪；人声分离模型是可选的，"
                     "只有开启「分离人声后再转谱」时才需要。")
    md_desc.setObjectName("sub")
    md_desc.setWordWrap(True)
    mdl.addWidget(md_desc)

    md_card = QFrame()
    md_card.setObjectName("card")
    md_cl = QVBoxLayout(md_card)
    md_cl.setContentsMargins(18, 16, 18, 16)
    md_cl.setSpacing(10)
    model_marks = {}
    model_btns = {}
    model_ready = {key: False for key in MODEL_KEYS}
    online_state = {"ready": False, "checked": False, "mode": "fetch"}
    for key in MODEL_KEYS:
        row = QHBoxLayout()
        row.setSpacing(10)
        name = QLabel(MODEL_LABELS[key])
        name.setStyleSheet("font-weight: bold;")
        name.setMinimumWidth(88)
        row.addWidget(name)
        hint = QLabel(MODEL_HINTS[key])
        hint.setObjectName("sub")
        row.addWidget(hint)
        row.addStretch(1)
        mark = QLabel("待下载")
        mark.setStyleSheet(f"color: {MUTED};")
        mark.setMinimumWidth(66)
        mark.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        model_marks[key] = mark
        row.addWidget(mark)
        btn = QPushButton("下载")
        btn.setObjectName("small")
        btn.setMinimumWidth(84)
        model_btns[key] = btn
        row.addWidget(btn)
        md_cl.addLayout(row)

    online_divider = QFrame()
    online_divider.setFrameShape(QFrame.HLine)
    online_divider.setFixedHeight(1)
    online_divider.setStyleSheet(f"background: {LINE}; border: none;")
    md_cl.addWidget(online_divider)

    online_row = QHBoxLayout()
    online_row.setSpacing(10)
    online_name = QLabel(ONLINE_LABEL)
    online_name.setStyleSheet("font-weight: bold;")
    online_name.setMinimumWidth(88)
    online_row.addWidget(online_name)
    online_hint = QLabel(ONLINE_HINT)
    online_hint.setObjectName("sub")
    online_row.addWidget(online_hint)
    online_row.addStretch(1)
    online_toggle = QPushButton("一并安装")
    online_toggle.setObjectName("toggle")
    online_toggle.setCheckable(True)
    online_toggle.setChecked(True)
    online_toggle.setCursor(Qt.PointingHandCursor)
    online_toggle.setMinimumWidth(104)
    online_toggle.setToolTip(
        "勾上之后，「下载全部模型」会在模型下完后顺带装好 Playwright 与 Chromium 内核。\n"
        "这只是模型安装这一步的选项；第 3 步的「获取音频」不会自己去装组件。"
    )
    online_row.addWidget(online_toggle)
    online_mark = QLabel("未安装")
    online_mark.setStyleSheet(f"color: {MUTED};")
    online_mark.setMinimumWidth(66)
    online_mark.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    online_row.addWidget(online_mark)
    btn_online = QPushButton("安装")
    btn_online.setObjectName("small")
    btn_online.setMinimumWidth(84)
    btn_online.setToolTip("只安装 Playwright 组件，不下载模型")
    online_row.addWidget(btn_online)
    md_cl.addLayout(online_row)
    mdl.addWidget(md_card)

    md_bar = QProgressBar()
    md_bar.setTextVisible(False)
    md_bar.setRange(0, 100)
    md_bar.setValue(0)
    mdl.addWidget(md_bar)
    md_state = QLabel("检查中…")
    md_state.setObjectName("status")
    mdl.addWidget(md_state)

    md_row = QHBoxLayout()
    btn_md = QPushButton("下载全部模型")
    btn_md.setObjectName("primary")
    btn_md_cancel = QPushButton("取消下载")
    btn_md_cancel.setEnabled(False)
    btn_md_next = QPushButton("已就绪，下一步")
    btn_md_next.setEnabled(False)
    md_row.addWidget(btn_md)
    md_row.addWidget(btn_md_cancel)
    md_row.addWidget(btn_md_next)
    md_row.addStretch(1)
    mdl.addLayout(md_row)
    mdl.addStretch(1)

    # ---------- 第 3 步：选择音频 ----------
    au_page = QWidget()
    al = QVBoxLayout(au_page)
    al.setContentsMargins(0, 4, 0, 0)
    al.setSpacing(6)

    au_title = QLabel("第 3 步 · 选择音频")
    au_title.setObjectName("h2")
    al.addWidget(au_title)
    au_desc = QLabel("建议使用旋律清晰的单声部或多声部混音，时长 30 秒以上效果更稳定。")
    au_desc.setObjectName("sub")
    au_desc.setWordWrap(True)
    al.addWidget(au_desc)

    drop = DropArea(compact=compact)
    al.addWidget(drop)

    audio_edit = QLineEdit()
    audio_edit.setPlaceholderText("尚未选择文件")
    al.addWidget(audio_edit)

    url_row = QHBoxLayout()
    url_row.setSpacing(8)
    url_edit = QLineEdit()
    url_edit.setPlaceholderText("或粘贴抖音 / 快手 / 小红书链接，直接从视频里取音频")
    url_edit.setClearButtonEnabled(True)
    url_row.addWidget(url_edit, 1)
    btn_url = QPushButton("获取音频")
    btn_url.setObjectName("small")
    btn_url.setMinimumWidth(96)
    btn_url.setToolTip("用无 Cookie 的方式打开作品页，取背景音乐（需先在第 2 步安装 Playwright 组件）")
    url_row.addWidget(btn_url)
    al.addLayout(url_row)

    url_state = QLabel("")
    url_state.setObjectName("sub")
    url_state.setWordWrap(True)
    url_state.hide()
    al.addWidget(url_state)

    meta_card = QFrame()
    meta_card.setObjectName("card")
    mc = QHBoxLayout(meta_card)
    mc.setContentsMargins(18, 14, 18, 14)
    mc.setSpacing(10)
    mc.addWidget(QLabel("BPM"))
    bpm_edit = QLineEdit()
    bpm_edit.setPlaceholderText("自动")
    bpm_edit.setToolTip("留空表示沿用模型估计的速度。只有模型估错时才需要手动填。")
    bpm_edit.setMaximumWidth(72)
    mc.addWidget(bpm_edit)
    mc.addSpacing(14)
    mc.addWidget(QLabel("拍号"))
    meter_combo = QComboBox()
    meter_combo.addItems(["自动", "2/4", "3/4", "4/4", "6/8"])
    meter_combo.setToolTip(
        "默认沿用谱面自带拍号。手动指定只会改拍号标记、不重新切分音值，\n"
        "如果和实际音值不符，导出后每小节会显示超长。"
    )
    meter_combo.setMaximumWidth(90)
    mc.addWidget(meter_combo)
    mc.addSpacing(14)
    mc.addWidget(QLabel("输出目录"))
    out_edit = QLineEdit()
    out_edit.setPlaceholderText("默认与音频同目录")
    mc.addWidget(out_edit, 1)
    btn_out = QPushButton("…")
    btn_out.setMaximumWidth(40)
    mc.addWidget(btn_out)
    al.addWidget(meta_card)

    perf_card = QFrame()
    perf_card.setObjectName("card")
    pv = QVBoxLayout(perf_card)
    pv.setContentsMargins(18, 10, 18, 10)
    pv.setSpacing(9)

    sep_row = QHBoxLayout()
    sep_row.setSpacing(10)
    sep_check = QPushButton("分离人声后再转谱")
    sep_check.setObjectName("toggle")
    sep_check.setCheckable(True)
    sep_check.setCursor(Qt.PointingHandCursor)
    sep_check.setToolTip(
        "先用人声分离模型把歌声从伴奏里抽出来，再分别对人声轨和原始混音各转一次谱，\n"
        "最后合并：人声被伴奏盖住时旋律更完整（间奏的乐器旋律仍从混音里补）。\n"
        "代价是多一次分离、多一遍谱面分析，整体耗时大约翻一倍。"
    )
    sep_row.addWidget(sep_check)
    sep_hint = QLabel("旋律更干净，耗时约翻一倍")
    sep_hint.setObjectName("sub")
    sep_row.addWidget(sep_hint)
    sep_row.addStretch(1)
    sep_state = QLabel("")
    sep_state.setObjectName("sub")
    sep_row.addWidget(sep_state)
    btn_sep_get = QPushButton("去下载")
    btn_sep_get.setObjectName("small")
    btn_sep_get.setToolTip("到第 2 步下载人声分离模型（约 334 MB）")
    btn_sep_get.hide()
    sep_row.addWidget(btn_sep_get)
    pv.addLayout(sep_row)

    sep_divider = QFrame()
    sep_divider.setFrameShape(QFrame.HLine)
    sep_divider.setFixedHeight(1)
    sep_divider.setStyleSheet(f"background: {LINE}; border: none;")
    pv.addWidget(sep_divider)

    merge_row = QHBoxLayout()
    merge_row.setSpacing(10)
    merge_check = QPushButton("同音合并成长音")
    merge_check.setObjectName("toggle")
    merge_check.setCheckable(True)
    merge_check.setCursor(Qt.PointingHandCursor)
    merge_check.setToolTip(
        "把首尾相接、音高相同的连续音符并成一个长音。\n"
        "念唱、快速同音重复的段落会从一串十六分音符变成少数长音，谱面更好读；\n"
        "代价是丢掉「一字一音」的颗粒感。只影响导出，不用重新分析音频。"
    )
    merge_row.addWidget(merge_check)
    merge_hint = QLabel("念唱段更简洁，节奏细节会变少")
    merge_hint.setObjectName("sub")
    merge_row.addWidget(merge_hint)
    merge_row.addStretch(1)
    pv.addLayout(merge_row)

    merge_divider = QFrame()
    merge_divider.setFrameShape(QFrame.HLine)
    merge_divider.setFixedHeight(1)
    merge_divider.setStyleSheet(f"background: {LINE}; border: none;")
    pv.addWidget(merge_divider)

    pc = QHBoxLayout()
    pc.setSpacing(10)
    pc.addWidget(QLabel("解析线程"))
    thread_combo = QComboBox()
    for label, value in (("自动（推荐）", 0), ("1 线程", 1), ("2 线程", 2),
                         ("4 线程", 4), ("6 线程", 6), ("8 线程", 8)):
        thread_combo.addItem(label, value)
    thread_combo.setMaximumWidth(140)
    pc.addWidget(thread_combo)
    thread_hint = QLabel("自动＝按物理核数；线程超过物理核反而更慢，下次转谱生效")
    thread_hint.setObjectName("sub")
    pc.addWidget(thread_hint, 1)
    pv.addLayout(pc)

    divider = QFrame()
    divider.setFrameShape(QFrame.HLine)
    divider.setFixedHeight(1)
    divider.setStyleSheet(f"background: {LINE}; border: none;")
    pv.addWidget(divider)

    _idx = thread_combo.findData(int(load_settings().get("threads") or 0))
    if _idx >= 0:
        thread_combo.setCurrentIndex(_idx)

    def on_threads_changed() -> None:
        value = int(thread_combo.currentData() or 0)
        data = load_settings()
        data["threads"] = value
        save_settings(data)
        if value > 0:
            env["JIANPU_THREADS"] = str(value)
        else:
            env.pop("JIANPU_THREADS", None)
        log_line(f"解析线程已设为：{thread_combo.currentText()}")

    thread_combo.currentIndexChanged.connect(on_threads_changed)

    sep_check.setChecked(bool(load_settings().get("separate")))

    def refresh_separate_state(*_args) -> None:
        """勾了分离但没下模型时，提示并挡住「开始转谱」。"""
        want = sep_check.isChecked()
        ready = bool(model_ready.get("separate"))
        sep_check.setText("✓ 分离人声后再转谱" if want else "分离人声后再转谱")
        if want and not ready:
            sep_state.setText("未下载人声分离模型")
            sep_state.setStyleSheet("color: #B4453B;")
            btn_sep_get.show()
        elif want:
            sep_state.setText("模型已就绪")
            sep_state.setStyleSheet(f"color: {ACCENT};")
            btn_sep_get.hide()
        else:
            sep_state.setText("" if ready else "模型未下载（可选）")
            sep_state.setStyleSheet(f"color: {MUTED};")
            btn_sep_get.hide()
        btn_start.setEnabled(not (want and not ready) and not busy["tx"])
        refresh_cache_state()

    def on_separate_toggled(checked: bool) -> None:
        data = load_settings()
        data["separate"] = bool(checked)
        save_settings(data)
        log_line("已开启人声分离：先分离人声，再用人声轨与混音各转一次谱"
                      if checked else "已关闭人声分离：直接对原始混音转谱")
        refresh_separate_state()

    sep_check.toggled.connect(on_separate_toggled)

    merge_check.setChecked(bool(load_settings().get("merge_repeats")))

    def refresh_merge_state(*_args) -> None:
        on = merge_check.isChecked()
        merge_check.setText("✓ 同音合并成长音" if on else "同音合并成长音")
        merge_hint.setText("已开启：连续同音会并成长音" if on
                           else "念唱段更简洁，节奏细节会变少")

    def on_merge_toggled(checked: bool) -> None:
        data = load_settings()
        data["merge_repeats"] = bool(checked)
        save_settings(data)
        log_line("已开启同音合并：首尾相接的同音会并成一个长音"
                      if checked else "已关闭同音合并：保留每个音的原始时值")
        refresh_merge_state()

    merge_check.toggled.connect(on_merge_toggled)
    refresh_merge_state()

    cache_row = QHBoxLayout()
    cache_row.setSpacing(10)
    cache_row.addWidget(QLabel("分析缓存"))
    cache_state = QLabel("选择音频后可查看该曲的分析缓存")
    cache_state.setObjectName("sub")
    cache_state.setWordWrap(True)
    cache_row.addWidget(cache_state, 1)
    btn_cache_cur = QPushButton("清除本曲")
    btn_cache_cur.setObjectName("small")
    btn_cache_cur.setEnabled(False)
    btn_cache_cur.setToolTip("删除这首曲子的谱面与拍点分析结果，下次转谱会重新分析")
    cache_row.addWidget(btn_cache_cur)
    btn_cache_all = QPushButton("清除本目录")
    btn_cache_all.setObjectName("small")
    btn_cache_all.setEnabled(False)
    btn_cache_all.setToolTip("删除该音频所在目录下所有曲子的分析缓存")
    cache_row.addWidget(btn_cache_all)
    pv.addLayout(cache_row)
    al.addWidget(perf_card)

    btn_start = QPushButton("开始转谱")
    btn_start.setObjectName("primary")
    start_row.addWidget(btn_start)
    start_row.addStretch(1)
    al.addStretch(1)

    # ---------- 第 4 步：导出 ----------
    ex_page = QWidget()
    el = QVBoxLayout(ex_page)
    el.setContentsMargins(0, 4, 0, 0)
    el.setSpacing(10)

    ex_title = QLabel("第 4 步 · 导出 MusicXML")
    ex_title.setObjectName("h2")
    el.addWidget(ex_title)
    ex_phase = QLabel("准备中")
    ex_phase.setStyleSheet(f"color: {MUTED};")
    el.addWidget(ex_phase)
    ex_status = QLabel("正在准备…")
    ex_status.setObjectName("status")
    ex_status.setWordWrap(True)
    el.addWidget(ex_status)
    ex_bar = QProgressBar()
    ex_bar.setTextVisible(False)
    ex_bar.setRange(0, 100)
    ex_bar.setValue(0)
    ex_bar.hide()
    ex_pct = QLabel("")
    ex_pct.setObjectName("sub")
    ex_pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    ex_pct.setMinimumWidth(168)
    ex_pct.hide()
    bar_row = QHBoxLayout()
    bar_row.setSpacing(10)
    bar_row.addWidget(ex_bar, 1)
    bar_row.addWidget(ex_pct, 0)
    el.addLayout(bar_row)

    ex_card = QFrame()
    ex_card.setObjectName("card")
    ex_cl = QVBoxLayout(ex_card)
    ex_cl.setContentsMargins(18, 16, 18, 16)
    ex_cl.setSpacing(8)
    ex_hint = QLabel("生成的曲谱可以直接导入 MuseScore、Sibelius、Finale 等软件继续编辑。")
    ex_hint.setObjectName("sub")
    ex_hint.setWordWrap(True)
    ex_cl.addWidget(ex_hint)
    ex_path = QLabel("—")
    ex_path.setObjectName("path")
    ex_path.setWordWrap(True)
    ex_path.hide()
    ex_cl.addWidget(ex_path)
    el.addWidget(ex_card)

    ex_row = QHBoxLayout()
    btn_cancel = QPushButton("取消")
    btn_cancel.setEnabled(False)
    btn_open = QPushButton("打开所在文件夹")
    btn_open.setEnabled(False)
    btn_again = QPushButton("再转一首")
    btn_again.setEnabled(False)
    ex_row.addWidget(btn_cancel)
    ex_row.addWidget(btn_open)
    ex_row.addWidget(btn_again)
    ex_row.addStretch(1)
    el.addLayout(ex_row)
    el.addStretch(1)

    def wrap_scroll(page: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setWidget(page)
        return area

    for page in (rt_page, md_page, au_page, ex_page):
        stack.addWidget(wrap_scroll(page))

    # 运行日志默认折叠：只留一条细标题，把垂直空间让给页面和主按钮。
    # 小屏（窗口被压到 850 以下）时展开才需要，平时不占地方。
    log_head = QPushButton("▸ 运行日志")
    log_head.setObjectName("loghead")
    log_head.setCheckable(True)
    log_head.setChecked(False)
    log_head.setFixedHeight(20)
    log_head.setCursor(Qt.PointingHandCursor)
    log_head.setToolTip("展开/收起运行日志")
    outer.addWidget(log_head, 0)

    logbox = QTextEdit()
    logbox.setReadOnly(True)
    # 固定高度，避免小窗口时日志框抢走内容区的垂直空间
    logbox.setFixedHeight(84)
    logbox.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
    logbox.setPlaceholderText("运行日志")
    logbox.hide()
    outer.addWidget(logbox, 0)

    def log_line(text: str) -> None:
        logbox.append(text)
        if not log_head.isChecked():
            # 折叠时用标题提示有新日志，免得用户以为没输出
            count = logbox.document().blockCount()
            log_head.setText(f"▸ 运行日志 · {count} 条")

    def log_clear() -> None:
        logbox.clear()
        if not log_head.isChecked():
            log_head.setText("▸ 运行日志")

    def on_log_toggled(checked: bool) -> None:
        logbox.setVisible(checked)
        if checked:
            log_head.setText("▾ 运行日志")
            logbox.verticalScrollBar().setValue(logbox.verticalScrollBar().maximum())
        else:
            count = logbox.document().blockCount()
            log_head.setText(f"▸ 运行日志 · {count} 条" if count else "▸ 运行日志")

    log_head.toggled.connect(on_log_toggled)

    last_output: list[Path] = []
    busy = {"rt": False, "md": False, "tx": False, "ol": False}
    # 转谱计时：t0 用来算速度，eta 做平滑，避免数字来回跳
    clock: dict[str, float | None] = {"t0": None, "eta": None}

    def set_rt_busy(value: bool) -> None:
        busy["rt"] = value
        btn_rt.setEnabled(not value)
        btn_rt_next.setEnabled(not value)
        if value:
            rt_bar.setRange(0, 0)
        else:
            rt_bar.setRange(0, 100)

    def set_md_busy(value: bool) -> None:
        busy["md"] = value
        for btn in model_btns.values():
            btn.setEnabled(not value)
        btn_md_cancel.setEnabled(value)
        btn_md_next.setEnabled(not value and all(model_ready[key] for key in REQUIRED_MODELS))
        btn_online.setEnabled(not value and not busy["ol"])
        online_toggle.setEnabled(not value and not busy["ol"])
        if value:
            md_bar.setRange(0, 0)
            btn_md.setEnabled(False)
        else:
            md_bar.setRange(0, 100)
            refresh_md_action()

    def need_more_install() -> bool:
        """「下载全部模型」是否还有事可做：必需模型、可选模型、或勾了顺带装的组件。"""
        all_ready = all(model_ready[key] for key in REQUIRED_MODELS)
        optional_missing = not model_ready.get("separate")
        online_missing = online_toggle.isChecked() and not online_state["ready"]
        return (not all_ready) or optional_missing or online_missing

    def refresh_online_state() -> None:
        ready = online_state["ready"]
        if ready:
            online_mark.setText("✓ 已安装")
            online_mark.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
            btn_online.setText("重新下载")
            online_toggle.hide()
        else:
            online_mark.setText("未安装")
            online_mark.setStyleSheet(f"color: {MUTED};")
            btn_online.setText("安装")
            online_toggle.show()
            online_toggle.setText("✓ 一并安装" if online_toggle.isChecked() else "一并安装")
        btn_online.setEnabled(not busy["md"] and not busy["ol"])
        online_toggle.setEnabled(not busy["md"] and not busy["ol"])

    def refresh_md_action() -> None:
        """主按钮的文案与可用性随「还有没有要装的东西」变化。"""
        all_ready = all(model_ready[key] for key in REQUIRED_MODELS)
        btn_md.setText("下载全部模型" if not all_ready else "补齐可选项")
        btn_md.setEnabled(not busy["md"] and need_more_install())

    def apply_status(status: dict) -> None:
        """按真实检测结果更新每一行的状态、按钮与“下一步”可用性。"""
        for key in MODEL_KEYS:
            ready = bool(status.get(key))
            model_ready[key] = ready
            mark = model_marks[key]
            btn = model_btns[key]
            if ready:
                mark.setText("✓ 已就绪")
                mark.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
                btn.setText("重新下载")
            else:
                mark.setText("待下载")
                mark.setStyleSheet(f"color: {MUTED};")
                btn.setText("下载")
            btn.setEnabled(not busy["md"])

        all_ready = all(model_ready[key] for key in REQUIRED_MODELS)
        btn_md_next.setEnabled(all_ready and not busy["md"])
        if busy["md"]:
            return
        refresh_md_action()
        if all_ready:
            md_bar.setRange(0, 100)
            md_bar.setValue(100)
            md_state.setStyleSheet(f"color: {ACCENT};")
            parts = ["人声分离模型已就绪" if model_ready["separate"] else "人声分离模型未下载（可选）"]
            if online_state["checked"]:
                parts.append("Playwright 组件已就绪" if online_state["ready"]
                             else "Playwright 组件未安装（可选）")
            md_state.setText("转谱模型均已就绪，点击下一步继续 · " + "、".join(parts))
        else:
            done = sum(1 for k in REQUIRED_MODELS if model_ready[k])
            md_bar.setRange(0, 100)
            md_bar.setValue(int(100 * done / len(REQUIRED_MODELS)))
            md_state.setStyleSheet(f"color: {MUTED};")
            missing = [MODEL_LABELS[k] for k in REQUIRED_MODELS if not model_ready[k]]
            prefix = f"已完成 {done}/{len(REQUIRED_MODELS)} · " if done else ""
            md_state.setText(prefix + "尚未下载：" + "、".join(missing))
        refresh_separate_state()
        refresh_online_state()

    def set_tx_busy(value: bool) -> None:
        busy["tx"] = value
        btn_cancel.setEnabled(value)
        btn_url.setEnabled(not value and not busy["ol"])
        if value:
            ex_bar.setRange(0, 100)
            ex_bar.setValue(0)
            ex_bar.show()
            ex_pct.setText("估算剩余时间…")
            ex_pct.show()
            # 转谱过程中分析结果正在写入，禁止此时删缓存
            btn_cache_cur.setEnabled(False)
            btn_cache_all.setEnabled(False)
        else:
            ex_bar.hide()
            ex_pct.hide()
            refresh_cache_state()

    def set_ol_busy(value: bool) -> None:
        busy["ol"] = value
        btn_url.setEnabled(not value)
        url_edit.setEnabled(not value)
        btn_online.setEnabled(not value and not busy["md"])
        online_toggle.setEnabled(not value and not busy["md"])
        if value:
            # 装组件与下模型都是重活，别让两件事同时跑
            btn_start.setEnabled(False)
            btn_md.setEnabled(False)
            for btn in model_btns.values():
                btn.setEnabled(False)
        else:
            refresh_separate_state()
            for btn in model_btns.values():
                btn.setEnabled(not busy["md"])
            if not busy["md"]:
                refresh_md_action()

    # ---------- 队列消息 ----------
    def ui_message(kind: str, a, b) -> None:
        if kind == "log":
            log_line(str(a))
        elif kind == "nav":
            goto(int(a))
        elif kind == "rt_size_text":
            rt_size.setText(str(a))
        elif kind == "rt_ready":
            rt_bar.setRange(0, 100)
            rt_bar.setValue(100)
            rt_state.setStyleSheet(f"color: {ACCENT};")
            rt_state.setText("运行环境已就绪")
            btn_rt.setText("重新安装运行环境")
            btn_rt_next.setEnabled(True)
        elif kind == "md_init":
            # 启动时的状态探测：只刷新「已就绪/待下载」标记，
            # 不动 busy，否则会把正在下载的按钮重新点亮
            if isinstance(b, dict):
                apply_status(b)
        elif kind == "md_status":
            # 下载结束（成功）也要解除忙碌，否则按钮会一直停在禁用态
            set_md_busy(False)
            apply_status(b or {})
        elif kind == "rt_progress":
            show_progress(rt_bar, rt_state, a, b)
        elif kind == "rt_error":
            set_rt_busy(False)
            rt_state.setStyleSheet("color: #B4453B;")
            rt_state.setText("安装失败：" + str(a))
        elif kind == "rt_done":
            set_rt_busy(False)
            rt_bar.setRange(0, 100)
            rt_bar.setValue(100)
            rt_state.setText("运行环境已就绪")
            btn_rt.setText("重新安装运行环境")
            btn_rt_next.setEnabled(True)
            goto(1)
            md_state.setStyleSheet(f"color: {MUTED};")
            md_state.setText("请选择要下载的模型")
        elif kind == "dl_progress":
            show_progress(md_bar, md_state, a, b)
        elif kind == "dl_done":
            set_md_busy(False)
            md_bar.setRange(0, 100)
            md_bar.setValue(100)
        elif kind == "dl_error":
            set_md_busy(False)
            apply_status(dict(model_ready))
            md_state.setStyleSheet("color: #B4453B;")
            md_state.setText("下载失败：" + str(a))
        elif kind == "dl_stop":
            set_md_busy(False)
            apply_status(dict(model_ready))
            md_state.setStyleSheet(f"color: {MUTED};")
            md_state.setText("已取消，可重新下载（支持断点续传）")
        elif kind == "ol_init":
            if isinstance(b, dict):
                online_state["ready"] = bool(b.get("ready"))
                online_state["checked"] = True
                refresh_online_state()
        elif kind == "ol_stage":
            ratio = None
            if b is not None:
                try:
                    ratio = max(0.0, min(1.0, float(b)))
                except (TypeError, ValueError):
                    ratio = None
            # 装组件在第 2 步，抓音频在第 3 步：只往当前那一步写提示，别串到另一页
            if online_state["mode"] == "fetch":
                url_state.setStyleSheet(f"color: {ACCENT};")
                url_state.setText(str(a))
                url_state.show()
            md_state.setStyleSheet(f"color: {ACCENT};")
            md_state.setText(str(a))
            if ratio is None:
                md_bar.setRange(0, 0)
            else:
                md_bar.setRange(0, 100)
                md_bar.setValue(int(ratio * 100))
        elif kind == "ol_ready":
            online_state["ready"] = True
            online_state["checked"] = True
            refresh_online_state()
            md_bar.setRange(0, 100)
            md_bar.setValue(100)
        elif kind == "ol_finished":
            set_ol_busy(False)
            md_state.setStyleSheet(f"color: {ACCENT};")
            md_state.setText("Playwright 组件已就绪，可在第 3 步粘贴抖音 / 快手 / 小红书链接取音频")
            refresh_md_action()
        elif kind == "ol_note":
            # 顺带装组件失败时只提示，不影响已经下好的模型
            md_state.setStyleSheet("color: #B4453B;")
            md_state.setText(str(a))
        elif kind == "ol_audio":
            set_ol_busy(False)
            if a and Path(str(a)).is_file():
                use_audio(str(a))
            url_state.setStyleSheet(f"color: {ACCENT};")
            url_state.setText(f"已获取音频：{Path(str(a)).name}" if a else "已获取音频")
            url_state.show()
        elif kind == "ol_error":
            set_ol_busy(False)
            refresh_online_state()
            if online_state["mode"] == "fetch":
                url_state.setStyleSheet("color: #B4453B;")
                url_state.setText(str(a))
                url_state.show()
            md_state.setStyleSheet("color: #B4453B;")
            md_state.setText(("在线获取失败：" if online_state["mode"] == "fetch"
                              else "组件安装失败：") + str(a))
            if not log_head.isChecked():
                log_head.setChecked(True)
            QMessageBox.critical(window, "出错了", str(a))
        elif kind == "ol_stop":
            set_ol_busy(False)
            if online_state["mode"] == "fetch":
                url_state.setStyleSheet(f"color: {MUTED};")
                url_state.setText("已取消在线获取")
                url_state.show()
            else:
                md_state.setStyleSheet(f"color: {MUTED};")
                md_state.setText("已取消安装 Playwright 组件")
            refresh_md_action()
        elif kind == "phase":
            ex_phase.setText(str(a))
            if str(a).startswith("阶段 2"):
                ex_bar.setValue(max(ex_bar.value(), 97))
                ex_pct.setText("收尾中…")
        elif kind == "tx_progress":
            ratio = max(0.0, min(1.0, float(b or 0.0)))
            ex_status.setStyleSheet(f"color: {ACCENT};")
            ex_status.setText(str(a))
            ex_bar.setRange(0, 100)
            ex_bar.setValue(int(round(ratio * 100)))
            start = clock.get("t0")
            if not start:
                ex_pct.setText(f"{int(round(ratio * 100))}% · 估算剩余时间…")
                return
            elapsed = time.monotonic() - float(start)
            if ratio >= 0.02:
                eta = elapsed * (1.0 - ratio) / ratio
                previous = clock.get("eta")
                if previous:
                    eta = float(previous) * 0.6 + eta * 0.4
                clock["eta"] = eta
                ex_pct.setText(f"{int(round(ratio * 100))}% · 还需约 {_fmt_eta(eta)}")
            else:
                ex_pct.setText(f"{int(round(ratio * 100))}% · 估算剩余时间…")
        elif kind == "status":
            ex_status.setStyleSheet(f"color: {ACCENT};")
            ex_status.setText(str(a))
        elif kind == "error":
            set_tx_busy(False)
            ex_bar.hide()
            ex_status.setStyleSheet("color: #B4453B;")
            ex_status.setText(str(a))
            btn_again.setEnabled(True)
            # 出错时把折叠的日志展开，省得用户还要自己点
            if not log_head.isChecked():
                log_head.setChecked(True)
            QMessageBox.critical(window, "出错了", str(a))
        elif kind == "done":
            set_tx_busy(False)
            ex_bar.setRange(0, 100)
            ex_bar.setValue(100)
            ex_phase.setText("完成")
            ex_status.setText("曲谱已生成，可以导入制谱软件继续编辑。")
            ex_path.setText(str(a))
            ex_path.show()
            btn_open.setEnabled(True)
            btn_again.setEnabled(True)

    sig.message.connect(ui_message)

    def poll() -> None:
        while True:
            try:
                item = q.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            args = item[1:] + (None, None)
            sig.message.emit(kind, str(args[0]) if args[0] is not None else "", args[1])

    timer = QTimer(window)
    timer.timeout.connect(poll)
    timer.start(100)

    # ---------- 动作 ----------
    def on_download_runtime() -> None:
        cancel.clear()
        log_clear()
        set_rt_busy(True)
        rt_state.setStyleSheet(f"color: {ACCENT};")
        rt_state.setText("准备下载…")

        def target() -> None:
            try:
                ok = ensure_runtime(emit, cancel)
            except Exception as exc:  # 兜底，避免线程静默失败
                emit("rt_error", str(exc), None)
                return
            if ok and runtime_python().is_file():
                emit("rt_done", "", None)
            elif cancel.is_set():
                emit("rt_error", "已取消", None)
            else:
                emit("rt_error", "运行环境安装未完成，请重试", None)

        threading.Thread(target=target, daemon=True).start()

    def start_download(keys: list[str], with_online: bool = False) -> None:
        """下载指定模型；结束后按真实文件状态复核，而不是只信退出码。

        with_online=True 时，模型下完后顺带装 Playwright 组件（失败只提示，不影响模型）。
        """
        if busy["md"] or (not keys and not with_online):
            return
        cancel.clear()
        log_clear()
        md_bar.setRange(0, 0)
        md_state.setStyleSheet(f"color: {ACCENT};")
        md_state.setText("正在连接下载服务器…")
        set_md_busy(True)

        def target() -> None:
            if not runtime_python().is_file():
                emit("dl_error", "运行环境还没装好，请先完成第 1 步", None)
                return
            if keys:
                try:
                    ok = download_models(list(keys), env, emit, cancel)
                except Exception as exc:
                    emit("dl_error", str(exc), None)
                    return
                if not ok:
                    if cancel.is_set():
                        emit("dl_stop", "", None)
                    else:
                        emit("dl_error", "下载未完成，请重试", None)
                    return
            online_note = ""
            if with_online:
                if cancel.is_set():
                    emit("dl_stop", "", None)
                    return
                online_state["mode"] = "install"
                emit("ol_stage", "模型已就绪，正在安装 Playwright 组件…", None)
                try:
                    result = run_online(["install"], env, emit, cancel)
                except Exception as exc:  # 兜底，别让组件安装拖垮整批下载
                    result = {"error": str(exc)}
                if cancel.is_set():
                    emit("dl_stop", "", None)
                    return
                if result.get("error"):
                    online_note = "Playwright 组件安装失败：" + str(result["error"])
                else:
                    emit("ol_ready", "", None)
            try:
                status = model_status(env)
            except Exception as exc:
                emit("dl_error", f"下载完成但状态检测失败：{exc}", None)
                return
            emit("md_status", "", status)
            if online_note:
                emit("ol_note", online_note, None)

        threading.Thread(target=target, daemon=True).start()

    def on_download_models() -> None:
        with_online = online_toggle.isChecked() and not online_state["ready"]
        missing = [key for key in REQUIRED_MODELS if not model_ready[key]]
        keys = missing or [key for key in MODEL_KEYS if not model_ready[key]]
        if not keys and not with_online:
            return
        start_download(keys, with_online)

    def on_download_one(key: str) -> None:
        start_download([key])

    def on_cancel_download() -> None:
        cancel.set()
        btn_md_cancel.setEnabled(False)
        md_state.setText("正在取消…")

    def start_online_install() -> None:
        """只装 Playwright 组件，不抓音频。"""
        if busy["ol"] or busy["md"]:
            return
        if busy["tx"]:
            QMessageBox.information(window, BRAND, "正在转谱，等这次结束再安装")
            return
        cancel.clear()
        log_clear()
        online_state["mode"] = "install"
        md_state.setStyleSheet(f"color: {ACCENT};")
        md_state.setText("准备安装 Playwright 组件…")
        set_ol_busy(True)

        def target() -> None:
            if not runtime_python().is_file():
                emit("ol_error", "运行环境还没装好，请先完成第 1 步", None)
                return
            try:
                result = run_online(["install"], env, emit, cancel)
            except Exception as exc:  # 兜底，避免线程静默失败
                emit("ol_error", str(exc), None)
                return
            if cancel.is_set():
                return
            if result.get("error"):
                emit("ol_error", result["error"], None)
                return
            if result.get("ready"):
                emit("ol_ready", "", None)
            emit("ol_finished", "", None)

        threading.Thread(target=target, daemon=True).start()

    def start_fetch(text: str) -> None:
        """抓一次音频。组件必须已经装好——安装只在第 2 步做，这里不代劳。"""
        if busy["ol"] or busy["md"] or busy["tx"]:
            return
        if not online_state["ready"]:
            emit("ol_error", "还没有安装 Playwright 组件，请先到第 2 步安装", None)
            return
        cancel.clear()
        log_clear()
        online_state["mode"] = "fetch"
        url_state.setStyleSheet(f"color: {ACCENT};")
        url_state.setText("准备中…")
        url_state.show()
        set_ol_busy(True)

        def target() -> None:
            if not runtime_python().is_file():
                emit("ol_error", "运行环境还没装好，请先完成第 1 步", None)
                return
            try:
                result = run_online(["fetch", text, "--out", str(user_data_root() / "online")],
                                    env, emit, cancel)
            except Exception as exc:  # 兜底，避免线程静默失败
                emit("ol_error", str(exc), None)
                return
            if cancel.is_set():
                return
            if result.get("error"):
                emit("ol_error", result["error"], None)
                return
            audio = result.get("audio")
            if not audio or not Path(audio).is_file():
                emit("ol_error", "没有拿到音频文件，请重试", None)
                return
            emit("ol_audio", str(audio), result.get("title") or "")

        threading.Thread(target=target, daemon=True).start()

    def on_install_online() -> None:
        start_online_install()

    def on_fetch_url() -> None:
        text = url_edit.text().strip()
        if not text:
            QMessageBox.information(window, BRAND, "先粘贴抖音 / 快手 / 小红书链接")
            return
        if busy["ol"]:
            return
        if busy["tx"]:
            QMessageBox.information(window, BRAND, "正在转谱，等这次结束再获取音频")
            return
        if not online_state["ready"]:
            # 获取音频只管取，不替用户装组件——安装在第 2 步
            box = QMessageBox(window)
            box.setIcon(QMessageBox.Information)
            box.setWindowTitle(BRAND)
            box.setText("还没有安装 Playwright 组件")
            box.setInformativeText(
                "在线获取音频需要第 2 步的「Playwright 组件」（约 150 MB，只需装一次）。\n"
                "要现在去第 2 步安装吗？装好后再回来点「获取音频」。")
            go = box.addButton("去第 2 步安装", QMessageBox.AcceptRole)
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is go:
                goto(1)
            return
        start_fetch(text)

    def pick_audio() -> None:
        path, _ = QFileDialog.getOpenFileName(
            window, "选择音频", "", "音频文件 (*.mp3 *.wav *.m4a *.aac *.flac);;所有文件 (*.*)")
        if path:
            use_audio(path)

    def use_audio(path: str) -> None:
        url_state.hide()
        audio_edit.setText(path)
        drop.text.setText(Path(path).name)
        drop.hint.setText("已选择，可重新拖入替换")
        if not out_edit.text():
            out_edit.setText(str(Path(path).parent))
        refresh_cache_state()

    def pick_out() -> None:
        path = QFileDialog.getExistingDirectory(window, "输出目录")
        if path:
            out_edit.setText(path)

    # ---------- 分析缓存 ----------
    def cache_target() -> tuple[Path, Path] | None:
        raw = audio_edit.text().strip().strip('"')
        if not raw:
            return None
        audio = Path(raw).expanduser()
        if not audio.is_file():
            return None
        return audio, _analysis_cache_dir(audio)

    def refresh_cache_state(*_args) -> None:
        target = cache_target()
        if target is None:
            cache_state.setText("选择音频后可查看该曲的分析缓存")
            cache_state.setToolTip("")
            btn_cache_cur.setEnabled(False)
            btn_cache_all.setEnabled(False)
            return
        audio, folder = target
        caches = _analysis_caches(audio.parent)
        if folder.is_dir():
            mode = "人声分离" if _cache_separate(folder) else "直接转谱"
            text = f"已缓存 {_human_size(_dir_size(folder))} · {mode} · 再次转谱会跳过音频分析"
            if _cache_separate(folder) != sep_check.isChecked():
                text += "（与当前设置不一致，转谱会重新分析）"
            cache_state.setText(text)
            cache_state.setToolTip(str(folder))
        else:
            extra = len([item for item in caches if item.name != folder.name])
            suffix = f"（同目录另有 {extra} 首的缓存）" if extra else ""
            cache_state.setText(f"本曲暂无缓存{suffix}")
            cache_state.setToolTip("")
        btn_cache_cur.setEnabled(folder.is_dir())
        btn_cache_all.setEnabled(bool(caches))

    def confirm_delete(dirs: list[Path], label: str) -> bool:
        names = "\n".join(str(item) for item in dirs[:5])
        if len(dirs) > 5:
            names += f"\n… 共 {len(dirs)} 个目录"
        box = QMessageBox(window)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(BRAND)
        box.setText(f"将删除{label}（共 {_human_size(sum(_dir_size(item) for item in dirs))}）：\n{names}")
        box.setInformativeText("删除后再次转谱需要重新分析音频；已生成的 MusicXML 不受影响。")
        delete_btn = box.addButton("删除", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is delete_btn

    def remove_caches(dirs: list[Path]) -> None:
        failed: list[str] = []
        removed = 0
        for item in dirs:
            # 只删本工具生成的 .xxx-raw-analysis，避免误伤
            if not (item.name.startswith(".") and item.name.endswith("-raw-analysis")):
                continue
            try:
                shutil.rmtree(item)
                removed += 1
            except OSError as exc:
                failed.append(f"{item.name}：{exc}")
        if failed:
            log_line("部分缓存删除失败：\n" + "\n".join(failed))
            QMessageBox.warning(window, BRAND, "部分缓存删除失败，详见日志")
        else:
            log_line(f"已清除 {removed} 首曲子的分析缓存")
        refresh_cache_state()

    def on_clear_current() -> None:
        target = cache_target()
        if target is None or not target[1].is_dir():
            refresh_cache_state()
            return
        if confirm_delete([target[1]], "这首曲子的分析缓存"):
            remove_caches([target[1]])

    def on_clear_all() -> None:
        target = cache_target()
        if target is None:
            return
        caches = _analysis_caches(target[0].parent)
        if not caches:
            refresh_cache_state()
            return
        label = f"「{target[0].parent.name}」目录下 {len(caches)} 首曲子的分析缓存"
        if confirm_delete(caches, label):
            remove_caches(caches)

    def on_start() -> None:
        raw = audio_edit.text().strip().strip('"')
        audio = Path(raw).expanduser() if raw else None
        if audio is None or not audio.is_file():
            QMessageBox.warning(window, BRAND, "请先选择有效的音频文件")
            return
        try:
            bpm = float(bpm_edit.text().strip()) if bpm_edit.text().strip() else None
        except ValueError:
            QMessageBox.warning(window, BRAND, "BPM 需要是数字")
            return
        if bpm is not None and not (40 <= bpm <= 240):
            QMessageBox.warning(window, BRAND, "BPM 建议在 40–240 之间")
            return
        meter = meter_combo.currentText()
        outdir = Path(out_edit.text().strip().strip('"')).expanduser() if out_edit.text().strip() else audio.parent
        outdir.mkdir(parents=True, exist_ok=True)
        output = outdir / f"{audio.stem}.musicxml"
        analysis_dir = audio.parent / f".{audio.stem}-raw-analysis"

        cancel.clear()
        log_clear()
        last_output.clear()
        btn_open.setEnabled(False)
        btn_again.setEnabled(False)
        ex_path.hide()
        ex_phase.setText("阶段 1 / 2")
        ex_status.setStyleSheet(f"color: {ACCENT};")
        ex_status.setText("正在分析音频…")
        clock["t0"] = time.monotonic()
        clock["eta"] = None
        set_tx_busy(True)
        goto(3)

        separate = sep_check.isChecked()
        merge_repeats = merge_check.isChecked()

        def target() -> None:
            try:
                result = transcribe(audio, bpm, meter, output, analysis_dir, env, emit, cancel,
                                    separate=separate, merge_repeats=merge_repeats)
            except Exception as exc:  # 兜底，避免线程静默失败、界面一直转圈
                emit("error", f"转谱失败：{exc}", None)
                return
            if result is not None:
                last_output.append(result)
                emit("done", str(result), None)

        threading.Thread(target=target, daemon=True).start()

    def on_cancel() -> None:
        cancel.set()
        btn_cancel.setEnabled(False)
        ex_status.setText("正在取消…")

    def on_open() -> None:
        if not last_output:
            return
        path = str(last_output[0])
        if sys.platform == "darwin":
            subprocess.run(["open", "-R", path], check=False)
        elif sys.platform == "win32":
            subprocess.run(["explorer", "/select,", path], check=False)
        else:
            subprocess.run(["xdg-open", str(Path(path).parent)], check=False)

    btn_rt.clicked.connect(on_download_runtime)
    btn_rt_next.clicked.connect(lambda: goto(1))
    btn_md.clicked.connect(on_download_models)
    btn_md_cancel.clicked.connect(on_cancel_download)
    btn_md_next.clicked.connect(lambda: goto(2))
    btn_online.clicked.connect(on_install_online)

    def on_online_toggle(checked: bool) -> None:
        online_toggle.setText("✓ 一并安装" if checked else "一并安装")
        if not busy["md"]:
            refresh_md_action()

    online_toggle.toggled.connect(on_online_toggle)
    btn_url.clicked.connect(on_fetch_url)
    url_edit.returnPressed.connect(on_fetch_url)
    for _key, _btn in model_btns.items():
        _btn.clicked.connect(lambda _checked=False, k=_key: on_download_one(k))
    drop.clicked.connect(pick_audio)
    drop.dropped.connect(use_audio)
    audio_edit.editingFinished.connect(refresh_cache_state)
    btn_out.clicked.connect(pick_out)
    btn_sep_get.clicked.connect(lambda: goto(1))
    btn_cache_cur.clicked.connect(on_clear_current)
    btn_cache_all.clicked.connect(on_clear_all)
    btn_start.clicked.connect(on_start)
    btn_cancel.clicked.connect(on_cancel)
    btn_open.clicked.connect(on_open)

    def back_to_audio() -> None:
        refresh_cache_state()
        goto(2)

    btn_again.clicked.connect(back_to_audio)
    refresh_cache_state()
    refresh_separate_state()

    # ---------- 首次进入：自动定位到该做的那一步 ----------
    def initial_check() -> None:
        if os.environ.get("JIANPU_FORCE_STEP", "").isdigit():
            return
        # 第 1 步：体积与状态
        spec = runtime_spec()
        if spec and spec.get("size"):
            emit("rt_size_text", f"下载体积 · {_human_size(spec['size'])}", None)

        if not runtime_python().is_file():
            emit("nav", 0, None)
            emit("rt_progress", "尚未安装运行环境", 0.0)
            return

        emit("rt_progress", "运行环境已就绪", 1.0)
        emit("rt_ready", "", None)
        emit("nav", 1, None)

        # 组件状态先探：只查包和内核目录，几百毫秒就能回，别让模型探测把它拖住
        try:
            emit("ol_init", "", online_status(env))
        except Exception as exc:  # noqa: BLE001
            log_line(f"Playwright 组件状态检测失败：{exc}")
            emit("ol_init", "", {"ready": False})

        # 第 2 步：模型状态
        try:
            status = model_status(env)
        except Exception as exc:
            emit("md_init", "", None)
            log_line(f"模型状态检测失败：{exc}")
            return
        emit("md_init", "", status)
        if all(status.get(k, False) for k in REQUIRED_MODELS):
            emit("nav", 2, None)

    threading.Thread(target=initial_check, daemon=True).start()

    force = os.environ.get("JIANPU_FORCE_STEP", "")
    if force.isdigit():
        goto(int(force))

    shot = None
    if "--shot" in sys.argv:
        idx = sys.argv.index("--shot")
        if len(sys.argv) > idx + 1:
            shot = Path(sys.argv[idx + 1])
            if shot.is_file():
                shot.unlink()

    window.show()

    # 调试用：模拟转谱进度，便于截图检查进度条与剩余时间
    if os.environ.get("JIANPU_DEMO_PROGRESS") == "1":
        def _demo() -> None:
            emit("phase", "阶段 1 / 2", None)
            clock["t0"] = time.monotonic() - 210
            clock["eta"] = None
            set_tx_busy(True)
            emit("tx_progress", "正在转谱（人声轨）· 开始转谱", 0.38)

        QTimer.singleShot(500, _demo)

    # 调试用：自动开始下载，便于验证进度显示
    if os.environ.get("JIANPU_AUTOSTART") == "1":
        _one = os.environ.get("JIANPU_AUTOSTART_KEY")
        _fn = (lambda: on_download_one(_one)) if _one else on_download_models
        QTimer.singleShot(int(os.environ.get("JIANPU_AUTOSTART_DELAY", "5000")), _fn)

    # 调试用：只跑「模型下完顺带装组件」这一段，便于验证串联（不下模型）
    if os.environ.get("JIANPU_AUTOSTART") == "2":
        QTimer.singleShot(int(os.environ.get("JIANPU_AUTOSTART_DELAY", "3000")),
                          lambda: start_download([], with_online=True))

    # 调试用：自动填链接并抓一次音频，便于验证在线获取的进度与结果
    if os.environ.get("JIANPU_AUTOFETCH"):
        def _autofetch() -> None:
            url_edit.setText(os.environ["JIANPU_AUTOFETCH"])
            start_fetch(os.environ["JIANPU_AUTOFETCH"])

        QTimer.singleShot(int(os.environ.get("JIANPU_AUTOSTART_DELAY", "1500")), _autofetch)

    # 调试用：强制跳到某一步时也探一次在线组件状态，便于截图核对标记
    if os.environ.get("JIANPU_OL_PROBE") == "1":
        def _probe() -> None:
            def run() -> None:
                try:
                    emit("ol_init", "", online_status(env))
                except Exception as exc:  # noqa: BLE001
                    log_line(f"Playwright 组件状态检测失败：{exc}")

            threading.Thread(target=run, daemon=True).start()

        QTimer.singleShot(600, _probe)

    if shot is not None:
        def _grab() -> None:
            # 调试用：确认每页内容有没有超出可视高度（超了就会出现滚动条）
            if os.environ.get("JIANPU_DEBUG_SCROLL") == "1":
                for area in window.findChildren(QScrollArea):
                    if not area.isVisible():
                        continue
                    bar = area.verticalScrollBar()
                    print(f"visible page: scroll max={bar.maximum()}", flush=True)
            window.grab().save(str(shot))
            app.quit()

        QTimer.singleShot(int(os.environ.get("JIANPU_SHOT_DELAY", "1200")), _grab)

    app.exec()


if __name__ == "__main__":
    main()
