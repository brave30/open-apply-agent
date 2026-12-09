# Run from ordinary PowerShell with internet access and Python 3.12 installed.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with $LASTEXITCODE" }
}
# Use native PyTorch kernels on Windows; the optional Liger build requires Triton.
$env:USE_HUB_KERNELS = 'NO'
$env:HF_HOME = Join-Path (Get-Location) "artifacts\hf-training-cache"
$env:APPLYPILOT_BROWSER_CHANNEL = "chrome"
$python = ".venv-training\Scripts\python.exe"
if (!(Test-Path $python)) {
    Invoke-Checked "py" @("-3.12", "-m", "venv", ".venv-training")
}
Invoke-Checked $python @("-m", "pip", "install", "torch", "--index-url", "https://download.pytorch.org/whl/cu128")
Invoke-Checked $python @("-m", "pip", "install", "-e", ".[training]")
Invoke-Checked $python @("-c", "import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name())")
$trial = Join-Path "artifacts/specialist-pilot" ("trial-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
$common = @("-m", "auto_apply.pilot_training")
foreach ($name in @("verifier", "warmup")) {
    Invoke-Checked $python ($common + @("sft", "artifacts/specialist-pilot/$name.jsonl", "$trial/$name", "--max-steps", "1"))
}
Invoke-Checked $python ($common + @("grpo", "artifacts/specialist-pilot/actions.jsonl", "$trial/computer", "--warmup-adapter", "$trial/warmup", "--max-steps", "1"))
