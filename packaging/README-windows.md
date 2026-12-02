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
https://github.com/frank1569/audio_to_musicxml/releases/download/win-latest/JianpuAssistant-windows-x64.zip
```

也可以在 Actions 页面下载 artifact `JianpuAssistant-windows-x64`（保留 14 天）。

解压后运行 `JianpuAssistant\JianpuAssistant.exe` 即可。

打 `v` 开头的 tag 也会触发构建，并自动把 zip 挂到该 tag 的 Release 上。

## 运行时分发

`resources/runtime_manifest.json` 的 `windows` 条目决定下载地址与校验值：

```json
"windows": {
  "name": "runtime_win.zip",
  "size": 812345678,
  "sha256": "…",
  "urls": ["https://…/runtime_win.zip"]
}
```

- 默认地址是 GitHub Release `runtime-win-v1` 的资源。
- 想换成国内更快的魔搭：给仓库配置 secret `MODELSCOPE_TOKEN`，运行时任务会额外上传一份；
  再把仓库变量 `WINDOWS_RUNTIME_URLS` 设为魔搭地址（可逗号分隔多个，按顺序回退），下次
  `rebuild_runtime` 时清单就会优先写魔搭链接。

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
```

## 首次启动流程

1. 第 1 步点「下载并安装运行环境」→ 解压到 `%LOCALAPPDATA%\JianpuAssistant\runtime`。
2. 第 2 步分别下载谱面分析模型（SheetSage2 + MERT）与节拍模型（Beat This!）。
3. 第 3 步选择音频，可调「解析线程」（默认按物理核数）。
4. 第 4 步导出 MusicXML。

## 注意事项

- CPU 版 PyTorch，Intel/AMD 都能跑；4 分钟音频在四核笔记本上约 5–10 分钟。
- 建议先用 20–30 秒短音频验证链路。
- 音频与模型全部本地处理，不上传服务器。
- SheetSage2 / MERT 权重为 CC BY-NC 4.0，当前版本仅供非商业使用。
- 删除 `%LOCALAPPDATA%\JianpuAssistant` 会连模型和运行时一起清掉。
