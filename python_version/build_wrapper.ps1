# Build script for Windows (PowerShell)
# Requirements: Visual Studio with MSVC compiler, FTDI D2XX library

Write-Host "Building FT2232H Wrapper for Windows..." -ForegroundColor Cyan
Write-Host ""

# Set FTDI paths (modify these to match your installation)
$FTDI_INCLUDE = "C:\Users\DELL\Downloads\CDM-v2.12.36.20-WHQL-Certified"
$FTDI_LIB = "C:\Users\DELL\Downloads\CDM-v2.12.36.20-WHQL-Certified\amd64"

# Check if paths exist
if (-not (Test-Path "$FTDI_INCLUDE\ftd2xx.h")) {
    Write-Host "ERROR: FTDI header not found at $FTDI_INCLUDE" -ForegroundColor Red
    Write-Host "Please download D2XX from https://ftdichip.com/drivers/d2xx-drivers/" -ForegroundColor Yellow
    Write-Host "and update FTDI_INCLUDE path in this script" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "Press Enter to exit"
    exit 1
}

if (-not (Test-Path "$FTDI_LIB\ftd2xx.lib")) {
    Write-Host "ERROR: FTDI library not found at $FTDI_LIB" -ForegroundColor Red
    Write-Host "Please check FTDI_LIB path in this script" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "Press Enter to exit"
    exit 1
}

# Try to find Visual Studio tools
Write-Host "Looking for Visual Studio..." -ForegroundColor Yellow

# Common VS installation paths
$vsPaths = @(
    "D:\softwares\visual_studio1\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files (x86)\Microsoft Visual Studio\2019\Community\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files (x86)\Microsoft Visual Studio\2019\Professional\VC\Auxiliary\Build\vcvars64.bat"
)

$vcvarsPath = $null
foreach ($path in $vsPaths) {
    if (Test-Path $path) {
        $vcvarsPath = $path
        Write-Host "Found Visual Studio at: $path" -ForegroundColor Green
        break
    }
}

if (-not $vcvarsPath) {
    Write-Host "ERROR: Visual Studio not found!" -ForegroundColor Red
    Write-Host "Please install Visual Studio with C++ tools from:" -ForegroundColor Yellow
    Write-Host "https://visualstudio.microsoft.com/downloads/" -ForegroundColor Yellow
    Write-Host ""
    Read-Host "Press Enter to exit"
    exit 1
}

# Create a temporary batch file to compile
$tempBat = "temp_compile.bat"
@"
@echo off
call "$vcvarsPath"
cl /LD /O2 /MD ft2232_wrapper.c /I"$FTDI_INCLUDE" /link "$FTDI_LIB\ftd2xx.lib" /OUT:ft2232_wrapper.dll
"@ | Out-File -FilePath $tempBat -Encoding ASCII

# Run the batch file
Write-Host ""
Write-Host "Compiling..." -ForegroundColor Yellow
& cmd.exe /c $tempBat

# Check if compilation succeeded
if (Test-Path "ft2232_wrapper.dll") {
    Write-Host ""
    Write-Host "Build successful! Created ft2232_wrapper.dll" -ForegroundColor Green
    Write-Host ""
    Write-Host "Remember to copy ftd2xx.dll to the same directory or add it to PATH" -ForegroundColor Yellow
    
    # Clean up temporary files
    Remove-Item -Path $tempBat -ErrorAction SilentlyContinue
    Remove-Item -Path "*.obj" -ErrorAction SilentlyContinue
    Remove-Item -Path "*.exp" -ErrorAction SilentlyContinue
    Remove-Item -Path "*.lib" -ErrorAction SilentlyContinue
} else {
    Write-Host ""
    Write-Host "Build failed! Please check the errors above." -ForegroundColor Red
    Remove-Item -Path $tempBat -ErrorAction SilentlyContinue
}

Write-Host ""
Read-Host "Press Enter to exit"

