"""SES bounces and complaints through SNS (ffl_core.marketing.providers.ses). Messages are signed for real
with a self-signed certificate, and the module verifies them for real; only fetching the certificate is
handed in. Forged and altered signatures, foreign topics and certificate hosts are refused before
anything is read; a permanent bounce, a transient one and a complaint each do what they should, once."""
from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import frappe
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from ffl_core.api.marketing_mail import TEST
from ffl_core.marketing import SETTINGS, mailer
from ffl_core.marketing.contacts import BOUNCED, COMPLAINED, SUBSCRIBED, UNSUBSCRIBED
from ffl_core.marketing.providers import ses
from ffl_core.tests.marketing_mail_support import MailTestCase, contact
from ffl_core.tests.marketing_support import address, events_of, status_of

TOPIC = "arn:aws:sns:us-east-1:123456789012:store-ses-events"
CERT_URL = "https://sns.us-east-1.amazonaws.com/SimpleNotificationService-0000000000000000000000.pem"
SUBSCRIBE_URL = "https://sns.us-east-1.amazonaws.com/?Action=ConfirmSubscription&TopicArn=x&Token=y"


def _key_and_cert(days: int = 30, start: int = -1):
	key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
	name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sns.amazonaws.com")])
	now = datetime.now(UTC)
	cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
		.serial_number(x509.random_serial_number()).not_valid_before(now + timedelta(days=start))
		.not_valid_after(now + timedelta(days=days)).sign(key, hashes.SHA256()))
	return key, cert.public_bytes(serialization.Encoding.PEM)


KEY, PEM = _key_and_cert()
OTHER_KEY, _ = _key_and_cert()


def _signed(message: dict, key=KEY, version: str = "1") -> dict:
	message = {"SignatureVersion": version, "SigningCertURL": CERT_URL, **message}
	digest = hashes.SHA1() if version == "1" else hashes.SHA256()
	signature = key.sign(ses.string_to_sign(message).encode(), padding.PKCS1v15(), digest)
	return {**message, "Signature": base64.b64encode(signature).decode()}


def _notification(event: dict, message_id: str | None = None, topic: str = TOPIC, **kwargs) -> dict:
	return _signed({"Type": "Notification", "MessageId": message_id or frappe.generate_hash(length=20),
		"TopicArn": topic, "Message": json.dumps(event), "Timestamp": "2026-11-13T10:00:00.000Z"}, **kwargs)


def _mail(email: str, tag: str | None) -> dict:
	"""The ``mail`` object of an SES event; with *tag*, the message tags event publishing hands back."""
	tags = {"ses:configuration-set": ["store"], "campaign": [tag]} if tag is not None else None
	return {"destination": [email], **({"tags": tags} if tags else {})}


def _bounce(email: str, kind: str = "Permanent", tag: str | None = None, **kwargs) -> dict:
	return _notification({"eventType" if tag is not None else "notificationType": "Bounce", "bounce": {"bounceType": kind,
		"bounceSubType": "General", "bouncedRecipients": [{"emailAddress": email, "diagnosticCode": "smtp; 550 5.1.1 user unknown"}]},
		"mail": _mail(email, tag)}, **kwargs)


def _complaint(email: str, tag: str | None = None, **kwargs) -> dict:
	return _notification({"eventType": "Complaint", "complaint": {"complaintFeedbackType": "abuse",
		"complainedRecipients": [{"emailAddress": email}]}, "mail": _mail(email, tag)}, **kwargs)


class SESCase(MailTestCase):
	def setUp(self):
		super().setUp()
		self.set_single(SETTINGS, "sns_topic_arn", TOPIC)
		self.fetched: list[str] = []

	def _get(self, url: str) -> bytes:
		self.fetched.append(url)
		return PEM if url == CERT_URL else b"<ConfirmSubscriptionResponse/>"

	def handle(self, message: dict) -> dict:
		return ses.handle(json.dumps(message), http_get=self._get)


class TestWhatIsAccepted(SESCase):
	def test_a_valid_message_verifies_with_either_signature_version(self):
		for version in ("1", "2"):
			with self.subTest(version=version):
				result = self.handle(_notification({"eventType": "Delivery"}, version=version))
				self.assertEqual(result, {"type": "Notification", "processed": 0})
		self.assertEqual(self.fetched, [CERT_URL, CERT_URL])

	def test_a_forged_or_altered_signature_is_refused(self):
		email = contact(SUBSCRIBED)
		forged = _bounce(email, key=OTHER_KEY)
		altered = _bounce(address())
		altered["Message"] = altered["Message"].replace(altered["Message"].split('"emailAddress": "')[1].split('"')[0], email)
		for message in (forged, altered, {**_bounce(email), "Signature": "not base64!"}, {**_bounce(email), "Signature": ""},
				{**_bounce(email), "SignatureVersion": "3"}):
			with self.subTest(message=message.get("SignatureVersion")), self.assertRaises(ses.Refused):
				self.handle(message)
		self.assertEqual(status_of(email), SUBSCRIBED)

	def test_another_topic_is_refused_before_anything_is_fetched(self):
		email = contact(SUBSCRIBED)
		with self.assertRaises(ses.Refused):
			self.handle(_bounce(email, topic="arn:aws:sns:us-east-1:999999999999:someone-else"))
		self.set_single(SETTINGS, "sns_topic_arn", None)
		with self.assertRaises(ses.Refused):
			self.handle(_bounce(email))
		self.assertEqual(self.fetched, [])
		self.assertEqual(status_of(email), SUBSCRIBED)

	def test_a_certificate_anywhere_but_sns_is_never_fetched(self):
		for url in ("http://sns.us-east-1.amazonaws.com/cert.pem", "https://sns.us-east-1.amazonaws.com.evil.example/cert.pem",
				"https://evil.example/sns.us-east-1.amazonaws.com/cert.pem", "https://sns.us-east-1.amazonaws.com:8443/cert.pem",
				"https://user@sns.us-east-1.amazonaws.com/cert.pem", "https://sns.us-east-1.amazonaws.com/cert.txt",
				"https://s3.amazonaws.com/cert.pem"):
			with self.subTest(url=url), self.assertRaises(ses.Refused):
				message = _bounce(address())
				message["SigningCertURL"] = url
				self.handle(message)
		self.assertEqual(self.fetched, [])

	def test_an_expired_certificate_is_refused(self):
		key, pem = _key_and_cert(days=-1, start=-30)
		with self.assertRaises(ses.Refused):
			ses.handle(json.dumps(_bounce(address(), key=key)), http_get=lambda url: pem)

	def test_not_json_or_not_sns(self):
		for body in ("", "not json", "[]", json.dumps({"TopicArn": TOPIC})):
			with self.subTest(body=body), self.assertRaises(ses.Refused):
				ses.handle(body, http_get=self._get)


class TestSubscription(SESCase):
	def _confirmation(self, url: str = SUBSCRIBE_URL, topic: str = TOPIC) -> dict:
		return _signed({"Type": "SubscriptionConfirmation", "MessageId": "m-1", "Token": "tok", "TopicArn": topic,
			"Message": "You have chosen to subscribe", "SubscribeURL": url, "Timestamp": "2026-11-13T10:00:00.000Z"})

	def test_the_configured_topic_is_confirmed(self):
		self.assertEqual(self.handle(self._confirmation()), {"type": "SubscriptionConfirmation", "processed": 0})
		self.assertEqual(self.fetched, [CERT_URL, SUBSCRIBE_URL])

	def test_a_verified_message_is_what_lets_campaigns_be_sent(self):
		self.assertIn("Nothing has arrived", ses.feedback_problem())
		with self.assertRaises(ses.Refused):
			self.handle(self._confirmation(topic="arn:aws:sns:us-east-1:999999999999:other"))
		with self.assertRaises(ses.Refused):
			self.handle({**self._confirmation(), "Signature": "AAAA"})
		self.assertIn("Nothing has arrived", ses.feedback_problem(), "a message that is refused verifies nothing")
		self.handle(self._confirmation())
		self.assertIsNone(ses.feedback_problem())
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "sns_confirmed_topic"), TOPIC)
		self.assertIsNotNone(frappe.db.get_single_value(SETTINGS, "sns_confirmed_at"))

	def test_a_notification_verifies_the_topic_too_and_another_topic_needs_its_own(self):
		self.handle(_notification({"eventType": "Delivery"}))
		self.assertIsNone(ses.feedback_problem())
		self.set_single(SETTINGS, "sns_topic_arn", "arn:aws:sns:us-east-1:123456789012:another-topic")
		self.assertIn("Nothing has arrived", ses.feedback_problem(), "the verified message was the old topic's")
		self.set_single(SETTINGS, "sns_topic_arn", None)
		self.assertIn("set the SNS topic ARN", ses.feedback_problem())

	def test_another_topic_or_a_foreign_confirm_address_is_not(self):
		with self.assertRaises(ses.Refused):
			self.handle(self._confirmation(topic="arn:aws:sns:us-east-1:999999999999:other"))
		with self.assertRaises(ses.Refused):
			self.handle(self._confirmation(url="https://evil.example/?Action=ConfirmSubscription"))
		self.assertNotIn(SUBSCRIBE_URL, self.fetched)
		self.assertFalse([u for u in self.fetched if "evil" in u])


class TestFeedback(SESCase):
	def test_a_permanent_bounce_bounces_the_contact_once(self):
		email = contact(SUBSCRIBED)
		message = _bounce(email, message_id="msg-permanent")
		self.assertEqual(self.handle(message)["processed"], 1)
		self.assertEqual(status_of(email), BOUNCED)
		events = events_of(email, BOUNCED)
		self.assertEqual([e.dedupe_key for e in events], [f"sns:msg-permanent:{email}"])
		detail = frappe.parse_json(events[0].detail)
		self.assertEqual((detail["provider"], detail["bounce_type"]), ("ses", "Permanent"))
		self.assertEqual(frappe.db.get_value("Marketing Contact", email, "status_reason"), "Bounce (General)")
		self.assertEqual(self.handle(message)["processed"], 0, "SNS retrying the same message changes nothing")
		self.assertEqual(len(events_of(email, BOUNCED)), 1)

	def test_a_transient_bounce_is_logged_and_keeps_the_status(self):
		email = contact(SUBSCRIBED)
		message = _bounce(email, kind="Transient", message_id="msg-transient")
		self.assertEqual(self.handle(message)["processed"], 1)
		self.assertEqual(status_of(email), SUBSCRIBED)
		self.assertEqual(frappe.parse_json(events_of(email, BOUNCED)[0].detail)["bounce_type"], "Transient")
		self.handle(message)
		self.assertEqual(len(events_of(email, BOUNCED)), 1)

	def test_a_complaint_outranks_an_unsubscribe(self):
		email = contact(UNSUBSCRIBED)
		self.assertEqual(self.handle(_complaint(email))["processed"], 1)
		self.assertEqual(status_of(email), COMPLAINED)

	def test_a_bounce_does_not_undo_a_complaint(self):
		email = contact(COMPLAINED)
		self.assertEqual(self.handle(_bounce(email))["processed"], 0)
		self.assertEqual(status_of(email), COMPLAINED)

	def test_an_address_that_is_not_a_contact_is_ignored(self):
		email = address("transactional")
		self.assertEqual(self.handle(_bounce(email))["processed"], 0)
		self.assertEqual(self.handle(_complaint(email))["processed"], 0)
		self.assertFalse(frappe.db.exists("Marketing Contact", email), "nothing is created")

	def test_an_address_in_another_case_or_with_a_name_is_found(self):
		email = contact(SUBSCRIBED)
		self.handle(_bounce(f"Pat <{email.upper()}>"))
		self.assertEqual(status_of(email), BOUNCED)

	def test_other_events_and_other_messages_are_ignored(self):
		email = contact(SUBSCRIBED)
		for event in ({"eventType": "Delivery", "delivery": {"recipients": [email]}}, {"eventType": "Open"}, "not an object"):
			with self.subTest(event=event):
				self.assertEqual(self.handle(_notification(event))["processed"], 0)
		self.assertEqual(status_of(email), SUBSCRIBED)


class TestCampaignOfAFeedback(SESCase):
	"""The mailer tags every mail ``campaign=<key>``; SES event publishing hands the tag back."""

	def _send(self, email: str, campaign: str) -> None:
		self.assertTrue(mailer.send(email, "news", TEST, {"sent_by": "t", "link": "https://e.example/"},
			category=mailer.MARKETING, campaign=campaign))

	def test_a_bounce_and_a_complaint_are_filed_under_the_campaign_they_answer(self):
		bounced, complained = contact(SUBSCRIBED), contact(SUBSCRIBED)
		for email in (bounced, complained):
			self._send(email, "spring-sale")
			self._send(email, "summer-sale")
		self.handle(_bounce(bounced, tag="spring-sale"))
		self.handle(_complaint(complained, tag="summer-sale"))
		(event,) = events_of(bounced, BOUNCED)
		self.assertEqual((event.campaign, status_of(bounced)), ("spring-sale", BOUNCED))
		(event,) = events_of(complained, COMPLAINED)
		self.assertEqual((event.campaign, status_of(complained)), ("summer-sale", COMPLAINED))
		self.assertEqual(frappe.db.get_value("Marketing Event", {"contact": bounced, "kind": BOUNCED}, "mail"), "news")

	def test_a_delivery_of_one_of_our_mails_is_logged_under_it_once(self):
		email = contact(SUBSCRIBED)
		self._send(email, "spring-sale")
		delivery = _notification({"eventType": "Delivery", "delivery": {"recipients": [email]}, "mail": _mail(email, "spring-sale")})
		self.handle(delivery)
		self.handle(delivery)
		(event,) = events_of(email, "Delivered")
		self.assertEqual((event.campaign, status_of(email)), ("spring-sale", SUBSCRIBED))
		other = contact(SUBSCRIBED)   # a mail tagged with a campaign never sent to the address: not ours
		self.handle(_notification({"eventType": "Delivery", "delivery": {"recipients": [other]}, "mail": _mail(other, "spring-sale")}))
		self.assertEqual(events_of(other, "Delivered"), [])

	def test_a_transient_bounce_is_filed_under_its_campaign_too(self):
		email = contact(SUBSCRIBED)
		self._send(email, "spring-sale")
		self.handle(_bounce(email, kind="Transient", tag="spring-sale"))
		self.assertEqual(([e.campaign for e in events_of(email, BOUNCED)], status_of(email)), (["spring-sale"], SUBSCRIBED))

	def test_a_key_that_is_not_a_legal_tag_is_found_by_the_tag_it_was_sent_with(self):
		email = contact(SUBSCRIBED)
		key = "test:20261209:a1b2 c3"
		self.assertEqual(ses.ses_tag(key), "test_20261209_a1b2_c3")
		self.assertRegex(ses.ses_tag("né" * 300), r"^[A-Za-z0-9_-]{256}$")
		self._send(email, key)
		self.handle(_bounce(email, tag=ses.ses_tag(key)))
		self.assertEqual([e.campaign for e in events_of(email, BOUNCED)], [key])

	def test_a_tag_is_not_taken_for_a_campaign_on_its_own_word(self):
		"""Without a tag, with a tag of a campaign this address was never sent, or with a malformed one:
		the status still moves, and the event names no campaign."""
		for tags in (None, {"campaign": ["never-sent-to-them"]}, {"campaign": []}, {"campaign": "spring-sale-x"},
				{"campaign": [{"x": 1}]}, {"campaign": ["x" * 300]}, ["campaign"], {"other": ["spring-sale"]}):
			with self.subTest(tags=tags):
				email = contact(SUBSCRIBED)
				self._send(email, "spring-sale")
				event = {"eventType": "Bounce", "bounce": {"bounceType": "Permanent", "bouncedRecipients": [{"emailAddress": email}]},
					"mail": {"destination": [email], **({"tags": tags} if tags is not None else {})}}
				self.assertEqual(self.handle(_notification(event))["processed"], 1)
				self.assertEqual((status_of(email), [e.campaign for e in events_of(email, BOUNCED)]), (BOUNCED, [None]))

	def test_the_queued_mail_carries_the_tag(self):
		from ffl_core.tests.marketing_mail_support import head_and_body, queue_rows

		email = contact(SUBSCRIBED)
		self._send(email, "spring-sale")
		self._send(email, "test:1:x y")
		heads = [head_and_body(row.message)[0].split("\r\n") for row in queue_rows(email)]
		self.assertIn("X-SES-MESSAGE-TAGS: campaign=spring-sale", heads[0])
		self.assertIn("X-SES-MESSAGE-TAGS: campaign=test_1_x_y", heads[1])
