param(
  [string]$PythonVersion = "3.12.10",
  [string]$PipIndex = "https://mirrors.cloud.tencent.com/pypi/simple/"
)

$ErrorActionPreference = "Stop"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"

$root = Split-Path -Parent $PSScriptRoot
$work = Join-Path $root "build_windows"
$runtime = Join-Path $work "runtime"
$resources = Join-Path $root "resources"
$dist = Join-Path $work "dist"
$release = Join-Path $root "release_windows"

Write-Host "==> Preparing Windows embedded runtime"
if (Test-Path $work) { Remove-Item $work -Recurse -Force }
New-Item -ItemType Directory -Force -Path $runtime, $resources, $dist, $release | Out-Null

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
& $python -m pip install --no-warn-script-location `
  --index-url https://download.pytorch.org/whl/cpu `
  "torch==2.6.0" "torchaudio==2.6.0"

Write-Host "==> Installing transcription dependencies"
& $python -m pip install --no-warn-script-location --index-url $PipIndex `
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
  "sounddevice" `
  "qrcode" `
  "imageio-ffmpeg"

$runtimeZip = Join-Path $resources "runtime_win.zip"
if (Test-Path $runtimeZip) { Remove-Item $runtimeZip -Force }
Compress-Archive -Path (Join-Path $runtime '*') -DestinationPath $runtimeZip -CompressionLevel Optimal

Write-Host "==> Building PyInstaller app"
$buildVenv = Join-Path $work "buildvenv"
& python -m venv $buildVenv
$buildPython = Join-Path $buildVenv "Scripts\python.exe"
& $buildPython -m pip install --no-warn-script-location --index-url $PipIndex pyinstaller PySide6

$spec = Join-Path $root "packaging\manmantan_win.spec"
& $buildPython -m PyInstaller $spec `
  --distpath $dist `
  --workpath (Join-Path $work "pyinstaller") `
  --noconfirm

$appDir = Join-Path $dist "ManManTan"
$releaseApp = Join-Path $release "ManManTan"
if (Test-Path $releaseApp) { Remove-Item $releaseApp -Recurse -Force }
Copy-Item -Path $appDir -Destination $releaseApp -Recurse -Force

$releaseZip = Join-Path $release "ManManTan-windows-x64.zip"
if (Test-Path $releaseZip) { Remove-Item $releaseZip -Force }
Compress-Archive -Path $releaseApp -DestinationPath $releaseZip -CompressionLevel Optimal

Write-Host "==> Done"
Write-Host "EXE: $releaseApp\ManManTan.exe"
Write-Host "ZIP: $releaseZip"
