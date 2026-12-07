"""在线音频获取：从抖音链接提取作品背景音乐（BGM）。

只依赖公开视频页，不需要登录 Cookie：用 Playwright 打开作品页，
截获页面自己发出的 `/aweme/v1/web/aweme/detail/` 响应，从中取
`music.play_url`，再把这个音频下载到本地交给转谱流程。

Playwright 与浏览器内核属于可选组件，装不装由用户决定，
所以这里把「检测 / 安装 / 抓取」拆成三个子命令，由界面按需调用：

    python -m jianpu.online status
    python -m jianpu.online install
    python -m jianpu.online fetch <链接或作品ID> [--out 目录]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from .paths import app_data_root

# 用桌面版 Chrome 的 UA：移动端 UA 拿到的详情接口字段更少，且更容易触发风控。
# UA 必须和实际运行平台一致——抖音会核对 UA 与浏览器指纹，用 Mac UA 跑在
# Windows 上会被判定为伪造，详情接口只返回空 body（界面表现就是「解析失败」）。
# 版本号同样要对：UA 写死 154 而内核其实是 136，UA 与 sec-ch-ua 自相矛盾，
# 一样会被判成异常客户端，所以版本从 playwright 自带的 browsers.json 里取。
_FALLBACK_CHROME_MAJOR = "136"
_UA_PLATFORM_TOKENS = {
    "darwin": "Macintosh; Intel Mac OS X 10_15_7",
    "win32": "Windows NT 10.0; Win64; x64",
}

# 抹掉 Playwright 的自动化指纹，否则抖音对无头浏览器返回空详情或要求滑块验证。
_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});
window.chrome = {runtime: {}};
"""
# 关闭自动化标记：去掉 --enable-automation，浏览器就不会挂上「受自动软件控制」横幅，
# 也不再暴露 navigator.webdriver 的默认值。
_LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled", "--lang=zh-CN"]
_IGNORE_ARGS = ["--enable-automation"]

PIP_INDEX = "https://mirrors.cloud.tencent.com/pypi/simple/"
# 浏览器内核：国内镜像优先，官方 CDN 兜底
BROWSER_HOSTS = (
    "https://cdn.npmmirror.com/binaries/playwright",
    "https://cdn.playwright.dev",
)

DETAIL_PATH = "/aweme/v1/web/aweme/detail/"
PAGE_TIMEOUT_MS = 60000
WAIT_SECONDS = 45

_ID_PATTERNS = (
    re.compile(r"(?:video|note|share/video)/(\d{6,})"),
    re.compile(r"modal_id=(\d{6,})"),
    re.compile(r"aweme_id=(\d{6,})"),
    re.compile(r"^\s*(\d{6,})\s*$"),
)
_URL_RE = re.compile(r"https?://[^\s，,。、；;\"'<>]+")


class OnlineError(RuntimeError):
    """可读的失败原因，界面直接展示给用户。"""


def log(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def emit(stage: str, ratio: float | None = None) -> None:
    log({"stage": stage, "ratio": ratio})


# ---------- 路径与状态 ----------


def online_dir() -> Path:
    """抓下来的音频放这里，和模型、运行时同在应用数据目录下。"""
    return app_data_root() / "online"


def browsers_dir() -> Path:
    override = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if override and override not in ("0", "1"):
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def _manifest() -> dict:
    """Playwright 自带的 browsers.json：内核版本与目录名都以它为准。"""
    spec = importlib.util.find_spec("playwright")
    if spec is None or not spec.origin:
        return {}
    path = Path(spec.origin).parent / "driver" / "package" / "browsers.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _expected_browsers() -> list[tuple[str, str]]:
    """从 browsers.json 读出当前版本需要的浏览器内核。"""
    expected = []
    for item in _manifest().get("browsers") or []:
        name = str(item.get("name") or "")
        revision = str(item.get("revision") or "")
        if not name.startswith("chromium") or not revision:
            continue
        if item.get("installByDefault") is False:
            continue
        expected.append((name, revision))
    return expected


def _chromium_major() -> str:
    """内核真实大版本号，用来拼 UA；读不到时退回常量。"""
    for item in _manifest().get("browsers") or []:
        if item.get("name") != "chromium":
            continue
        major = str(item.get("browserVersion") or "").split(".")[0]
        if major.isdigit():
            return major
    return _FALLBACK_CHROME_MAJOR


def user_agent(chrome_major: str | None = None) -> str:
    """按当前系统与真实内核版本拼桌面版 Chrome 的 UA。

    Windows 上必须给 Windows 的 UA：UA 说 mac、Client Hints 说 Windows
    这种自相矛盾的特征，正是抖音风控最先抓的点。
    """
    token = _UA_PLATFORM_TOKENS.get(sys.platform, "X11; Linux x86_64")
    major = chrome_major or _chromium_major()
    return (f"Mozilla/5.0 ({token}) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36")


def _browser_ready() -> bool:
    """内核必须和已装的 Playwright 版本对上，不能只看「有没有 chromium 目录」。"""
    expected = _expected_browsers()
    if not expected:
        return False
    folder = browsers_dir()
    if not folder.is_dir():
        return False
    for name, revision in expected:
        target = folder / f"{name.replace('-', '_')}-{revision}"
        if not target.is_dir() or not any(target.iterdir()):
            return False
    return True


def status() -> dict:
    package = importlib.util.find_spec("playwright") is not None
    browser = _browser_ready()
    return {
        "playwright": package,
        "browser": browser,
        "ready": bool(package and browser),
        "browsers_dir": str(browsers_dir()),
    }


# ---------- 安装 ----------


def _run(cmd: list[str], env: dict | None = None) -> tuple[int, str]:
    """跑子进程并把输出原样打到 stdout（界面会当日志显示）。"""
    extra: dict = {}
    if sys.platform == "win32":
        # 打包版是无控制台的 GUI 程序，避免子进程弹黑窗
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace", **extra)
    text = proc.stdout or ""
    for line in text.splitlines():
        line = line.strip()
        if line:
            print(line, flush=True)
    return proc.returncode, text


def _package_spec() -> str:
    """macOS 12 及更早的系统上，新版 Playwright 自带的 node 缺 libc++ 符号跑不起来，
    固定到最后一个能在这些系统上启动的版本。"""
    if sys.platform == "darwin":
        try:
            major = int(platform.mac_ver()[0].split(".")[0])
        except Exception:  # noqa: BLE001
            major = 99
        if major < 13:
            return "playwright==1.52.0"
    return "playwright"


def _pip_install() -> bool:
    emit("正在安装 Playwright 组件…")
    base = [sys.executable, "-m", "pip", "install", "--upgrade", "--no-cache-dir",
            "--disable-pip-version-check", "-i", PIP_INDEX, _package_spec()]
    rc, text = _run(base)
    if rc != 0 and "No module named" in text and "pip" in text:
        # 嵌入式运行时可能没带 pip，先补一个
        emit("正在准备 pip…")
        _run([sys.executable, "-m", "ensurepip", "--upgrade"])
        rc, text = _run(base)
    if rc == 0:
        return True
    # 运行时是专用 venv，但基础镜像自带了 PEP 668 标记，需要显式放行
    if "externally-managed" in text:
        emit("安装到应用自带的运行环境…")
        rc, text = _run(base + ["--break-system-packages"])
        if rc == 0:
            return True
    # 镜像不可用时退回官方源
    emit("镜像不可用，改用官方源…")
    official = [c for c in base if c not in ("-i", PIP_INDEX)]
    rc, text = _run(official)
    if rc == 0:
        return True
    if "externally-managed" in text:
        rc, _ = _run(official + ["--break-system-packages"])
        return rc == 0
    return False


def _install_browser() -> bool:
    for host in BROWSER_HOSTS:
        emit("正在下载浏览器内核（约 130 MB）…", 0.0)
        env = os.environ.copy()
        env["PLAYWRIGHT_DOWNLOAD_HOST"] = host
        cmd = [sys.executable, "-m", "playwright", "install", "chromium"]
        rc, text = _run(cmd, env=env)
        # 只看内核有没有真的落盘：某些系统上收尾删锁目录失败会让退出码非 0
        if _browser_ready():
            return True
        # 驱动自带的 node 在当前系统跑不起来时，换系统 node 再试一次
        node = shutil.which("node")
        if node and ("Symbol not found" in text or "driver" in text):
            emit("改用系统 node 启动驱动…")
            env["PLAYWRIGHT_NODEJS_PATH"] = node
            _run(cmd, env=env)
            if _browser_ready():
                return True
        emit("该下载源失败，换下一个源…")
    return False


def _installed_version() -> str | None:
    try:
        from importlib.metadata import version

        return version("playwright")
    except Exception:  # noqa: BLE001
        return None


def install() -> dict:
    spec = _package_spec()
    desired = spec.split("==", 1)[1] if "==" in spec else None
    current = _installed_version()
    if current is None or (desired and current != desired):
        if not _pip_install():
            raise OnlineError("Playwright 组件安装失败，请检查网络后重试")
    if not _browser_ready() and not _install_browser():
        raise OnlineError("浏览器内核下载失败，请检查网络后重试")
    result = status()
    if not result["ready"]:
        raise OnlineError("安装未完成：未找到可用的浏览器内核")
    return result


# ---------- 链接解析 ----------


def parse_aweme_id(text: str) -> str | None:
    """从分享文案、完整链接或裸作品 ID 里取出作品 ID。"""
    for pattern in _ID_PATTERNS:
        found = pattern.search(text)
        if found:
            return found.group(1)
    return None


def _first_url(text: str) -> str | None:
    found = _URL_RE.search(text)
    return found.group(0) if found else None


def _follow_redirect(url: str) -> str:
    """短链（v.douyin.com/xxx）跟到最终地址。"""
    request = urllib.request.Request(url, headers={"User-Agent": user_agent()})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.geturl()
    except urllib.error.HTTPError as exc:
        # 有些短链直接 302，urllib 已经跟到底了；再兜一层
        location = exc.headers.get("Location") if exc.headers else None
        return location or url
    except Exception:  # noqa: BLE001
        return url


def resolve_id(text: str) -> str:
    text = text.strip()
    if not text:
        raise OnlineError("请输入抖音链接或作品 ID")
    found = parse_aweme_id(text)
    if found:
        return found
    url = _first_url(text)
    if not url:
        raise OnlineError("没能从输入里找到作品 ID，请粘贴完整的抖音链接")
    emit("正在解析短链…")
    found = parse_aweme_id(_follow_redirect(url))
    if not found:
        raise OnlineError("链接里没有作品 ID，请确认是作品链接而不是主页链接")
    return found


# ---------- 抓取 ----------


def _start_playwright():
    """启动驱动；驱动自带的 node 跑不起来时，退用系统里的 node。"""
    from playwright.sync_api import sync_playwright

    try:
        return sync_playwright().start()
    except Exception as exc:  # noqa: BLE001
        node = shutil.which("node")
        if not node:
            raise OnlineError(
                "浏览器驱动启动失败，请到第 2 步重新安装在线获取组件"
            ) from exc
        os.environ["PLAYWRIGHT_NODEJS_PATH"] = node
        return sync_playwright().start()


def _launch_chromium(play):
    """用反指纹参数启动 Chromium。"""
    return play.chromium.launch(
        headless=True,
        args=_LAUNCH_ARGS,
        ignore_default_args=_IGNORE_ARGS,
    )


def _detail_via_browser(aweme_id: str) -> dict:
    """打开作品页，截获详情接口的响应。"""
    captured: dict = {}

    play = _start_playwright()
    browser = _launch_chromium(play)
    try:
        # UA 里的 Chrome 版本用真实内核版本，避免和 sec-ch-ua 自相矛盾
        major = str(getattr(browser, "version", "") or "").split(".")[0]
        ua = user_agent(major or None)
        context = browser.new_context(
            user_agent=ua,
            viewport={"width": 1440, "height": 900},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9"},
        )
        context.add_init_script(_STEALTH_JS)
        page = context.new_page()

        def on_response(response) -> None:
            if captured.get("detail") or DETAIL_PATH not in response.url:
                return
            try:
                payload = response.json()
            except Exception:  # noqa: BLE001
                return
            detail = (payload or {}).get("aweme_detail")
            if isinstance(detail, dict):
                captured["detail"] = detail

        page.on("response", on_response)
        emit("正在打开作品页…", 0.15)
        page.goto(f"https://www.douyin.com/video/{aweme_id}",
                  wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)

        waited = 0
        while waited < WAIT_SECONDS and not captured.get("detail"):
            page.wait_for_timeout(1000)
            waited += 1
            if waited == 8:
                emit("等待作品数据…", 0.35)
            elif waited == 20:
                emit("仍在等待作品数据…", 0.5)

        if not captured.get("detail"):
            final_url = page.url
            if "verify" in final_url or "captcha" in final_url:
                raise OnlineError("抖音要求人机验证，请稍后重试，或改用本地音频文件")
            raise OnlineError("没拿到作品数据：链接可能已失效，或抖音限制了这台机器的访问")
    finally:
        try:
            browser.close()
        finally:
            play.stop()

    return captured["detail"]


def _flatten_urls(music: dict) -> list[str]:
    """分享页的 play_url 既可能是 {url_list: [...]} 也可能是字符串列表。"""
    play = music.get("play_url") or {}
    if isinstance(play, dict):
        urls = play.get("url_list") or []
    elif isinstance(play, list):
        urls = play
    else:
        urls = [play] if isinstance(play, str) else []
    urls = [u for u in urls if isinstance(u, str) and u.startswith("http")]
    for key in ("play_url_h265", "url_list"):
        extra = music.get(key)
        if isinstance(extra, dict):
            urls.extend(u for u in (extra.get("url_list") or []) if isinstance(u, str))
    return urls


def _safe_name(text: str, fallback: str) -> str:
    text = re.sub(r"[\x00-\x1f]", "", text or "")
    text = re.sub(r'[\\/:*?"<>|#]', " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > 60:
        text = text[:60].rstrip()
    return text or fallback


def _download(urls: list[str], target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for index, url in enumerate(urls[:4]):
        request = urllib.request.Request(url, headers={
            "User-Agent": user_agent(),
            "Referer": "https://www.douyin.com/",
        })
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                total = int(response.headers.get("Content-Length") or 0)
                done = 0
                part = target.with_suffix(target.suffix + ".part")
                with part.open("wb") as handle:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        done += len(chunk)
                        if total:
                            emit("正在下载 BGM…", 0.6 + 0.35 * min(1.0, done / total))
                        else:
                            emit(f"正在下载 BGM…（{done // 1048576} MB）")
                part.replace(target)
                return target
        except Exception as exc:  # noqa: BLE001
            last = exc
            emit(f"第 {index + 1} 个音源不可用，换下一个…")
    raise OnlineError(f"BGM 下载失败：{last}")


def fetch(text: str, out_dir: Path | None = None) -> dict:
    info = status()
    if not info["ready"]:
        raise OnlineError("还没有安装浏览器内核，请先安装在线获取组件")

    aweme_id = resolve_id(text)
    emit("正在获取作品信息…", 0.05)

    detail = _detail_via_browser(aweme_id)

    music = (detail or {}).get("music") or {}
    urls = _flatten_urls(music)
    if not urls:
        raise OnlineError("这个作品没有可下载的背景音乐")

    title = (music.get("title") or "").strip()
    author = ((detail.get("author") or {}).get("nickname") or "").strip()
    desc = (detail.get("desc") or "").strip()
    label = title or desc or aweme_id
    emit(f"作品：{desc[:40] or aweme_id} · 音乐：{title or '未知'}")

    folder = out_dir or online_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = _safe_name(f"{label} - {author}" if author and author not in label else label, aweme_id)
    target = folder / f"{name}.mp3"
    counter = 2
    while target.exists():
        target = folder / f"{name} ({counter}).mp3"
        counter += 1

    _download(urls, target)
    emit("完成", 1.0)
    return {
        "audio": str(target),
        "title": title or desc or aweme_id,
        "author": author,
        "music_author": music.get("author") or "",
        "duration": music.get("duration") or 0,
    }


# ---------- 命令行 ----------


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass

    parser = argparse.ArgumentParser(description="在线音频获取（抖音 BGM）")
    parser.add_argument("command", choices=("status", "install", "fetch"))
    parser.add_argument("target", nargs="?", default="", help="链接、分享文案或作品 ID")
    parser.add_argument("--out", default="", help="音频保存目录")
    args = parser.parse_args(argv)

    try:
        if args.command == "status":
            log(status())
            return 0
        if args.command == "install":
            log(install())
            return 0
        result = fetch(args.target, Path(args.out).expanduser() if args.out else None)
        log(result)
        return 0
    except OnlineError as exc:
        log({"error": str(exc)})
        return 2
    except Exception as exc:  # noqa: BLE001
        log({"error": f"{type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
