# Windows version of scripts/deploy. Run from your PC: deploys the plugin to your Hermes host.
# Works in Windows PowerShell 5.1 and PowerShell 7; needs the OpenSSH client (ssh.exe), which
# ships with Windows 10/11.
#
#   scripts\deploy.cmd              deploy origin/main (merge your PR first)
#   scripts\deploy.cmd <ref>        deploy a branch/tag/commit, e.g. origin/my-branch
#   scripts\deploy.cmd --rollback   undo the last deploy (running it twice redoes it)
#   scripts\deploy.cmd --status     what's deployed, recent deploys, gateway state
#   scripts\deploy.cmd --setup      one-time: make the host's plugin folder a git clone (see setup-droplet.sh)
#
# deploy.cmd just runs this file with -ExecutionPolicy Bypass; `.\scripts\deploy.ps1 --status`
# works too if your execution policy allows local scripts.
#
# Where to deploy (an ssh destination: user@host or a ~/.ssh/config alias), first found wins:
#   1. $env:HERMES_DEPLOY_TARGET
#   2. the first non-comment line of .deploy-target in the repo root (gitignored, so it stays local)
# Optional: $env:HERMES_PLUGIN_DIR, the plugin path on the host relative to its home
# (default .hermes/plugins/reasoning_recall).

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$targetFile = Join-Path $repoRoot '.deploy-target'

$target = $env:HERMES_DEPLOY_TARGET
if (-not $target -and (Test-Path -LiteralPath $targetFile)) {
    $target = Get-Content -LiteralPath $targetFile |
        ForEach-Object { $_.Trim() } |
        Where-Object { $_ -and -not $_.StartsWith('#') } |
        Select-Object -First 1
}
if (-not $target) {
    [Console]::Error.WriteLine("deploy: no target. Put your ssh destination (e.g. user@host) in $targetFile,")
    [Console]::Error.WriteLine("        or set HERMES_DEPLOY_TARGET.")
    exit 1
}

# Quote a value for the remote bash command line: wrap in single quotes, escape inner ones.
function ConvertTo-BashArg([string]$s) { "'" + ($s -replace "'", "'\''") + "'" }

if ($args.Count -gt 0 -and $args[0] -eq '--setup') {
    # Send the setup script base64-encoded on the command line rather than over stdin: Windows
    # PowerShell's pipe to native programs can add CRLFs or change the encoding.
    $script = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'setup-droplet.sh')) -replace "`r`n", "`n"
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($script))
    & ssh $target "echo $b64 | base64 -d | bash"
    exit $LASTEXITCODE
}

$remoteDir = if ($env:HERMES_PLUGIN_DIR) { $env:HERMES_PLUGIN_DIR } else { '.hermes/plugins/reasoning_recall' }
$remoteCmd = 'bash ' + (ConvertTo-BashArg "$remoteDir/scripts/deploy-remote.sh")
foreach ($a in $args) { $remoteCmd += ' ' + (ConvertTo-BashArg "$a") }
& ssh $target $remoteCmd
exit $LASTEXITCODE
