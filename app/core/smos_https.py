"""ESA SMOS HTTPS downloads using the EO Sign In form and an in-memory session."""

from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests

IDP = "eoiam-idp.eo.esa.int"
DATA = "smos-diss.eo.esa.int"


class DownloadError(Exception):
    """Only locally defined diagnostic messages may reach the operator."""


class Forms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.headings = []
        self.in_heading = False
        self.inputs = set()
        self.fields = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("title", "h1", "h2", "h3", "legend"):
            self.in_heading = True
        if tag == "input":
            self.inputs.add((a.get("name") or "").lower())
            if a.get("autocomplete") == "one-time-code":
                self.inputs.add("otp")
        if tag == "form":
            self.fields = None
            if (a.get("method") or "").lower() == "post" and a.get("action"):
                self.fields = {}
                self.forms.append((a["action"], self.fields))
        elif tag == "input" and self.fields is not None and a.get("name"):
            self.fields[a["name"]] = a.get("value") or ""

    def handle_data(self, data):
        if self.in_heading:
            self.headings.append(data.lower())

    def handle_endtag(self, tag):
        if tag in ("title", "h1", "h2", "h3", "legend"):
            self.in_heading = False
        if tag == "form":
            self.fields = None

    def check_interactive(self, path):
        """Only report known categories. Never echo the page, identity or session parameters."""
        page = path.lower().rsplit("/", 1)[-1]
        title = " ".join(" ".join(self.headings).split())
        if (
            "consent" in page
            or "user consent" in title
            or self.inputs.intersection(
                {"consent", "consentclaims", "consentmandatoryclaims", "approvealways"}
            )
        ):
            raise DownloadError(
                "ESA consent page detected. Review the SMOS permissions in your browser "
                "at https://smos-diss.eo.esa.int/oads/access/ before retrying."
            )
        if (
            "otp" in page
            or self.inputs.intersection({"otp", "totp", "otpcode", "verificationcode"})
            or any(
                term in title
                for term in (
                    "one-time password",
                    "verification code",
                    "two-factor authentication",
                )
            )
        ):
            raise DownloadError(
                "ESA requires interactive verification. Complete it on the ESA portal. "
                "Unattended sign-in may require a different ESA-supported method."
            )
        if (
            "passwordreset" in page
            or "password expired" in title
            or "newpassword" in self.inputs
        ):
            raise DownloadError(
                "ESA password update required. Complete it in the ESA portal."
            )
        if "authentication failed" in title or "invalid credentials" in title:
            raise DownloadError(
                "ESA reported failed authentication. Verify sign-in in the ESA portal before retrying."
            )


def destination(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in (IDP, DATA):
        raise DownloadError("Refusing an unexpected ESA redirect or form destination.")
    return parts


def parse_forms(response):
    contents = bytearray()
    for block in response.iter_content(65536):
        contents.extend(block)
        if len(contents) > 2 * 1024**2:
            raise DownloadError("ESA returned an oversized sign-in page.")
    parser = Forms()
    parser.feed(contents.decode("utf-8", errors="replace"))
    return parser


class EsaSession:
    """One credential submission per invocation. Never persist cookies or tokens."""

    def __init__(self, session, get_credentials):
        self.session = session
        self.get_credentials = get_credentials
        self.submitted = False

    def transfer(self, url, write=None):
        """With no writer, stop at the official login form, without signing in."""
        data = None
        stage = "HTTPS product request"
        for _ in range(15):
            target = destination(url)
            try:
                with self.session.request(
                    "GET" if data is None else "POST",
                    url,
                    data=data,
                    timeout=(15, 90),
                    stream=True,
                    allow_redirects=False,
                ) as response:
                    status = response.status_code
                    if status in (301, 302, 303, 307, 308):
                        if data and status in (307, 308):
                            raise DownloadError(
                                "Refusing to forward an ESA sign-in POST."
                            )
                        location = response.headers.get("Location")
                        if not location:
                            raise DownloadError("Incomplete ESA redirect.")
                        url = urljoin(url, location)
                        data = None
                        stage = "HTTPS sign-in redirect"
                        continue
                    if status in (401, 403):
                        raise DownloadError(
                            "ESA denied access. Verify EO Sign In and SMOS collection access."
                        )
                    if status != 200:
                        raise DownloadError(f"{stage} returned HTTP {status}.")
                    media = response.headers.get("Content-Type", "").lower()
                    if target.netloc == DATA and "html" not in media:
                        if not target.path.startswith("/oads/data/"):
                            raise DownloadError("Unexpected ESA download path.")
                        if write is None:
                            return "ESA HTTPS product endpoint reached."
                        stage = "HTTPS NetCDF transfer"
                        for block in response.iter_content(65536):
                            write(block)
                        return
                    stage = "HTTPS sign-in page"
                    page = parse_forms(response)
                    page.check_interactive(target.path)
                    url, data = self.next_form(url, page.forms, check=write is None)
                    if data is None:
                        return "ESA HTTPS sign-in form reached. No credentials sent."
                    stage = (
                        "EO Sign In"
                        if "password" in data
                        else "ESA session confirmation"
                    )
            except requests.exceptions.SSLError:
                raise DownloadError(
                    f"{stage}: certificate or TLS failure. Check system time and trusted CAs."
                ) from None
            except requests.exceptions.Timeout:
                raise DownloadError(f"{stage} timed out on HTTPS port 443.") from None
            except requests.exceptions.RequestException:
                raise DownloadError(
                    f"{stage} failed. Check network connectivity to ESA over HTTPS."
                ) from None
        raise DownloadError("Too many ESA sign-in redirects.")

    def next_form(self, url, forms, check):
        if destination(url).netloc != IDP:
            raise DownloadError(
                "ESA returned a web page instead of a NetCDF product. Check collection access."
            )
        for action, fields in forms:
            dest = urljoin(url, action)
            if "password" in fields and fields.get("sessionDataKey"):
                if dest != f"https://{IDP}/samlsso":
                    raise DownloadError("Refusing an unexpected ESA login form.")
                if self.submitted:
                    raise DownloadError(
                        "ESA returned to sign-in. Check your EO username and password in the portal."
                    )
                if check:
                    return dest, None
                user, password = self.get_credentials()
                self.submitted = True
                # Use the EO IAM fields sent by ESA's documented command-line client.
                return dest, dict(
                    sessionDataKey=fields["sessionDataKey"],
                    tocommonauth="true",
                    username=user,
                    password=password,
                )
            if fields.get("SAMLResponse"):
                if destination(dest).netloc != DATA or not self.submitted:
                    raise DownloadError("Refusing unexpected ESA session confirmation.")
                return dest, {
                    k: fields[k] for k in ("SAMLResponse", "RelayState") if k in fields
                }
        phase = "after submitting the login" if self.submitted else "before sign-in"
        raise DownloadError(
            f"Unrecognized ESA page {phase} ({len(forms)} POST forms). "
            "Verify a SMOS download in your browser and check for first-use consent. "
            "Login success is unconfirmed."
        )
