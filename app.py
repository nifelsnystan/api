# === Importer start ===
import base64
import ipaddress
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from flask import Flask, Response, jsonify, request
# === Importer slut ===

# === Inställningar start ===
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024

ALLOWED_ORIGINS = {
    "https://nifelsnystan.github.io",
    "https://localhost",       # Android-appen (Capacitor)
    "capacitor://localhost",   # iOS (Capacitor)
}
REDIRECT_URIS = {
    "https://nifelsnystan.github.io/app/",
    "nifelsnystan://oauth-callback",
    "https://localhost/oauth-callback",
}
TOKEN_URL = "https://auth.ravelry.com/oauth2/token"
API = "https://api.ravelry.com"
MAX_FILE = 40 * 1024 * 1024
# === Inställningar slut ===


# === Hjälpfunktioner start ===
def _cors_headers():
    origin = request.headers.get("Origin", "")
    headers = {
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
        "Vary": "Origin",
    }
    if origin in ALLOWED_ORIGINS:
        headers["Access-Control-Allow-Origin"] = origin
    return headers


def _error(code, status):
    return (jsonify({"error": code}), status, _cors_headers())


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


RAVELRY_DOMAINS = ("ravelry.com", "ravelrycache.com")  # PDF:erna ligger på pdf.ravelrycache.com


def _is_ravelry(host):
    return any(host == d or host.endswith("." + d) for d in RAVELRY_DOMAINS)


def _is_public(host):
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def _check_url(url, must_be_ravelry):
    try:
        p = urllib.parse.urlsplit(url)
        host = (p.hostname or "").lower()
        port = p.port
    except ValueError:
        return None
    ok = p.scheme == "https" and port in (None, 443) and not p.username and host
    if ok and must_be_ravelry:
        ok = _is_ravelry(host)
    if ok:
        ok = _is_public(host)
    if not ok:
        app.logger.warning("Nekad adress, värd: %s", host)
        return None
    return host


def _download(url, auth):
    """Startadressen måste ligga på en av RAVELRY_DOMAINS. Omdirigeringar får gå vidare
    till publika https-värdar, men token skickas bara till api.ravelry.com."""
    for hop in range(5):
        host = _check_url(url, must_be_ravelry=(hop == 0))
        if not host:
            return None, None, "host_not_allowed"
        headers = {"User-Agent": "NifelsNystan/1.0"}
        if host == "api.ravelry.com":
            headers["Authorization"] = auth
        try:
            with _opener.open(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                data = resp.read(MAX_FILE + 1)
                if len(data) > MAX_FILE:
                    return None, None, "too_large"
                return data, resp.headers.get("Content-Type", "application/octet-stream"), None
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location")
            if e.code in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                continue
            raise
    return None, None, "too_many_redirects"


def _api_json(path, auth, data=None):
    headers = {"Authorization": auth}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers)
    with _opener.open(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))
# === Hjälpfunktioner slut ===


# === Hälsokontroll start ===
@app.route("/", methods=["GET"])
def health():
    return (jsonify({"ok": True}), 200, _cors_headers())
# === Hälsokontroll slut ===


# === Inloggning och token start ===
@app.route("/ravelry-token", methods=["POST", "OPTIONS"])
def ravelry_token():
    if request.method == "OPTIONS":
        return ("", 204, _cors_headers())
    # Android-appens egna HTTP-anrop saknar Origin. Webbsidor skickar alltid med den.
    origin = request.headers.get("Origin")
    if origin is not None and origin not in ALLOWED_ORIGINS:
        return _error("origin_not_allowed", 403)

    client_id = os.environ.get("RAVELRY_CLIENT_ID")
    secret = os.environ.get("RAVELRY_CLIENT_SECRET")
    if not client_id or not secret:
        return _error("not_configured", 503)

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error("missing_params", 400)
    grant = body.get("grant_type")
    if grant == "authorization_code":
        fields = ("code", "code_verifier", "redirect_uri")
    elif grant == "refresh_token":
        fields = ("refresh_token",)
    else:
        return _error("bad_grant", 400)
    if not all(isinstance(body.get(f), str) and body[f] for f in fields):
        return _error("missing_params", 400)
    form = {f: body[f] for f in fields}
    if "redirect_uri" in form and form["redirect_uri"] not in REDIRECT_URIS:
        return _error("bad_redirect_uri", 400)
    form["grant_type"] = grant
    form["client_id"] = client_id

    basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=urllib.parse.urlencode(form).encode(),
        headers={
            "Authorization": "Basic " + basic,
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "NifelsNystan/1.0",
        },
    )
    try:
        with _opener.open(req, timeout=20) as resp:
            headers = _cors_headers()
            headers["Cache-Control"] = "no-store"
            return Response(resp.read(), status=200, headers=headers, mimetype="application/json")
    except urllib.error.HTTPError as e:
        return _error(f"upstream_{e.code}", 502)
    except Exception:
        return _error("token_failed", 502)
# === Inloggning och token slut ===


# === Filproxy start ===
@app.route("/ravelry-file", methods=["POST", "OPTIONS"])
def ravelry_file_proxy():
    if request.method == "OPTIONS":
        return ("", 204, _cors_headers())

    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or len(auth) < 20:
        return _error("login_required", 401)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error("missing_params", 400)
    vol_id = body.get("volId")
    att_id = body.get("attId")
    direct_url = str(body.get("url") or "").strip()

    try:
        file_url = direct_url
        if not file_url:
            if not vol_id:
                return _error("missing_params", 400)

            vol = _api_json(f"/volumes/{int(vol_id)}.json", auth).get("volume") or {}

            if att_id:
                for dl_path in (
                    f"/product_attachments/{int(att_id)}/generate_download_link.json",
                    f"/volumes/{int(vol_id)}/generate_download_link.json",
                ):
                    try:
                        dl_json = _api_json(dl_path, auth, data=b"{}")
                        cand = (
                            (dl_json.get("download_link") or {}).get("url")
                            or dl_json.get("download_url")
                            or dl_json.get("url")
                            or ""
                        )
                        if cand:
                            file_url = cand
                            break
                    except urllib.error.HTTPError:
                        pass

            atts = vol.get("volume_attachments") or vol.get("attachments") or []

            def _pick_url(a):
                dl = a.get("download_location")
                dl_url = dl.get("url") if isinstance(dl, dict) else (dl if isinstance(dl, str) else "")
                return (
                    a.get("ravelry_download_url")
                    or a.get("download_url")
                    or a.get("pdf_url")
                    or dl_url
                    or a.get("url")
                    or ""
                )

            if not file_url and att_id:
                match = next(
                    (a for a in atts if str(a.get("product_attachment_id") or a.get("id")) == str(att_id)),
                    {},
                )
                file_url = _pick_url(match)
            if not file_url and atts:
                file_url = _pick_url(atts[0])
            if not file_url:
                file_url = vol.get("pdf_url") or vol.get("download_url") or ""
            if not file_url:
                return _error("no_url_in_volume", 404)

        data, ctype, problem = _download(file_url, auth)
        if problem:
            return _error(problem, 413 if problem == "too_large" else 403)
        if not direct_url and not data.startswith(b"%PDF"):
            return _error("not_a_pdf", 502)

        headers = _cors_headers()
        headers["Content-Type"] = ctype
        headers["X-Content-Type-Options"] = "nosniff"
        headers["Content-Disposition"] = "attachment"
        return Response(data, status=200, headers=headers)
    except urllib.error.HTTPError as e:
        return _error(f"upstream_{e.code}", 502)
    except Exception:
        return _error("proxy_failed", 502)
# === Filproxy slut ===
