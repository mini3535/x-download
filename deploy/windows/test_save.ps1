using namespace System.Windows.Automation
# Drive only the file dialog of the disposable installation created by smoke.py.
param([int]$AppProcess, [string]$Destination, [string]$Title)
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or (Test-Path -LiteralPath $Destination)) {
    throw 'This check requires a new file on an isolated Windows runner.'
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes

function Get-DialogElement($Root, $Property, $Value) {
    $condition = [PropertyCondition]::new($Property, $Value)
    return $Root.FindFirst([TreeScope]::Descendants, $condition)
}
$main = Get-Process -Id $AppProcess
if ($main.ProcessName -ne 'x-download') { throw 'Unexpected app' }
$ownsDialog = [AndCondition]::new(
    [PropertyCondition]::new([AutomationElement]::ProcessIdProperty, $AppProcess),
    [PropertyCondition]::new([AutomationElement]::ClassNameProperty, '#32770'),
    [PropertyCondition]::new([AutomationElement]::NameProperty, $Title))
$until = (Get-Date).AddSeconds(35)
while ((Get-Date) -lt $until -and -not $main.HasExited) {
    $dialog = [AutomationElement]::RootElement.FindFirst([TreeScope]::Children, $ownsDialog)
    if ($dialog) {
        $field = Get-DialogElement $dialog ([AutomationElement]::AutomationIdProperty) '1001'
        $save = Get-DialogElement $dialog ([AutomationElement]::AutomationIdProperty) '1'
        if ($field -and $save -and $save.Current.IsEnabled) {
            $path = $field.GetCurrentPattern([ValuePattern]::Pattern)
            $path.SetValue($Destination)
            if ($path.Current.Value -ne $Destination) { throw 'Unexpected destination' }
            $save.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
            Write-Output 'SaveFileDialog accepted the isolated destination'
            exit 0
        }
    }
    Start-Sleep -Milliseconds 200
}
throw 'No active SaveFileDialog from the test app'
