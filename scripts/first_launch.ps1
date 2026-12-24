# first_launch.ps1 - one-time Isaac Sim bring-up for isaac-mcp.
#
# Running this script ACCEPTS the NVIDIA Omniverse License Agreement
# (https://docs.omniverse.nvidia.com/platform/latest/common/NVIDIA_Omniverse_License_Agreement.html)
# and records that in .isaac-eula-accepted. Do not run it if you do not accept those terms.
#
# It then proves the install: Isaac Sim runs headless, drops a box, and moves both robot
# twins (tests/test_live_isaac.py). Needs about 8 GB of free GPU memory. The very first
# launch can take several minutes while Isaac builds its caches.

$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$marker = Join-Path $repo ".isaac-eula-accepted"
if (-not (Test-Path $marker)) {
    "NVIDIA license accepted by running first_launch.ps1 on $(Get-Date -Format s)" |
        Set-Content -Path $marker -Encoding ascii
}

$env:ISAAC_LIVE = "1"
uv run pytest tests/test_live_isaac.py -s --no-cov
exit $LASTEXITCODE
