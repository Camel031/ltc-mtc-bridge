# Install the Camel0311 self-signed code-signing certificate into
# CurrentUser's Trusted Root and Trusted Publishers stores, so that
# Authenticode treats the signature as fully Valid on this machine and
# Windows / SmartScreen doesn't warn when launching the signed exe.
#
# This is per-machine. Other people downloading the exe still see
# SmartScreen unless they install the cert too.
#
# To undo: run `Remove-Item Cert:\CurrentUser\Root\<thumbprint>` and
# `Remove-Item Cert:\CurrentUser\TrustedPublisher\<thumbprint>`.

param(
    [string]$Subject = "CN=Camel0311"
)

$ErrorActionPreference = "Stop"

$cert = Get-ChildItem -Path Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Subject -eq $Subject } |
        Select-Object -First 1

if ($null -eq $cert) {
    Write-Error "No certificate with subject '$Subject' found in CurrentUser\My. Run sign_exe.ps1 first to create one."
}

Write-Host ("Installing cert: {0} (thumbprint {1})" -f $cert.Subject, $cert.Thumbprint)

# Export the public part to a temp .cer; private key is NOT exported.
$cer = Join-Path $env:TEMP "Camel0311.cer"
Export-Certificate -Cert $cert -FilePath $cer -Force | Out-Null

# Install into trusted stores (CurrentUser, no admin required).
$rootResult = Import-Certificate -FilePath $cer -CertStoreLocation Cert:\CurrentUser\Root
$pubResult  = Import-Certificate -FilePath $cer -CertStoreLocation Cert:\CurrentUser\TrustedPublisher

Remove-Item $cer -Force

Write-Host ""
Write-Host "Installed into:"
Write-Host "  Cert:\CurrentUser\Root\$($rootResult.Thumbprint)"
Write-Host "  Cert:\CurrentUser\TrustedPublisher\$($pubResult.Thumbprint)"
Write-Host ""
Write-Host "Re-run sign_exe.ps1 (or right-click the exe -> Properties ->"
Write-Host "Digital Signatures) to confirm Status is now 'Valid'."
