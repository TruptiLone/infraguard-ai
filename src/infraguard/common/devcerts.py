"""A private CA and server certificates for local and kind clusters (never production).

``python -m infraguard.common.devcerts --out deploy/certs kafka localhost`` writes:

- ``ca.pem``: the CA certificate clients trust (``INFRAGUARD_KAFKA_CA_FILE``)
- ``ca-key.pem``: the CA key, to issue more certificates; keep it out of every container
- ``kafka.pem``: the broker's key and certificate chain, as Kafka's PEM keystore reads it

Production certificates come from the organisation's CA or cert-manager (threat model).
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Issued:
    ca_cert: bytes
    ca_key: bytes
    server_key: bytes
    server_cert: bytes

    @property
    def keystore(self) -> bytes:
        """Kafka PEM keystore: unencrypted PKCS#8 key, then the leaf and CA certificates."""
        return self.server_key + self.server_cert + self.ca_cert


def issue(names: list[str], days: int = 365) -> Issued:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    if not names:
        raise ValueError("at least one server name is needed")
    now = dt.datetime.now(dt.UTC)

    def pem_key(k: rsa.RSAPrivateKey) -> bytes:
        return k.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "InfraGuard dev CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    sans: list[x509.GeneralName] = []
    for n in names:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            sans.append(x509.DNSName(n))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    enc = serialization.Encoding.PEM
    return Issued(ca.public_bytes(enc), pem_key(ca_key), pem_key(key), cert.public_bytes(enc))


def write(out: Path, issued: Issued) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "ca.pem").write_bytes(issued.ca_cert)
    for name, data in [("ca-key.pem", issued.ca_key), ("kafka.pem", issued.keystore)]:
        path = out / name
        path.write_bytes(data)
        # Readable by the Kafka container's user (uid 1000) through the bind mount; still
        # never world-writable, and the directory itself is git-ignored.
        os.chmod(path, 0o644 if name == "kafka.pem" else 0o600)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m infraguard.common.devcerts")
    ap.add_argument("--out", type=Path, default=Path("deploy/certs"))
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("names", nargs="+", help="DNS names or IPs the broker is reached by")
    args = ap.parse_args(argv)
    write(args.out, issue(args.names, args.days))
    print(f"wrote {args.out}/ca.pem, ca-key.pem, kafka.pem for {', '.join(args.names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
