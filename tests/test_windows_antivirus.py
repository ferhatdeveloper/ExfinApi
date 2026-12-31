"""Antivirüs keşif yanıtının ürün listesini koruduğunu doğrular."""

from __future__ import annotations

import unittest

from app.clients.windows_inventory import decode_av_product_state, normalize_antivirus


class WindowsAntivirusTests(unittest.TestCase):
    def test_product_state_enabled_and_current(self) -> None:
        decoded = decode_av_product_state(0x061100)
        self.assertTrue(decoded["realtime_enabled"])
        self.assertEqual(decoded["health"], "ok")

    def test_product_state_disabled(self) -> None:
        decoded = decode_av_product_state(0x060000)
        self.assertFalse(decoded["realtime_enabled"])
        self.assertEqual(decoded["health"], "disabled")

    def test_normalize_keeps_every_product(self) -> None:
        data = normalize_antivirus(
            {
                "ok": True,
                "products": [
                    {"product_name": "Microsoft Defender", "realtime_enabled": True, "health": "ok"},
                    {"product_name": "ESET", "realtime_enabled": False, "health": "disabled"},
                    {"product_name": "Microsoft Defender", "realtime_enabled": True, "health": "ok"},
                ],
            }
        )
        self.assertEqual(data["count"], 2)
        self.assertEqual([row["product_name"] for row in data["products"]], ["Microsoft Defender", "ESET"])
        self.assertEqual(data["product_name"], "Microsoft Defender")

    def test_normalize_legacy_defender_payload(self) -> None:
        data = normalize_antivirus(
            {
                "ok": True,
                "product_name": "Microsoft Defender",
                "realtime_enabled": True,
                "health": "ok",
            }
        )
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["products"][0]["product_name"], "Microsoft Defender")


if __name__ == "__main__":
    unittest.main()
