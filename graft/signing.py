"""Ed25519 signatures on certificates, so a pipeline can require that a trusted key signed what it deploys.

The certificate's digest already covers every field; the signature covers the digest. Checking a signature needs
only the standard library (RFC 8032 verification below), so a CI job can enforce it with graft's core install.
Making keys and signing use the `cryptography` package: the `sign` extra (graft.extras.install_hint).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from graft import certificate, genome
from graft.extras import install_hint

FORMAT = "graft-signature/1"
DOMAIN = b"graft certificate signature v1\n"
NAME = "certificate.sig"


class SigningError(Exception):
    pass


def load_json(raw: str | bytes) -> Any:
    """JSON with one reading only. A repeated key is refused: Python keeps the last value and other readers the first,
    so a signed file could show them different claims. Deep nesting is an error rather than a traceback."""
    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found = dict(pairs)
        if len(found) != len(pairs):
            names = [key for key, _ in pairs]
            raise ValueError(f"the key {next(k for k in names if names.count(k) > 1)!r} appears more than once")
        return found
    try:
        return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw, object_pairs_hook=once)
    except RecursionError:
        raise ValueError("nested too deeply") from None


def default_key() -> Path:
    if os.environ.get("GRAFT_SIGNING_KEY"):
        return Path(os.environ["GRAFT_SIGNING_KEY"]).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "graft" / "signing-key.pem"


def key_id(public: bytes) -> str:
    return "ed25519:" + hashlib.sha256(public).hexdigest()[:16]


def _crypto() -> Any:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError:
        raise SigningError("making keys and signing need the cryptography package (checking signatures does "
                           "not): " + install_hint("sign")) from None
    return ed25519, serialization


def keygen(path: Path) -> bytes:
    """A new private key at path (mode 0600) and its public key at path.pub; returns the public key."""
    ed25519, serialization = _crypto()
    if path.exists() or path.with_suffix(".pub").exists():
        raise SigningError(f"{path} already exists; graft never overwrites a key")
    path.parent.mkdir(parents=True, exist_ok=True)
    private = ed25519.Ed25519PrivateKey.generate()
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(pem)
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    path.with_suffix(".pub").write_text(public_line(public) + "\n", encoding="utf-8")
    return public


def public_line(public: bytes) -> str:
    return f"{key_id(public)} {base64.b64encode(public).decode()}"


def read_public(value: str) -> bytes:
    """A public key given as a .pub file, its line, or the bare base64 key."""
    text = value
    path = Path(value).expanduser()
    if len(value) < 4096 and path.is_file():
        text = path.read_text(encoding="utf-8")
    words = text.split()
    if not words:
        raise SigningError(f"no public key in {value!r}")
    try:
        public = base64.b64decode(words[-1], validate=True)
    except ValueError:
        raise SigningError(f"{value!r} is not a graft public key (a .pub file or its base64 key)") from None
    if len(public) != 32:
        raise SigningError(f"{value!r} is not an Ed25519 public key (32 bytes)")
    if len(words) > 1 and words[0].startswith("ed25519:") and words[0] != key_id(public):
        raise SigningError(f"{value!r}: the key id does not match the key")
    return public


def sign(cert: dict[str, Any], key: Path) -> dict[str, Any]:
    ed25519, serialization = _crypto()
    if not certificate.intact(cert):
        raise SigningError("the certificate was changed after graft wrote it; graft does not sign it")
    try:
        private = serialization.load_pem_private_key(key.read_bytes(), password=None)
    except FileNotFoundError:
        raise SigningError(f"no signing key at {key}; make one with `graft keygen`") from None
    except (ValueError, TypeError) as err:
        raise SigningError(f"{key} is not an unencrypted PEM private key: {err}") from None
    if not isinstance(private, ed25519.Ed25519PrivateKey):
        raise SigningError(f"{key} is not an Ed25519 key")
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    signature = private.sign(DOMAIN + cert["digest"].encode())
    return {"format": FORMAT, "algorithm": "ed25519", "key_id": key_id(public),
            "public_key": base64.b64encode(public).decode(), "certificate_digest": cert["digest"],
            "signature": base64.b64encode(signature).decode()}


def signer(sig: dict[str, Any] | None) -> str:
    """The id of the key a signature carries, computed from the key: the file's key_id is a label anyone can edit."""
    try:
        return key_id(base64.b64decode((sig or {})["public_key"], validate=True))
    except (ValueError, KeyError, TypeError):
        return "an unreadable key"


def problems(cert: dict[str, Any], sig: dict[str, Any] | None, trusted: list[bytes]) -> list[str]:
    """Why this certificate and signature should not be trusted; empty when they can be."""
    found = []
    if not certificate.intact(cert):
        found.append("the certificate was changed after graft wrote it (its digest does not match)")
    if not trusted:
        return found
    if sig is None:
        return found + ["the certificate is not signed"]
    try:
        if sig.get("format") != FORMAT or sig.get("algorithm") != "ed25519":
            raise ValueError("unknown signature format")
        public = base64.b64decode(sig["public_key"], validate=True)
        signature = base64.b64decode(sig["signature"], validate=True)
    except (ValueError, KeyError, TypeError, AttributeError):
        return found + ["the signature file is not a graft signature"]
    if sig.get("certificate_digest") != cert.get("digest"):
        found.append("the signature is for another certificate")
    elif public not in trusted:
        found.append(f"signed by {key_id(public)}, which is not a trusted key")
    elif sig.get("key_id") != key_id(public):
        found.append(f"the signature file names another key than the one it carries ({key_id(public)})")
    elif not verify(public, DOMAIN + str(cert.get("digest")).encode(), signature):
        found.append("the signature does not verify")
    return found


def load_signature(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        value = load_json(path.read_bytes())
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def folder_check(folder: Path, cert: dict[str, Any]) -> tuple[list[str], list[str]]:
    """What a run folder holds beside its certificate: (problems, notes). The certificate has the digest of
    graft.json. REPORT.md is only a rendering, worded differently by each graft version, so a difference is a note."""
    problems, notes = [], []
    sealed = cert.get("graft") if isinstance(cert.get("graft"), dict) else {}
    path = folder / "graft.json"
    if path.is_file():
        try:
            graft = load_json(path.read_bytes())
            same = genome.digest({k: v for k, v in graft.items() if k != "adapter"}) == sealed.get("sha256")
        except (ValueError, AttributeError):     # not JSON, a lone surrogate, not an object
            same = False
        if not same:
            problems.append("graft.json is not the graft the certificate describes")
    path = folder / "REPORT.md"
    if path.is_file():
        try:
            same = path.read_text(encoding="utf-8") == certificate.report(cert)
        except (ValueError, KeyError, TypeError, AttributeError):
            same = False
        if not same:
            notes.append("REPORT.md is not what this graft writes for certificate.json (it was edited, or another "
                         "version wrote it): read certificate.json")
    if sealed.get("kind") == "lora":
        notes.append("the adapter's files are not checked here: `graft show` checks them in the project, and an "
                     "export bundle carries them")
    return problems, notes


# ---- export bundles ----

# the keys `graft export` writes into manifest.json
MANIFEST_KEYS = {"format_version", "kind", "certificate_digest", "target", "graft", "signed_by", "envelope",
                 "requires_guard", "certified_base", "template_args", "request_extra_body", "serve_argv",
                 "request_model", "gguf", "served_as_certified", "check"}


@dataclass
class Bundle:
    """What an export bundle holds, and why its payload does not match its certificate (empty when it does)."""
    cert: dict[str, Any]
    sig: dict[str, Any] | None
    graft: dict[str, Any]
    manifest: dict[str, Any]
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _member_problem(name: str) -> str | None:
    path = PurePosixPath(name)
    parts = name.rstrip("/").split("/")
    # a name must be in one form only: "adapter/./w.bin" and "adapter//w.bin" would unpack to adapter/w.bin
    if (not name or "\\" in name or path.is_absolute() or ":" in path.parts[0] or ".." in path.parts
            or any(part in ("", ".") for part in parts)):
        return f"the bundle has a member with an unsafe path: {name!r}"
    return None


def read_bundle(path: Path) -> Bundle:
    """Read an export bundle and check that its payload is the one its certificate describes.

    The signature covers only the certificate's digest. The certificate holds the digest of the graft (with a
    prompt graft's text) and of a trained adapter's files, so the payload is checked against those here. What the
    certificate cannot cover (the base model named in the serve command, and a GGUF file made after it) is
    checked for shape and reported as a note.
    """
    try:
        with zipfile.ZipFile(path) as package:
            infos = package.infolist()
            names = [info.filename for info in infos]
            cert = load_json(package.read("certificate.json"))
            manifest = load_json(package.read("manifest.json"))
            sig = load_json(package.read(NAME)) if NAME in names else None
            if not isinstance(cert, dict) or not isinstance(manifest, dict):
                raise ValueError("certificate.json and manifest.json must be JSON objects")
            if sig is not None and not isinstance(sig, dict):
                sig = {}
            problems: list[str] = []
            notes: list[str] = []
            seen: set[str] = set()
            folded: set[str] = set()
            for name in names:
                # case-insensitive file systems (macOS, Windows) unpack "W.bin" and "w.bin" to one file
                same = name.rstrip("/").casefold()
                if name in seen or same in folded:
                    problems.append(f"the bundle holds {name!r} more than once")
                seen.add(name)
                folded.add(same)
                unsafe = _member_problem(name)
                if unsafe:
                    problems.append(unsafe)
            files = {n for n in names if not n.endswith("/")}
            graft = manifest.get("graft")
            graft = dict(graft) if isinstance(graft, dict) else {}
            if "system.txt" in files:
                text = package.read("system.txt").decode("utf-8")
                if "system" in graft and graft["system"] != text:
                    problems.append("system.txt is not the prompt manifest.json describes")
                graft["system"] = text
            sealed = cert.get("graft") if isinstance(cert.get("graft"), dict) else {}
            kind = sealed.get("kind")
            gguf = manifest.get("gguf")
            gguf = gguf if isinstance(gguf, dict) else None
            expected = {"certificate.json", "manifest.json"} | ({NAME} if sig is not None else set())
            if graft.get("system"):
                expected.add("system.txt")
                if "system.txt" not in files:
                    problems.append("the bundle has no system.txt for its prompt graft")
            adapter_dir = kind == "lora" and gguf is None
            if gguf is not None and isinstance(gguf.get("file"), str):
                expected.add(gguf["file"])
            for name in sorted(seen):
                inside_adapter = adapter_dir and name.startswith("adapter/") and not _member_problem(name)
                if name not in expected and not inside_adapter:
                    problems.append(f"the bundle holds {name!r}, which graft export does not write")
            if adapter_dir:
                adapter_files = sorted(n for n in files if n.startswith("adapter/") and not _member_problem(n))
                if not adapter_files:
                    problems.append("the certificate is for a trained adapter, and the bundle has no adapter/")
                else:
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp) / "adapter"
                        for name in adapter_files:
                            target = Path(tmp) / name
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(package.read(name))
                        if genome.tree_digest(root) != sealed.get("adapter_sha256"):
                            problems.append("the adapter in the bundle is not the one its certificate describes")
            if gguf is not None:
                problems += _gguf_problems(package, gguf, files, kind)
    except (OSError, KeyError, ValueError, UnicodeDecodeError, zipfile.BadZipFile) as err:
        raise SigningError(f"could not read an export bundle from {path}: {err}") from None
    problems += _manifest_problems(cert, sig, manifest, graft)
    if (manifest.get("serve_argv") or [None])[0] in {"goethe", "vllm"}:
        notes.append(f"the serve command's base model ({_base_named(manifest)!r}) is not covered by the "
                     "certificate: check it is the base the certificate names")
    if gguf is not None:
        notes.append("the GGUF file was made after the certificate and is not covered by it or its signature; "
                     "check the served file with `graft verify <model> --against <this bundle>`")
    return Bundle(cert, sig, graft, manifest, problems, notes)


def _gguf_problems(package: zipfile.ZipFile, gguf: dict[str, Any], files: set[str], kind: Any) -> list[str]:
    name = gguf.get("file")
    if not isinstance(name, str) or "/" in name or not name.endswith(".gguf") or name not in files:
        return ["manifest.json names a GGUF file the bundle does not hold"]
    found = []
    digest = hashlib.sha256()
    with package.open(name) as weights:
        for block in iter(lambda: weights.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != gguf.get("sha256"):
        found.append(f"{name} does not match the sha256 in manifest.json")
    if gguf.get("adapter_merged") is not (kind == "lora"):
        found.append("manifest.json says the wrong thing about the adapter being merged into the GGUF file")
    return found


def _base_named(manifest: dict[str, Any]) -> Any:
    argv = manifest.get("serve_argv") or []
    return argv[2] if len(argv) > 2 else None


def _serve_problem(manifest: dict[str, Any], kind: Any, template: dict[str, Any]) -> str | None:
    """The serve command and request model, if they are not one of the shapes `graft export` writes."""
    argv, model = manifest.get("serve_argv"), manifest.get("request_model")
    if argv is None and model is None:
        return None
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv) or len(argv) < 3:
        return "manifest.json has a serve command graft export does not write"
    option = "--default-chat-template-kwargs" if argv[0] == "vllm" else "--chat-template-kwargs"
    flags = [option, json.dumps(template, sort_keys=True)] if template else []
    base = argv[2]
    plain = bool(base) and not base.startswith("-")
    gguf = manifest.get("gguf") or {}
    if argv[0] == "goethe":
        good = kind != "lora" and plain and argv == ["goethe", "load", base] and model == base
    elif argv[0] == "vllm":
        lora = ["--enable-lora", "--lora-modules", "grafted=./adapter"] if kind == "lora" else []
        good = (plain and argv == ["vllm", "serve", base, *flags, *lora]
                and model == ("grafted" if kind == "lora" else base))
    elif argv[0] == "llama-server":
        good = (argv == ["llama-server", "-m", gguf.get("file"), "--jinja", "--alias", "grafted", *flags]
                and model == "grafted")
    else:
        good = False
    return None if good else "manifest.json has a serve command graft export does not write"


def _manifest_problems(cert: dict[str, Any], sig: dict[str, Any] | None, manifest: dict[str, Any],
                       graft: dict[str, Any]) -> list[str]:
    found = []
    sealed = cert.get("graft") if isinstance(cert.get("graft"), dict) else {}
    kind = sealed.get("kind")
    unknown = sorted(set(manifest) - MANIFEST_KEYS)
    if unknown:
        found.append(f"manifest.json has fields graft export does not write: {', '.join(unknown)}")
    if manifest.get("certificate_digest") != cert.get("digest"):
        found.append("manifest.json is for another certificate")
    if manifest.get("format_version") != 1:
        found.append("manifest.json has an unknown format_version")
    if not (manifest.get("kind") == graft.get("kind") == kind):
        found.append("the graft kind in manifest.json is not the certificate's")
    if kind == "prompt" and not graft.get("system"):
        found.append("the certificate is for a prompt graft, and the bundle has no prompt")
    if genome.digest({k: v for k, v in graft.items() if k != "adapter"}) != sealed.get("sha256"):
        found.append("the graft in manifest.json is not the one its certificate describes")
    if "adapter" in graft and graft["adapter"] != ("adapter" if kind == "lora" and "gguf" not in manifest else None):
        found.append("manifest.json points the graft at an adapter the bundle does not hold")
    target = cert.get("target") if isinstance(cert.get("target"), dict) else {}
    if manifest.get("target") != target.get("name"):
        found.append("manifest.json names another target than the certificate")
    if manifest.get("signed_by") != (sig.get("key_id") if sig is not None else None):
        found.append("manifest.json names another signer than certificate.sig")
    try:
        envelope = cert.get("envelope")
        wanted = ({"earned": envelope["earned"], "passed_every_gate": cert.get("passed") is True,
                   "rails": envelope["safety"]["rails"], "coverage": envelope["coverage"]} if envelope else None)
    except (KeyError, TypeError):
        wanted = object()
    if manifest.get("envelope") != wanted:
        found.append("the envelope in manifest.json is not the certificate's")
    guard = (cert.get("episodes") or {}).get("guard") if isinstance(cert.get("episodes"), dict) else None
    if manifest.get("requires_guard") != (guard or None):
        found.append("the required guard in manifest.json is not the certificate's")
    fingerprint = target.get("fingerprint") if isinstance(target.get("fingerprint"), dict) else {}
    base = {k: fingerprint[k] for k in ("path", "model", "revision", "config_sha256") if fingerprint.get(k)}
    if manifest.get("certified_base") != (base or None):
        found.append("the certified base in manifest.json is not the certificate's")
    template = fingerprint.get("template_args") or {}
    if (manifest.get("template_args") != (template or None)
            or manifest.get("request_extra_body") != ({"chat_template_kwargs": template} if template else None)):
        found.append("the chat template arguments in manifest.json are not the certificate's")
    serve = _serve_problem(manifest, kind, template if isinstance(template, dict) else {})
    if serve:
        found.append(serve)
    if "gguf" in manifest:
        if manifest.get("served_as_certified") is not False or not isinstance(manifest.get("check"), str):
            found.append("manifest.json does not say the GGUF file is served unlike the certified weights")
    elif "served_as_certified" in manifest or "check" in manifest:
        found.append("manifest.json has GGUF fields, and the bundle has no GGUF file")
    return found


# ---- Ed25519 verification, RFC 8032 section 5.1.7 ----

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _add(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[int, ...]:
    x = (a[1] - a[0]) * (b[1] - b[0]) % _P
    y = (a[1] + a[0]) * (b[1] + b[0]) % _P
    c = 2 * a[3] * b[3] * _D % _P
    d = 2 * a[2] * b[2] % _P
    e, f, g, h = y - x, d - c, d + c, y + x
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s: int, point: tuple[int, ...]) -> tuple[int, ...]:
    result: tuple[int, ...] = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            result = _add(result, point)
        point = _add(point, point)
        s >>= 1
    return result


def _equal(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _decompress(raw: bytes) -> tuple[int, ...] | None:
    if len(raw) != 32:
        return None
    y = int.from_bytes(raw, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
assert _GX is not None
_G = (_GX, _GY, 1, _GX * _GY % _P)


@lru_cache(maxsize=256)
def _public_point(raw: bytes) -> tuple[int, ...] | None:
    point = _decompress(raw)
    identity = (0, 1, 1, 0)
    if point is None or _equal(point, identity) or not _equal(_mul(_L, point), identity):
        return None
    return point


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    a, r = _public_point(bytes(public)), _decompress(signature[:32])
    if a is None or r is None or _equal(r, (0, 1, 1, 0)):
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % _L
    return _equal(_mul(s, _G), _add(r, _mul(h, a)))
