"""零依赖 HTTP 客户端：超时、重试退避、按主机限流、代理、磁盘缓存。

为什么不用 requests / httpx
--------------------------
目标 API（MusicBrainz / Cover Art Archive / LRCLIB）都是简单 GET，
不需要 HTTP/2 与连接池复用；用标准库可以把依赖压到只剩 mutagen + PySide6，
单文件打包更小、DLL 冲突面更少，嵌入式 Python 环境下也更稳。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import random
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..core import paths

log = logging.getLogger(__name__)

APP_UA = "SeqAudioManager/0.1 ( https://github.com/seqaudio )"
DEFAULT_TIMEOUT = 12.0

#: 网易云图片 CDN 域名后缀，命中则补 Referer 防盗链头（否则部分封面 403）
_NETMUSIC_IMAGE_HOST_SUFFIX = "music.126.net"


class NetworkError(Exception):
    """统一的网络异常，携带可读原因，供 UI 展示。"""


@dataclass
class RetryPolicy:
    attempts: int = 3
    base_delay: float = 1.2
    max_delay: float = 12.0


class CircuitBreaker:
    """简易熔断器：某数据源连续失败 N 次后冷却一段时间，避免整批任务被拖死。

    需求 3.2.7 要求「数据源故障自动切换、限流退避」，熔断是其中最关键的一环：
    当 LRCLIB 大面积 503 或 Cover Art Archive 超时时，继续逐首重试毫无意义，
    只会把 1000 首的批量任务从几分钟拖到几小时。
    """

    def __init__(self, name: str, threshold: int = 3, cooldown: float = 180.0):
        """建熔断器：``threshold`` 次连续失败后冷却 ``cooldown`` 秒。

        ``threshold`` 下限钳到 1：设成 0 会导致首次失败就永远熔断，等于该数据源
        完全不可用。``_lock`` 保护计数与开闸时间 —— 批量任务的多个线程会同时
        报成功/失败。
        """
        self.name = name
        self.threshold = max(1, threshold)
        self.cooldown = cooldown
        self._failures = 0
        self._open_until = 0.0
        self._lock = threading.Lock()

    @property
    def is_open(self) -> bool:
        """熔断是否处于打开（拒绝请求）状态。

        冷却到期时顺手把状态复位：这样「到期」不需要额外定时器，任何一次查询
        都会自动收敛。复位后 ``_failures`` 也清零 —— 否则下次一次失败就又立刻
        熔断，形成永久死循环。
        """
        with self._lock:
            if self._open_until and time.monotonic() >= self._open_until:
                self._open_until = 0.0
                self._failures = 0
                return False
            return self._open_until > 0

    def allow(self) -> bool:
        """是否可以发起请求（``is_open`` 的语义化别名）。"""
        if self.is_open:
            return False
        return True

    def success(self) -> None:
        """报一次成功：清零失败计数并立即合闸。"""
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def failure(self) -> None:
        """报一次失败：累计到阈值就开闸。

        ``and not self._open_until`` 防止冷却期内反复刷新开闸时间 —— 那样在持续
        故障时熔断永远不会到期，数据源被永久封死。
        """
        with self._lock:
            self._failures += 1
            if self._failures >= self.threshold and not self._open_until:
                self._open_until = time.monotonic() + self.cooldown
                log.warning(
                    "%s 连续失败 %d 次，熔断 %.0f 秒后重试", self.name, self._failures, self.cooldown
                )


class HostRateLimiter:
    """按主机最小间隔限流 + 全局并发闸门（防止被 API 封 IP）。"""

    def __init__(self, max_concurrency: int = 4):
        """建限流器：按主机的上次请求时间表 + 全局并发信号量。

        ``max(1, max_concurrency)``：并发度 0 会让信号量永远拿不到，所有请求
        永久阻塞 —— 配置里读到 0 是常见情况（滑杆拖到底）。
        """
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}
        self._semaphore = threading.Semaphore(max(1, max_concurrency))

    def wait(self, host: str, min_interval: float) -> None:
        """按主机最小间隔阻塞等待，保证同一主机两次请求不早于 ``min_interval``。

        在锁内 ``sleep`` 是刻意的：这样同一主机的多个线程会真正串行排队。若释放
        锁再睡，两个线程会同时算出「还没到时间」并一起发出去，限流形同虚设。
        不同主机互不阻塞（各看自己的 ``_last`` 项）。

        ``min_interval <= 0`` 直接返回：多数接口不限流，省一次加锁。
        """
        if min_interval <= 0:
            return
        with self._lock:
            last = self._last.get(host, 0.0)
            now = time.monotonic()
            delay = last + min_interval - now
            if delay > 0:
                time.sleep(delay)
                now = time.monotonic()
            self._last[host] = now

    def gate(self):
        """返回全局并发信号量，供 ``with`` 语句限制同时在飞的请求数。"""
        return self._semaphore


class DiskCache:
    """URL 级 JSON 缓存，减少重复请求（需求 3.2.7 检索结果本地缓存）。"""

    def __init__(self, directory: Optional[Path] = None, ttl_days: int = 30):
        """建 URL 缓存目录并换算 TTL。

        ``max(1, ttl_days)``：TTL 设成 0 天会让缓存永远立即过期，等于每次请求
        都重来；下限 1 天至少能挡住同一次批量任务里的重复查询。
        """
        self.directory = directory or (paths.cache_dir() / "http")
        self.directory.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = max(1, ttl_days) * 86400

    def _key(self, url: str) -> Path:
        """URL → 缓存文件路径：``<目录>/<sha1 前 2 位>/<sha1>.json``。

        分子目录（前两位十六进制）是为了避免单个目录塞进上万个小文件 —— 
        Windows 上目录项过多会显著拖慢 ``exists()``。
        """
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return self.directory / digest[:2] / f"{digest}.json"

    def get(self, url: str) -> Optional[Any]:
        """读缓存；不存在、过期或解析失败一律返回 ``None``。

        用文件 ``mtime`` 判过期而不是在 JSON 里存时间戳：写入时不用多包一层
        结构，且用户手动删改缓存文件也能自然生效。
        """
        path = self._key(url)
        try:
            if not path.exists():
                return None
            if time.time() - path.stat().st_mtime > self.ttl_seconds:
                return None
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def set(self, url: str, payload: Any) -> None:
        """写缓存：先写 ``.tmp`` 再原子替换，失败静默忽略。

        缓存是纯优化：磁盘满、权限不足、路径过长都不该让一次成功的网络请求
        变成失败。原子替换则保证并发读不会读到半个 JSON。
        """
        path = self._key(url)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass

    def clear(self) -> int:
        """清空缓存，返回删除的文件数。单个文件删除失败跳过（可能正被别的进程占用）。"""
        count = 0
        for item in self.directory.rglob("*.json"):
            try:
                item.unlink()
                count += 1
            except OSError:
                continue
        return count


class HttpClient:
    def __init__(
        self,
        *,
        proxy: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        user_agent: str = APP_UA,
        concurrency: int = 4,
        retry: Optional[RetryPolicy] = None,
        cache: Optional[DiskCache] = None,
        offline: bool = False,
    ):
        """建客户端：记录代理、超时、重试策略、缓存与离线开关，然后装配 opener。

        ``cache is not None`` 而不是 ``cache or DiskCache()``：调用方传进来的空缓存
        对象也是合法值，用 ``or`` 会把它悄悄换成一个新的默认缓存（丢配置）。
        """
        self.proxy = proxy.strip()
        self.timeout = timeout
        self.user_agent = user_agent
        self.retry = retry or RetryPolicy()
        self.cache = cache if cache is not None else DiskCache()
        self.offline = offline
        self.limiter = HostRateLimiter(concurrency)
        self._build_opener()

    def _build_opener(self) -> None:
        """装配 urllib 的 opener：有代理就显式挂 ProxyHandler，没代理就留空。

        代理串没写协议时补 ``http://``：用户在设置里多半只填 ``127.0.0.1:7890``，
        缺协议会让 ``ProxyHandler`` 直接抛异常。
        不传 handler 时 urllib 会自动读系统代理（IE/环境变量），这正是我们要的
        默认行为 —— 不能写死 ``ProxyHandler({})``，那会把系统代理也一起禁掉。
        """
        if self.proxy:
            if "://" not in self.proxy:
                self.proxy = "http://" + self.proxy
            handler = urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
            self._opener = urllib.request.build_opener(handler)
        else:
            # 不传 handler：沿用系统代理设置（IE/系统级代理）
            self._opener = urllib.request.build_opener()

    # ------------------------------------------------------------ 请求

    def _request(
        self,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        accept: str = "application/json",
        attempts: Optional[int] = None,
        timeout: Optional[float] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[bytes, str]:
        """发一次 GET（含重试与退避），返回 ``(原始字节, Content-Type)``。

        几个关键约定：

        * **404/400 不重试**：资源不存在或参数错，重试一百次也一样，直接抛可读错误。
        * **429/5xx 重试**：这是「服务器暂时不行」，指数退避 + 抖动（``random.uniform``）
          避免多个线程同步重试把对方再次打挂。
        * **超时/连接错误也重试**：DNS 抖动、代理暂时不可用都属于这一类。
        * **gzip 手动解压**：标准库不会自动处理 ``Content-Encoding``，不解压就把
          压缩字节当 JSON 喂给 ``json.loads``，报错信息完全对不上真实原因。
        * **信号量包住整个重试循环**：保证同时在飞的请求数受控，而不是每次重试
          各自占一个位置。
        """
        if self.offline:
            raise NetworkError("离线模式已开启")
        if params:
            query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
            url = f"{url}{'&' if '?' in url else '?'}{query}"

        last_error: Optional[Exception] = None
        total_attempts = max(1, attempts if attempts is not None else self.retry.attempts)
        use_timeout = timeout if timeout is not None else self.timeout

        base_headers = {
            "User-Agent": self.user_agent,
            "Accept": accept,
            "Accept-Encoding": "gzip",
        }
        if headers:
            base_headers.update(headers)

        with self.limiter.gate():
            for attempt in range(1, total_attempts + 1):
                request = urllib.request.Request(
                    url,
                    headers=base_headers,
                )
                try:
                    with self._opener.open(request, timeout=use_timeout) as response:
                        raw = response.read()
                        if response.headers.get("Content-Encoding") == "gzip":
                            raw = gzip.decompress(raw)
                        return raw, response.headers.get("Content-Type", "")
                except urllib.error.HTTPError as exc:
                    last_error = exc
                    if exc.code in (404, 400):
                        raise NetworkError(f"未找到（HTTP {exc.code}）") from exc
                    if exc.code == 429 or exc.code >= 500:
                        delay = min(
                            self.retry.max_delay,
                            self.retry.base_delay * (2 ** (attempt - 1)) + random.uniform(0, 0.4),
                        )
                        log.warning("HTTP %s %s，%.1fs 后重试（%d/%d）", exc.code, url, delay,
                                    attempt, total_attempts)
                        if attempt < total_attempts:
                            time.sleep(delay)
                        continue
                    raise NetworkError(f"HTTP {exc.code}：{url}") from exc
                except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
                    last_error = exc
                    delay = min(
                        self.retry.max_delay,
                        self.retry.base_delay * (2 ** (attempt - 1)),
                    )
                    log.warning("网络错误 %s，%.1fs 后重试（%d/%d）：%s", url, delay,
                                attempt, total_attempts, exc)
                    if attempt < total_attempts:
                        time.sleep(delay)
                    continue
        raise NetworkError(f"请求失败：{last_error}")

    # ------------------------------------------------------------ 便捷方法

    def get_json(
        self,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        min_interval: float = 0.0,
        use_cache: bool = True,
        attempts: Optional[int] = None,
        timeout: Optional[float] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> Any:
        """取 JSON（走缓存、按主机限流、兼容 JSONP）。

        缓存键用**拼好参数的完整 URL**，不能用裸 ``url`` —— 同一个接口不同查询参数
        （专辑名不同）会互相覆盖，表现为「搜 A 得到 B 的结果」。
        JSONP 兜底是给 QQ 音乐这类接口准备的：它们返回
        ``MusicJsonCallback({...})``，直接 ``json.loads`` 必失败。
        """
        full = url
        if params:
            query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
            full = f"{url}?{query}"
        if use_cache:
            cached = self.cache.get(full)
            if cached is not None:
                return cached
        self.limiter.wait(urllib.parse.urlparse(full).netloc, min_interval)
        raw, _ = self._request(
            url, params=params, attempts=attempts, timeout=timeout, headers=headers
        )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # 兼容 JSONP：MusicJsonCallback({...}) —— QQ 音乐等接口可能包一层
            payload = _strip_jsonp(raw)
            if payload is None:
                raise NetworkError(f"响应不是合法 JSON：{exc}") from exc
        if use_cache:
            self.cache.set(full, payload)
        return payload

    def get_bytes(
        self,
        url: str,
        *,
        min_interval: float = 0.0,
        max_size: int = 12 * 1024 * 1024,
        attempts: int = 1,
        timeout: float = 8.0,
    ) -> Optional[bytes]:
        """取二进制资源（封面图）。

        封面属于「有则更好」的可选数据，默认只尝试 1 次、8 秒超时 ——
        不能让一张取不到的图把整批任务拖死。
        """
        self.limiter.wait(urllib.parse.urlparse(url).netloc, min_interval)
        headers: Optional[dict[str, str]] = None
        if urllib.parse.urlparse(url).netloc.lower().endswith(_NETMUSIC_IMAGE_HOST_SUFFIX):
            headers = {"Referer": "https://music.163.com/"}
        raw, _ = self._request(
            url,
            accept="image/*",
            attempts=attempts,
            timeout=min(self.timeout, timeout),
            headers=headers,
        )
        if len(raw) > max_size:
            log.warning("封面体积超限已丢弃：%s bytes", len(raw))
            return None
        return raw


def sniff_image_mime(data: bytes) -> str:
    """按文件头魔数判断图片 MIME，认不出时按 JPEG 处理。

    为什么不看 URL 后缀：封面 URL 经常是无扩展名的 CDN 路径，后缀不可信。
    默认回 JPEG 是实用选择 —— 写进标签时 MIME 只影响极少数播放器的显示，
    而 JPEG 是兼容性最好的那个。
    """
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return "image/jpeg"


def _strip_jsonp(raw: bytes) -> Optional[Any]:
    """剥离 JSONP 包装（``MusicJsonCallback({...})``），返回解析后的对象。

    解析失败返回 ``None``，由调用方决定是否抛错。
    """
    try:
        text = raw.decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return None
    start = text.find("(")
    end = text.rfind(")")
    if start == -1 or end <= start:
        return None
    try:
        return json.loads(text[start + 1 : end])
    except json.JSONDecodeError:
        return None
