# A pre-release goes over the real app, on a real person's data. Refuse one whose database is newer than the release's: once it has
# upgraded the data, the release can't open it again. For prerelease.refuse; its last line is the reason.
#   pwsh -NoProfile -File refuse-schema.ps1 [-Schemas app/schemas]
param([string]$Schemas = 'app/schemas')
$tag = "v$env:PIPELINE_BASE_VERSION"
$highest = { param($at) $n = @(git ls-tree -r --name-only $at -- $Schemas | ForEach-Object { if ($_ -match '(\d+)\.json$') { [int]$Matches[1] } }); if ($n.Count) { ($n | Measure-Object -Maximum).Maximum } else { 0 } }
$new = & $highest 'HEAD'; $old = & $highest $tag
if ($LASTEXITCODE) { Write-Host "couldn't read $Schemas at $tag"; exit 1 }
if ($new -gt $old) { Write-Host "it has database version $new, and $tag has ${old}: after it, $tag couldn't open the data any more. Release it instead."; exit 1 }
exit 0
