param(
  [switch]$SkipRuntime,
  [switch]$RuntimeOnly,
  [string]$RuntimeUrls = "",
  [string]$PythonVersion = "3.12.10",
  [string]$PipIndex = "https://pypi.org/simple"
)

$ErrorActionPreference = "Stop"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
# 脚本里的中文输出靠 UTF-8 传给父进程，否则 Windows 控制台会用 cp1252 解码
$env:PYTHONIOENCODING = "utf-8"

$root = Split-Path -Parent $PSScriptRoot
$work = Join-Path $root "build_windows"
$runtime = Join-Path $work "runtime"
$resources = Join-Path $root "resources"
$dist = Join-Path $work "dist"
$release = Join-Path $root "release_windows"
$runtimeZip = Join-Path $resources "runtime_win.zip"

if ($SkipRuntime) {
  Write-Host "==> Skipping runtime build (runtime_win.zip is downloaded on first run)"
}
else {
  Write-Host "==> Preparing Windows embedded runtime (Python $PythonVersion)"
  if (Test-Path $work) { Remove-Item $work -Recurse -Force }
  New-Item -ItemType Directory -Force -Path $runtime, $resources | Out-Null

  $embedZip = Join-Path $work "python-embed.zip"
  $embedUrl = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
  Invoke-WebRequest -Uri $embedUrl -OutFile $embedZip
  Expand-Archive -Path $embedZip -DestinationPath $runtime -Force

  $shortVersion = ($PythonVersion -replace '^(\d+)\.(\d+).*', '$1$2')
  $pth = Join-Path $runtime "python$shortVersion._pth"
  if (-not (Test-Path $pth)) {
    throw "Cannot find python$shortVersion._pth in embedded runtime"
  }
  $pthLines = Get-Content $pth
  $pthLines = $pthLines | ForEach-Object {
    if ($_ -match '^#import site') { 'import site' } else { $_ }
  }
  if ($pthLines -notcontains 'Lib\site-packages') { $pthLines += 'Lib\site-packages' }
  if ($pthLines -notcontains 'import site') { $pthLines += 'import site' }
  Set-Content -Path $pth -Value $pthLines -Encoding ASCII

  $python = Join-Path $runtime "python.exe"
  $getPip = Join-Path $work "get-pip.py"
  Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPip
  & $python $getPip --no-warn-script-location

  Write-Host "==> Installing CPU PyTorch"
  & $python -m pip install --no-warn-script-location --retries 5 --timeout 120 `
    --index-url https://download.pytorch.org/whl/cpu `
    "torch==2.6.0" "torchaudio==2.6.0"

  Write-Host "==> Installing transcription dependencies"
  & $python -m pip install --no-warn-script-location --retries 5 --timeout 120 --index-url $PipIndex `
    "numpy==1.26.4" `
    "scipy==1.13.1" `
    "transformers==4.57.6" `
    "huggingface-hub==0.36.2" `
    "safetensors==0.8.0" `
    "accelerate" `
    "sentencepiece" `
    "einops" `
    "regex" `
    "tqdm" `
    "mir-eval" `
    "beat-this==1.1.0" `
    "soxr" `
    "pretty-midi" `
    "mido" `
    "pydantic" `
    "av" `
    "psutil" `
    "sounddevice" `
    "qrcode" `
    "imageio-ffmpeg"

  Write-Host "==> Smoke test runtime"
  & $python -c "import torch, transformers, av, scipy, psutil; print('torch', torch.__version__, 'transformers', transformers.__version__, 'av', av.__version__)"
  if ($LASTEXITCODE -ne 0) { throw "runtime smoke test failed" }

  Write-Host "==> Packing runtime_win.zip"
  if (Test-Path $runtimeZip) { Remove-Item $runtimeZip -Force }
  # .NET 的压缩比 Compress-Archive 快很多，也更适合上千个文件
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  [System.IO.Compression.ZipFile]::CreateFromDirectory(
    $runtime, $runtimeZip, [System.IO.Compression.CompressionLevel]::Optimal, $false)

  $size = (Get-Item $runtimeZip).Length
  $sha = (Get-FileHash -Path $runtimeZip -Algorithm SHA256).Hash.ToLower()

  $urls = @()
  if ($RuntimeUrls) {
    $urls = $RuntimeUrls -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }
  }
  if ($urls.Count -eq 0) {
    $repo = $env:GITHUB_REPOSITORY
    if (-not $repo) { $repo = "frank1569/audio_to_musicxml" }
    # 主源走魔搭（国内直连，不会像 GitHub 那样超时），GitHub Release 仅作兜底
    $urls = @(
      "https://www.modelscope.cn/datasets/panghu01/jianpu-assistant-runtime/resolve/master/runtime_win.zip",
      "https://github.com/$repo/releases/download/runtime-win-v1/runtime_win.zip"
    )
  }

  $entry = [ordered]@{
    name   = "runtime_win.zip"
    size   = $size
    sha256 = $sha
    urls   = $urls
  }
  $entryPath = Join-Path $root "windows_runtime_entry.json"
  $entry | ConvertTo-Json -Depth 5 | Set-Content -Path $entryPath -Encoding UTF8

  Write-Host ("RUNTIME_SIZE=" + $size)
  Write-Host ("RUNTIME_SHA256=" + $sha)
  Write-Host ("RUNTIME_ZIP=" + $runtimeZip)
  Write-Host ("RUNTIME_ENTRY=" + $entryPath)
  Write-Host ("压缩后 {0:N1} MB" -f ($size / 1MB))
}

if ($RuntimeOnly) {
  Write-Host "==> RuntimeOnly, skip app packaging"
  exit 0
}

Write-Host "==> Building PyInstaller app"
New-Item -ItemType Directory -Force -Path $work, $dist, $release | Out-Null
$buildVenv = Join-Path $work "buildvenv"
$buildPython = Join-Path $buildVenv "Scripts\python.exe"
if (-not (Test-Path $buildPython)) {
  & python -m venv $buildVenv
}
# 只要 Essentials：Addons / WebEngine 等 170MB 依赖用不上，还会拖慢构建、拉高失败率
& $buildPython -m pip install --no-warn-script-location --retries 5 --timeout 120 `
  --index-url $PipIndex "pyinstaller" "PySide6-Essentials==6.8.3"

# 图标与安装向导图：源文件改了才重画，避免每次构建都跑一遍 Qt
$env:PYTHONIOENCODING = "utf-8"
$iconSvg = Join-Path $resources "icon.svg"
$iconIco = Join-Path $resources "icon.ico"
$needIcons = (-not (Test-Path $iconIco)) -or
  ((Test-Path $iconSvg) -and ((Get-Item $iconSvg).LastWriteTime -gt (Get-Item $iconIco).LastWriteTime))
if ($needIcons) {
  Write-Host "==> Regenerating icons"
  & $buildPython (Join-Path $PSScriptRoot "make_icon.py")
  # 图标已经提交进仓库，重画失败不影响出包，别让整条流水线挂在这
  if ($LASTEXITCODE -ne 0) {
    if (Test-Path $iconIco) {
      Write-Warning "icon regeneration failed, using the committed icon.ico"
    } else {
      throw "icon generation failed and no icon.ico in repo"
    }
  }
}
if (-not (Test-Path (Join-Path $resources "win-wizard.bmp"))) {
  Write-Host "==> Generating installer wizard image"
  & $buildPython (Join-Path $PSScriptRoot "make_win_wizard.py")
  if ($LASTEXITCODE -ne 0) { throw "wizard image generation failed" }
}

# exe 的文件属性版本号与安装包版本号都取自 src\jianpu\__init__.py
$versionOut = & $buildPython (Join-Path $PSScriptRoot "make_win_version.py")
if ($LASTEXITCODE -ne 0) { throw "version resource generation failed" }
$appVersion = ($versionOut | Select-String -Pattern '^VERSION=' | Select-Object -First 1).ToString().Split('=')[1]
if (-not $appVersion) { throw "cannot read app version" }
Write-Host "==> App version $appVersion"

$spec = Join-Path $root "packaging\jianpu_win.spec"
& $buildPython -m PyInstaller $spec `
  --distpath $dist `
  --workpath (Join-Path $work "pyinstaller") `
  --noconfirm

$appDir = Join-Path $dist "JianpuAssistant"
if (-not (Test-Path $appDir)) { throw "PyInstaller output missing: $appDir" }

$releaseApp = Join-Path $release "JianpuAssistant"
if (Test-Path $releaseApp) { Remove-Item $releaseApp -Recurse -Force }
Copy-Item -Path $appDir -Destination $releaseApp -Recurse -Force

$releaseZip = Join-Path $release "JianpuAssistant-windows-x64.zip"
if (Test-Path $releaseZip) { Remove-Item $releaseZip -Force }
Compress-Archive -Path $releaseApp -DestinationPath $releaseZip -CompressionLevel Optimal

Write-Host "==> Building single-file installer (Inno Setup)"
$iscc = $null
foreach ($base in @(${env:ProgramFiles(x86)}, $env:ProgramFiles)) {
  if (-not $base) { continue }
  $cand = Join-Path $base "Inno Setup 6\ISCC.exe"
  if (Test-Path $cand) { $iscc = $cand; break }
}
if ($iscc) {
  $iss = Join-Path $PSScriptRoot "windows_installer.iss"
  & $iscc "/DMyAppVersion=$appVersion" $iss
  if ($LASTEXITCODE -ne 0) { throw "Inno Setup compile failed (exit $LASTEXITCODE)" }
  $setupExe = Join-Path $release "JianpuAssistant-Setup-x64.exe"
  if (-not (Test-Path $setupExe)) { throw "Installer output missing: $setupExe" }
  Write-Host ("SETUP_SIZE=" + (Get-Item $setupExe).Length)
}
else {
  Write-Warning "ISCC.exe not found; skipped installer. Install Inno Setup 6 to produce Setup.exe."
}

Write-Host "==> Done"
Write-Host "EXE: $releaseApp\JianpuAssistant.exe"
Write-Host "ZIP: $releaseZip"
Write-Host ("ZIP_SIZE=" + (Get-Item $releaseZip).Length)
if (Test-Path (Join-Path $release "JianpuAssistant-Setup-x64.exe")) {
  Write-Host "SETUP: $(Join-Path $release 'JianpuAssistant-Setup-x64.exe')"
}
