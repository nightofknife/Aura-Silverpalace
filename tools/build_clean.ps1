# Run a child process after removing case-insensitive duplicate environment names.
#
# Why: this session's block carries both NO_PROXY and no_proxy. MSBuild copies
# the block into a case-insensitive Hashtable and dies with MSB6001 before it
# ever reaches cl.exe, and Start-Process -UseNewEnvironment hits the same
# collision. Dropping the duplicate from this process only fixes the build for
# every child without touching the user or machine environment.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_clean.ps1 cmake --build native\inject\build --config Release
param(
    [Parameter(Mandatory = $true, ValueFromRemainingArguments = $true)]
    [string[]] $Command
)

$ErrorActionPreference = 'Stop'

$seen = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$duplicates = New-Object 'System.Collections.Generic.List[string]'
foreach ($key in [System.Environment]::GetEnvironmentVariables().Keys) {
    $name = [string]$key
    if ([string]::IsNullOrEmpty($name)) { continue }
    if ($name.StartsWith('=')) { continue }
    if (-not $seen.Add($name)) { $duplicates.Add($name) }
}
foreach ($name in $duplicates) {
    try {
        [System.Environment]::SetEnvironmentVariable($name, $null, 'Process')
        [Console]::Error.WriteLine("build_clean: dropped duplicate variable '$name'")
    } catch {
        [Console]::Error.WriteLine("build_clean: cannot drop '$name': $($_.Exception.Message)")
    }
}

$executable = $Command[0]
$arguments = @()
if ($Command.Count -gt 1) {
    for ($i = 1; $i -lt $Command.Count; $i++) {
        $value = [string]$Command[$i]
        # Start-Process joins -ArgumentList with spaces and does not quote, so
        # an argument such as the generator name would be split in two.
        if ($value -match '\s' -and -not ($value.StartsWith('"') -and $value.EndsWith('"'))) {
            $value = '"' + $value + '"'
        }
        $arguments += $value
    }
}
$process = Start-Process -FilePath $executable -ArgumentList $arguments -NoNewWindow -Wait -PassThru
exit $process.ExitCode
