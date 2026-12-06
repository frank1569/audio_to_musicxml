# Windows 版打包说明

Windows 版不能在 macOS 上交叉编译，统一用 GitHub Actions 构建（仓库：`frank1569/audio_to_musicxml`）。

## 结构

和 macOS 版一致，采用「小安装包 + 首启下载运行环境」：

| 内容 | 体积 | 说明 |
|---|---|---|
| `JianpuAssistant.exe` + `_internal` | 约 60–80 MB | 只有界面与业务代码 |
| `runtime_win.zip` | 约 0.8–1.2 GB | 嵌入式 Python + torch CPU + 依赖，首次启动下载 |
| 模型 | 约 2.8 GB | 第 2 步从魔搭下载 |

## 用 Actions 打包

1. 打开仓库 Actions → `Build Windows package` → `Run workflow`。
2. 只改了界面/代码（大多数情况）：`rebuild_runtime` 不勾，直接运行。
3. 改了运行时依赖（torch / transformers / 新增 pip 包）：勾上 `rebuild_runtime`，会先重建
   `runtime_win.zip` 上传到 Release 的 `runtime-win-v1`，并把大小与 sha256 合进清单再打 exe。

构建完成后可以直接从滚动 Release 下载（推荐）：

```text
https://github.com/frank1569/audio_to_musicxml/releases/download/win-latest/JianpuAssistant-Setup-x64.exe
https://github.com/frank1569/audio_to_musicxml/releases/download/win-latest/JianpuAssistant-windows-x64.zip
```

- `JianpuAssistant-Setup-x64.exe`：单文件安装程序（Inno Setup），双击装到
  `C:\Program Files\JianpuAssistant`，自动建开始菜单/桌面快捷方式，带卸载项。
  安装向导的图标与侧边图跟应用一致（`resources/icon.ico`、`resources/win-wizard.bmp`）。
- `JianpuAssistant-windows-x64.zip`：绿色版，解压后运行 `JianpuAssistant\JianpuAssistant.exe`。

## 版本号与图标

版本号唯一来源是 `src/jianpu/__init__.py` 的 `__version__`。`build_windows.ps1` 会调用
`packaging/make_win_version.py` 生成 exe 的版本资源（文件属性里可见），并用同一个值
`/DMyAppVersion=…` 传给 Inno Setup，所以安装包、exe、卸载项三处不会出现版本不一致。

图标源文件是 `resources/icon.svg`。`icon.ico` 过期时构建脚本会用 `make_icon.py` 重新生成；
安装向导侧边图由 `make_win_wizard.py` 生成（缺文件时才跑）。

也可以在 Actions 页面下载 artifact `JianpuAssistant-windows-x64`（保留 14 天）。

打 `v` 开头的 tag 也会触发构建，并自动把两个产物挂到该 tag 的 Release 上。

## 运行时分发

`resources/runtime_manifest.json` 的 `windows` 条目决定下载地址与校验值：

```json
"windows": {
  "name": "runtime_win.zip",
  "size": 812345678,
  "sha256": "…",
  "urls": [
    "https://www.modelscope.cn/datasets/panghu01/jianpu-assistant-runtime/resolve/master/runtime_win.zip",
    "https://github.com/…/releases/download/runtime-win-v1/runtime_win.zip"
  ]
}
```

- 主源走魔搭（`panghu01/jianpu-assistant-runtime`，国内直连，不会像 GitHub 那样超时），
  GitHub Release 只作兜底；程序按 `urls` 顺序回退，任一源 404/超时都会自动换下一个。
- `rebuild_runtime` 时，CI 重建完 `runtime_win.zip` 会先传 GitHub Release，再用仓库 secret
  `MODELSCOPE_TOKEN` 镜像到魔搭数据集（`--namespace panghu01`）。该步骤失败不会中断构建，
  只是魔搭源暂时不可用。
- 想临时换源：给仓库变量 `WINDOWS_RUNTIME_URLS` 填逗号分隔的地址，会覆盖默认顺序。

## 本机打包（可选）

Windows x64 + Python 3.12：

```powershell
# 只打 exe（运行时已存在或稍后下载）
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1 -SkipRuntime

# 连运行时一起重建
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1 -RuntimeOnly
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1 -SkipRuntime
```

产物：

```text
resources/runtime_win.zip
windows_runtime_entry.json
release_windows/JianpuAssistant/JianpuAssistant.exe
release_windows/JianpuAssistant-windows-x64.zip
release_windows/JianpuAssistant-Setup-x64.exe
```

本机要生成安装包，需先装 [Inno Setup 6](https://jrsoftware.org/isinfo.php)（`choco install innosetup`）；
没装时脚本会跳过安装包、只出 zip。

## 首次启动流程

1. 第 1 步点「下载并安装运行环境」→ 解压到 `%LOCALAPPDATA%\JianpuAssistant\runtime`。
2. 第 2 步分别下载谱面分析模型（SheetSage2 + MERT）与节拍模型（Beat This!）。
3. 第 3 步选择音频，可调「解析线程」（默认按物理核数）；「分析缓存」一栏会显示当前曲子是否已分析过，可一键清除后重新分析。
   也可以把抖音链接粘到「或粘贴抖音链接 / 作品 ID」里点「获取音频」，直接从视频里取 BGM。
   这需要先在第 2 步装「Playwright 组件」（约 150 MB，可选，不装不影响本地文件转谱）：点该行的「安装」单独装，或在模型没下完时勾「一并安装」让「下载全部模型」顺带装好。
   勾选「分离人声后再转谱」会先分离人声，再用人声轨与原始混音各转一次谱并合并，旋律更干净但耗时约翻倍；
   该功能需要第 2 步额外下载人声分离模型（约 334 MB，可选）。
   「同音合并成长音」把首尾相接的同音并成长音，只影响导出、不用重新分析。
   运行日志默认折叠成一行，展开后显示完整输出。
4. 第 4 步导出 MusicXML，转谱过程中显示百分比与「还需约 X 分 X 秒」。

## 注意事项

- CPU 版 PyTorch，Intel/AMD 都能跑；4 分钟音频在四核笔记本上约 5–10 分钟。
- 建议先用 20–30 秒短音频验证链路。
- 音频与模型全部本地处理，不上传服务器。
- SheetSage2 / MERT 权重为 CC BY-NC 4.0，当前版本仅供非商业使用。
- 删除 `%LOCALAPPDATA%\JianpuAssistant` 会连模型和运行时一起清掉。
