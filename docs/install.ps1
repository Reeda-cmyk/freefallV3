# Install Freefall, the open-source voice and screen agent, on Windows in one line
# (PowerShell, a normal window; Windows asks for administrator rights itself):
#
#   irm https://walidboulanouar.github.io/freefall/install.ps1 | iex
#
# Downloads Freefall-windows-x64.msi from the latest release of
# https://github.com/walidboulanouar/freefall, checks it against SHA256SUMS from the
# same release, runs the installer (license, progress, last page) and opens
# Freefall. macOS and Linux: use install.sh.
#
# A checksum that is missing or does not match stops the script before the
# installer runs. The installer is not signed yet, so Windows says "Unknown
# publisher" when it asks for administrator rights.
#
# Optional settings (environment):
#   FREEFALL_NO_OPEN=1     do not open Freefall when done
#   FREEFALL_RELEASE_URL   fetch release files from here instead (mirrors, tests)

function Install-Freefall {
  # Errors are thrown, never `exit`: run through iex, exit closes the user's window.
  $ErrorActionPreference = "Stop"
  $Repo = "walidboulanouar/freefall"
  $MsiName = "Freefall-windows-x64.msi"
  $SumsName = "SHA256SUMS"

  if ($env:OS -ne "Windows_NT") { throw "install.ps1 is for Windows. On macOS and Linux use install.sh." }
  if (-not [Environment]::Is64BitOperatingSystem) { throw "Freefall needs 64-bit Windows; nothing was installed" }

  $Base = "https://github.com/$Repo/releases/latest/download"
  if ($env:FREEFALL_RELEASE_URL) { $Base = $env:FREEFALL_RELEASE_URL.TrimEnd("/") }

  # curl.exe ships with Windows 10 1803 and later. HTTPS only (file:// for a
  # local mirror), redirects HTTPS only, as install.sh does.
  $System = Join-Path $env:SystemRoot "System32"
  $Curl = Join-Path $System "curl.exe"
  if (-not (Test-Path -LiteralPath $Curl)) {
    throw "curl.exe was not found (it ships with Windows 10 1803 and later). Download $Base/$MsiName by hand and check it against $Base/$SumsName"
  }

  $Dir = Join-Path ([IO.Path]::GetTempPath()) ("freefall-install-" + [Guid]::NewGuid().ToString("N"))
  New-Item -ItemType Directory -Path $Dir | Out-Null
  try {
    Write-Host "Downloading $MsiName"
    foreach ($Name in @($SumsName, $MsiName)) {
      & $Curl -fsSL --proto "=https,file" --proto-redir "=https" --retry 2 -o (Join-Path $Dir $Name) "$Base/$Name"
      if ($LASTEXITCODE -ne 0) { throw "could not download $Base/$Name (is there a release with this file yet?); nothing was installed" }
    }

    # The file's SHA-256 must equal the line for its name in SHA256SUMS.
    $Msi = Join-Path $Dir $MsiName
    $Expected = $null
    foreach ($Line in [IO.File]::ReadAllLines((Join-Path $Dir $SumsName))) {
      $Parts = $Line.Trim() -split "\s+", 2
      if ($Parts.Count -eq 2 -and $Parts[1].TrimStart("*") -ceq $MsiName) { $Expected = $Parts[0].ToLowerInvariant(); break }
    }
    if (-not $Expected) { throw "$MsiName is not listed in $SumsName; nothing was installed" }
    if ($Expected -notmatch "^[0-9a-f]{64}$") { throw "$SumsName has a malformed line for $MsiName; nothing was installed" }
    $Actual = (Get-FileHash -LiteralPath $Msi -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($Actual -cne $Expected) { throw "checksum mismatch for $MsiName (expected $Expected, got $Actual); nothing was installed" }
    Write-Host "Checksum OK ($MsiName)"

    Write-Host "Starting the installer. Windows asks for administrator rights; it says 'Unknown publisher', as the installer is not signed yet."
    $Setup = Start-Process -FilePath (Join-Path $System "msiexec.exe") -ArgumentList @("/i", "`"$Msi`"") -Wait -PassThru
    # 3010 and 1641: done, a restart finishes it. 1602: the user cancelled.
    if ($Setup.ExitCode -eq 1602) { throw "the installer was cancelled; nothing was installed" }
    if ($Setup.ExitCode -notin @(0, 3010, 1641)) { throw "the installer stopped with code $($Setup.ExitCode)" }
    Write-Host "Installed. Freefall is in the Start menu."
    if ($Setup.ExitCode -ne 0) { Write-Host "Restart Windows to finish the installation." }

    $Shortcut = Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\Freefall.lnk"
    if ($env:FREEFALL_NO_OPEN -ne "1" -and $Setup.ExitCode -eq 0 -and (Test-Path -LiteralPath $Shortcut)) {
      Start-Process -FilePath $Shortcut
    }
  } finally {
    Remove-Item -LiteralPath $Dir -Recurse -Force -ErrorAction SilentlyContinue
  }
}

# Everything runs from here, so a download cut short by the network runs nothing.
Install-Freefall
