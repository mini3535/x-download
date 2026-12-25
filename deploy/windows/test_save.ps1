using namespace System.Windows.Automation
# Test only the disposable installation created on a GitHub-hosted runner.
param([int]$AppProcess, [string]$Destination, [string]$Title)
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or (Test-Path -LiteralPath $Destination)) {
    throw 'This check requires a new file on an isolated Windows runner.'
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$main = Get-Process -Id $AppProcess
if ($main.ProcessName -ne 'x-download') { throw 'Unexpected app' }
$owned = [PropertyCondition]::new([AutomationElement]::ProcessIdProperty, $AppProcess)
$named = [PropertyCondition]::new([AutomationElement]::NameProperty, $Title)
$until = (Get-Date).AddSeconds(26)
$seen = $false
while ((Get-Date) -lt $until -and -not $main.HasExited) {
    $windows = [AutomationElement]::RootElement.FindAll([TreeScope]::Children, $owned)
    foreach ($root in $windows) {
        # Modern file pickers may be UI Automation children of their owner.
        $dialog = $root.FindFirst([TreeScope]::Subtree, $named)
        if (!$dialog -or $dialog.Current.ProcessId -ne $AppProcess) { continue }
        if (!$seen) { Write-Output 'Located save window of installed app'; $seen = $true }
        $edits = $dialog.FindAll([TreeScope]::Descendants,
            [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::Edit))
        $primary = [AndCondition]::new(
            [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::Button),
            [PropertyCondition]::new([AutomationElement]::AutomationIdProperty, '1'))
        $save = $dialog.FindFirst([TreeScope]::Descendants, $primary)
        if (!$save -or !$save.Current.IsEnabled) { continue }
        foreach ($field in $edits) {
            $path = $null
            if (!$field.TryGetCurrentPattern([ValuePattern]::Pattern, [ref]$path)) { continue }
            # The media endpoint suggests video.mp4. Ignore the address and search bars.
            if ($path.Current.IsReadOnly -or $path.Current.Value -notmatch '^video(\.mp4)?$') { continue }
            $path.SetValue($Destination)
            if ($path.Current.Value -ne $Destination) { throw 'Unexpected destination' }
            $save.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
            Write-Output 'SaveFileDialog accepted the isolated destination'
            exit 0
        }
    }
    Start-Sleep -Milliseconds 300
}
foreach ($root in $windows) {
    Write-Output ('Window class ' + $root.Current.ClassName)
    $list = $root.FindAll([TreeScope]::Descendants, $owned)
    foreach ($item in $list) {
        if ($item.Current.ControlType.ProgrammaticName -in 'ControlType.Window','ControlType.Button','ControlType.Edit','ControlType.ComboBox') {
            Write-Output ($item.Current.ControlType.ProgrammaticName + ' class ' + $item.Current.ClassName + ' ID ' + $item.Current.AutomationId)
        }
    }
}
throw 'No active SaveFileDialog from the test app'
