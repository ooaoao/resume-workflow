$ErrorActionPreference = 'Stop'
$workflowPython = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $workflowPython -PathType Leaf)) {
    $workflowPython = 'python'
}
$workflowOriginalPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = $PSScriptRoot
    if ($workflowOriginalPythonPath) {
        $env:PYTHONPATH += [IO.Path]::PathSeparator + $workflowOriginalPythonPath
    }
    & $workflowPython -B -P -m resume_workflow @args
    $workflowExitCode = $LASTEXITCODE
}
finally {
    $env:PYTHONPATH = $workflowOriginalPythonPath
}
exit $workflowExitCode
