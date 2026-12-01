#!/usr/bin/env python3
"""漫漫弹 · 音频转谱工作台

向导式桌面工具：首次启动下载模型（带进度），模型就绪后选择音频转谱（带进度），
导出 MusicXML。界面基于 PySide6，转谱流程由项目自带的 manmantan 模块实现。
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

BRAND = "漫漫弹"
MODEL_KEYS = ("score_analysis", "beat")
MODEL_LABELS = {"score_analysis": "谱面分析模型", "beat": "节拍分析模型"}
MODEL_HINTS = {
    "score_analysis": "识别音符、和弦与调性（约 2.6 GB）",
    "beat": "识别拍点与小节线（约 77 MB）",
}

BG = "#F7F6F1"
CARD = "#FFFFFF"
ACCENT = "#3A6B5C"
ACCENT_DARK = "#2C5448"
TEXT = "#2C2C2A"
MUTED = "#75746E"
LINE = "#E5E3DA"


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


def ensure_runtime(emit, cancel: threading.Event) -> bool:
    """确保运行时 venv 存在且依赖齐全；回流安装进度。"""
    target = runtime_python()  # .../runtime/bin/python
    if target.is_file():
        emit("rt_progress", "运行环境已就绪", 1.0)
        return True

    # 打包版：从 app 内附带的运行时归档解包（无需 uv、无需联网）
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        archives = [
            base / "runtime_win.zip",
            base / "runtime_win.tar.gz",
            base / "runtime.tar.gz",
        ]
        for archive in archives:
            if not archive.is_file():
                continue
            emit("rt_progress", "正在安装运行环境（首次约需 1–2 分钟）…", None)
            if archive.name.startswith("runtime_win"):
                dest = user_data_root() / "runtime"
            else:
                dest = user_data_root()
            dest.mkdir(parents=True, exist_ok=True)
            try:
                if archive.suffix.lower() == ".zip":
                    import zipfile

                    with zipfile.ZipFile(archive) as bundle:
                        bundle.extractall(dest)
                else:
                    subprocess.run(["tar", "xzf", str(archive), "-C", str(dest)], check=True)
            except Exception as exc:
                emit("rt_error", f"解压运行环境失败：{exc}")
                return False
            if target.is_file():
                emit("rt_progress", "运行环境安装完成", 1.0)
                return True
        emit("rt_error", "安装包缺少运行环境组件")
        return False

    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    if shutil.which("uv") is None and not Path(uv).is_file():
        emit("rt_error", "未找到 uv 包管理器，请先安装 uv")
        return False
    runtime_dir = target.parent.parent
    runtime_dir.mkdir(parents=True, exist_ok=True)
    if not (runtime_dir / "pyvenv.cfg").is_file():
        emit("rt_progress", "正在创建运行环境…", None)
        result = subprocess.run([uv, "venv", str(runtime_dir)],
                                capture_output=True, text=True)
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
    emit("rt_progress", "运行环境安装完成", 1.0)
    return True


def base_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["MANMANTAN_DATA_DIR"] = str(user_data_root())
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if sys.platform == "win32":
        runtime_dir = runtime_python().parent
        env["PATH"] = str(runtime_dir) + os.pathsep + env.get("PATH", "")
    return env


def user_data_root() -> Path:
    """漫漫弹用户数据目录（与底层 application_paths 保持一致，避免打包版导入链）。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ManManTan"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        root = Path(local) if local else Path.home() / "AppData" / "Local"
        return root / "ManManTan"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "manmantan"


def runtime_python() -> Path:
    """后端解释器路径。

    打包版把 venv 放在用户数据目录（app 只读）；开发版用项目 .venv。
    """
    exe_name = "python.exe" if sys.platform == "win32" else "bin/python"
    if getattr(sys, "frozen", False):
        candidates = [user_data_root() / "runtime" / exe_name]
    else:
        candidates = [ROOT / ".venv" / exe_name]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def python_exe() -> str:
    """返回可用于后端子进程的解释器：优先运行时 venv，其次当前解释器。"""
    candidate = runtime_python()
    return str(candidate) if candidate.is_file() else sys.executable


def stream_command(cmd: list[str], env: dict[str, str], emit, cancel: threading.Event) -> int | None:
    """运行子进程并逐行回流输出；取消时终止。返回退出码，取消返回 None。"""
    emit("log", "$ " + " ".join(str(c) for c in cmd))
    proc = subprocess.Popen(
        [str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, env=env, bufsize=1, start_new_session=True,
    )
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
        if line:
            emit("log", line)
    return proc.wait()


def model_status(env: dict[str, str]) -> dict[str, bool]:
    result = subprocess.run([python_exe(), "-m", "manmantan.models", "status"], env=env,
                            capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-500:])
    return json.loads(result.stdout.strip().splitlines()[-1])


def download_models(keys: list[str], env: dict[str, str], emit, cancel: threading.Event) -> bool:
    """逐个下载模型，解析进度回调并回流。"""
    proc = subprocess.Popen(
        [python_exe(), "-m", "manmantan.models", "download", *keys],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env=env, bufsize=1, start_new_session=True,
    )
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
        if line.startswith("PROGRESS"):
            try:
                data = json.loads(line[len("PROGRESS"):])
                emit("progress", data.get("stage", ""), data.get("ratio"))
            except Exception:
                emit("log", line)
        else:
            emit("log", line)
    return proc.wait() == 0


def transcribe(audio: Path, bpm: float | None, meter: str, output: Path,
               analysis_dir: Path, env: dict[str, str], emit, cancel: threading.Event) -> Path | None:
    # 阶段 1：调用独立分析流程
    cmd1 = [python_exe(), "-m", "manmantan.pipeline", str(audio), str(analysis_dir)]
    emit("phase", "阶段 1 / 2")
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

    # 阶段 2：导出 MusicXML
    emit("phase", "阶段 2 / 2")
    emit("status", "正在导出 MusicXML…")
    cmd2 = [python_exe(), "-m", "manmantan.musicxml", str(abc),
            "--output", str(output), "--title", audio.stem]
    if bpm is not None:
        cmd2.extend(["--bpm", str(bpm)])
    if meter:
        cmd2.extend(["--meter", meter])
    rc = stream_command(cmd2, env, emit, cancel)
    if rc is None:
        return None
    if rc != 0 or not output.exists():
        emit("error", f"导出失败（退出码 {rc}），请查看日志")
        return None
    emit("status", "完成")
    return output


def main() -> None:
    from PySide6.QtCore import Qt, QTimer, Signal, QObject
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel,
        QLineEdit, QMessageBox, QProgressBar, QPushButton,
        QTextEdit, QVBoxLayout, QWidget, QStackedWidget, QFrame,
    )

    class Signals(QObject):
        message = Signal(str, str, object)

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(BRAND)

    window = QWidget()
    window.setWindowTitle(BRAND)
    window.resize(820, 660)
    window.setMinimumSize(720, 580)
    window.setStyleSheet(f"""
        QWidget {{ background: {BG}; color: {TEXT};
                  font-family: 'PingFang SC', 'Microsoft YaHei', sans-serif; font-size: 13px; }}
        QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 10px; }}
        QLabel#h1 {{ font-size: 22px; font-weight: bold; }}
        QLabel#h2 {{ font-size: 16px; font-weight: bold; }}
        QLabel#sub {{ color: {MUTED}; }}
        QLabel#status {{ color: {ACCENT}; }}
        QLineEdit, QComboBox {{ background: #FCFBF7; border: 1px solid {LINE};
                               border-radius: 6px; padding: 7px 9px; }}
        QPushButton {{ background: #EAE7DE; border: none; border-radius: 6px; padding: 8px 16px; }}
        QPushButton:hover {{ background: #DFDCCF; }}
        QPushButton:disabled {{ background: #EFEDE6; color: #B0AEA6; }}
        QPushButton#primary {{ background: {ACCENT}; color: white; font-weight: bold; padding: 10px 22px; }}
        QPushButton#primary:hover {{ background: {ACCENT_DARK}; }}
        QTextEdit {{ background: #FCFBF7; border: 1px solid {LINE};
                     border-radius: 6px; font-family: 'Menlo', 'Consolas', monospace; font-size: 11px; }}
        QProgressBar {{ border: none; background: #E8E6DE; border-radius: 5px; height: 9px; }}
        QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}
    """)

    outer = QVBoxLayout(window)
    outer.setContentsMargins(26, 22, 26, 24)
    outer.setSpacing(6)

    title = QLabel(BRAND)
    title.setObjectName("h1")
    outer.addWidget(title)
    sub = QLabel("音频转谱工作台 · 提取主旋律并导出 MusicXML")
    sub.setObjectName("sub")
    outer.addWidget(sub)
    outer.addSpacing(10)

    stack = QStackedWidget()
    outer.addWidget(stack, 1)

    sig = Signals()
    q: queue.Queue[tuple] = queue.Queue()
    cancel = threading.Event()
    env = base_env()
    log_target = {"widget": None}  # 当前日志流向的文本框

    def emit(kind: str, *args) -> None:
        q.put((kind, *args))

    def ui_message(kind: str, a, b) -> None:
        if kind == "log":
            target = log_target["widget"] or trans_log
            target.append(str(a))
        elif kind == "status":
            trans_status.setText(str(a))
            model_status_label.setText(str(a))
        elif kind == "error":
            trans_status.setText("失败：" + str(a))
            set_trans_busy(False)
            QMessageBox.critical(window, "出错了", str(a))
        elif kind == "phase":
            trans_phase.setText(str(a))
        elif kind == "dl_progress":
            stage, ratio = a, b
            model_progress.setRange(0, 100)
            if ratio is not None:
                model_progress.setValue(int(max(0.0, min(1.0, ratio)) * 100))
            model_status_label.setText(f"{stage}" + (f" · {int(ratio*100)}%" if ratio is not None else ""))
        elif kind == "dl_done":
            set_download_busy(False)
            QMessageBox.information(window, BRAND, "模型已就绪，可以开始转谱了。")
            goto_transcribe()
        elif kind == "dl_error":
            set_download_busy(False)
            model_status_label.setText("下载失败，请查看日志后重试")
            QMessageBox.critical(window, "下载失败", str(a))
        elif kind == "rt_progress":
            stage, ratio = a, b
            model_progress.setRange(0, 100)
            if ratio is not None:
                model_progress.setValue(int(ratio * 100))
            else:
                model_progress.setRange(0, 0)
            model_status_label.setText(str(stage))
        elif kind == "rt_error":
            set_download_busy(False)
            model_status_label.setText("环境准备失败：" + str(a))
            QMessageBox.critical(window, BRAND, str(a))
        elif kind == "done":
            set_trans_busy(False)
            trans_open.setEnabled(True)
            trans_status.setText(f"完成：{a}")
            QMessageBox.information(window, BRAND, f"MusicXML 已生成：\n{a}")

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

    # ---------- 页面 1：模型下载 ----------
    model_page = QWidget()
    ml = QVBoxLayout(model_page)
    ml.setContentsMargins(0, 0, 0, 0)
    ml.setSpacing(10)

    intro = QLabel("首次使用需要准备运行环境与转谱模型")
    intro.setObjectName("h2")
    ml.addWidget(intro)
    ml.addWidget(QLabel("程序会自动准备，只需一次。请保持网络畅通。"))

    model_card = QFrame()
    model_card.setObjectName("card")
    mcl = QVBoxLayout(model_card)
    mcl.setContentsMargins(16, 14, 16, 14)
    mcl.setSpacing(8)
    for key in MODEL_KEYS:
        row = QHBoxLayout()
        name = QLabel(f"• {MODEL_LABELS[key]}")
        name.setStyleSheet("font-weight: bold;")
        row.addWidget(name)
        row.addWidget(QLabel(MODEL_HINTS[key]))
        row.addStretch(1)
        mcl.addLayout(row)
    ml.addWidget(model_card)

    model_progress = QProgressBar()
    model_progress.setRange(0, 0)
    ml.addWidget(model_progress)

    model_status_label = QLabel("正在检查模型状态…")
    model_status_label.setObjectName("status")
    ml.addWidget(model_status_label)

    model_log = QTextEdit()
    model_log.setReadOnly(True)
    model_log.setMaximumHeight(120)
    ml.addWidget(model_log)

    download_row = QHBoxLayout()
    btn_download = QPushButton("下载模型")
    btn_download.setObjectName("primary")
    btn_skip = QPushButton("模型已下载，直接转谱")
    download_row.addWidget(btn_download)
    download_row.addWidget(btn_skip)
    download_row.addStretch(1)
    ml.addLayout(download_row)
    ml.addStretch(1)

    # ---------- 页面 2：转谱 ----------
    trans_page = QWidget()
    tl = QVBoxLayout(trans_page)
    tl.setContentsMargins(0, 0, 0, 0)
    tl.setSpacing(9)

    t_intro = QLabel("选择音频，开始转谱")
    t_intro.setObjectName("h2")
    tl.addWidget(t_intro)

    form = QFrame()
    form.setObjectName("card")
    fl = QVBoxLayout(form)
    fl.setContentsMargins(16, 14, 16, 14)
    fl.setSpacing(8)

    audio_edit = QLineEdit()
    audio_edit.setPlaceholderText("选择 MP3 / WAV / M4A 音频文件…")
    bpm_edit = QLineEdit("120")
    bpm_edit.setMaximumWidth(80)
    meter_combo = QComboBox()
    meter_combo.addItems(["2/4", "3/4", "4/4", "6/8"])
    out_edit = QLineEdit()
    out_edit.setPlaceholderText("输出目录（默认与音频同目录）")

    def pick_audio() -> None:
        path, _ = QFileDialog.getOpenFileName(
            window, "选择音频", "", "音频文件 (*.mp3 *.wav *.m4a *.aac *.flac);;所有文件 (*.*)")
        if path:
            audio_edit.setText(path)
            if not out_edit.text():
                out_edit.setText(str(Path(path).parent))

    def pick_out() -> None:
        path = QFileDialog.getExistingDirectory(window, "输出目录")
        if path:
            out_edit.setText(path)

    ar = QHBoxLayout()
    ar.addWidget(audio_edit, 1)
    ba = QPushButton("选择…")
    ba.clicked.connect(pick_audio)
    ar.addWidget(ba)
    fl.addLayout(ar)

    pr = QHBoxLayout()
    pr.addWidget(QLabel("BPM"))
    pr.addWidget(bpm_edit)
    pr.addSpacing(18)
    pr.addWidget(QLabel("拍号"))
    pr.addWidget(meter_combo)
    pr.addStretch(1)
    fl.addLayout(pr)

    orow = QHBoxLayout()
    orow.addWidget(out_edit, 1)
    bo = QPushButton("选择…")
    bo.clicked.connect(pick_out)
    orow.addWidget(bo)
    fl.addLayout(orow)
    tl.addWidget(form)

    trans_phase = QLabel("")
    trans_phase.setStyleSheet(f"color: {MUTED};")
    tl.addWidget(trans_phase)
    trans_status = QLabel("就绪")
    trans_status.setObjectName("status")
    tl.addWidget(trans_status)

    trans_progress = QProgressBar()
    trans_progress.setRange(0, 0)
    trans_progress.hide()
    tl.addWidget(trans_progress)

    actions = QHBoxLayout()
    btn_start = QPushButton("开始转谱")
    btn_start.setObjectName("primary")
    btn_cancel = QPushButton("取消")
    btn_cancel.setEnabled(False)
    trans_open = QPushButton("打开结果文件夹")
    trans_open.setEnabled(False)
    actions.addWidget(btn_start)
    actions.addWidget(btn_cancel)
    actions.addWidget(trans_open)
    actions.addStretch(1)
    tl.addLayout(actions)

    trans_log = QTextEdit()
    trans_log.setReadOnly(True)
    tl.addWidget(trans_log, 1)

    stack.addWidget(model_page)
    stack.addWidget(trans_page)

    def goto_transcribe() -> None:
        stack.setCurrentWidget(trans_page)

    def set_download_busy(busy: bool) -> None:
        btn_download.setEnabled(not busy)
        btn_skip.setEnabled(not busy)
        if busy:
            model_progress.setRange(0, 0)

    def set_trans_busy(busy: bool) -> None:
        btn_start.setEnabled(not busy)
        btn_cancel.setEnabled(busy)
        if busy:
            trans_progress.show()
            trans_progress.setRange(0, 0)
        else:
            trans_progress.hide()

    def on_download() -> None:
        cancel.clear()
        model_log.clear()
        log_target["widget"] = model_log
        set_download_busy(True)
        model_status_label.setText("准备下载…")
        emit("dl_progress", "准备中", None)

        def target() -> None:
            ok = download_models(list(MODEL_KEYS), env, emit, cancel)
            if ok:
                emit("dl_done", "", None)
            else:
                emit("dl_error", "下载未完成，请重试", None)

        threading.Thread(target=target, daemon=True).start()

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
        trans_log.clear()
        log_target["widget"] = trans_log
        trans_open.setEnabled(False)
        set_trans_busy(True)
        trans_status.setText("准备中…")

        def target() -> None:
            result = transcribe(audio, bpm, meter, output, analysis_dir, env, emit, cancel)
            if result is not None:
                last_output.append(result)
                emit("done", str(result), None)

        last_output.clear()
        threading.Thread(target=target, daemon=True).start()

    last_output: list[Path] = []

    def on_cancel() -> None:
        cancel.set()
        btn_cancel.setEnabled(False)
        trans_status.setText("正在取消…")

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

    btn_download.clicked.connect(on_download)
    btn_skip.clicked.connect(goto_transcribe)
    btn_start.clicked.connect(on_start)
    btn_cancel.clicked.connect(on_cancel)
    trans_open.clicked.connect(on_open)

    # 启动流程：先备运行环境，再查模型；都就绪则直接进转谱页
    def initial_check() -> None:
        log_target["widget"] = model_log
        if not ensure_runtime(emit, cancel):
            return
        try:
            status = model_status(env)
            ready = all(status.get(k, False) for k in MODEL_KEYS)
            if ready:
                model_status_label.setText("模型已就绪")
                goto_transcribe()
            else:
                model_status_label.setText("模型未就绪，请点击下载模型")
        except Exception as exc:
            model_status_label.setText(f"检查失败：{exc}")

    threading.Thread(target=initial_check, daemon=True).start()

    window.show()
    app.exec()


if __name__ == "__main__":
    main()
