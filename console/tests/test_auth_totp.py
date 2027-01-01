
from __future__ import annotations

import base64
import unittest
from urllib.parse import parse_qs, unquote, urlsplit

from zcb_auth import totp

RFC_KEY = b"12345678901234567890"
RFC_SECRET = base64.b32encode(RFC_KEY).decode("ascii")


class Vectors(unittest.TestCase):
    def test_rfc4226_appendix_d(self) -> None:
        expected = ["755224", "287082", "359152", "969429", "338314", "254676", "287922", "162583", "399871", "520489"]
        self.assertEqual([totp.hotp(RFC_KEY, counter) for counter in range(10)], expected)

    def test_rfc6238_appendix_b_sha1(self) -> None:
        vectors = [(59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"), (1234567890, "89005924"),
                   (2000000000, "69279037"), (20000000000, "65353130")]
        for at, code in vectors:
            with self.subTest(at=at):
                self.assertEqual(totp.hotp(RFC_KEY, totp.step_of(at), digits=8), code)
                self.assertEqual(totp.code_at(RFC_SECRET, at), code[2:])


class Secret(unittest.TestCase):
    def test_160_random_bits_in_base32(self) -> None:
        secrets = {totp.new_secret() for _ in range(50)}
        self.assertEqual(len(secrets), 50)
        for secret in secrets:
            self.assertRegex(secret, r"\A[A-Z2-7]{32}\Z")
            self.assertEqual(len(base64.b32decode(secret)), 20)

    def test_otpauth_address(self) -> None:
        uri = totp.otpauth_uri("JBSWY3DPEHPK3PXP", "阿达", "我的 魔杖")
        parts = urlsplit(uri)
        self.assertEqual((parts.scheme, parts.netloc), ("otpauth", "totp"))
        self.assertEqual(unquote(parts.path), "/我的 魔杖:阿达")
        self.assertEqual(parse_qs(parts.query), {"secret": ["JBSWY3DPEHPK3PXP"], "issuer": ["我的 魔杖"],
                                                 "algorithm": ["SHA1"], "digits": ["6"], "period": ["30"]})
        self.assertTrue(uri.isascii(), uri)

    def test_a_secret_typed_in_lower_case_or_without_padding(self) -> None:
        self.assertEqual(totp.code_at("jbswy3dpehpk3pxp", 59), totp.code_at("JBSWY3DPEHPK3PXP", 59))


class Verify(unittest.TestCase):
    NOW = 1_800_000_015.0
    STEP = totp.step_of(NOW)

    def code(self, steps: int) -> str:
        return totp.code_at(RFC_SECRET, self.NOW + 30 * steps)

    def test_the_present_step_and_one_either_side(self) -> None:
        for steps in (-1, 0, 1):
            self.assertEqual(totp.verify(RFC_SECRET, self.code(steps), self.NOW, 0), self.STEP + steps)
        for steps in (-3, -2, 2, 3):
            self.assertIsNone(totp.verify(RFC_SECRET, self.code(steps), self.NOW, 0), steps)

    def test_a_code_is_good_once(self) -> None:
        self.assertIsNone(totp.verify(RFC_SECRET, self.code(0), self.NOW, self.STEP))
        self.assertIsNone(totp.verify(RFC_SECRET, self.code(-1), self.NOW, self.STEP))
        self.assertEqual(totp.verify(RFC_SECRET, self.code(1), self.NOW, self.STEP), self.STEP + 1)

    def test_what_is_not_a_code_matches_nothing_and_never_raises(self) -> None:
        good = self.code(0)
        wide = good.translate({ord(str(d)): 0xFF10 + d for d in range(10)})
        for junk in (None, 123456, int(good), 1.5, True, [good], {"code": good}, b"123456", "", " ", good[:5],
                     good + "0", " " + good, good + "\n", wide, "abcdef", "\ud800" * 6, "0" * 100000):
            with self.subTest(junk=repr(junk)[:40]):
                self.assertIsNone(totp.verify(RFC_SECRET, junk, self.NOW, 0))

    def test_every_candidate_is_computed_whatever_was_given(self) -> None:
        calls = []
        real = totp.hotp
        earlier = self.code(-1)
        totp.hotp = lambda key, counter, digits=totp.DIGITS: calls.append(counter) or real(key, counter, digits)
        try:
            totp.verify(RFC_SECRET, earlier, self.NOW, 0)
            totp.verify(RFC_SECRET, "nonsense", self.NOW, 0)
            totp.verify(RFC_SECRET, None, self.NOW, 0)
        finally:
            totp.hotp = real
        self.assertEqual(calls, [self.STEP - 1, self.STEP, self.STEP + 1] * 3)

    def test_the_first_minute_of_time(self) -> None:
        self.assertEqual(totp.verify(RFC_SECRET, totp.code_at(RFC_SECRET, 5), 5, -1), 0)


if __name__ == "__main__":
    unittest.main()
