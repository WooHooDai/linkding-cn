import io
import os.path
import tempfile
from pathlib import Path
from unittest import mock

import requests
from django.conf import settings
from django.test import TestCase, override_settings

from bookmarks.services import favicon_loader

mock_icon_data = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + b"mock_icon_data"
mock_ico_data = bytes([0x00, 0x00, 0x01, 0x00]) + b"mock_ico_data"
mock_svg_data = b"<svg>mock</svg>"


class MockStreamingResponse:
    def __init__(self, data=mock_icon_data, content_type="image/png"):
        self.content = data
        self.chunks = [data]
        self.headers = {"Content-Type": content_type}

    def iter_content(self, **kwargs):
        return self.chunks

    def raise_for_status(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        pass


class FaviconLoaderTestCase(TestCase):
    def setUp(self) -> None:
        self.temp_favicon_folder = tempfile.TemporaryDirectory()
        self.favicon_folder_override = self.settings(
            LD_FAVICON_FOLDER=self.temp_favicon_folder.name
        )
        self.favicon_folder_override.enable()
        # 重置健康检查器，标记为已初始化（跳过探测，避免干扰 mock）
        favicon_loader._provider_health.reset()
        with favicon_loader._provider_health._lock:
            favicon_loader._provider_health._initialized = True

        # 全局 mock requests.get，防止测试发出真实 HTTP 请求
        self._requests_patcher = mock.patch("requests.get")
        self._mock_requests_get = self._requests_patcher.start()
        self._mock_requests_get.return_value = self.create_mock_response()

    def tearDown(self) -> None:
        self._requests_patcher.stop()
        self.temp_favicon_folder.cleanup()
        self.favicon_folder_override.disable()

    def create_mock_response(self, icon_data=mock_icon_data, content_type="image/png"):
        return MockStreamingResponse(icon_data, content_type)

    def clear_favicon_folder(self):
        folder = Path(settings.LD_FAVICON_FOLDER)
        # 安全检查：确保不会删除真正的 favicon 文件夹
        assert str(folder) == self.temp_favicon_folder.name, (
            f"Refusing to clear favicon folder {folder} - expected temp folder "
            f"{self.temp_favicon_folder.name}"
         )
        for file in folder.iterdir():
            if file.is_file():
                file.unlink()

    def get_icon_path(self, filename):
        return Path(os.path.join(settings.LD_FAVICON_FOLDER, filename))

    def icon_exists(self, filename):
        return self.get_icon_path(filename).exists()

    def get_icon_data(self, filename):
        return self.get_icon_path(filename).read_bytes()

    def count_icons(self):
        files = [f for f in os.listdir(settings.LD_FAVICON_FOLDER)
                 if os.path.isfile(os.path.join(settings.LD_FAVICON_FOLDER, f))]
        return len(files)

    # --- fetch_and_save_favicon ---

    def test_fetch_and_save_favicon(self):
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response()
            result = favicon_loader.fetch_and_save_favicon("example.com")

            self.assertEqual(result, "example_com.png")
            self.assertTrue(self.icon_exists("example_com.png"))
            self.assertEqual(mock_icon_data, self.get_icon_data("example_com.png"))

    def test_fetch_creates_folder_if_not_exists(self):
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response()
            folder = Path(settings.LD_FAVICON_FOLDER)
            # 安全检查：确保不会删除真正的 favicon 文件夹
            assert str(folder) == self.temp_favicon_folder.name, (
                f"Refusing to remove favicon folder {folder} - expected temp folder "
                f"{self.temp_favicon_folder.name}"
            )
            folder.rmdir()
            self.assertFalse(folder.exists())

            favicon_loader.fetch_and_save_favicon("example.com")
            self.assertTrue(folder.exists())

    def test_fetch_single_icon_per_domain(self):
        """同一域名只会产生一个文件，不管调用多少次。"""
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response()
            favicon_loader.fetch_and_save_favicon("example.com")
            favicon_loader.fetch_and_save_favicon("example.com")

            self.assertEqual(1, self.count_icons())
            self.assertTrue(self.icon_exists("example_com.png"))

    def test_fetch_multiple_icons_for_different_domains(self):
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response()
            favicon_loader.fetch_and_save_favicon("example.com")
            favicon_loader.fetch_and_save_favicon("sub.example.com")
            favicon_loader.fetch_and_save_favicon("other-domain.com")

            self.assertEqual(3, self.count_icons())
            self.assertTrue(self.icon_exists("example_com.png"))
            self.assertTrue(self.icon_exists("sub_example_com.png"))
            self.assertTrue(self.icon_exists("other_domain_com.png"))

    def test_fetch_replaces_existing_variant(self):
        """下载新文件后旧变体保留（清理由 _fetch_domain_favicon_task 在缓存更新后统一执行）。"""
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response(
                content_type="image/x-icon",
                icon_data=mock_ico_data,
            )
            favicon_loader.fetch_and_save_favicon("example.com")

        self.assertTrue(self.icon_exists("example_com.ico"))
        self.assertEqual(self.count_icons(), 1)

        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response(
                content_type="image/png",
                icon_data=mock_icon_data,
            )
            result = favicon_loader.fetch_and_save_favicon("example.com")

        self.assertEqual(result, "example_com.png")
        self.assertTrue(self.icon_exists("example_com.png"))
        self.assertTrue(self.icon_exists("example_com.ico"))  # 旧变体保留，任务层负责清理
        self.assertEqual(self.count_icons(), 2)  # 新旧文件共存，任务层负责清理
        self.assertTrue(self.get_icon_data("example_com.png").startswith(bytes([0x89, 0x50, 0x4E, 0x47])))

    def test_fetch_returns_empty_on_request_error(self):
        with mock.patch(
            "requests.get", side_effect=requests.exceptions.RequestException("boom")
        ):
            result = favicon_loader.fetch_and_save_favicon("example.com")
            self.assertEqual(result, "")

    def test_fetch_skips_data_uri_response(self):
        """Provider 返回 data URI 应被视为无效，尝试下一个 provider。"""
        with mock.patch("requests.get") as mock_get:
            data_uri_resp = MockStreamingResponse(
                data=b"data:image/gif;base64,R0lGODlhAQABAIAAAP",
                content_type="text/plain",
            )
            real_resp = self.create_mock_response()
            mock_get.side_effect = [data_uri_resp, real_resp]

            result = favicon_loader.fetch_and_save_favicon("example.com")
            self.assertEqual(result, "example_com.png")
            self.assertEqual(mock_get.call_count, 2)

    # --- Multi-provider fallback ---

    @override_settings(
        LD_FAVICON_PROVIDERS=[
            "https://failing.provider/{domain}",
            "https://fallback.provider/{domain}",
        ]
    )
    def test_multi_provider_fallback(self):
        with mock.patch("requests.get") as mock_get:
            ok_resp = self.create_mock_response()
            mock_get.side_effect = [requests.exceptions.RequestException("fail"), ok_resp]

            result = favicon_loader.fetch_and_save_favicon("example.com")
            self.assertEqual(result, "example_com.png")
            self.assertEqual(mock_get.call_count, 2)

    @override_settings(
        LD_FAVICON_PROVIDERS=[
            "https://custom.icons.com/?url={domain}",
        ]
    )
    def test_custom_provider_with_domain_param(self):
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response()
            favicon_loader.fetch_and_save_favicon("example.com")
            mock_get.assert_called_with(
                "https://custom.icons.com/?url=example.com",
                timeout=10,
            )

    @override_settings(
        LD_FAVICON_PROVIDERS=[
            "https://custom.icons.com/?url={url}",
        ]
    )
    def test_custom_provider_with_url_param(self):
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response()
            favicon_loader.fetch_and_save_favicon("example.com")
            mock_get.assert_called_with(
                "https://custom.icons.com/?url=https://example.com",
                timeout=10,
            )

    # --- File extension guessing ---

    def test_guess_file_extension(self):
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response(content_type="image/png")
            favicon_loader.fetch_and_save_favicon("example.com")
            self.assertTrue(self.icon_exists("example_com.png"))

        self.clear_favicon_folder()

        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response(
                content_type="image/x-icon"
            )
            favicon_loader.fetch_and_save_favicon("example.com")
            self.assertTrue(self.icon_exists("example_com.ico"))

    # --- find_cached_favicon_file ---

    def testfind_cached_favicon_file(self):
        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response()
            favicon_loader.fetch_and_save_favicon("example.com")

        result = favicon_loader.find_cached_favicon_file("example.com")
        self.assertEqual(result, "example_com.png")

    def testfind_cached_favicon_file_missing(self):
        result = favicon_loader.find_cached_favicon_file("nonexistent.com")
        self.assertIsNone(result)

    def testfind_cached_favicon_file_prefers_svg(self):
        """当同一域名有多个扩展名时，优先返回 SVG。"""
        name = favicon_loader.domain_to_filename("example.com")
        for ext in [".png", ".ico", ".svg"]:
            path = Path(os.path.join(settings.LD_FAVICON_FOLDER, f"{name}{ext}"))
            path.write_bytes(mock_icon_data)

        result = favicon_loader.find_cached_favicon_file("example.com")
        self.assertEqual(result, f"{name}.svg")

    # --- domain_to_filename ---

    def test_domain_to_filename(self):
        self.assertEqual(favicon_loader.domain_to_filename("example.com"), "example_com")
        self.assertEqual(favicon_loader.domain_to_filename("sub.example.com"), "sub_example_com")
        self.assertEqual(favicon_loader.domain_to_filename("a-b.com"), "a_b_com")

    # --- _calculate_favicon_score ---

    def test_score_prefers_32px(self):
        """32px 应该得到最高分（SVG 除外）。"""
        score_32 = favicon_loader._calculate_favicon_score(32, "image/png", "icon")
        score_16 = favicon_loader._calculate_favicon_score(16, "image/png", "icon")
        score_48 = favicon_loader._calculate_favicon_score(48, "image/png", "icon")
        score_64 = favicon_loader._calculate_favicon_score(64, "image/png", "icon")
        score_128 = favicon_loader._calculate_favicon_score(128, "image/png", "icon")

        self.assertGreater(score_32, score_16)
        self.assertGreater(score_32, score_48)
        self.assertGreater(score_32, score_64)
        self.assertGreater(score_32, score_128)

    def test_score_prefers_closer_to_32px(self):
        """距离 32px 越近，分数越高。"""
        score_16 = favicon_loader._calculate_favicon_score(16, "image/png", "icon")
        score_48 = favicon_loader._calculate_favicon_score(48, "image/png", "icon")
        score_64 = favicon_loader._calculate_favicon_score(64, "image/png", "icon")
        score_128 = favicon_loader._calculate_favicon_score(128, "image/png", "icon")

        # 16px 和 48px 距离相同，但偏好更大尺寸（48px > 16px）
        self.assertGreater(score_48, score_16)
        self.assertGreater(score_48, score_64)
        self.assertGreater(score_64, score_128)

    def test_score_svg_always_best(self):
        """SVG 应该得到最高分。"""
        score_svg = favicon_loader._calculate_favicon_score(None, "image/svg+xml", "icon")
        score_32 = favicon_loader._calculate_favicon_score(32, "image/png", "icon")

        self.assertGreater(score_svg, score_32)

    def test_score_penalizes_apple_touch_icon(self):
        """apple-touch-icon 应该被降分。"""
        score_normal = favicon_loader._calculate_favicon_score(180, "image/png", "icon")
        score_apple = favicon_loader._calculate_favicon_score(180, "image/png", "apple-touch-icon")

        self.assertGreater(score_normal, score_apple)

    # --- _extract_best_ico_frame ---

    def _create_valid_ico(self, entries):
        """创建一个有效的 ICO 文件用于测试。

        entries: list of (width, height, is_png, data)
        """
        import struct

        count = len(entries)
        header = struct.pack("<HHH", 0, 1, count)

        # 计算每个 entry 的 offset
        dir_size = 6 + count * 16
        current_offset = dir_size

        directory = b""
        image_data = b""
        for width, height, is_png, data in entries:
            # Directory entry: width(1), height(1), colors(1), reserved(1), planes(2), bpp(2), size(4), offset(4)
            w = 0 if width == 256 else width
            h = 0 if height == 256 else height
            entry = struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(data), current_offset)
            directory += entry
            image_data += data
            current_offset += len(data)

        return header + directory + image_data

    def test_extract_ico_frame_with_png(self):
        """从 ICO 中提取 PNG 帧。"""
        # 创建一个包含 32x32 PNG 的 ICO
        png_data = b"\x89PNG" + b"\x00" * 100  # 假的 PNG 数据
        ico_data = self._create_valid_ico([(32, 32, True, png_data)])

        result = favicon_loader._extract_best_ico_frame(ico_data)
        self.assertEqual(result, png_data)

    def test_extract_ico_frame_prefers_closest_to_32(self):
        """应该选择最接近 32px 的 PNG 帧。"""
        png_16 = b"\x89PNG" + b"\x00" * 50
        png_32 = b"\x89PNG" + b"\x00" * 100
        png_64 = b"\x89PNG" + b"\x00" * 200
        ico_data = self._create_valid_ico([
            (16, 16, True, png_16),
            (32, 32, True, png_32),
            (64, 64, True, png_64),
        ])

        result = favicon_loader._extract_best_ico_frame(ico_data)
        self.assertEqual(result, png_32)

    def test_extract_ico_frame_skips_bmp(self):
        """应该跳过 BMP 帧，只提取 PNG 帧。"""
        bmp_data = b"BM" + b"\x00" * 100  # BMP 数据
        png_data = b"\x89PNG" + b"\x00" * 100
        ico_data = self._create_valid_ico([
            (32, 32, False, bmp_data),  # BMP，会被跳过
            (256, 256, True, png_data),  # PNG
        ])

        result = favicon_loader._extract_best_ico_frame(ico_data)
        self.assertEqual(result, png_data)

    def test_extract_ico_frame_returns_none_for_no_png(self):
        """如果没有 PNG 帧，应该返回 None。"""
        bmp_data = b"BM" + b"\x00" * 100
        ico_data = self._create_valid_ico([
            (32, 32, False, bmp_data),
        ])

        result = favicon_loader._extract_best_ico_frame(ico_data)
        self.assertIsNone(result)

    def test_extract_ico_frame_returns_none_for_invalid_data(self):
        """无效数据应该返回 None。"""
        self.assertIsNone(favicon_loader._extract_best_ico_frame(b""))
        self.assertIsNone(favicon_loader._extract_best_ico_frame(b"not an ico"))
        self.assertIsNone(favicon_loader._extract_best_ico_frame(b"\x00\x00\x01\x00"))

    def test_fetch_and_save_ico_extracts_png_frame(self):
        """ICO 文件应该被提取为 PNG。"""
        import struct

        # 创建一个有效的 ICO，包含 32x32 PNG 帧
        png_data = b"\x89PNG" + b"\x00" * 100
        ico_data = self._create_valid_ico([(32, 32, True, png_data)])

        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response(
                icon_data=ico_data, content_type="image/x-icon"
            )
            result = favicon_loader.fetch_and_save_favicon("example.com")

        # 应该保存为 .png（因为提取了 PNG 帧）
        self.assertEqual(result, "example_com.png")
        self.assertTrue(self.icon_exists("example_com.png"))

        # 文件内容应该是提取的 PNG 数据
        saved_data = self.get_icon_data("example_com.png")
        self.assertEqual(saved_data, png_data)

    def test_extract_ico_frame_returns_none_when_all_bmp(self):
        """所有帧都是 BMP 时，应返回 None，保留原 ICO。"""
        bmp_16 = b"BM" + b"\x00" * 50
        bmp_32 = b"BM" + b"\x00" * 100
        ico_data = self._create_valid_ico([
            (16, 16, False, bmp_16),
            (32, 32, False, bmp_32),
        ])

        result = favicon_loader._extract_best_ico_frame(ico_data)
        self.assertIsNone(result)

    def test_fetch_and_save_ico_keeps_original_when_no_png(self):
        """ICO 只有 BMP 帧时，应保留原 ICO 文件。"""
        bmp_data = b"BM" + b"\x00" * 100
        ico_data = self._create_valid_ico([(32, 32, False, bmp_data)])

        with mock.patch("requests.get") as mock_get:
            mock_get.return_value = self.create_mock_response(
                icon_data=ico_data, content_type="image/x-icon"
            )
            result = favicon_loader.fetch_and_save_favicon("example.com")

        # 无法提取 PNG，保留原 ICO
        self.assertEqual(result, "example_com.ico")
        self.assertTrue(self.icon_exists("example_com.ico"))

    def test_score_32px_beats_128px(self):
        """关键行为回归：新评分下 32px 胜过 128px（旧评分下相反）。"""
        score_32 = favicon_loader._calculate_favicon_score(32, "image/png", "icon")
        score_128 = favicon_loader._calculate_favicon_score(128, "image/png", "icon")

        self.assertGreater(score_32, score_128)
        # 验证具体分值，防止未来改动意外反转
        self.assertEqual(score_32, 195)
        self.assertEqual(score_128, 120)


class FaviconUsabilityTest(TestCase):
    """「这个缓存文件能不能当图标渲染」的判定：渲染与筛选共用此项。"""

    MONOGRAM_SVG = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">\n'
        b'  <circle cx="50" cy="50" r="40" fill="#808080" />\n'
        b'  <text x="50" y="65" font-family="Times New Roman, serif" font-size="50"'
        b' fill="white" text-anchor="middle">Q</text>\n'
        b"</svg>"
    )
    # 应用的兜底 favicon：圆 + 路径，是真正画出来的图标
    REAL_SVG = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
        b'<circle cx="255" cy="255" r="224" fill="#5856e0"/>'
        b'<path d="M120 120 L392 392" stroke="#fff" stroke-width="30"/>'
        + b"<!-- padding to exceed the 200-byte real-icon floor -->" 
        + b"</svg>"
    )

    def setUp(self):
        self.temp_folder = tempfile.TemporaryDirectory()
        self.folder_override = self.settings(LD_FAVICON_FOLDER=self.temp_folder.name)
        self.folder_override.enable()

    def tearDown(self):
        self.folder_override.disable()
        self.temp_folder.cleanup()

    def write(self, name, data):
        path = Path(self.temp_folder.name) / name
        path.write_bytes(data)
        return path

    def test_monogram_svg_is_placeholder(self):
        self.assertTrue(
            favicon_loader._is_svg_placeholder(self.MONOGRAM_SVG, "image/svg+xml")
        )

    def test_drawn_svg_is_not_placeholder(self):
        self.assertFalse(
            favicon_loader._is_svg_placeholder(self.REAL_SVG, "image/svg+xml")
        )

    def test_large_text_only_svg_is_not_placeholder(self):
        # 例如被当成 favicon 抓到的 og:image 卡片：有文字、无路径，但体积远大于 1KB
        body = (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630">'
            + b"<!-- "
            + b"x" * 1200
            + b' --><text x="10" y="10">Title</text></svg>'
        )
        self.assertFalse(
            favicon_loader._is_svg_placeholder(body, "image/svg+xml")
        )

    def test_usable_png(self):
        self.write("ok.png", bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 40)
        self.assertIsNotNone(favicon_loader.usable_favicon("ok.png"))

    def test_missing_file_is_not_usable(self):
        self.assertIsNone(favicon_loader.usable_favicon("nope.png"))

    def test_corrupt_file_is_not_usable(self):
        self.write("corrupt.png", b"not an image")
        self.assertIsNone(favicon_loader.usable_favicon("corrupt.png"))

    def test_monogram_svg_is_not_usable(self):
        self.write("mono.svg", self.MONOGRAM_SVG)
        self.assertIsNone(favicon_loader.usable_favicon("mono.svg"))

    def test_path_outside_folder_is_not_usable(self):
        with tempfile.TemporaryDirectory() as outside:
            p = Path(outside) / "outside.png"
            p.write_bytes(bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 40)
            self.assertIsNone(
                favicon_loader.usable_favicon(f"../{Path(outside).name}/outside.png")
            )

    def test_discard_unusable_favicon_removes_monogram(self):
        self.write("mono.svg", self.MONOGRAM_SVG)
        self.assertTrue(favicon_loader.discard_unusable_favicon("mono.svg"))
        self.assertFalse((Path(self.temp_folder.name) / "mono.svg").exists())

    def test_discard_keeps_usable_favicon(self):
        self.write("ok.png", bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 40)
        self.assertFalse(favicon_loader.discard_unusable_favicon("ok.png"))
        self.assertTrue((Path(self.temp_folder.name) / "ok.png").exists())

    def test_fetch_rejects_provider_placeholder(self):
        """写盘前的唯一闸口：provider 返回字母牌时不应落盘、不应返回文件名。"""
        with mock.patch(
            "bookmarks.services.favicon_loader._try_fetch_from_providers",
            return_value=("image/svg+xml", self.MONOGRAM_SVG),
        ):
            self.assertEqual(favicon_loader.fetch_and_save_favicon("example.com"), "")
        self.assertEqual(list(Path(self.temp_folder.name).glob("example_com*")), [])


class InlineDataUriIconTest(TestCase):
    """页面把图标内联成 data: URI 时，也要能当图标抓下来。"""

    PNG_BYTES = bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 40
    # 体积要过 200 字节下限，否则会被当成 provider 的占位图
    SVG_BYTES = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        b'<circle cx="16" cy="16" r="14" fill="#5856e0"/>'
        b'<path d="M8 8 L24 24" stroke="#fff" stroke-width="3"/>'
        b"<!-- padding to exceed the 200-byte real-icon floor -->"
        b"</svg>"
    )

    def setUp(self):
        self.temp_folder = tempfile.TemporaryDirectory()
        self.folder_override = self.settings(LD_FAVICON_FOLDER=self.temp_folder.name)
        self.folder_override.enable()

    def tearDown(self):
        self.folder_override.disable()
        self.temp_folder.cleanup()

    def data_uri(self, content_type, body, base64_encoded=True):
        if base64_encoded:
            import base64

            payload = base64.b64encode(body).decode()
            return f"data:{content_type};base64,{payload}"
        import urllib.parse

        return f"data:{content_type},{urllib.parse.quote_from_bytes(body)}"

    def test_decodes_base64_png(self):
        uri = self.data_uri("image/png", self.PNG_BYTES)

        content_type, body = favicon_loader._decode_data_uri(uri)

        self.assertEqual(content_type, "image/png")
        self.assertEqual(body, self.PNG_BYTES)

    def test_decodes_percent_encoded_svg(self):
        uri = self.data_uri("image/svg+xml", self.SVG_BYTES, base64_encoded=False)

        content_type, body = favicon_loader._decode_data_uri(uri)

        self.assertEqual(content_type, "image/svg+xml")
        self.assertEqual(body, self.SVG_BYTES)

    def test_empty_data_uri_means_no_icon(self):
        """`data:,` 是站点「没有图标」的标准写法，不该被当成图标。"""
        self.assertIsNone(favicon_loader._decode_data_uri("data:,"))
        self.assertIsNone(favicon_loader._decode_data_uri("data:;base64,"))

    def test_non_image_data_uri_is_ignored(self):
        self.assertIsNone(
            favicon_loader._decode_data_uri("data:text/html;base64,PGh0bWw+")
        )

    def test_oversized_inline_icon_is_ignored(self):
        huge = self.PNG_BYTES + b"\x00" * (favicon_loader._INLINE_ICON_MAX_BYTES + 1)

        self.assertIsNone(
            favicon_loader._decode_data_uri(self.data_uri("image/png", huge))
        )

    def test_broken_base64_is_ignored(self):
        self.assertIsNone(favicon_loader._decode_data_uri("data:image/png;base64,@@@"))

    def test_parse_collects_inline_icon_as_candidate(self):
        uri = self.data_uri("image/svg+xml", self.SVG_BYTES)
        html = f'<html><head><link rel="icon" href="{uri}"></head></html>'

        candidates = favicon_loader._parse_html_for_favicons(
            html, "https://example.com"
        )

        self.assertTrue(candidates)
        self.assertEqual(candidates[0][0], uri)

    def test_parse_skips_empty_data_uri(self):
        html = '<html><head><link rel="icon" href="data:,"></head></html>'

        self.assertEqual(
            favicon_loader._parse_html_for_favicons(html, "https://example.com"), []
        )

    def test_fetch_from_site_saves_inline_icon(self):
        """端到端：站点只声明内联图标时，应把内联字节存成图标文件。"""
        uri = self.data_uri("image/svg+xml", self.SVG_BYTES)
        html = f'<html><head><link rel="icon" href="{uri}"></head></html>'

        class Response:
            def __init__(self, ok, url, text="", headers=None, content=b""):
                self.ok = ok
                self.url = url
                self.text = text
                self.headers = headers or {}
                self.content = content

            def raise_for_status(self):
                if not self.ok:
                    raise requests.exceptions.HTTPError("404")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        html_response = Response(
            True,
            "https://example.com/",
            text=html,
            headers={"Content-Type": "text/html; charset=utf-8"},
        )
        not_found = Response(False, "https://example.com/missing")

        with (
            mock.patch.object(
                favicon_loader._provider_health, "get_active_providers", return_value=[]
            ),
            mock.patch("requests.get") as mock_get,
        ):
            # 首页给 HTML，其余（manifest / 固定路径 fallback）404
            mock_get.side_effect = lambda url, **kwargs: (
                html_response if url.rstrip("/") == "https://example.com" else not_found
            )

            result = favicon_loader.fetch_and_save_favicon("example.com")

        self.assertEqual(result, "example_com.svg")
        saved = (Path(self.temp_folder.name) / "example_com.svg").read_bytes()
        self.assertEqual(saved, self.SVG_BYTES)
