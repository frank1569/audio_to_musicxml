# Windows exe 打包说明

Windows 版不能在 macOS 上直接交叉编译。打包需要在 Windows x64 环境执行，推荐用 GitHub Actions。

## 方式一：GitHub Actions

1. 把 `/Users/kim/github/manmantan` 目录初始化为 Git 仓库并推送到你的 GitHub 仓库。
2. 推送后，在仓库的 Actions 页面找到 `Build Windows exe`。
3. 点击 `Run workflow`。
4. 构建完成后下载 artifact：

```text
ManManTan-windows-x64
```

artifact 中包含：

```text
ManManTan/
  ManManTan.exe
  _internal/
    runtime_win.zip
    src/manmantan/...
ManManTan-windows-x64.zip
```

解压后运行：

```text
ManManTan.exe
```

也可以给仓库打 `v` 开头的 tag 触发构建：

```bash
git tag v1.0.0-win
git push origin v1.0.0-win
```

## 方式二：Windows 本机打包

在 Windows x64 机器、Python 3.12 环境下执行：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

产物目录：

```text
release_windows/ManManTan/ManManTan.exe
release_windows/ManManTan-windows-x64.zip
```

## 首次启动流程

1. 程序自动解压嵌入式 Python 运行时到：

```text
%LOCALAPPDATA%\ManManTan\runtime
```

2. 点击“下载模型”下载 SheetSage2 / MERT 和 Beat This!。
3. 模型就绪后选择音频转谱，导出 MusicXML。

## 注意事项

- 当前 Windows 运行时使用 CPU 版 PyTorch，兼容优先，速度可能较慢。
- 测试建议先用 20–30 秒短音频。
- 音频和模型都只在本地处理，不会上传服务器。
- SheetSage2 / MERT 权重为 CC BY-NC 4.0，当前版本仅供非商业测试。
- 如果删除 `%LOCALAPPDATA%\ManManTan`，会同时删除已下载模型和运行环境。
