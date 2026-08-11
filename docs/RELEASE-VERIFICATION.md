# Verify a PaperRAG release

PaperRAG publishes three related files for each Windows release:

- the versioned ZIP package;
- a `.sha256` checksum file;
- a detached `.sig` SSH signature over the checksum file.

The public release-signing key and an OpenSSH `allowed_signers` file are committed under `signing/`.

## 1. Verify the checksum signature

Run this command from the repository root with Windows OpenSSH installed:

```powershell
cmd /c "ssh-keygen -Y verify -f signing\allowed_signers -I paperrag-release -n file -s release\PaperRAG-0.9.0-alpha-Windows-x64.zip.sha256.sig < release\PaperRAG-0.9.0-alpha-Windows-x64.zip.sha256"
```

A valid result contains `Good "file" signature for paperrag-release`.

## 2. Verify the ZIP hash

```powershell
$expected = (Get-Content release\PaperRAG-0.9.0-alpha-Windows-x64.zip.sha256).Split()[0].Trim()
$actual = (Get-FileHash release\PaperRAG-0.9.0-alpha-Windows-x64.zip -Algorithm SHA256).Hash
$actual -eq $expected
```

The result must be `True`.

## Windows publisher warning

The current alpha package is cryptographically signed as a release artifact, but the executable does not yet carry a commercial Windows Authenticode certificate. Windows SmartScreen may therefore show an unknown-publisher warning even when the detached signature and SHA-256 checksum are valid.
