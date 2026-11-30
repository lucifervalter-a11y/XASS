$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$classes = Join-Path $project "build\session-check"
[IO.Directory]::CreateDirectory($classes) | Out-Null
& javac -encoding UTF-8 --release 8 -d $classes (Join-Path $project "src\main\java\org\xass\status\AgentSession.java") (Join-Path $PSScriptRoot "SessionCheck.java")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& java -cp $classes org.xass.status.SessionCheck
exit $LASTEXITCODE
