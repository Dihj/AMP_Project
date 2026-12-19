"""Download Madagascar SMOS granules from ESA using HTTPS or explicit FTPS.

This only persists raw observations and receipt records. Processing and review
of the satellite retrievals remain separate from the operational score.
"""

import argparse
from contextlib import closing, nullcontext
from datetime import date, datetime, timezone
import ftplib
import getpass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import ssl
import sys
import tempfile
import warnings

import requests

from app.core.products import ROOT, writer_lock
from app.core.smos_https import DownloadError, EsaSession
from app.scripts.smos_catalog import DAY, URL, catalogue, inspect_swath

HOST = "smos-diss.eo.esa.int"
CREDENTIAL = "amp-esa.json"
MAX_BYTES = 512 * 1024**2


def read_field(label, strip=False):
    for _ in range(3):
        value = getpass.getpass(f"ESA {label} (hidden, press Enter to submit): ")
        if strip:
            value = value.strip()
        if value and "\r" not in value and "\n" not in value:
            return value
        print(
            f"Empty or invalid {label}. Enter one line. Nothing has been sent.",
            file=sys.stderr,
        )
    raise DownloadError(f"No valid {label} entered. Nothing was sent.")


def credentials(prompt):
    if prompt:
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise DownloadError("Interactive credentials require a private terminal")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            print("Both entries are hidden. Type one field at a time.", file=sys.stderr)
            account = read_field("EO Sign In username", strip=True)
            password = read_field("password")
    else:
        directory = os.environ.get("CREDENTIALS_DIRECTORY")
        if not directory or not (Path(directory) / CREDENTIAL).is_file():
            raise DownloadError("Missing systemd ESA credential")
        auth = json.loads((Path(directory) / CREDENTIAL).read_text())
        account, password = auth["username"], auth["password"]
    if any(
        not isinstance(x, str) or not x or "\r" in x or "\n" in x
        for x in (account, password)
    ):
        raise DownloadError("Empty or invalid ESA credential")
    return account, password


def enter(ftp, options):
    children = {
        PurePosixPath(x).name.casefold(): PurePosixPath(x).name for x in ftp.nlst()
    }
    for key in options:
        if key.casefold() in children:
            ftp.cwd(children[key.casefold()])
            return
    raise DownloadError(
        "ESA directory layout differs. Verify AMP_SMOS_FTP_ROOT in the ESA FTPS listing."
    )


def product_root(ftp, collection):
    override = os.getenv("AMP_SMOS_FTP_ROOT")
    if override:
        if not re.fullmatch(r"/[A-Za-z0-9_ /-]+/MIR_SMUDP2_nc/?", override, flags=re.I):
            raise DownloadError("Expected an absolute ESA path ending in MIR_SMUDP2_nc")
        ftp.cwd(override)
    else:
        enter(ftp, [collection, "SMOS_Open"])
        enter(
            ftp,
            ["Level2", "Level_2", "Level 2", "L2", "Level-2", "Level_2_Soil_Moisture"],
        )
        enter(ftp, ["MIR_SMUDP2_nc"])
    return ftp.pwd()


def cached(path):
    receipt = path.with_suffix(".json")
    if not path.exists():
        return False
    if not receipt.is_file():
        raise DownloadError(
            "Existing SMOS file lacks its receipt. Inspect the cache before retrying."
        )
    record = json.loads(receipt.read_text())
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != record.get("sha256") or record.get("file") != path.name:
        raise DownloadError(
            "SMOS cache integrity check failed. Inspect the affected granule."
        )
    return True


def fetch(dest, transfer):
    """Validate the completed transfer before exposing a new file. Never overwrite."""
    if shutil.disk_usage(dest.parent).free < MAX_BYTES * 2:
        raise DownloadError("Insufficient free space for SMOS transfer")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        temp = Path(tmp) / dest.name
        with temp.open("xb") as f:

            def write(block):
                if f.tell() + len(block) > MAX_BYTES:
                    raise DownloadError("SMOS file exceeds the transfer limit")
                f.write(block)

            transfer(write)
        received = datetime.now(timezone.utc).isoformat()
        record = inspect_swath(temp)
        record["received_utc"] = received
        record["status"] = "raw_unreviewed"
        receipt = temp.with_suffix(".json")
        receipt.write_text(json.dumps(record, indent=2))
        final_receipt = dest.with_suffix(".json")
        os.link(receipt, final_receipt)
        try:
            os.link(temp, dest)
        except BaseException:
            final_receipt.unlink(missing_ok=True)
            raise
    print(
        "Received",
        dest.name,
        "finite VOD before QA:",
        record.get("finite_vod_before_qa", "unknown"),
        "missing fields:",
        record["missing"],
        flush=True,
    )


def ftps(pending, prompt, check):
    stage = "FTPS connection on port 21"
    try:
        with closing(
            ftplib.FTP_TLS(context=ssl.create_default_context(), timeout=30)
        ) as ftp:
            ftp.connect(HOST, 21)
            stage = "FTPS TLS negotiation"
            ftp.auth()
            if check:
                print("ESA FTPS control channel verified. No credentials sent.")
                return
            stage = "FTPS login"
            try:
                ftp.login(*credentials(prompt))
            except ftplib.error_perm:
                raise DownloadError(
                    "ESA sign-in rejected. Verify EO username and collection access."
                ) from None
            stage = "FTPS protected data channel"
            ftp.prot_p()
            ftp.set_pasv(True)
            home = ftp.pwd()
            roots = {}
            for url, dest in pending:
                stage = "FTPS passive directory listing"
                collection = PurePosixPath(url).parent.name
                if collection not in roots:
                    ftp.cwd(home)
                    roots[collection] = product_root(ftp, collection)
                ftp.cwd(roots[collection])
                stamp = URL.fullmatch(url)[1]
                for part in (stamp[:4], stamp[4:6], stamp[6:8]):
                    enter(ftp, [part, str(int(part))])
                stage = "FTPS NetCDF transfer"
                fetch(
                    dest,
                    lambda write: ftp.retrbinary(
                        "RETR " + dest.name, write, blocksize=65536
                    ),
                )
    except TimeoutError:
        raise DownloadError(f"{stage} timed out. Use --transport https.") from None
    except ftplib.all_errors as exc:
        raise DownloadError(
            f"{stage} failed ({type(exc).__name__}). Use --transport https."
        ) from None


def sync(
    end,
    *,
    latest=False,
    prompt=False,
    directory=None,
    transport="https",
    check=False,
    prepare=False,
):
    if prepare and (check or latest):
        raise DownloadError("Preparation requires a full catalogue window")
    folder = ROOT / "smos" if directory is None else Path(directory)
    raw = folder / "raw"
    if not check:
        raw.mkdir(parents=True, exist_ok=True, mode=0o700)
    with nullcontext() if check else writer_lock(folder / "download"):
        try:
            files = catalogue(end)
        except (requests.RequestException, ValueError):
            raise DownloadError(
                "Public ESA catalogue search failed. No credentials sent."
            ) from None
        if not files or any(not URL.fullmatch(url) for url in files):
            raise DownloadError("No valid ESA product links.")
        if latest or check:
            files = [max(files, key=lambda url: URL.fullmatch(url)[1])]
        pending = []
        for url in files:
            dest = raw / PurePosixPath(url).name
            if check or not cached(dest):
                pending.append((url, dest))
        print(
            f"SMOS {transport.upper()} candidates: {len(files)} pending: {len(pending)}",
            flush=True,
        )
        if pending:
            transfer_pending(pending, transport, prompt, check)
        if prepare:
            from app.scripts.prepare_smos import prepare as composite

            print("Candidate VOD:", composite(folder, end, files))


def transfer_pending(pending, transport, prompt, check):
    if transport == "ftps":
        return ftps(pending, prompt, check)
    if transport != "https":
        raise DownloadError("Unsupported transport.")
    with requests.Session() as session:
        session.trust_env = (
            False  # No ambient .netrc authentication or proxy credentials.
        )
        client = EsaSession(session, lambda: credentials(prompt))
        if check:
            print(client.transfer(pending[0][0]))
            return
        for url, dest in pending:
            fetch(dest, lambda write: client.transfer(url, write))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="Build a screened VOD candidate after a full download",
    )
    parser.add_argument(
        "--prompt", action="store_true", help="Read credentials interactively once"
    )
    parser.add_argument(
        "--latest", action="store_true", help="Fetch only the most recent granule"
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=datetime.now(timezone.utc).date() - DAY,
    )
    parser.add_argument(
        "--transport",
        choices=("https", "ftps"),
        default=os.getenv("AMP_SMOS_TRANSPORT", "https"),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check the catalogue and sign-in route without credentials",
    )
    args = parser.parse_args()
    try:
        sync(**vars(args))
    except BlockingIOError:
        parser.exit(
            1,
            "SMOS: Another download is running. Finish it in the original terminal first.\n",
        )
    except DownloadError as e:
        parser.exit(1, f"SMOS: {e}\n")
    except Exception as e:
        # Remote replies, URLs and authentication errors can contain user information.
        parser.exit(
            1,
            f"SMOS: {type(e).__name__}. Check the file format, local storage and ESA connection.\n",
        )


if __name__ == "__main__":
    main()
