"""简谱助手所需模型的本地状态检查与下载。

只处理两类模型：谱面分析（SheetSage2 + MERT）和节拍分析（Beat This!）。
模型文件本身来自各自的上游项目，简谱助手只负责下载到本地并调用。
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

from .paths import model_root

MODEL_KEYS = ("score_analysis", "beat", "separate")

SHEETSAGE2_REPO = "m-a-p/SheetSage2"
MERT_REPO = "m-a-p/MERT-v2-FullSong"
MERT_REVISION = "d8ba1c745e733b3908ce6ad16ebeb17ac7600a42"
SKIP_PATTERNS = ("assets/*", "benchmarks/*", "render_assets/*", "tests/*", "*.png", "*.mp3")

# 谱面模型在魔搭有官方镜像，国内直连可达 20 MB/s 以上，作为主源
MS_ENDPOINT = "https://www.modelscope.cn"
MS_SHEETSAGE2_REPO = "m-a-p/SheetSage2"
MS_MERT_REPO = "m-a-p/MERT-v2-FullSong"

# 主源走魔搭（国内直连、不限速），HF 镜像与原 JKU 站点依次兜底
BEAT_URLS = (
    "https://www.modelscope.cn/datasets/panghu01/jianpu-assistant-runtime"
    "/resolve/master/beat-this-final0.ckpt",
    "https://hf-mirror.com/oulianov/beat_this/resolve/main/final0.ckpt",
    "https://cloud.cp.jku.at/public.php/dav/files/7ik4RrBKTS273gp/final0.ckpt",
)
# 20 秒内连 3% 都下不到，判定该源不可用，直接换下一个
SLOW_GRACE_SECONDS = 20.0
SLOW_MIN_RATIO = 0.03
BEAT_SHA256 = "8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331"

# 人声分离用 torchaudio 自带的 HDemucs（hybrid demucs），不需要额外 pip 依赖，
# 只下载一份权重。魔搭镜像优先，PyTorch 官方 CDN 兜底。
SEPARATE_URLS = (
    "https://www.modelscope.cn/datasets/panghu01/jianpu-assistant-runtime"
    "/resolve/master/hdemucs_high_trained.pt",
    "https://download.pytorch.org/torchaudio/models/hdemucs_high_trained.pt",
)
SEPARATE_SHA256 = "a004b2790d73ffeaa535db458a1a79b539dfdbafbccc31f275d07e632ebd7816"

Progress = Callable[[str, float | None], None]


def sheet_dir() -> Path:
    return model_root() / "SheetSage2" / "model"


def mert_dir() -> Path:
    return model_root() / "SheetSage2" / "mert"


def beat_file() -> Path:
    return model_root() / "BeatThis" / "model" / "final0.ckpt"


def separate_file() -> Path:
    return model_root() / "Demucs" / "model" / "hdemucs_high_trained.pt"


def _complete(directory: Path) -> bool:
    return (directory / "config.json").is_file() and (directory / "model.safetensors").is_file()


def status() -> dict[str, bool]:
    return {
        "score_analysis": _complete(sheet_dir()) and _complete(mert_dir()),
        "beat": beat_file().is_file(),
        "separate": separate_file().is_file(),
    }


def emit_progress(progress: Progress, stage: str, ratio: float | None) -> None:
    progress(stage, ratio)


def _fmt_bytes(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit != "GB" else f"{num:.2f} GB"
        num /= 1024
    return f"{num:.2f} GB"


def _dir_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _repo_bytes(repo: str, revision: str | None, endpoint: str) -> int | None:
    """向仓库查询文件总量，用于把进度换算成真实字节比例。"""
    try:
        from huggingface_hub import HfApi

        info = HfApi(endpoint=endpoint, token=False).model_info(
            repo, revision=revision, files_metadata=True)
        sizes = [s.size for s in info.siblings if s.size]
        return sum(sizes) if sizes else None
    except Exception:
        return None


@contextlib.contextmanager
def download_lock():
    """同一时刻只允许一个下载进程，避免重复下载或并发写坏文件。"""
    path = model_root() / ".download.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    locked = False
    try:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except ImportError:  # Windows
            import msvcrt

            # msvcrt 只能锁已存在的字节，空文件先写 1 字节占位
            handle.seek(0)
            if not handle.read(1):
                handle.write("\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                locked = False
        except OSError:
            locked = False
        if not locked:
            raise RuntimeError("已有下载任务在进行，请等待完成后再试")
        yield
    finally:
        if locked:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except ImportError:
                try:
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        handle.close()


def _manifest_ok(directory: Path) -> bool:
    """按仓库自带的 weights_manifest.json 校验权重，缺失清单则视为通过。"""
    manifest = directory / "weights_manifest.json"
    if not manifest.is_file():
        return True
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return True
    expect = data.get("sha256")
    name = data.get("filename") or "model.safetensors"
    target = directory / name
    if not expect or not target.is_file():
        return True
    return _sha256_file(target) == expect


def _download_verified(repo: str, destination: Path, stage: str,
                       span: tuple[float, float], progress: Progress,
                       **opts) -> None:
    """下载并按清单校验；不一致就清掉重下一次，避免半截文件被当成完成。"""
    _ms_download_repo(repo, destination, stage, span, progress, **opts)
    if _manifest_ok(destination):
        return
    emit_progress(progress, f"{stage} 校验未通过，正在重新下载", span[0])
    for item in destination.rglob("*"):
        if item.is_file() and (item.suffix == ".part" or item.name == "model.safetensors"):
            item.unlink(missing_ok=True)
    _ms_download_repo(repo, destination, stage, span, progress, **opts)
    if not _manifest_ok(destination):
        raise RuntimeError("模型文件校验失败，请检查网络后重试")


def _skip_file(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in SKIP_PATTERNS)


def _ms_file_list(repo: str, revision: str = "master") -> list[tuple[str, int]]:
    """读取魔搭仓库文件清单（路径, 字节数），用于按字节显示进度。"""
    url = (f"{MS_ENDPOINT}/api/v1/models/{repo}/repo/files"
           f"?Revision={revision}&Recursive=True")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=60) as response:
        payload = json.loads(response.read().decode("utf-8"))
    files = payload.get("Data", {}).get("Files") or []
    result: list[tuple[str, int]] = []
    for item in files:
        if item.get("Type") == "tree":
            continue
        name = str(item.get("Path") or "")
        if not name or _skip_file(name):
            continue
        result.append((name, int(item.get("Size") or 0)))
    return result


def _ms_fetch_file(url: str, target: Path, size: int, counter: list[int],
                   lock: threading.Lock) -> None:
    """单文件下载，落盘到 .part，中断后可续传。"""
    partial = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    have = partial.stat().st_size if partial.exists() else 0
    if size and have > size:
        partial.unlink(missing_ok=True)
        have = 0
    if size and have == size:
        partial.replace(target)
        return
    headers = {"Range": f"bytes={have}-"} if have else {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=180) as response:
        mode = "ab" if have and getattr(response, "status", 200) == 206 else "wb"
        if mode == "wb" and have:
            have = 0
        with partial.open(mode) as handle:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                handle.write(block)
                with lock:
                    counter[0] += len(block)
    if size and partial.stat().st_size != size:
        raise RuntimeError(f"{target.name} 大小不符")
    partial.replace(target)


def _ms_download_repo(repo: str, destination: Path, stage: str,
                      span: tuple[float, float], progress: Progress,
                      files: list[tuple[str, int]] | None = None,
                      base: int = 0, grand_total: int | None = None) -> None:
    """下载一个魔搭仓库。

    base / grand_total 用于把「多个仓库组成的一次任务」合并成一份真实字节进度：
    进度条和百分比按 base+已下载 / grand_total 计算，而不是把前一个仓库直接算成 50%。
    """
    files = files if files is not None else _ms_file_list(repo)
    if not files:
        raise RuntimeError("魔搭仓库文件清单为空")
    total = sum(size for _name, size in files) or None
    destination.mkdir(parents=True, exist_ok=True)
    emit_progress(progress, stage, span[0])

    counter = [0]
    lock = threading.Lock()
    pending: list[tuple[str, int]] = []
    for name, size in files:
        path = destination / name
        done = path.stat().st_size if path.is_file() else 0
        part = path.with_name(path.name + ".part")
        part_size = part.stat().st_size if part.is_file() else 0
        if size and done >= size:
            counter[0] += size
            continue
        counter[0] += min(part_size, size) if size else 0
        pending.append((name, size))

    stop = threading.Event()

    def watch() -> None:
        last, last_time, smooth = counter[0], time.time(), 0.0
        while not stop.is_set():
            now = time.time()
            gap = now - last_time
            got = counter[0]
            instant = (got - last) / gap if gap > 0.3 and got >= last else 0.0
            last, last_time = got, now
            smooth = instant if smooth == 0 else smooth * 0.65 + instant * 0.35
            if total and grand_total:
                got_all = min(grand_total, base + got)
                ratio = min(0.995, got_all / grand_total)
                emit_progress(
                    progress,
                    f"{stage}  {_fmt_bytes(got_all)} / {_fmt_bytes(grand_total)}"
                    f" · {_fmt_bytes(smooth)}/s",
                    ratio,
                )
            elif total:
                ratio = span[0] + (span[1] - span[0]) * min(0.995, got / total)
                emit_progress(
                    progress,
                    f"{stage}  {_fmt_bytes(got)} / {_fmt_bytes(total)} · {_fmt_bytes(smooth)}/s",
                    ratio,
                )
            else:
                emit_progress(progress, f"{stage}  {_fmt_bytes(got)} · {_fmt_bytes(smooth)}/s", None)
            stop.wait(0.6)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()

    errors: list[Exception] = []
    index = [0]
    index_lock = threading.Lock()

    def worker() -> None:
        while not stop.is_set():
            with index_lock:
                if index[0] >= len(pending):
                    return
                name, size = pending[index[0]]
                index[0] += 1
            url = f"{MS_ENDPOINT}/models/{repo}/resolve/master/{name}"
            for attempt in range(2):
                try:
                    _ms_fetch_file(url, destination / name, size, counter, lock)
                    break
                except Exception as exc:  # noqa: BLE001
                    if attempt == 1 or stop.is_set():
                        with lock:
                            errors.append(exc)
                        return

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stop.set()
    watcher.join(timeout=2)
    if errors:
        raise errors[0]
    emit_progress(progress, stage, span[1])


def _download_repo(repo: str, destination: Path, stage: str,
                   span: tuple[float, float], progress: Progress,
                   *, revision: str | None = None) -> None:
    # 环境变量必须在导入 huggingface_hub 之前设置
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    from huggingface_hub import snapshot_download

    endpoint = os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(parents=True, exist_ok=True)
    emit_progress(progress, stage, span[0])

    total = _repo_bytes(repo, revision, endpoint)
    stop = threading.Event()

    def watch() -> None:
        last_bytes, last_time = 0, time.time()
        smooth = 0.0
        while not stop.is_set():
            got = _dir_bytes(destination)
            now = time.time()
            gap = now - last_time
            instant = (got - last_bytes) / gap if gap > 0.3 and got >= last_bytes else 0.0
            last_bytes, last_time = got, now
            # 指数平滑：文件切换的瞬间不会掉到 0
            smooth = instant if smooth == 0 else smooth * 0.65 + instant * 0.35
            speed = smooth
            if total:
                ratio = span[0] + (span[1] - span[0]) * min(1.0, got / total)
                emit_progress(
                    progress,
                    f"{stage}  {_fmt_bytes(got)} / {_fmt_bytes(total)} · {_fmt_bytes(speed)}/s",
                    ratio,
                )
            else:
                emit_progress(progress, f"{stage}  {_fmt_bytes(got)} · {_fmt_bytes(speed)}/s", None)
            stop.wait(0.7)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        snapshot_download(
            repo_id=repo,
            revision=revision,
            local_dir=str(destination),
            ignore_patterns=list(SKIP_PATTERNS),
            max_workers=8,
            etag_timeout=60,
            proxies={},
            endpoint=endpoint,
        )
    finally:
        stop.set()
        watcher.join(timeout=2)
    emit_progress(progress, stage, span[1])


def download_score(progress: Progress) -> None:
    try:
        stage = "正在下载谱面分析模型"
        # 一次任务含两个仓库，先取两份清单，按总字节算百分比
        sheet_files = _ms_file_list(MS_SHEETSAGE2_REPO)
        mert_files = _ms_file_list(MS_MERT_REPO)
        sheet_total = sum(size for _name, size in sheet_files)
        grand_total = sheet_total + sum(size for _name, size in mert_files)
        _download_verified(MS_SHEETSAGE2_REPO, sheet_dir(), stage, (0.0, 0.5), progress,
                           files=sheet_files, base=0, grand_total=grand_total)
        _download_verified(MS_MERT_REPO, mert_dir(), stage, (0.5, 1.0), progress,
                           files=mert_files, base=sheet_total, grand_total=grand_total)
    except Exception:
        # 魔搭不可用时退回 HF 镜像，保持与旧版本一致的行为
        _download_repo(SHEETSAGE2_REPO, sheet_dir(), "正在下载谱面分析模型",
                       (0.0, 0.5), progress)
        _download_repo(
            MERT_REPO, mert_dir(), "正在下载谱面分析依赖模型", (0.5, 1.0), progress,
            revision=MERT_REVISION,
        )
    if not status()["score_analysis"]:
        raise RuntimeError("谱面分析模型下载完成但文件不完整")


BEAT_CHUNKS = 6
BEAT_MIN_PARALLEL = 8 * 1024 * 1024


def _asset_caption(label: str, got: int, total: int | None, speed: float) -> str:
    if total:
        return (
            f"{label}  {_fmt_bytes(got)} / {_fmt_bytes(total)}"
            f" · {_fmt_bytes(speed)}/s"
        )
    return f"{label}  {_fmt_bytes(got)} · {_fmt_bytes(speed)}/s"


def _beat_caption(got: int, total: int | None, speed: float) -> str:
    return _asset_caption("正在下载节拍分析模型", got, total, speed)


def _probe(url: str, opener) -> tuple[int | None, bool]:
    """探测文件总大小与是否支持 Range，用于决定能否分片下载。"""
    try:
        req = urllib.request.Request(url, method="HEAD")
        with opener.open(req, timeout=60) as resp:
            size = resp.headers.get("Content-Length")
            ranges = (resp.headers.get("Accept-Ranges") or "").lower()
            if size and size.isdigit() and int(size) > 1024:
                return int(size), "bytes" in ranges
    except Exception:
        pass
    try:
        req = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
        with opener.open(req, timeout=60) as resp:
            content_range = resp.headers.get("Content-Range") or ""
            if "/" in content_range:
                total = content_range.rsplit("/", 1)[1]
                if total.isdigit():
                    return int(total), True
    except Exception:
        pass
    return None, False


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _download_chunk(url: str, opener, part: Path, start: int, end: int,
                    counter: list[int], lock: threading.Lock,
                    abort: threading.Event | None = None) -> None:
    expected = end - start + 1
    have = part.stat().st_size if part.exists() else 0
    if have > expected:
        part.unlink(missing_ok=True)
        have = 0
    if have == expected:
        return
    req = urllib.request.Request(url, headers={"Range": f"bytes={start + have}-{end}"})
    with opener.open(req, timeout=180) as response:
        status = getattr(response, "status", 200)
        if status not in (200, 206):
            raise RuntimeError(f"分片请求返回 HTTP {status}")
        with part.open("ab") as handle:
            while True:
                if abort is not None and abort.is_set():
                    raise RuntimeError("下载源速度过慢")
                block = response.read(1 << 20)
                if not block:
                    break
                handle.write(block)
                with lock:
                    counter[0] += len(block)


def _fetch_beat_parallel(url: str, opener, target: Path, size: int,
                         progress: Progress, caption=_beat_caption) -> None:
    """多连接分片下载；每个分片单独落盘，中断后可接着下。"""
    chunk = size // BEAT_CHUNKS
    ranges: list[tuple[int, int]] = []
    for index in range(BEAT_CHUNKS):
        begin = index * chunk
        finish = size - 1 if index == BEAT_CHUNKS - 1 else begin + chunk - 1
        ranges.append((begin, finish))
    parts = [target.with_name(f"{target.name}.part{index}") for index in range(BEAT_CHUNKS)]

    counter = [0]
    lock = threading.Lock()
    for part, (begin, finish) in zip(parts, ranges):
        if part.exists():
            if part.stat().st_size > finish - begin + 1:
                part.unlink(missing_ok=True)
            else:
                counter[0] += part.stat().st_size

    stop = threading.Event()
    abort = threading.Event()
    started = time.time()

    def watch() -> None:
        last, last_time, smooth = counter[0], time.time(), 0.0
        while not stop.is_set():
            got = sum(p.stat().st_size for p in parts if p.exists())
            now = time.time()
            gap = now - last_time
            instant = (got - last) / gap if gap > 0.3 and got >= last else 0.0
            last, last_time = got, now
            smooth = instant if smooth == 0 else smooth * 0.65 + instant * 0.35
            emit_progress(progress, caption(got, size, smooth),
                          min(0.99, got / size) if size else None)
            if size and now - started > SLOW_GRACE_SECONDS and got < size * SLOW_MIN_RATIO:
                abort.set()
                return
            stop.wait(0.5)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()

    errors: list[Exception] = []

    def worker(part: Path, begin: int, finish: int) -> None:
        try:
            _download_chunk(url, opener, part, begin, finish, counter, lock, abort)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(part, begin, finish), daemon=True)
        for part, (begin, finish) in zip(parts, ranges)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stop.set()
    watcher.join(timeout=2)
    if abort.is_set():
        raise RuntimeError("下载源速度过慢")
    if errors:
        raise errors[0]

    merged = target.with_name(target.name + ".part")
    with merged.open("wb") as out:
        for part, (begin, finish) in zip(parts, ranges):
            if not part.is_file() or part.stat().st_size != finish - begin + 1:
                raise RuntimeError("分片数据不完整")
            with part.open("rb") as handle:
                shutil.copyfileobj(handle, out, 4 << 20)
    for part in parts:
        part.unlink(missing_ok=True)
    if merged.stat().st_size != size:
        merged.unlink(missing_ok=True)
        raise RuntimeError("合并后大小不符")


def _fetch_beat_single(url: str, opener, target: Path, progress: Progress,
                       caption=_beat_caption) -> None:
    partial = target.with_name(target.name + ".part")
    expected: int | None = None
    received = 0
    started = time.time()
    with opener.open(url, timeout=180) as response:
        length = response.headers.get("Content-Length")
        expected = int(length) if length and length.isdigit() else None
        with partial.open("wb") as handle:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                handle.write(block)
                received += len(block)
                elapsed = max(1e-6, time.time() - started)
                if (expected and elapsed > SLOW_GRACE_SECONDS
                        and received / expected < SLOW_MIN_RATIO):
                    raise RuntimeError("下载源速度过慢")
                emit_progress(
                    progress,
                    caption(received, expected, received / elapsed),
                    min(0.99, received / expected) if expected else None,
                )


def _fetch_beat(url: str, target: Path, progress: Progress,
                caption=_beat_caption, checksum: str = BEAT_SHA256) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    partial = target.with_name(target.name + ".part")
    size, ranged = _probe(url, opener)
    if size and ranged and size > BEAT_MIN_PARALLEL:
        try:
            _fetch_beat_parallel(url, opener, target, size, progress, caption)
        except Exception:
            # 分片失败时清掉残片，退回单连接重下，避免拼出坏文件
            for index in range(BEAT_CHUNKS):
                target.with_name(f"{target.name}.part{index}").unlink(missing_ok=True)
            partial.unlink(missing_ok=True)
            raise
    else:
        _fetch_beat_single(url, opener, target, progress, caption)

    if not partial.is_file():
        raise RuntimeError("下载未产生文件")
    if _sha256_file(partial) != checksum:
        partial.unlink(missing_ok=True)
        raise RuntimeError("校验失败")
    partial.replace(target)


def download_beat(progress: Progress) -> None:
    target = beat_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    emit_progress(progress, "正在下载节拍分析模型", 0.0)
    failures: list[str] = []
    for url in BEAT_URLS:
        try:
            _fetch_beat(url, target, progress)
            emit_progress(progress, "节拍分析模型已就绪", 1.0)
            return
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{url.split('/')[2]}: {exc}")
            emit_progress(progress, "下载源不可用，正在切换备用源…", 0.0)
    raise RuntimeError("节拍分析模型下载失败（" + "；".join(failures) + "）")


def download_separate(progress: Progress) -> None:
    target = separate_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    emit_progress(progress, "正在下载人声分离模型", 0.0)
    caption = lambda got, total, speed: _asset_caption(  # noqa: E731
        "正在下载人声分离模型", got, total, speed)
    failures: list[str] = []
    for url in SEPARATE_URLS:
        try:
            _fetch_beat(url, target, progress, caption=caption, checksum=SEPARATE_SHA256)
            emit_progress(progress, "人声分离模型已就绪", 1.0)
            return
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{url.split('/')[2]}: {exc}")
            emit_progress(progress, "下载源不可用，正在切换备用源…", 0.0)
    raise RuntimeError("人声分离模型下载失败（" + "；".join(failures) + "）")


def download(keys: list[str], progress: Progress | None = None) -> None:
    report = progress or (lambda _stage, _ratio: None)
    for key in keys:
        if key not in MODEL_KEYS:
            raise ValueError(f"未知模型：{key}")
    with download_lock():
        for key in keys:
            if key == "score_analysis":
                download_score(report)
            elif key == "beat":
                download_beat(report)
            elif key == "separate":
                download_separate(report)
            emit_progress(report, f"{key} 完成", 1.0)


def _stdout_progress(stage: str, ratio: float | None) -> None:
    print("PROGRESS" + json.dumps({"stage": stage, "ratio": ratio}, ensure_ascii=False), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="简谱助手模型管理")
    parser.add_argument("action", choices=("status", "download"))
    parser.add_argument("keys", nargs="*")
    args = parser.parse_args()
    try:
        if args.action == "status":
            print(json.dumps(status(), ensure_ascii=False))
            return 0
        download(args.keys or list(MODEL_KEYS), _stdout_progress)
        return 0
    except Exception as exc:
        print(f"模型操作失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
