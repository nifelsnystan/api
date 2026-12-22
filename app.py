import json
import urllib.error
import urllib.request
from flask import Flask, Response, jsonify, request

app = Flask(__name__)

ALLOWED_ORIGIN = "https://nifelsnystan.github.io"


def _cors_headers():
    return {
        "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
    }


@app.route("/", methods=["GET"])
def health():
    return (jsonify({"ok": True}), 200, _cors_headers())


@app.route("/ravelry-file", methods=["POST", "OPTIONS"])
def ravelry_file_proxy():
    if request.method == "OPTIONS":
        return ("", 204, _cors_headers())

    auth = request.headers.get("Authorization", "")
    body = request.get_json(silent=True) or {}
    vol_id = body.get("volId")
    att_id = body.get("attId")
    direct_url = (body.get("url") or "").strip()

    try:
        file_url = direct_url
        if not file_url:
            if not auth.startswith("Bearer ") or (not vol_id and not att_id):
                return (jsonify({"error": "missing_params"}), 400, _cors_headers())

            vol_req = urllib.request.Request(
                "https://api." + "ravelry.com" + f"/volumes/{int(vol_id)}.json",
                headers={"Authorization": auth},
            )
            with urllib.request.urlopen(vol_req, timeout=20) as resp:
                vol = (json.loads(resp.read().decode("utf-8"))).get("volume") or {}

            if att_id:
                for dl_path in (
                    f"/product_attachments/{int(att_id)}/generate_download_link.json",
                    f"/volumes/{int(vol_id)}/generate_download_link.json",
                ):
                    try:
                        dl_req = urllib.request.Request(
                            "https://api." + "ravelry.com" + dl_path,
                            data=b"{}",
                            method="POST",
                            headers={
                                "Authorization": auth,
                                "Content-Type": "application/json",
                            },
                        )
                        with urllib.request.urlopen(dl_req, timeout=20) as dl_resp:
                            dl_json = json.loads(dl_resp.read().decode("utf-8"))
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
                att_keys = sorted(atts[0].keys()) if atts and isinstance(atts[0], dict) else []
                return (
                    jsonify({"error": "no_url_in_volume", "att_keys": att_keys}),
                    404,
                    _cors_headers(),
                )
        if not file_url.startswith(("https://", "http://")):
            return (jsonify({"error": "no_download_url"}), 404, _cors_headers())

        file_req = urllib.request.Request(
            file_url,
            headers={"User-Agent": "NifelsNystan/1.0", "Authorization": auth},
        )
        with urllib.request.urlopen(file_req, timeout=30) as fresp:
            data = fresp.read()
            ctype = fresp.headers.get("Content-Type", "application/octet-stream")
        if not direct_url and not data.startswith(b"%PDF"):
            return (
                jsonify({
                    "error": "not_a_pdf",
                    "ctype": ctype,
                    "start_url": file_url[:140],
                    "final_url": fresp.geturl()[:140],
                }),
                502,
                _cors_headers(),
            )

        headers = _cors_headers()
        headers["Content-Type"] = ctype
        return Response(data, status=200, headers=headers)
    except urllib.error.HTTPError as e:
        return (jsonify({"error": f"upstream_{e.code}"}), 502, _cors_headers())
    except Exception:
        return (jsonify({"error": "proxy_failed"}), 502, _cors_headers())
