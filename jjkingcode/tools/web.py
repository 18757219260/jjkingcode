"""tools_web.py — Web tool implementations: WebFetch, WebSearch."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse


_DEFAULT_WEB_FETCH_MAX_BYTES = 512 * 1024
_DEFAULT_WEB_MAX_SECONDS = 30
_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def validate_public_url(url: str) -> str | None:
    """Reject non-HTTP(S) schemes and private/loopback/link-local/metadata network targets."""
    if not isinstance(url, str) or not url.strip():
        return "Error: URL must be a non-empty string."
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return f"Error: only http:// and https:// URLs with a valid host are supported (got '{url}')."
    if os.environ.get("JJKINGCODE_ALLOW_PRIVATE_WEB") == "1":
        return None
    host = parsed.hostname.strip().lower().rstrip(".")
    if host in {"localhost", "0.0.0.0"} or host.endswith((".localhost", ".local", ".internal")):
        return f"Error: access to local/private host '{parsed.hostname}' is blocked by SSRF policy."
    try:
        ip = ipaddress.ip_address(host)
        checked = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
        if not checked.is_global or checked.is_multicast or checked.is_reserved:
            return f"Error: access to non-public IP '{host}' is blocked by SSRF policy."
        return None
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        # Offline/stubbed tests or transient DNS error; transport handles connectivity.
        return None
    for _fam, _kind, _proto, _canon, sockaddr in infos:
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
            if isinstance(resolved, ipaddress.IPv6Address) and resolved.ipv4_mapped:
                resolved = resolved.ipv4_mapped
            if resolved in _FAKE_IP_NET:
                continue
            if not resolved.is_global or resolved.is_multicast or resolved.is_reserved:
                return f"Error: '{host}' resolved to non-public IP '{sockaddr[0]}', blocked by SSRF policy."
        except ValueError:
            return f"Error: '{host}' resolved to invalid IP, blocked by SSRF policy."
    return None

# HTML void elements emit no matching end tag (when written bare, e.g.
# ``<img>``/``<br>`` as DuckDuckGo serves them), so depth counters that
# increment on every start tag and decrement on every end tag would drift.
_VOID_ELEMENTS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})


def _coerce_max_seconds(value: int | float) -> float:
    try:
        return float(max(1, float(value)))
    except (TypeError, ValueError):
        return float(_DEFAULT_WEB_MAX_SECONDS)


_IGNORED_HTML_TAGS = frozenset({"script", "style", "noscript", "template"})
_SNIPPET_CLASS_PREFIXES = ("c-abstract", "content-right", "VwiC3b", "IsZvec", "BNeawe")


class _HTMLTextExtractor(HTMLParser):
    """Extract visible HTML text without regex backtracking hazards."""

    def __init__(self, char_cap: int):
        super().__init__(convert_charrefs=True)
        self._char_cap = char_cap
        self._parts: list[str] = []
        self._chars = 0
        self._ignored_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _IGNORED_HTML_TAGS:
            self._ignored_depth += 1

    def handle_endtag(self, tag):
        if tag in _IGNORED_HTML_TAGS:
            self._ignored_depth = max(0, self._ignored_depth - 1)

    def handle_data(self, data):
        if self._ignored_depth or not data or self._chars >= self._char_cap:
            return
        text = " ".join(data.split())
        if not text:
            return
        remaining = self._char_cap - self._chars
        self._parts.append(text[:remaining])
        self._chars += min(len(text), remaining)

    def get_text(self) -> str:
        return " ".join(self._parts).strip()


class _DuckDuckGoResultParser(HTMLParser):
    """Small, bounded parser for DuckDuckGo's HTML-only result cards."""

    def __init__(self, result_cap: int = 8, field_cap: int = 4_000):
        super().__init__(convert_charrefs=True)
        self._result_cap = result_cap
        self._field_cap = field_cap
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._result_div_depth = 0
        self._title_depth = 0
        self._snippet_depth = 0

    @staticmethod
    def _classes(attrs) -> set[str]:
        # A valueless attribute (e.g. ``<div class>``) yields ('class', None),
        # so ``.get("class", "")`` returns None, not the default — guard with
        # ``or ""`` so a single bare attribute can't crash the whole parse.
        return set((dict(attrs).get("class") or "").split())

    def _finish_current(self) -> None:
        if self._current and (self._current["title"] or self._current["link"]):
            self.results.append(self._current)
        self._current = None
        self._result_div_depth = 0
        self._title_depth = 0
        self._snippet_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _VOID_ELEMENTS:
            # No end tag will follow, so touching the depth counters here would
            # leave title/snippet depth permanently offset and misattribute the
            # rest of the result's text.
            return
        if self._current is None and tag != "div":
            return
        classes = self._classes(attrs) if attrs else set()
        if tag == "div" and "result" in classes:
            self._finish_current()
            if len(self.results) < self._result_cap:
                self._current = {"title": "", "link": "", "snippet": ""}
                self._result_div_depth = 1
        if self._current is None:
            return
        if tag == "div" and not ("result" in classes and self._result_div_depth == 1):
            self._result_div_depth += 1
        if "result__title" in classes or self._title_depth:
            self._title_depth += 1
        if "result__snippet" in classes or self._snippet_depth:
            self._snippet_depth += 1
        if tag == "a" and self._title_depth and attrs:
            href = dict(attrs).get("href")
            if href:
                self._current["link"] = href[:self._field_cap]

    def handle_endtag(self, tag):
        if tag in _VOID_ELEMENTS:
            # Mirror handle_starttag: a self-closed void tag (``<br/>``) drives
            # the parser's default start+end pair, so skip it on both sides to
            # keep the depth counters balanced.
            return
        if tag == "div" and self._current is not None:
            self._result_div_depth -= 1
            if self._result_div_depth <= 0:
                self._finish_current()
                return
        if self._title_depth:
            self._title_depth -= 1
        if self._snippet_depth:
            self._snippet_depth -= 1

    def handle_data(self, data):
        if self._current is None or not data:
            return
        field = "title" if self._title_depth else "snippet" if self._snippet_depth else None
        if not field:
            return
        text = " ".join(data.split())
        if not text:
            return
        existing = self._current[field]
        if len(existing) < self._field_cap:
            separator = " " if existing else ""
            self._current[field] = (existing + separator + text)[:self._field_cap]

    def close(self):
        super().close()
        self._finish_current()


async def _read_response_bytes_async(
    response,
    max_bytes: int,
    deadline: float,
) -> tuple[bytes, bool]:
    """Bound raw response bytes while allowing cancellation of a stalled body."""
    data = bytearray()
    truncated = False
    try:
        content_length = int(response.headers.get("content-length", ""))
    except (TypeError, ValueError):
        content_length = None

    async for chunk in response.aiter_raw():
        if time.monotonic() >= deadline:
            truncated = True
            break
        remaining = max_bytes - len(data)
        if remaining <= 0:
            truncated = True
            break
        if len(chunk) > remaining:
            data.extend(chunk[:remaining])
            truncated = True
            break
        data.extend(chunk)
        if len(data) == max_bytes:
            truncated = content_length is None or content_length > len(data)
            break

    if content_length is not None:
        truncated = truncated or content_length > len(data)
    return bytes(data), truncated


async def _stream_identity_bytes_async_impl(
    httpx,
    url: str,
    *,
    params: dict | None,
    headers: dict[str, str],
    max_bytes: int,
    deadline: float,
) -> tuple[bytes | None, bool, dict, str, str | None]:
    """Async transport path; outer ``wait_for`` owns the global deadline."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, True, {}, "utf-8", "Error: web request exceeded its elapsed-time budget."

    async with httpx.AsyncClient(
        headers=headers,
        timeout=remaining,
        follow_redirects=False,
    ) as client:
        current_url = url
        current_params = params
        for redirect_count in range(6):
            blocked = validate_public_url(current_url)
            if blocked:
                return None, True, {}, "utf-8", blocked
            request = client.build_request("GET", current_url, params=current_params)
            response = await client.send(request, stream=True)
            try:
                response_headers = dict(response.headers)
                status = getattr(response, "status_code", 0)
                location = response_headers.get("location")
                if status in {301, 302, 303, 307, 308} and location:
                    if redirect_count == 5:
                        return None, True, {}, "utf-8", "Error: web request exceeded 5 redirects."
                    current_url = urljoin(str(getattr(response, "url", current_url)), location)
                    current_params = None
                    continue
                response.raise_for_status()
                content_encoding = response_headers.get("content-encoding", "identity").lower()
                if content_encoding not in {"", "identity"}:
                    return (
                        None, True, {}, "utf-8",
                        "Error: compressed HTTP responses are not accepted; retry with identity encoding.",
                    )
                raw, truncated = await _read_response_bytes_async(
                    response, max_bytes, deadline,
                )
                return raw, truncated, response_headers, response.encoding or "utf-8", None
            finally:
                await response.aclose()
    return None, True, {}, "utf-8", "Error: web request could not resolve redirects."


async def _stream_identity_bytes_async(
    httpx,
    url: str,
    *,
    params: dict | None,
    headers: dict[str, str],
    max_bytes: int,
    deadline: float,
) -> tuple[bytes | None, bool, dict, str, str | None]:
    """Enforce one cancellable elapsed-time budget for the entire request."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, True, {}, "utf-8", "Error: web request exceeded its elapsed-time budget."
    try:
        return await asyncio.wait_for(
            _stream_identity_bytes_async_impl(
                httpx, url, params=params, headers=headers,
                max_bytes=max_bytes, deadline=deadline,
            ),
            timeout=remaining,
        )
    except asyncio.TimeoutError:
        return None, True, {}, "utf-8", "Error: web request exceeded its elapsed-time budget."


_ASYNC_DISPATCH_POOL: ThreadPoolExecutor | None = None
_ASYNC_DISPATCH_LOCK = threading.Lock()


def _get_async_dispatch_pool() -> ThreadPoolExecutor:
    global _ASYNC_DISPATCH_POOL
    if _ASYNC_DISPATCH_POOL is None:
        with _ASYNC_DISPATCH_LOCK:
            if _ASYNC_DISPATCH_POOL is None:
                _ASYNC_DISPATCH_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="webfetch_async")
    return _ASYNC_DISPATCH_POOL


def _stream_bounded_identity_bytes(httpx, url: str, *, params: dict | None,
                                   headers: dict[str, str], max_bytes: int,
                                   deadline: float) -> tuple[bytes | None, bool, dict, str, str | None]:
    coro = _stream_identity_bytes_async(
        httpx, url, params=params, headers=headers,
        max_bytes=max_bytes, deadline=deadline,
    )
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        return _get_async_dispatch_pool().submit(asyncio.run, coro).result()
    return asyncio.run(coro)


def _webfetch(
    url: str,
    prompt: str = None,
    max_bytes: int = _DEFAULT_WEB_FETCH_MAX_BYTES,
    max_seconds: int | float = _DEFAULT_WEB_MAX_SECONDS,
) -> str:
    try:
        import httpx
        byte_limit = max(1, int(max_bytes or _DEFAULT_WEB_FETCH_MAX_BYTES))
        seconds = _coerce_max_seconds(max_seconds)
        deadline = time.monotonic() + seconds
        raw, source_truncated, response_headers, encoding, error = _stream_bounded_identity_bytes(
            httpx, url, params=None,
            headers={"User-Agent": "JjKingCode/1.0", "Accept-Encoding": "identity"},
            max_bytes=byte_limit, deadline=deadline,
        )
        if error:
            return error
        assert raw is not None
        content_type = response_headers.get("content-type", "")

        text = raw.decode(encoding, errors="replace")
        if "html" in content_type.lower():
            extractor = _HTMLTextExtractor(char_cap=25_000)
            extractor.feed(text)
            extractor.close()
            text = extractor.get_text()

        output = text[:25000]
        if source_truncated:
            output += (
                f"\n\n[... WebFetch stopped after {len(raw):,} response bytes "
                "at its configured byte bound or elapsed collection budget ...]"
            )
        return output
    except ImportError:
        return "Error: httpx not installed — run: pip install httpx"
    except Exception as e:
        return f"Error: {e}"


_ENGINES = {
    "bing": ("https://cn.bing.com/search", "q"),
    "baidu": ("https://www.baidu.com/s", "wd"),
    "google": ("https://www.google.com/search", "q"),
    "duckduckgo": ("https://html.duckduckgo.com/html/", "q"),
}
_ROUTES = {"domestic": ("bing", "baidu"), "international": ("google", "duckduckgo")}


def search_provider(config: dict) -> str:
    default = os.environ.get("JJKINGCODE_WEB_SEARCH_PROVIDER") or "auto"
    return str(config.get("web_search_provider") or default).strip().lower()


class _SearchParser(HTMLParser):
    """Read static result headings, including links wrapping Google headings."""

    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.results = []
        self.anchor = ""
        self.heading = "h2" if engine == "bing" else "h3"
        self.in_heading = False
        self.snippet_tag = ""
        self.snippet_depth = 0
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = ""
            for k, v in attrs:
                if k == "href":
                    href = v or ""
                    break
            self.anchor = href[:4000]
            if self.in_heading:
                self.current["link"] = self.anchor
        if tag == self.heading:
            self.current = {"title": "", "link": self.anchor, "snippet": ""}
            self.in_heading = True
            self.snippet_depth = 0
        elif self.snippet_depth:
            self.snippet_depth += tag == self.snippet_tag
        elif self.current and not self.in_heading and not self.current["snippet"]:
            if tag == "p":
                self.snippet_tag = tag
                self.snippet_depth = 1
            elif attrs:
                cls_val = ""
                for k, v in attrs:
                    if k == "class":
                        cls_val = v or ""
                        break
                if cls_val and any(c.startswith(_SNIPPET_CLASS_PREFIXES) for c in cls_val.split()):
                    self.snippet_tag = tag
                    self.snippet_depth = 1

    def handle_endtag(self, tag):
        if tag == "a":
            self.anchor = ""
        if tag == self.heading and self.in_heading:
            self.in_heading = False
            if self.current["title"] and self.current["link"] and len(self.results) < 8:
                self.results.append(self.current)
        if self.snippet_depth and tag == self.snippet_tag:
            self.snippet_depth -= 1

    def handle_data(self, data):
        if self.in_heading or self.snippet_depth:
            field = "title" if self.in_heading else "snippet"
            existing = self.current[field]
            if len(existing) < 4000:
                self.current[field] = (existing + data)[:4000]


def _result_url(engine, href):
    if not href or href.startswith("#"):
        return ""
    url = urljoin(_ENGINES[engine][0], href)
    parsed = urlparse(url)
    if engine == "google" and parsed.path == "/url" and parsed.hostname == "www.google.com":
        params = parse_qs(parsed.query)
        url = (params.get("q") or params.get("url") or [""])[0]
    elif engine == "duckduckgo" and parsed.hostname in {"duckduckgo.com", "html.duckduckgo.com"}:
        url = parse_qs(parsed.query).get("uddg", [url])[0]
    parsed = urlparse(url)
    return url if parsed.scheme in {"http", "https"} and parsed.hostname else ""


_ROUTE_TTL = 300
_route_lock = threading.Lock()
_route_cache: tuple[float, tuple[str, str]] = (0.0, _ROUTES["domestic"])


def _search_once(httpx, engine, query, limit, deadline):
    url, key = _ENGINES[engine]
    used = 0
    try:
        raw, truncated, _, encoding, error = _stream_bounded_identity_bytes(
            httpx, url, params={key: query},
            headers={"User-Agent": "Mozilla/5.0 (compatible)", "Accept-Encoding": "identity"},
            max_bytes=limit, deadline=deadline,
        )
        if error or raw is None:
            return "", 0
        used = len(raw)
        parser = _DuckDuckGoResultParser() if engine == "duckduckgo" else _SearchParser(engine)
        parser.feed(raw.decode(encoding, errors="replace"))
        parser.close()
        entries = {}
        for item in parser.results:
            link = _result_url(engine, item["link"])
            title = " ".join(item["title"].split())
            if link and title:
                snippet = " ".join(item["snippet"].split())
                entries.setdefault(link, f"**{title}**\n{link}\n{snippet}")
        output = "\n\n".join(entries.values())
        if output and truncated:
            output += f"\n\n[... WebSearch stopped after {used:,} response bytes at its configured budget ...]"
        return output, used
    except (httpx.HTTPError, OSError, ValueError, LookupError):
        return "", used


def _auto_route(httpx, remaining, deadline):
    global _route_cache
    # A single cold caller probes; waiting must not exhaust the search budget.
    budget = min(3.0, max(0.0, deadline - time.monotonic()) / 3)
    if not _route_lock.acquire(timeout=budget):
        return _ROUTES["domestic"], remaining
    try:
        expires, route = _route_cache
        now = time.monotonic()
        if now < expires:
            return route, remaining
        limit = min(128 * 1024, remaining // 4)
        if limit < 8192 or deadline - now < 1:
            return _ROUTES["domestic"], remaining
        available = []
        for engine in ("google", "bing"):
            stop = min(deadline, time.monotonic() + budget / 2)
            output, used = _search_once(httpx, engine, "example", limit, stop)
            remaining -= used
            if output:
                available.append(engine)
        if len(available) == 2:
            route = ("google", "bing")
        elif "google" in available:
            route = _ROUTES["international"]
        else:
            route = _ROUTES["domestic"]
        _route_cache = (time.monotonic() + (_ROUTE_TTL if available else 30), route)
        return route, remaining
    finally:
        _route_lock.release()


def _record_auto_failure(route):
    global _route_cache
    if not _route_lock.acquire(blocking=False):
        return
    try:
        expires, current = _route_cache
        if current == route:
            # Limit repeated timeouts without permanently reordering the engines.
            _route_cache = (min(expires, time.monotonic() + 30), route[::-1])
    finally:
        _route_lock.release()


def _websearch(query: str, max_bytes: int = _DEFAULT_WEB_FETCH_MAX_BYTES,
               max_seconds: int | float = _DEFAULT_WEB_MAX_SECONDS, *, config=None) -> str:
    from jjkingcode.tools.registry import ToolOutcome

    provider = search_provider(config or {})
    engines = _ROUTES.get(provider, (provider,))
    if provider != "auto" and provider not in _ENGINES and provider not in _ROUTES:
        return ToolOutcome("Error: unsupported web search provider.", "error", "invalid_provider")
    try:
        import httpx
    except ImportError:
        return "Error: httpx not installed — run: pip install httpx"
    attempted = []
    remaining = max(1, int(max_bytes or _DEFAULT_WEB_FETCH_MAX_BYTES))
    deadline = time.monotonic() + _coerce_max_seconds(max_seconds)
    if provider == "auto":
        engines, remaining = _auto_route(httpx, remaining, deadline)
    for index, engine in enumerate(engines):
        now = time.monotonic()
        if remaining <= 0 or now >= deadline:
            break
        attempted.append(engine)
        stop = now + (deadline - now) / (len(engines) - index)
        output, used = _search_once(httpx, engine, query, remaining, stop)
        remaining -= used
        if output:
            return output
        if provider == "auto" and index == 0 and remaining > 0:
            _record_auto_failure(engines)
    message = "Error: WebSearch found no usable results from " + ", ".join(attempted) + "."
    return ToolOutcome(message, "error", "search_unavailable")
