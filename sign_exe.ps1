# Sign dist\LtcMtcBridge.exe with a self-signed Camel0311 code-signing cert.
#
# On first run this creates a code-signing certificate in your current-user
# personal store (Cert:\CurrentUser\My) — no admin needed. On subsequent runs
# it reuses the same cert. The signed exe will show "Camel0311" as the
# publisher in UAC / SmartScreen dialogs instead of "Unknown publisher".
#
# To make the signature actually validate as "trusted" on *this* machine
# (no warning, "Verified publisher: Camel0311"), also run install_cert.ps1
# once. That step is per-machine — other people downloading the exe will
# still see SmartScreen unless they install the cert too, or you switch to
# a CA-issued certificate.
#
# Usage:
#   .\sign_exe.ps1            # signs dist\LtcMtcBridge.exe
#   .\sign_exe.ps1 -Path x    # signs a different exe path

param(
    [string]$Path = "",
    [string]$Subject = "CN=Camel0311",
    [string]$TimestampUrl = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Definition
if ([string]::IsNullOrEmpty($Path)) {
    $Path = Join-Path $here "dist\LtcMtcBridge.exe"
}
if (-not (Test-Path $Path)) {
    Write-Error "exe not found at $Path -- run build_exe.ps1 first"
}

# Find an existing code-signing cert with the requested subject; create one
# if none exists. Self-signed certs are valid for 5 years here.
$cert = Get-ChildItem -Path Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Subject -eq $Subject } |
        Select-Object -First 1

if ($null -eq $cert) {
    Write-Host "No existing code-signing cert with subject '$Subject' found."
    Write-Host "Creating a new self-signed certificate (valid 5 years)..."
    $cert = New-SelfSignedCertificate `
        -Type CodeSigningCert `
        -Subject $Subject `
        -KeyUsage DigitalSignature `
        -FriendlyName "Camel0311 Code Signing" `
        -CertStoreLocation Cert:\CurrentUser\My `
        -NotAfter ((Get-Date).AddYears(5)) `
        -KeyAlgorithm RSA `
        -KeyLength 2048 `
        -HashAlgorithm SHA256
    Write-Host ("Created cert thumbprint: {0}" -f $cert.Thumbprint)
} else {
    Write-Host ("Reusing existing cert thumbprint: {0}" -f $cert.Thumbprint)
}

Write-Host ""
Write-Host "Signing $Path ..."
$result = Set-AuthenticodeSignature `
    -FilePath $Path `
    -Certificate $cert `
    -TimestampServer $TimestampUrl `
    -HashAlgorithm SHA256

Write-Host ("Status:          {0}" -f $result.Status)
Write-Host ("Status message:  {0}" -f $result.StatusMessage)
Write-Host ("Signer:          {0}" -f $result.SignerCertificate.Subject)

if ($result.Status -ne "Valid") {
    Write-Host ""
    Write-Warning ("Signature status is '{0}' (not 'Valid')." -f $result.Status)
    Write-Warning "Self-signed root is untrusted by default. Run install_cert.ps1"
    Write-Warning "to add Camel0311 to Trusted Root + Trusted Publishers on"
    Write-Warning "this machine -- after that, Status will show 'Valid' and"
    Write-Warning "SmartScreen / UAC won't warn about this exe locally."
}
