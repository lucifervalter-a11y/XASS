import hashlib
from pathlib import Path
import tempfile
import unittest

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from deploy.synology import carry


class SyntheticCarry(unittest.TestCase):
    def setUp(self):
        self.private = X25519PrivateKey.generate()
        self.recipient = self.private.public_key().public_bytes_raw()
        self.dummy = "99999:fake_local_test_bot_only_never_live"
        self.data = {"update_id": 93, "business_message": {"message_id": 12, "date": 1234,
                     "business_connection_id": "c", "chat": {"type": "private", "id": 567},
                     "text": "fake personal text", "reply_to_message": {"text": "ignored"},
                     "via_bot": {"username": "unused"}, "photo": [{"file_id": "fixture"}]}}
        self.events = [carry.eligible(self.data)]

    def test_only_business_projection_and_reject_direct_commands(self):
        self.assertNotIn("ignored", repr(self.events))
        self.assertNotIn("unused", repr(self.events))
        self.assertEqual(self.events[0], carry.eligible(self.events[0]))
        for event in ({"message": {"text": "/grant 101"}}, {"callback_query": {"data": "xi:home"}},
                      {"business_message": dict(self.data["business_message"], view_once=True)},
                      {"business_message": dict(self.data["business_message"], has_protected_content=True)}):
            self.assertIsNone(carry.eligible({"update_id": 2, **event}))
            with self.assertRaises(ValueError):
                carry.batch([event], self.recipient, self.dummy)
        with self.assertRaises(ValueError):
            carry.batch(self.events * 2, self.recipient, self.dummy)

    def test_fsync_idempotent_publish_and_wrong_token(self):
        blob = carry.batch(self.events, self.recipient, self.dummy)
        self.assertNotIn(self.dummy.encode(), blob)
        self.assertNotIn(b"fake personal text", blob)
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work).resolve()
            first = carry.store(folder, blob)
            self.assertEqual(first, carry.store(folder, blob))
            self.assertEqual(len(list(folder.iterdir())), 1)
            packet = next(folder.iterdir()).read_bytes()
            self.assertEqual(carry.unpack(packet, first, self.private, self.dummy), self.events)
            with self.assertRaises(InvalidTag):
                carry.unpack(packet, first, self.private, self.dummy+"wrong")
            with self.assertRaises(InvalidTag):
                carry.unpack(packet, first, X25519PrivateKey.generate(), self.dummy)
            edited = packet[:-1] + bytes([packet[-1] ^ 8])
            with self.assertRaises(ValueError):
                carry.unpack(edited, first, self.private, self.dummy)
            with self.assertRaises(InvalidTag):
                carry.unpack(edited, hashlib.sha256(edited).hexdigest(), self.private, self.dummy)
