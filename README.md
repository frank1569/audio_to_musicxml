# 漫漫弹

音频转谱工作台。选择一首歌曲，自动提取主旋律并导出 MusicXML 乐谱文件，可用 MuseScore、Finale、Dorico 等打谱软件打开。

## 使用

1. 打开 `漫漫弹.dmg`，把「漫漫弹」拖进「应用程序」。
2. 首次启动时，程序会自动安装运行环境（约 1–2 分钟，只需一次）。
3. 接着下载转谱模型：谱面分析模型（约 2.6 GB）与节拍分析模型（约 77 MB）。界面会实时显示下载进度。
4. 模型就绪后，选择音频文件，可调整 BPM 与拍号，点击「开始转谱」。转换过程分两阶段显示进度。
5. 完成后点击「打开结果文件夹」即可拿到 `.musicxml` 文件。

模型和运行环境存放在 `~/Library/Application Support/ManManTan/`，卸载时删除该目录即可清理全部数据。

## Windows 测试版

Windows 版使用同一套 SheetSage2 / MERT 转谱流程，当前仅供测试。  
Windows exe 不能从 macOS 直接打包，需要在 Windows x64 环境构建：

1. 将项目推送到 GitHub；
2. 在 Actions 中运行 `Build Windows exe`；
3. 下载 artifact `ManManTan-windows-x64`；
4. 解压后运行 `ManManTan.exe`。

详细步骤见 `packaging/README-windows.md`。

## 支持的音频

MP3、WAV、M4A、AAC、FLAC。

## 说明

- 全部在本地运行，音频不会上传到任何服务器。
- 源码为漫漫弹独立实现，仅调用公开的上游模型，不依赖其他桌面项目源码。
- 首次下载模型需要联网，之后可完全离线使用。
- 转谱由 AI 模型完成，复杂编曲可能存在识别误差，建议导入打谱软件后再人工校对。

## 项目结构

- `scripts/app.py` — 漫漫弹界面与主流程
- `src/manmantan/` — 独立的模型管理、分析流程与 MusicXML 导出模块
- `packaging/manmantan.spec` — Mac 打包配置
- `packaging/manmantan_win.spec` — Windows 打包配置
- `packaging/build_windows.ps1` — Windows 嵌入式运行时与 exe 构建脚本
- `.github/workflows/build-windows.yml` — GitHub Actions 自动构建配置
- `漫漫弹.dmg` — Mac 安装包
