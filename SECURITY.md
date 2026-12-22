# Security

## Genomes and graft.toml run code

A graft project is code, not data. graft runs it with your user's permissions, and with whatever is in your
environment, API keys included:

- `graft.toml` names programs to run: a model's `argv` (the command runner), `[trainer] command` and
  `[rebase] after_train`, which runs after each trained round (inside the container with `--runner modal`).
- A genome can name a sandbox as `file.py:Class`. graft imports that file and runs it. The path is not
  limited to the project folder.
- A `command` verifier runs the `argv` the genome gives it.

`graft check`, `graft verify` and `graft rebase` run these. Only run genomes and graft.toml
files you trust, and review a pull request that changes them as you would review code. A shared genome or example
project you did not write is untrusted until you have read it.

## What a certificate check covers

This section describes 0.9.2. The v0.9.1 release does not have `--require-signature`, the `OK (digest only ...)`
label, the export bundle payload checks or `graft verify --against --key`.

- A certificate's `digest` is a sha256 with no key. It shows that the certificate is consistent with itself, and it
  catches an accidental edit. Anyone who edits a certificate can recompute it. Without `--key`,
  `graft check-certificate` says so (`OK (digest only ...)`). `--require-signature` makes it exit 1 unless a key you
  trust signed the certificate.
- A signature (`graft sign`) covers the certificate's digest. The certificate holds the digest of the graft (a
  prompt graft's text included) and of a trained adapter's files. On an export bundle, `graft check-certificate`
  and `graft verify --against` check `manifest.json`, `system.txt` and `adapter/` against those digests, refuse
  members with unsafe paths, duplicate names and files `graft export` does not write, and check the fields of
  `manifest.json` that follow from the certificate.
- Not covered by the certificate or its signature: the base model named in a bundle's serve command (its shape is
  checked, the name is not), and a GGUF file, which is made after the certificate. Check the served model with
  `graft verify <model> --against <bundle>`.
- `graft verify --against` checks a signature only with `--key`.
- On the v0.10 development branch, `graft check-certificate` and `graft report` also check a run folder's
  `graft.json` against its certificate, refuse JSON that names a key twice, and show the signer computed from the
  public key instead of the name written in `certificate.sig`. They do not check an adapter's files in a run
  folder: `graft show` and an export bundle do.

## Other notes

- `graft scrub` works by pattern. It does not find every secret or every piece of personal data; read a sample of
  the output before it leaves your machine. [docs/cli.md](docs/cli.md#graft-scrub-file) lists what it finds.
- A `user:password@` part in an endpoint URL is sent as an HTTP Basic header and left out of fingerprints,
  certificates and error messages. Prefer `api_key_env`.
- `graft rebase --runner modal` writes back only files under `.graft`, and refuses to write or delete through a
  symbolic link below it.

## Reporting a vulnerability

Please do not report a vulnerability in a public issue. If the repository's Security tab offers "Report a
vulnerability" (GitHub private vulnerability reporting), use it. Otherwise contact the repository owner,
[Csabesz1130 on GitHub](https://github.com/Csabesz1130), and ask for a private channel without giving details in
public. Say which version you tested and how to reproduce the problem.
