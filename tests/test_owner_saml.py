from __future__ import annotations

import base64
import zlib
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.test import Client, override_settings
from django.utils import timezone
from lxml import etree
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from apps.accounts.models import (
    Membership,
    Organization,
    OrganizationDomain,
    OrganizationSSOConfig,
    User,
)
from apps.accounts.sso import apply_sso_config

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as ClientResponse

ORIGIN = "https://app.example.test"
EMAIL = "owner@corp.example.test"
PASSWORD = "correct-horse-42"
SSO = "/accounts/saml/free-org"
AUTH = "/_allauth/browser/v1"


@pytest.fixture
def idp_credentials() -> tuple[bytes, bytes]:
    """Issue a temporary certificate and key for the test identity provider."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pgeye test IdP")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return (
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        cert.public_bytes(serialization.Encoding.PEM),
    )


def saml_round_trip(
    browser: Client, process: str, credentials: tuple[bytes, bytes], uid: str = "directory-user-1"
) -> ClientResponse:
    """Sign a response to the actual SAML request and submit it to the assertion consumer."""
    reply = browser.post(
        AUTH + "/auth/provider/redirect",
        {
            "provider": "saml_free-org",
            "process": process,
            "callback_url": "/app/org/sso",
        },
        secure=True,
    )
    assert reply.status_code == 302, reply.content
    request = parse_qs(urlsplit(reply["Location"]).query)["SAMLRequest"][0]
    request_id = etree.fromstring(zlib.decompress(base64.b64decode(request), -15)).get("ID")
    now = datetime.now(UTC)
    issued = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    acs = ORIGIN + SSO + "/acs/"
    assertion = f"""<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion"
      ID="_{uuid4().hex}" Version="2.0" IssueInstant="{issued}">
      <saml:Issuer>https://idp.example.test</saml:Issuer>
      <saml:Subject><saml:NameID>{uid}</saml:NameID>
        <saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">
          <saml:SubjectConfirmationData InResponseTo="{request_id}"
            NotOnOrAfter="{expires}" Recipient="{acs}"/>
        </saml:SubjectConfirmation></saml:Subject>
      <saml:Conditions NotOnOrAfter="{expires}"><saml:AudienceRestriction>
        <saml:Audience>{ORIGIN}{SSO}/metadata/</saml:Audience>
      </saml:AudienceRestriction></saml:Conditions>
      <saml:AuthnStatement AuthnInstant="{issued}"><saml:AuthnContext><saml:AuthnContextClassRef>
        urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport
      </saml:AuthnContextClassRef></saml:AuthnContext></saml:AuthnStatement>
      <saml:AttributeStatement><saml:Attribute Name="email">
      <saml:AttributeValue>{EMAIL}</saml:AttributeValue>
      </saml:Attribute></saml:AttributeStatement></saml:Assertion>"""
    signature = OneLogin_Saml2_Utils.add_sign(assertion, *credentials)
    signed = signature.decode() if isinstance(signature, bytes) else signature
    response = f"""<p:Response xmlns:p="urn:oasis:names:tc:SAML:2.0:protocol"
      ID="_{uuid4().hex}" Version="2.0" IssueInstant="{issued}"
      Destination="{acs}" InResponseTo="{request_id}">
      <saml:Issuer xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">https://idp.example.test</saml:Issuer>
      <p:Status><p:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></p:Status>
      {signed}</p:Response>"""
    acs_reply = browser.post(
        SSO + "/acs/", {"SAMLResponse": base64.b64encode(response.encode()).decode()}, secure=True
    )
    assert acs_reply.status_code == 302
    return browser.get(acs_reply["Location"], secure=True)


@pytest.mark.django_db(transaction=True)
@override_settings(
    ALLOWED_HOSTS=["app.example.test"],
    PGEYE_PUBLIC_URL=ORIGIN,
    ACCOUNT_REAUTHENTICATION_REQUIRED=True,
)
def test_owner_explicitly_connects_signs_in_and_disconnects(
    idp_credentials: tuple[bytes, bytes],
) -> None:
    """Use a signed identity-provider response to exercise the owner's full identity-link
    lifecycle.
    """
    org = Organization.objects.create(slug="free-org", name="Free Org")
    owner = User.objects.create_user(EMAIL, PASSWORD)
    member = Membership.objects.create(organization=org, user=owner, role="owner")
    EmailAddress.objects.create(user=owner, email=EMAIL, verified=True, primary=True)
    OrganizationDomain.objects.create(
        organization=org, domain="corp.example.test", verified_at=timezone.now()
    )
    cfg = OrganizationSSOConfig.objects.create(
        organization=org,
        enabled=True,
        require_sso=True,
        idp_entity_id="https://idp.example.test",
        idp_sso_url="https://idp.example.test/sso",
        idp_x509cert=idp_credentials[1].decode(),
    )
    apply_sso_config(cfg)
    browser = Client(HTTP_HOST="app.example.test")

    def password_login() -> None:
        """Sign in with the owner's password before linking or changing the SAML identity."""
        r = browser.post(
            AUTH + "/auth/login",
            {"email": EMAIL, "password": PASSWORD},
            content_type="application/json",
            secure=True,
        )
        assert r.status_code == 200, r.content

    old = SocialAccount.objects.create(user=owner, provider="saml_free-org", uid="old-subject")
    assert "sso_owner" in saml_round_trip(browser, "login", idp_credentials, old.uid)["Location"]
    browser.force_login(owner)
    assert "sso_owner" in saml_round_trip(browser, "connect", idp_credentials)["Location"]
    member.refresh_from_db()
    assert member.owner_saml_account_id is None
    browser.logout()
    password_login()
    reply = saml_round_trip(browser, "connect", idp_credentials)
    assert reply.status_code == 302 and urlsplit(reply["Location"]).path == "/app/org/sso", (
        reply.content
    )
    member.refresh_from_db()
    assert member.owner_saml_account is not None
    assert member.owner_saml_account.uid == "directory-user-1"
    settings = browser.get("/api/orgs/current/sso", secure=True, headers={"X-Pgeye-Org": org.slug})
    assert settings.status_code == 200, settings.content
    assert settings.json()["owner_saml_uid"] == "directory-user-1"
    browser.logout()
    assert "sso_owner" in saml_round_trip(browser, "login", idp_credentials, old.uid)["Location"]
    saml_round_trip(browser, "login", idp_credentials)
    assert browser.session["_auth_user_id"] == str(owner.pk)
    browser.logout()
    password_login()
    r = browser.delete(
        AUTH + "/account/providers",
        {"provider": "saml_free-org", "account": "directory-user-1"},
        content_type="application/json",
        secure=True,
    )
    assert r.status_code == 200, r.content
    member.refresh_from_db()
    assert member.owner_saml_account_id is None
    browser.logout()
    assert "sso_owner" in saml_round_trip(browser, "login", idp_credentials)["Location"]
    password_login()
