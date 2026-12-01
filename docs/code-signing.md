# Code signing

## What the release exe carries

The release artifacts on GitHub are signed with a self-signed code-signing
certificate, so Windows shows the publisher as `Camel0311` instead of
`Unknown publisher`. Two PowerShell scripts in the repo handle this.

`sign_exe.ps1` runs after `build_exe.ps1`. It creates a certificate in
`CurrentUser\My` if none exists, then signs `dist\LtcMtcBridge.exe` with a
DigiCert timestamp. Later runs reuse the same certificate.

```powershell
.\sign_exe.ps1
```

`install_cert.ps1` is a one-time step per machine. It copies the public
certificate into the current user's Trusted Root and Trusted Publisher
stores, so Authenticode reports `Status = Valid` and SmartScreen and UAC
stop warning on that machine.

```powershell
.\install_cert.ps1
```

## Why other machines still see a warning

A self-signed root is not trusted on anyone else's machine. Other users
still get the SmartScreen prompt ("Run anyway"), and the file's Properties
show "Verified publisher: Camel0311 (Untrusted)". The signature identifies
the publisher; it does not remove the warning.

Removing the warning for everyone needs a certificate from a public CA. An
EV code-signing certificate (roughly USD 200-500 per year from vendors such
as Sectigo or DigiCert) is trusted by SmartScreen right away. A standard OV
certificate also works, but only after the signed file has built up enough
download reputation.
