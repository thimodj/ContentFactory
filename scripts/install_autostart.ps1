# Zet een snelkoppeling in de Opstartmap: de toolbox-API start bij elke Windows-login (geen adminrechten nodig).
# Verwijderen: verwijder "Content Factory Toolbox.lnk" uit  shell:startup
$root    = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$script  = Join-Path $root "scripts\toolbox_service.py"
$lnk     = Join-Path ([Environment]::GetFolderPath("Startup")) "Content Factory Toolbox.lnk"

$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath       = $pythonw
$s.Arguments        = "`"$script`""
$s.WorkingDirectory = $root
$s.Description      = "Content Factory toolbox-API (localhost:8787)"
$s.Save()
Write-Output "Autostart ingesteld: $lnk"
