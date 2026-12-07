# 简谱助手

音频转谱工作台。选择一首歌曲，自动提取主旋律并导出 MusicXML 乐谱文件，可用 MuseScore、Finale、Dorico 等打谱软件打开。

## 使用

1. 打开 `简谱助手.dmg`，安装窗口里把「简谱助手」图标拖到右边的「应用程序」文件夹，之后从「应用程序」或启动台打开即可。Windows 版运行 `JianpuAssistant-Setup-x64.exe`，按向导装好后从桌面或开始菜单打开。
2. 启动后界面按四步引导推进，顶部步骤条显示当前进度：

   | 步骤 | 内容 | 说明 |
   |---|---|---|
   | ① 运行环境 | 下载并安装 Python 运行时 | 约 295 MB，含 PyTorch |
   | ② 转谱模型 | 下载谱面分析 + 节拍分析模型 | 约 2.7 GB，显示实时字节进度 |
   | ③ 选择音频 | 拖入或点选音频，BPM 与拍号默认「自动」 | 支持 MP3 / WAV / M4A / FLAC |
   | ④ 导出 MusicXML | 生成曲谱并打开所在文件夹 | 可直接导入打谱软件 |

   第 2 步底部还有一行可选的「Playwright 组件」：勾上「一并安装」后，点「下载全部模型」会在模型下完后顺带装好；也可以点该行的「安装」单独装。装好后在第 3 步粘贴抖音 / 快手 / 小红书链接就能直接取音频，不必先自己下载 mp3。详见下面「在线获取音频」。

3. 已完成的步骤会打勾，下次启动自动跳到尚未完成的那一步。
4. 下载支持断点续传与多镜像回退；下载中断后重新点击即可从断点继续。
5. 第 3 步的「解析线程」可调节转谱时使用的 CPU 线程数，默认「自动」＝按物理核数。线程数超过物理核数反而会更慢，机器 CPU 越强转谱越快（双核老机器上 4 分钟音频约需 13 分钟）。
6. BPM 与拍号默认都留「自动」，此时完全沿用模型从音频里估出的速度与拍号（含中途变拍号，实测会输出 4/4→3/4→2/4→1/4 这样的变化）。只有模型估错时才需要手动指定；手动指定拍号**只改写拍号标记、不重新切分音值**，选成与实际音值不符的拍号会让每小节显示超长。
7. 小节线由**节拍分析模型的真实重拍**决定：谱面分析负责音高与和弦，节拍分析给出脉冲与重拍，两者合成后小节线落在实际重拍上。所以弱起、渐慢、中途变拍号都能跟上，不会像只看谱面时那样越到后面偏得越多。节拍结果不可用时会自动退回谱面自带的小节划分。
8. 第 3 步可以勾选「分离人声后再转谱」：先用分离模型把歌声从伴奏里抽出来，再分别对**人声轨**和**原始混音**各转一次谱并合并。合并时保留两个声部——**人声部**取人声轨的转谱结果，只在换气等短空档用混音补（要求离已检出的人声片段 2 秒以内，或该时刻人声轨本身还有能量）；**器乐部**取混音里主旋律以外的轨道，只在没人唱的地方保留。这样前奏、间奏的器乐 hook 不会被误写成人声。和弦始终取混音。人声被伴奏盖住时旋律会明显更完整，代价是要额外下载约 334 MB 的人声分离模型，且整体耗时大约翻一倍，所以默认关闭。
9. 第 3 步的「分析缓存」显示当前曲子是否已有分析结果。转谱会在音频同目录生成隐藏目录 `.{文件名}-raw-analysis`，再次转同一首时直接复用，所以很快。想强制重新分析（比如换了解析线程、怀疑结果不对）就点「清除本曲」；「清除本目录」会删掉该音频所在目录下所有曲子的缓存。只删分析缓存，已导出的 MusicXML 不受影响。
10. 第 3 步还有「同音合并成长音」开关（默认关闭）：把首尾相接、音高相同的连续音符并成一个长音。念唱、快速同音重复的段落会从一串十六分音符变成少数长音，谱面更好读；代价是丢掉「一字一音」的颗粒感。它只影响导出这一步，不改变音频分析结果，所以开关来回切换不用重新分析，几秒就能重新导出。
11. 第 4 步转谱时显示百分比进度与「还需约 X 分 X 秒」。进度按各阶段（分离 / 两次转谱 / 拍点）的预计耗时加权，已完成的阶段会用真实耗时校准后续预估，所以第二个转谱阶段开始后剩余时间会明显更准。

安装包本体约 38 MB；运行环境与模型存放在 `~/Library/Application Support/JianpuAssistant/`，下载一次后可离线使用，卸载时删除该目录即可清理全部数据。

## 体积

| 项目 | 体积 |
|---|---|
| `简谱助手.dmg`（含 app） | 约 38 MB |
| app 解压后 | 约 86 MB |
| 首次下载的运行时 | 约 295 MB |
| 转谱模型 | 约 2.7 GB（魔搭主源，20 MB/s 以上） |
| 人声分离模型（可选） | 约 334 MB |
| Playwright 组件（可选） | 约 150 MB（Playwright + Chromium 内核） |

早期版本把 295 MB 运行时直接塞进 app，安装包 358 MB。现在改成首次启动按清单下载，包体降到 38 MB。

## 在线获取音频（抖音 / 快手 / 小红书）

第 3 步除了拖入本地文件，也可以把作品链接粘进输入框，点「获取音频」。三个平台的取法不同：

| 平台 | 链接形式 | 取到的音频 |
|---|---|---|
| 抖音 | `www.douyin.com/video/…`、`v.douyin.com/…` 短链、分享口令，或直接填作品 ID | 作品自带的**背景音乐**（`music.play_url`），本身是 mp3 |
| 快手 | `v.kuaishou.com/…` 短链、`www.kuaishou.com/short-video/…` | 整条视频的音轨（快手没有独立 BGM 文件） |
| 小红书 | `xhslink.com` / `xhslink.cn` 短链、`www.xiaohongshu.com/explore/…` | 整条视频的音轨 |

- 都不需要登录 Cookie。抖音是截获页面自己发出的作品详情请求；快手走**移动端分享页**（桌面版详情接口对未登录的浏览器一律要滑块验证）；小红书先访问一次首页拿访客 cookie，再从 `__INITIAL_STATE__` 里取视频地址。
- 快手和小红书拿到的是视频地址，用 PyAV 远程解码音轨直接转成 mp3（192 kbps），不会把整段视频存到磁盘。
- 抓到的 mp3 放在应用数据目录的 `online/` 下，之后和本地文件一样参与转谱、缓存与导出。

组件是可选的，不装不影响其它功能。安装只在**第 2 步**做：可以点「Playwright 组件」那一行的「安装」单独装，也可以在模型还没下完时勾上「一并安装」，让「下载全部模型」在模型下完后顺带装好（约 150 MB，装一次以后都能用）。第 3 步的「获取音频」只负责取音频，没装组件时会提示你去第 2 步安装，不会自己下载。装完会按 Playwright 的 `browsers.json` 核对内核版本，版本对不上时提示重装。

限制：抖音偶尔会要求人机验证，小红书分享链接有效期很短（过期会提示重新复制），快手部分作品要登录才能看；这几种情况都会直接报错，过一会儿再试或改用本地音频；macOS 12 及更早的系统会自动装兼容版本的 Playwright（新版自带的 node 在这些系统上缺 libc++ 符号，起不来）。

## 打包（macOS）

```bash
# 一次性准备构建环境
python3 -m venv .buildenv
.buildenv/bin/pip install pyinstaller PySide6-Essentials dmgbuild==1.6.7

# 生成/更新运行时下载清单（上传归档后执行）
.buildenv/bin/python packaging/make_manifest.py \
  --archive resources/runtime.tar.gz --platform macos \
  --url https://www.modelscope.cn/datasets/panghu01/jianpu-assistant-runtime/resolve/master/runtime-macos.tar.gz

# 打包 + 生成 DMG（图标与安装窗口背景会自动重新生成）
./packaging/build_mac.sh
```

产物在 `dist_lite/`：`简谱助手.app` 与 `简谱助手.dmg`。

也可以在 GitHub Actions 里手动跑 `Build macOS dmg`（默认 `macos-15-intel`，出 x86_64 包，和现有 `runtime-macos.tar.gz` 架构一致），产物会挂到滚动 Release `mac-latest`；打 `v*` tag 时则挂到该 tag 的 Release。

图标源文件是 `resources/icon.svg`（简谱数字 1 2 3 + 减时线 + 高音点），改完运行 `packaging/make_icon.py` 生成 `icon.icns` / `icon.ico` / `icon.png`；安装窗口的背景与布局在 `packaging/make_dmg_background.py` 与 `packaging/dmg_settings.py`。`dmgbuild` 用 1.6.x：2.0 依赖 macOS 13 才有的 `diskutil image`，在 macOS 12 上会失败。

打包后自检（不打开界面，直接输出运行环境与模型状态；加 `JIANPU_SELFTEST_PREPARE=1` 会真实走一遍下载安装）：

```bash
"dist_lite/简谱助手.app/Contents/MacOS/简谱助手" --selftest /tmp/selftest.json
cat /tmp/selftest.json
```

### 运行时归档怎么发

运行时归档（`resources/runtime.tar.gz`，295 MB）托管在魔搭（ModelScope）数据集仓库：

```text
数据集：https://www.modelscope.cn/datasets/panghu01/jianpu-assistant-runtime
下载地址：https://www.modelscope.cn/datasets/panghu01/jianpu-assistant-runtime/resolve/master/runtime-macos.tar.gz
```

重新上传（运行时代码有更新时）：

```bash
PYTHONPATH=/tmp/mslib .buildenv/bin/python packaging/upload_runtime_modelscope.py \
  --token <ModelScope 访问令牌> --file resources/runtime.tar.gz --name runtime-macos.tar.gz
```

清单支持多个镜像地址，程序按顺序尝试、失败自动切换；换源后记得重新生成清单并重新打包。

临时换下载源调试可以不重新打包，直接设环境变量：

```bash
JIANPU_RUNTIME_URL="https://your-cdn/runtime-macos.tar.gz" \
JIANPU_RUNTIME_SIZE=308986834 \
"dist_lite/简谱助手.app/Contents/MacOS/简谱助手"
```

## Windows 版

Windows 版与 macOS 版是同一份界面代码（`scripts/app.py`），四步引导、分离人声、同音合并、百分比进度与日志折叠完全一致；差别只在系统层面：字体用微软雅黑、任务栏图标取 exe 自带的 ico、安装方式换成安装向导（可建桌面快捷方式）。

exe 不能从 macOS 直接打包，需要在 Windows x64 环境构建：

1. 在 Windows 上运行 `packaging\build_windows.ps1`（不带参数）生成 `resources/runtime_win.zip`，上传到魔搭并用 `make_manifest.py --platform windows` 登记；
2. 将项目推送到 GitHub；
3. 在 Actions 中运行 `Build Windows package`（CI 用 `-SkipRuntime`，只打 exe，几分钟完成）；
4. 下载 `JianpuAssistant-Setup-x64.exe` 双击安装，或下载绿色版 zip 解压后运行 `JianpuAssistant.exe`（首次启动同样会下载运行时）。

安装包与 exe 的版本号、图标、安装向导侧边图都由 `packaging/build_windows.ps1` 自动生成，版本号唯一来源是 `src/jianpu/__init__.py` 的 `__version__`。

详细步骤见 `packaging/README-windows.md`。

## 支持的音频

MP3、WAV、M4A、AAC、FLAC。

## 说明

- 全部在本地运行，音频不会上传到任何服务器。
- 源码为简谱助手独立实现，仅调用公开的上游模型，不依赖其他桌面项目源码。
- 首次下载运行环境与模型需要联网，之后可完全离线使用。
- 模型下载源顺序：魔搭（ModelScope）→ HF 镜像 → 上游原站；单个源 20 秒内下不到 3% 会自动切换下一个。
- 转谱由 AI 模型完成，复杂编曲可能存在识别误差，建议导入打谱软件后再人工校对。

## 项目结构

- `scripts/app.py` — 界面、运行时下载与主流程
- `src/jianpu/` — 模型管理、分析流程、MusicXML 导出与在线音频获取（`online.py`）
- `packaging/jianpu_lite.spec` — macOS 瘦身版打包配置
- `packaging/jianpu_win.spec` — Windows 瘦身版打包配置
- `packaging/build_mac.sh` — macOS 打包 + DMG
- `packaging/build_windows.ps1` — Windows 打包 + 安装程序
- `packaging/make_win_wizard.py` — Windows 安装向导侧边图
- `packaging/make_win_version.py` — exe 版本资源（版本号取自 `src/jianpu/__init__.py`）
- `packaging/make_manifest.py` — 生成运行时下载清单
- `packaging/upload_runtime.sh` — 上传运行时到 GitHub Releases
- `.github/workflows/build-windows.yml` — Windows 自动构建
- `简谱助手.dmg` — macOS 安装包（38 MB）
