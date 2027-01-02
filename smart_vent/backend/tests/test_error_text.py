# SPDX-License-Identifier: AGPL-3.0-or-later
"""error_text: an Events-feed reason is never blank (#825)."""

from __future__ import annotations

from backend.error_text import TIMED_OUT, error_details, error_reason


class TestErrorReason:
    def test_message_is_used_as_is(self):
        assert error_reason(RuntimeError("unsupported service")) == "unsupported service"

    def test_bare_timeout_says_it_timed_out(self):
        assert error_reason(TimeoutError()) == "timed out with no answer"
        assert TIMED_OUT == "timed out with no answer"

    def test_timeout_with_a_message_keeps_the_message(self):
        exc = TimeoutError("Home Assistant did not answer within 10 s")
        assert error_reason(exc) == "Home Assistant did not answer within 10 s"

    def test_other_exception_without_a_message_falls_back_to_its_type(self):
        assert error_reason(ConnectionResetError()) == "ConnectionResetError"

    def test_whitespace_only_message_counts_as_blank(self):
        assert error_reason(ValueError("  ")) == "ValueError"

    def test_surrounding_whitespace_is_trimmed(self):
        assert error_reason(RuntimeError(" boom \n")) == "boom"


class TestErrorDetails:
    def test_carries_reason_and_type(self):
        assert error_details(TimeoutError()) == {
            "error": "timed out with no answer",
            "error_type": "TimeoutError",
        }

    def test_type_is_the_concrete_class_name(self):
        assert error_details(KeyError("cover.x")) == {
            "error": "'cover.x'",
            "error_type": "KeyError",
        }
