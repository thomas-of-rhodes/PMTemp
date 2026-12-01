# Copy the committed PMTemp code to a PMT Pi and (re)install the service.
# Usage (from the PMTemp folder, VPN connected):
#   .\deploy.ps1                 # deploys to pp018-pmt
#   .\deploy.ps1 -Target 2-2-2-12.pikpak007.leapautomation.com
# Only committed files are sent (git archive), so commit first.
param([string]$Target = "pp018-pmt")
$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$dirty = git -C $root status --porcelain
if ($dirty) { Write-Warning "You have uncommitted changes; they will NOT be deployed." }

$commit = git -C $root rev-parse --short HEAD
$date = git -C $root log -1 --format=%cd --date=format:"%Y-%m-%d %H:%M"
$tar = Join-Path $env:TEMP "pmtemp-$commit.tar"
git -C $root archive --format=tar -o $tar HEAD

Write-Host "Copying $commit to $Target ..."
scp $tar "${Target}:/tmp/pmtemp.tar"

Write-Host "Installing on $Target (you may be asked for the sudo password) ..."
ssh -t $Target "mkdir -p ~/PMTemp && tar -xf /tmp/pmtemp.tar -C ~/PMTemp && echo '$commit $date' > ~/PMTemp/VERSION && rm /tmp/pmtemp.tar && sudo bash ~/PMTemp/install.sh"
Remove-Item $tar
