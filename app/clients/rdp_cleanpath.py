"""RDCleanPath ağ geçidi — tarayıcıdaki IronRDP istemcisini yerel RDP'ye bağlar.

RDP protokolü burada uygulanmaz. IronRDP WASM konuşur; bu modül yalnızca
RDCleanPath el sıkışmasını, TLS sertifika aktarımını ve bayt aktarımını yapar.
Hedef her zaman bu makinedeki RDP dinleyicisidir. Parola loglanmaz.
"""

from __future__ import annotations

import logging
import socket
import ssl
from typing import Optional

logger = logging.getLogger(__name__)

VERSION_1 = 3390
TAG_SEQUENCE = 0x30
TAG_INTEGER = 0x02
TAG_OCTET_STRING = 0x04
TAG_UTF8STRING = 0x0C


class RdCleanPathError(Exception):
    """RDCleanPath veya RDP el sıkışması başarısız."""


def _der_encode_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = []
    temp = length
    while temp > 0:
        raw.append(temp & 0xFF)
        temp >>= 8
    raw.reverse()
    return bytes([0x80 | len(raw), *raw])


def _der_wrap(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _der_encode_length(len(content)) + content


def _der_encode_integer(value: int) -> bytes:
    if value == 0:
        return _der_wrap(TAG_INTEGER, b"\x00")
    raw: list[int] = []
    temp = int(value)
    while temp > 0:
        raw.append(temp & 0xFF)
        temp >>= 8
    raw.reverse()
    if raw[0] & 0x80:
        raw.insert(0, 0)
    return _der_wrap(TAG_INTEGER, bytes(raw))


def _der_encode_utf8(value: str) -> bytes:
    return _der_wrap(TAG_UTF8STRING, value.encode("utf-8"))


def _der_encode_octet(buf: bytes) -> bytes:
    return _der_wrap(TAG_OCTET_STRING, buf)


def _der_wrap_context(tag_num: int, content: bytes) -> bytes:
    return _der_wrap(0xA0 + tag_num, content)


def _der_decode_length(buf: bytes, offset: int) -> tuple[int, int]:
    first = buf[offset]
    if first < 0x80:
        return first, 1
    num_bytes = first & 0x7F
    length = 0
    for i in range(num_bytes):
        length = (length << 8) | buf[offset + 1 + i]
    return length, 1 + num_bytes


def _der_decode_tlv(buf: bytes, offset: int) -> tuple[int, bytes, int]:
    tag = buf[offset]
    length, nbytes = _der_decode_length(buf, offset + 1)
    header = 1 + nbytes
    value = buf[offset + header : offset + header + length]
    if len(value) != length:
        raise RdCleanPathError("RDCleanPath paketi eksik")
    return tag, value, header + length


def _der_decode_integer(buf: bytes) -> int:
    val = 0
    for b in buf:
        val = (val << 8) | b
    return val


def _der_decode_children(buf: bytes) -> list[tuple[int, bytes]]:
    children: list[tuple[int, bytes]] = []
    offset = 0
    while offset < len(buf):
        tag, value, total = _der_decode_tlv(buf, offset)
        children.append((tag, value))
        offset += total
    return children


def parse_rdcleanpath_request(data: bytes) -> dict[str, object]:
    tag, value, _total = _der_decode_tlv(data, 0)
    if tag != TAG_SEQUENCE:
        raise RdCleanPathError("RDCleanPath isteği SEQUENCE değil")
    version = None
    destination = None
    proxy_auth = None
    x224 = None
    for child_tag, child_val in _der_decode_children(value):
        ctx = child_tag & 0x1F
        if ctx == 0:
            _t, inner, _n = _der_decode_tlv(child_val, 0)
            version = _der_decode_integer(inner)
        elif ctx == 2:
            _t, inner, _n = _der_decode_tlv(child_val, 0)
            destination = inner.decode("utf-8")
        elif ctx == 3:
            _t, inner, _n = _der_decode_tlv(child_val, 0)
            proxy_auth = inner.decode("utf-8")
        elif ctx == 6:
            _t, inner, _n = _der_decode_tlv(child_val, 0)
            x224 = inner
    if version != VERSION_1:
        raise RdCleanPathError(f"Desteklenmeyen RDCleanPath sürümü: {version}")
    if not destination:
        raise RdCleanPathError("RDCleanPath hedefi yok")
    if not x224:
        raise RdCleanPathError("X.224 bağlantı isteği yok")
    return {
        "destination": destination,
        "proxy_auth": proxy_auth or "",
        "x224_connection_request": x224,
    }


def build_rdcleanpath_request(
    *,
    destination: str,
    x224_connection_request: bytes,
    proxy_auth: str = "",
) -> bytes:
    """Test ve istemci uyumu için istek üretir."""
    parts = [
        _der_wrap_context(0, _der_encode_integer(VERSION_1)),
        _der_wrap_context(2, _der_encode_utf8(destination)),
    ]
    if proxy_auth:
        parts.append(_der_wrap_context(3, _der_encode_utf8(proxy_auth)))
    parts.append(_der_wrap_context(6, _der_encode_octet(x224_connection_request)))
    return _der_wrap(TAG_SEQUENCE, b"".join(parts))


def build_rdcleanpath_response(
    server_addr: str,
    x224_response: bytes,
    cert_chain: list[bytes],
) -> bytes:
    cert_octets = b"".join(_der_encode_octet(cert) for cert in cert_chain)
    parts = [
        _der_wrap_context(0, _der_encode_integer(VERSION_1)),
        _der_wrap_context(6, _der_encode_octet(x224_response)),
        _der_wrap_context(7, _der_wrap(TAG_SEQUENCE, cert_octets)),
        _der_wrap_context(9, _der_encode_utf8(server_addr)),
    ]
    return _der_wrap(TAG_SEQUENCE, b"".join(parts))


def build_rdcleanpath_error(error_code: int = 1, http_status_code: Optional[int] = 502) -> bytes:
    err_parts = [_der_wrap_context(0, _der_encode_integer(error_code))]
    if http_status_code is not None:
        err_parts.append(_der_wrap_context(1, _der_encode_integer(http_status_code)))
    parts = [
        _der_wrap_context(0, _der_encode_integer(VERSION_1)),
        _der_wrap_context(1, _der_wrap(TAG_SEQUENCE, b"".join(err_parts))),
    ]
    return _der_wrap(TAG_SEQUENCE, b"".join(parts))


def parse_destination(destination: str) -> tuple[str, int]:
    raw = (destination or "").strip()
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            raise RdCleanPathError("Geçersiz IPv6 hedefi")
        host = raw[1:end]
        rest = raw[end + 1 :]
        port = int(rest[1:]) if rest.startswith(":") else 3389
        return host, port
    if ":" in raw:
        host, _, port_s = raw.rpartition(":")
        try:
            return host, int(port_s)
        except ValueError:
            return raw, 3389
    return raw, 3389


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise RdCleanPathError("RDP sunucusu bağlantıyı kesti")
        buf.extend(chunk)
    return bytes(buf)


def _read_x224_confirm(sock: socket.socket) -> bytes:
    header = _recv_exact(sock, 4)
    if header[0] == 0x03:
        length = int.from_bytes(header[2:4], "big")
        if length < 4 or length > 8192:
            raise RdCleanPathError("X.224 yanıt uzunluğu geçersiz")
        rest = _recv_exact(sock, length - 4)
        return header + rest
    extra = sock.recv(4096)
    return header + extra


def perform_rdp_handshake(
    host: str,
    port: int,
    x224_request: bytes,
    *,
    timeout: float = 15.0,
) -> tuple[bytes, list[bytes], ssl.SSLSocket]:
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        sock.sendall(x224_request)
        x224_response = _read_x224_confirm(sock)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        tls_sock = ctx.wrap_socket(sock, server_hostname=host if host not in {"127.0.0.1", "::1"} else None)
        leaf = tls_sock.getpeercert(binary_form=True)
        chain = [leaf] if leaf else []
        if not chain:
            tls_sock.close()
            raise RdCleanPathError("RDP sunucu sertifikası alınamadı")
        tls_sock.settimeout(None)
        return x224_response, chain, tls_sock
    except Exception:
        try:
            sock.close()
        except Exception:
            pass
        raise
