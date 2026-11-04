# build_start_srv.ps1 — пересборка start_srv.exe из scripts\StartSrv.cs
# Использование: .\scripts\build_start_srv.ps1

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $PSScriptRoot "StartSrv.cs"
$output = Join-Path $root "start_srv.exe"

$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) {
    $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
if (-not (Test-Path $csc)) {
    throw "Не найден csc.exe (.NET Framework 4.x)"
}

& $csc /nologo /codepage:65001 /target:exe /out:"$output" "$source"
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe завершился с кодом $LASTEXITCODE"
}

Write-Host "[build_start_srv] готово: $output"
