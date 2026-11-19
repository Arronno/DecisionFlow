"""Allowlisted HTTPS with validated IP pinning, bounded bodies and manual redirects."""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

Resolver = Callable[[str], Awaitable[tuple[str, ...]]]


class ResearchFailure(Exception):
    def __init__(self, category: str, message: str) -> None:
        self.category = category
        super().__init__(message)


async def resolve(host: str) -> tuple[str, ...]:
    records = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return tuple(dict.fromkeys(str(record[4][0]) for record in records))


@dataclass(frozen=True)
class FetchPolicy:
    hosts: tuple[str, ...] = ("en.wikipedia.org",)
    max_bytes: int = 1_000_000
    max_characters: int = 50_000
    timeout_seconds: float = 15
    max_redirects: int = 3

    def __post_init__(self) -> None:
        if not (1 <= self.max_bytes <= 2_000_000 and 1 <= self.max_characters <= 100_000):
            raise ValueError("Invalid source size limits")
        if not (0 < self.timeout_seconds <= 60 and 0 <= self.max_redirects <= 5):
            raise ValueError("Invalid fetch limits")
        for host in self.hosts:
            if host != host.lower() or not host or any(c in host for c in "/:@*%[]"):
                raise ValueError("Allowlist requires exact lowercase DNS hosts")

    def canonical(self, value: str) -> httpx.URL:
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL:
            raise ResearchFailure("policy_denied", "Invalid source URL") from None
        if (
            len(value) > 2048
            or url.scheme != "https"
            or url.port not in (None, 443)
            or url.userinfo
            or url.host not in self.hosts
            or "%" in url.host
        ):
            raise ResearchFailure("policy_denied", "Source URL is outside the research policy")
        return url.copy_with(fragment=None)


@dataclass(frozen=True)
class Download:
    canonical_url: str
    final_url: str
    media_type: str
    body: bytes


@dataclass(frozen=True)
class Snapshot:
    canonical_url: str
    final_url: str
    title: str
    text: str


class TextExtractor(HTMLParser):
    """Text-only extraction. Scripts, styles and invisible containers are excluded."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.in_title = False
        self.parts: list[str] = []
        self.title: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "template"}:
            self.hidden += 1
        if tag == "title":
            self.in_title = True
        if tag in {"p", "div", "br", "li", "h1", "h2", "h3", "section", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "template"} and self.hidden:
            self.hidden -= 1
        if tag == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            if self.in_title:
                self.title.append(data)
            else:
                self.parts.append(data)


class SafeFetcher:
    def __init__(
        self,
        policy: FetchPolicy,
        *,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.policy = policy
        self.resolver = resolver
        self.transport = transport

    async def download(self, value: str, *, json: bool = False) -> Download:
        try:
            async with asyncio.timeout(self.policy.timeout_seconds):
                return await self._download(value, json=json)
        except (TimeoutError, httpx.TimeoutException):
            raise ResearchFailure("timeout", "Source download timed out") from None
        except (httpx.HTTPError, OSError, UnicodeError):
            raise ResearchFailure("source_unavailable", "Source download failed") from None

    async def _download(self, value: str, *, json: bool) -> Download:
        original = self.policy.canonical(value)
        current = original
        for hop in range(self.policy.max_redirects + 1):
            addresses = await self.resolver(current.host)
            if not addresses:
                raise ResearchFailure("source_unavailable", "Source hostname has no addresses")
            for address in addresses:
                try:
                    ip = ipaddress.ip_address(address)
                    if not ip.is_global or ip.is_multicast or ip.is_reserved:
                        raise ValueError
                    if isinstance(ip, ipaddress.IPv6Address) and (
                        ip.ipv4_mapped is not None
                        or ip.sixtofour is not None
                        or ip.teredo is not None
                    ):
                        raise ValueError
                except ValueError:
                    raise ResearchFailure(
                        "policy_denied", "Source resolves to a blocked address"
                    ) from None
            # One fresh client per hop prevents cookies and cross-host pooled TLS reuse.
            # Dial the literal validated IP; SNI and certificate checks use the DNS host.
            pinned = current.copy_with(host=addresses[0])
            async with (
                httpx.AsyncClient(
                    transport=self.transport,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=self.policy.timeout_seconds,
                ) as client,
                client.stream(
                    "GET",
                    pinned,
                    headers={
                        "Host": current.host,
                        "Accept-Encoding": "identity",
                        "User-Agent": "DecisionFlow/0.1 (bounded research)",
                    },
                    extensions={"sni_hostname": current.host},
                ) as response,
            ):
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if location is None or hop == self.policy.max_redirects:
                        raise ResearchFailure(
                            "policy_denied", "Source redirect limit or target invalid"
                        )
                    current = self.policy.canonical(urljoin(str(current), location))
                    continue
                if response.status_code != 200:
                    raise ResearchFailure(
                        "source_unavailable", "Source returned an unsuccessful status"
                    )
                media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                permitted = (
                    {"application/json"}
                    if json
                    else {"text/html", "text/plain", "text/markdown", "application/xhtml+xml"}
                )
                if media not in permitted:
                    raise ResearchFailure(
                        "unsupported_content", "Source content type is unsupported"
                    )
                # Refuse compressed responses rather than exposing an automatic decompressor
                # to untrusted compression bombs. identity is explicitly requested above.
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ResearchFailure(
                        "unsupported_content", "Compressed sources are unsupported"
                    )
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > self.policy.max_bytes:
                        raise ResearchFailure(
                            "unsupported_content", "Source exceeds download limit"
                        )
                    body.extend(chunk)
                return Download(str(original), str(current), media, bytes(body))
        raise AssertionError("Redirect loop exhausted")

    async def fetch(self, value: str) -> Snapshot:
        download = await self.download(value)
        try:
            text = download.body.decode("utf-8-sig", errors="strict")
        except UnicodeError:
            raise ResearchFailure("unsupported_content", "Source must contain UTF-8 text") from None
        title = httpx.URL(download.final_url).host
        if download.media_type in {"text/html", "application/xhtml+xml"}:
            parser = TextExtractor()
            parser.feed(text)
            text = "\n".join(
                line.strip() for line in "".join(parser.parts).splitlines() if line.strip()
            )
            title = " ".join("".join(parser.title).replace("\x00", "").split())[:200] or title
        text = text.replace("\x00", "").strip()[: self.policy.max_characters]
        if not text:
            raise ResearchFailure("unsupported_content", "Source has no extractable text")
        return Snapshot(download.canonical_url, download.final_url, title, text)
