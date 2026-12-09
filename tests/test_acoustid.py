"""AcoustID 指纹查库（P0-4）的离线用例。

**绝不联网**：所有 HTTP 交互都走假客户端，``fpcalc`` 交互都走替身
``subprocess.run``。这套用例必须能在无网络、无 fpcalc 的机器上跑通 ——
否则它就变成了「只有装了外部工具的开发者才能验证」的测试，CI 上毫无价值。

覆盖三块：
1. **探测**：``data/tools/`` 优先于系统 PATH，都没有时功能判不可用。
2. **指纹**：正常 JSON、退出码非 0、坏 JSON、超时、argv 形态。
3. **查询**：四种错误分支必须分开（用户下一步动作完全不同），以及
   响应里结构坏掉的条目要逐条跳过而不是整批失败。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from seqaudio.net import acoustid  # noqa: E402
from seqaudio.net.http import NetworkError  # noqa: E402


class FakeClient:
    """假 HttpClient：记录调用参数并按预置结果返回/抛错。

    只实现 ``get_json``：被测代码只用到这一个方法，多实现别的反而会让
    「被测代码是不是偷偷调了别的方法」变得不可见。
    """

    def __init__(self, payload=None, error: Exception | None = None) -> None:
        """``payload`` 为返回体；``error`` 非空则抛它（模拟网络层失败）。"""
        self.payload = payload
        self.error = error
        self.calls: list[dict] = []

    def get_json(self, url, **kwargs):
        """记录 ``(url, kwargs)`` 后返回预置负载或抛预置异常。"""
        self.calls.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        return self.payload


def _completed(stdout: str = "", returncode: int = 0, stderr: str = "") -> "subprocess.CompletedProcess":
    """造一个 ``subprocess.run`` 的返回值替身。"""
    return subprocess.CompletedProcess(
        args=["fpcalc"], returncode=returncode, stdout=stdout, stderr=stderr)


class _TmpCase(unittest.TestCase):
    """提供隔离的临时目录（绝不碰真实 data/）。"""

    def setUp(self) -> None:
        """建临时根目录，并把它当成 ``paths.data_dir()``。"""
        self._tmp = tempfile.mkdtemp(prefix="seq_acoustid_")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.root = Path(self._tmp)

    def patch_data_dir(self) -> None:
        """把 ``paths.data_dir`` 指向临时目录，让 ``data/tools`` 落在沙箱内。"""
        patcher = mock.patch("seqaudio.core.paths.data_dir", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_tool(self, name: str = "fpcalc.exe") -> Path:
        """在 ``<tmp>/tools/`` 下造一个假的 fpcalc 文件。"""
        tools = self.root / "tools"
        tools.mkdir(parents=True, exist_ok=True)
        target = tools / name
        target.write_bytes(b"fake-binary")
        return target


# ---------------------------------------------------------------- 探测


class FindFpcalc(_TmpCase):
    """定位 fpcalc 的顺序与缺失判定。"""

    def test_prefers_data_tools(self) -> None:
        """``data/tools/fpcalc.exe`` 存在时优先返回它。

        顺序是产品决策：便携版用户把文件丢进程序目录就该生效，不能被机器上
        另一份老版本 fpcalc 抢走（版本差异会表现为「莫名识别不出来」）。
        """
        self.patch_data_dir()
        tool = self.make_tool()
        with mock.patch.object(acoustid.shutil, "which", return_value="/usr/bin/fpcalc"):
            found = acoustid.find_fpcalc()
        self.assertEqual(found, tool)

    def test_falls_back_to_path(self) -> None:
        """便携目录没有时用系统 PATH 里的那一个。"""
        self.patch_data_dir()  # 临时目录里没有 tools/
        with mock.patch.object(acoustid.shutil, "which", return_value="/usr/bin/fpcalc"):
            found = acoustid.find_fpcalc()
        self.assertEqual(found, Path("/usr/bin/fpcalc"))

    def test_missing_everywhere_returns_none_and_unavailable(self) -> None:
        """两处都没有 → ``None``，且 ``available()`` 为 False（UI 据此置灰）。"""
        self.patch_data_dir()
        with mock.patch.object(acoustid.shutil, "which", return_value=None):
            self.assertIsNone(acoustid.find_fpcalc())
            self.assertFalse(acoustid.available())


# ---------------------------------------------------------------- 指纹


class FingerprintFile(_TmpCase):
    """调 fpcalc 算指纹：成功路径与四种失败路径。"""

    def setUp(self) -> None:
        """固定 fpcalc 的位置，让用例专注在 subprocess 交互上。"""
        super().setUp()
        self.exe = self.root / "fpcalc.exe"
        self.exe.write_bytes(b"fake")
        patcher = mock.patch.object(acoustid, "find_fpcalc", return_value=self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.media = self.root / "song.flac"
        self.media.write_bytes(b"not-really-flac")

    def test_parses_duration_and_fingerprint(self) -> None:
        """正常 JSON → 正确取出 duration 与 fingerprint。"""
        payload = json.dumps({"duration": 214.5, "fingerprint": "AQADtEmi..."})
        with mock.patch.object(acoustid.subprocess, "run", return_value=_completed(payload)):
            fp = acoustid.fingerprint_file(self.media)
        self.assertIsNotNone(fp)
        assert fp is not None
        self.assertAlmostEqual(fp.duration, 214.5, places=3)
        self.assertEqual(fp.fingerprint, "AQADtEmi...")

    def test_nonzero_exit_returns_none(self) -> None:
        """fpcalc 退出码非 0 → ``None``，不抛（一条坏文件不该打断整批）。"""
        with mock.patch.object(acoustid.subprocess, "run",
                               return_value=_completed("", returncode=2, stderr="bad file")):
            self.assertIsNone(acoustid.fingerprint_file(self.media))

    def test_invalid_json_returns_none(self) -> None:
        """输出不是合法 JSON → ``None``，不抛。"""
        with mock.patch.object(acoustid.subprocess, "run",
                               return_value=_completed("DURATION=12\nnot json at all")):
            self.assertIsNone(acoustid.fingerprint_file(self.media))

    def test_timeout_returns_none(self) -> None:
        """超时 → ``None``，不抛。

        为什么这条必须存在：fpcalc 遇到损坏容器会挂住不退，没有超时会让整个
        批处理卡死在一条坏文件上 —— 那是「一条文件拖死万首曲库」的失败模式。
        """
        with mock.patch.object(
            acoustid.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(cmd="fpcalc", timeout=30.0),
        ):
            self.assertIsNone(acoustid.fingerprint_file(self.media))

    def test_argv_uses_json_and_length(self) -> None:
        """argv 必须含 ``-json`` 与 ``-length``。

        ``-json``：默认的 ``DURATION=..`` 裸文本靠等号切分，文件名里出现等号
        就会解析错，而那种错会伪装成「这首识别不出来」。
        ``-length``：只取前两分钟，否则万级曲库扫描时间成倍增长。
        """
        payload = json.dumps({"duration": 100.0, "fingerprint": "ABC"})
        with mock.patch.object(acoustid.subprocess, "run",
                               return_value=_completed(payload)) as runner:
            acoustid.fingerprint_file(self.media)
        argv = runner.call_args.args[0]
        self.assertIn("-json", argv)
        self.assertIn("-length", argv)
        self.assertIn(str(self.media), argv)
        self.assertEqual(argv[argv.index("-length") + 1], str(acoustid.FINGERPRINT_SECONDS))

    def test_missing_fingerprint_field_returns_none(self) -> None:
        """JSON 合法但缺指纹串 → ``None``（不能返回一个空指纹给上游）。"""
        payload = json.dumps({"duration": 100.0})
        with mock.patch.object(acoustid.subprocess, "run", return_value=_completed(payload)):
            self.assertIsNone(acoustid.fingerprint_file(self.media))

    def test_no_fpcalc_returns_none(self) -> None:
        """连 fpcalc 都没有 → 直接 ``None``，不去起子进程。"""
        with mock.patch.object(acoustid, "find_fpcalc", return_value=None), \
                mock.patch.object(acoustid.subprocess, "run") as runner:
            self.assertIsNone(acoustid.fingerprint_file(self.media))
        runner.assert_not_called()


# ---------------------------------------------------------------- 查询


class LookupErrors(unittest.TestCase):
    """四种失败必须分开表达 —— 用户下一步动作完全不同。"""

    def test_empty_key_raises_no_key(self) -> None:
        """没配 key → ``ACOUSTID_NO_KEY``，且一次请求都不发。

        本地就能判定的错误不该先发一次注定失败的请求：那会白等一个网络往返，
        还会在日志里留下一条误导性的「网络失败」。
        """
        client = FakeClient(payload={"status": "ok", "results": []})
        with self.assertRaises(acoustid.AcoustIdError) as caught:
            acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "  ")
        self.assertEqual(str(caught.exception), acoustid.ACOUSTID_NO_KEY)
        self.assertEqual(client.calls, [], "没 key 时不得发请求")

    def test_http_429_raises_rate_limited(self) -> None:
        """HTTP 429 → ``ACOUSTID_RATE_LIMITED``（用户该等一会儿，不是换 key）。"""
        client = FakeClient(error=NetworkError("请求失败：HTTP Error 429: Too Many Requests"))
        with self.assertRaises(acoustid.AcoustIdError) as caught:
            acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "key-123")
        self.assertEqual(str(caught.exception), acoustid.ACOUSTID_RATE_LIMITED)

    def test_invalid_key_raises_key_invalid(self) -> None:
        """``status=error`` + invalid API key → ``ACOUSTID_KEY_INVALID``。

        这条与 429 必须分开：文案都写成「查询失败」的话，用户不知道是该等
        还是该去换 key。
        """
        client = FakeClient(payload={
            "status": "error",
            "error": {"code": 4, "message": "invalid API key"},
        })
        with self.assertRaises(acoustid.AcoustIdError) as caught:
            acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "bad-key")
        self.assertEqual(str(caught.exception), acoustid.ACOUSTID_KEY_INVALID)

    def test_network_error_raises_network(self) -> None:
        """普通网络异常 → ``ACOUSTID_NETWORK``（提示检查连接）。"""
        client = FakeClient(error=NetworkError("请求失败：timed out"))
        with self.assertRaises(acoustid.AcoustIdError) as caught:
            acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "key-123")
        self.assertEqual(str(caught.exception), acoustid.ACOUSTID_NETWORK)

    def test_non_key_service_error_is_distinct_from_network(self) -> None:
        """``status=error`` 但非 key 问题 → ``ACOUSTID_SERVICE_ERROR``，**不是** NETWORK。

        两条文案的下一步动作完全不同：「无法连接」让用户去查网络和 DNS，
        但这里服务明明连上了、只是回了异常，正确动作是稍后重试。混成一条
        会把用户引到错误的方向上去排查。
        """
        client = FakeClient(payload={
            "status": "error",
            "error": {"code": 8, "message": "service unavailable"},
        })
        with self.assertRaises(acoustid.AcoustIdError) as caught:
            acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "key-123")
        message = str(caught.exception)
        self.assertEqual(message, acoustid.ACOUSTID_SERVICE_ERROR)
        self.assertNotEqual(message, acoustid.ACOUSTID_NETWORK,
                            "服务端返回错误不得归成「无法连接」")

    def test_service_error_code_is_logged(self) -> None:
        """真实错误码必须进日志 —— 文案给用户、码给排查，两者都要。

        归成 ``ACOUSTID_SERVICE_ERROR`` 之后用户拿到的是一句人话，如果错误码
        也随之消失，出问题时就没有任何可追的线索了。
        """
        client = FakeClient(payload={
            "status": "error",
            "error": {"code": 8, "message": "service unavailable"},
        })
        with self.assertLogs("seqaudio.net.acoustid", level="INFO") as captured:
            with self.assertRaises(acoustid.AcoustIdError):
                acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "key-123")
        joined = "\n".join(captured.output)
        self.assertIn("service unavailable", joined, "错误码/原文必须写进日志")

    def test_non_object_body_is_service_error_not_network(self) -> None:
        """HTTP 200 但响应体不是 JSON 对象 → ``ACOUSTID_SERVICE_ERROR``。

        典型现场是反代返回 HTML 错误页，或接口结构变更。连接是成功的，
        报「无法连接」会把用户引去查网络和 DNS，方向就错了。
        """
        client = FakeClient(payload="<html>oops</html>")
        with self.assertRaises(acoustid.AcoustIdError) as caught:
            acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "key-123")
        self.assertEqual(str(caught.exception), acoustid.ACOUSTID_SERVICE_ERROR)
        self.assertNotEqual(str(caught.exception), acoustid.ACOUSTID_NETWORK)

    def test_empty_fingerprint_sends_nothing(self) -> None:
        """指纹串为空 → 直接返回空列表，不发请求。

        发出去 AcoustID 会回 400，而归因会指向「参数错误」，掩盖真正的原因
        （上游没算出指纹）。
        """
        client = FakeClient(payload={"status": "ok", "results": []})
        self.assertEqual(
            acoustid.lookup(client, acoustid.Fingerprint(100.0, ""), "key-123"), [])
        self.assertEqual(client.calls, [])


class LookupResults(unittest.TestCase):
    """正常返回的解析与排序。"""

    def test_empty_results_is_not_an_error(self) -> None:
        """``status=ok`` 但认不出来 → 返回空列表，**不抛**。

        为什么这条最关键：批量处理几百首冷门曲目时，绝大多数都是「库里没有」。
        把这种情况当异常抛，界面会弹满红框，用户会以为软件坏了。
        """
        client = FakeClient(payload={"status": "ok", "results": []})
        self.assertEqual(
            acoustid.lookup(client, acoustid.Fingerprint(100.0, "ABC"), "key-123"), [])

    def test_results_sorted_by_score_desc(self) -> None:
        """多条结果按 score 降序 —— 上层要用最像的那个，不必自己再排。"""
        payload = {"status": "ok", "results": [
            {"score": 0.42, "recordings": [
                {"id": "rec-low", "title": "Low", "artists": [{"name": "A"}]}]},
            {"score": 0.97, "recordings": [
                {"id": "rec-high", "title": "High", "artists": [{"name": "B"}]}]},
        ]}
        got = acoustid.lookup(FakeClient(payload=payload),
                              acoustid.Fingerprint(100.0, "ABC"), "key-123")
        self.assertEqual([match.recording_id for match in got], ["rec-high", "rec-low"])
        self.assertGreater(got[0].score, got[1].score)
        self.assertEqual(got[0].title, "High")
        self.assertEqual(got[0].artist, "B")

    def test_broken_entries_are_skipped_not_fatal(self) -> None:
        """缺 ``recordings`` / ``score`` 是字符串 / ``recording.id`` 缺失 → 逐条跳过。

        这三种坏法在 AcoustID 的真实返回里都见过。只要一条坏掉就整批失败，
        会让同一次结果里 90% 的好数据跟着丢。
        """
        payload = {"status": "ok", "results": [
            {"score": 0.9},                                        # 缺 recordings
            {"score": "0.8", "recordings": [{"id": "rec-2"}]},      # score 是字符串
            {"score": 0.7, "recordings": [{"title": "无 id"}]},     # 缺 recording.id
            {"score": 0.6, "recordings": [
                {"id": "rec-good", "title": "好条", "artists": [{"name": "歌手"}]}]},
        ]}
        got = acoustid.lookup(FakeClient(payload=payload),
                              acoustid.Fingerprint(100.0, "ABC"), "key-123")
        self.assertEqual([match.recording_id for match in got], ["rec-good"])
        self.assertEqual(got[0].artist, "歌手")

    def test_artist_joinphrase_is_kept(self) -> None:
        """``joinphrase`` 必须跟着走：丢掉会拼出「A B」而不是「A feat. B」。

        与标签里已有写法对不上时，后续相似度比较会白白扣分。
        """
        payload = {"status": "ok", "results": [
            {"score": 0.9, "recordings": [
                {"id": "rec-1", "title": "T",
                 "artists": [{"name": "A", "joinphrase": " feat. "},
                             {"name": "B", "joinphrase": ""}]}]},
        ]}
        got = acoustid.lookup(FakeClient(payload=payload),
                              acoustid.Fingerprint(100.0, "ABC"), "key-123")
        self.assertEqual(got[0].artist, "A feat. B")

    def test_request_params_carry_key_duration_fingerprint(self) -> None:
        """请求参数必须带 key / duration / fingerprint / meta。

        key 走参数而不是拼进 URL：拼进 URL 会让它出现在日志、异常栈与崩溃
        报告里。
        """
        client = FakeClient(payload={"status": "ok", "results": []})
        acoustid.lookup(client, acoustid.Fingerprint(123.6, "FP-ABC"), "my-key")
        params = client.calls[0]["params"]
        self.assertEqual(params["client"], "my-key")
        self.assertEqual(params["duration"], "124", "时长应四舍五入为整数秒")
        self.assertEqual(params["fingerprint"], "FP-ABC")
        self.assertEqual(params["meta"], "recordings")
        self.assertNotIn("my-key", client.calls[0]["url"],
                         "API key 不得拼进 URL")


class ModuleContracts(unittest.TestCase):
    """跨层契约：net 层不认识界面语言，也不认识播放器。"""

    def test_no_ui_or_player_import(self) -> None:
        """``acoustid.py`` 不得 import ui / player / PySide6。

        违反会让这个纯逻辑模块被拖进 Qt 依赖，命令行批处理与无界面环境
        都用不了它。
        """
        source = Path(acoustid.__file__).read_text(encoding="utf-8")
        for forbidden in ("from ..ui", "from ..player", "import PySide6",
                          "from .ui", "seqaudio.ui", "seqaudio.player"):
            self.assertNotIn(forbidden, source, f"违规依赖：{forbidden}")

    def test_error_messages_are_plain_constants(self) -> None:
        """四条错误文案是非空的纯中文常量，不是 i18n 调用。

        net 层查 i18n 会把网络层和界面语言绑死；UI 拿到异常后自己决定
        怎么展示才是正确方向。
        """
        for text in (acoustid.ACOUSTID_NO_KEY, acoustid.ACOUSTID_RATE_LIMITED,
                     acoustid.ACOUSTID_KEY_INVALID, acoustid.ACOUSTID_NETWORK):
            self.assertTrue(text.strip())
            self.assertIsInstance(text, str)


if __name__ == "__main__":
    unittest.main(verbosity=2)
