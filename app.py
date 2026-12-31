import json
import logging
import os
import re
import shutil
import subprocess
import uuid
from urllib.parse import urlparse
import requests
from flask import Flask, Response, jsonify, render_template, request, send_file

app = Flask(__name__)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bpss-tiktoks")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TMP_WORK_DIR = os.path.join("/tmp", "bpss_work") if os.path.exists("/tmp") else os.path.join(BASE_DIR, "_bpss_work")
os.makedirs(TMP_WORK_DIR, exist_ok=True)

import time as _time

def _bpss_cleanup_tmp(max_age_sec=900):
    try:
        if not os.path.isdir(TMP_WORK_DIR):
            return
        now = _time.time()
        for entry in os.listdir(TMP_WORK_DIR):
            full = os.path.join(TMP_WORK_DIR, entry)
            if os.path.isdir(full):
                try:
                    if (now - os.path.getmtime(full)) > max_age_sec:
                        shutil.rmtree(full, ignore_errors=True)
                except Exception:
                    pass
    except Exception:
        pass


def _bpss_purge_boot():
    """Al arrancar: borra restos viejos del cache temporal (mas de 60 s) para empezar limpio."""
    import glob
    try:
        now = _time.time()
        rutas = [os.path.join(TMP_WORK_DIR, e) for e in os.listdir(TMP_WORK_DIR)]
        for patron in ("bpss_motion_*", "bpss_msrc_*"):
            rutas += glob.glob(os.path.join(os.path.dirname(TMP_WORK_DIR), patron))
        for full in rutas:
            try:
                if os.path.isdir(full) and (now - os.path.getmtime(full)) > 60:
                    shutil.rmtree(full, ignore_errors=True)
            except Exception:
                pass
    except Exception:
        pass


_bpss_purge_boot()


ALLOWED_HOSTS = {
    "tiktok.com",
    "www.tiktok.com",
    "m.tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "tiktokv.com",
    "www.tiktokv.com",
}

MEDIA_HOST_SUFFIXES = (
    "tiktok.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tiktokv.com",
    "muscdn.com",
    "byteoversea.com",
    "ibyteimg.com",
)

UA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Referer": "https://www.tiktok.com/",
}


def is_valid_tiktok_url(raw_url):
    try:
        parsed = urlparse((raw_url or "").strip())
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return False
        if len(raw_url or "") > 2048 or "@" in parsed.netloc or parsed.port not in (None, 80, 443):
            return False
        return host in ALLOWED_HOSTS or host.endswith(".tiktok.com") or host.endswith(".tiktokv.com")
    except Exception:
        return False


def is_safe_media_url(raw_url):
    try:
        parsed = urlparse((raw_url or "").strip())
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return False
        return any(host == s or host.endswith("." + s) for s in MEDIA_HOST_SUFFIXES)
    except Exception:
        return False


def safe_slug(text, fallback):
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (text or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned[:60] if cleaned else fallback


_BPSS_FFMPEG_PATH_CACHE = {"path": None, "checked": False}

def _bpss_get_ffmpeg_path():
    if _BPSS_FFMPEG_PATH_CACHE["checked"]:
        return _BPSS_FFMPEG_PATH_CACHE["path"]
    _BPSS_FFMPEG_PATH_CACHE["checked"] = True
    found = shutil.which("ffmpeg")
    if not found:
        try:
            import imageio_ffmpeg
            found = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            found = ""
    _BPSS_FFMPEG_PATH_CACHE["path"] = found or ""
    return _BPSS_FFMPEG_PATH_CACHE["path"]


# === BPSS_CAROUSEL_SOLUCION_START ===
_BPSS_MOBILE_UA = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Referer": "https://www.tiktok.com/",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}

def _bpss_resolve_tiktok_url(raw_url):
    u = (raw_url or "").strip()
    if not u:
        return u
    for hdrs in (UA_HEADERS, _BPSS_MOBILE_UA):
        try:
            r = requests.get(u, headers=hdrs, allow_redirects=True, timeout=6, stream=True)
            final_u = r.url or u
            r.close()
            if final_u and final_u != u:
                return final_u
        except Exception:
            pass
    return u

def _bpss_collect_carousel_from_obj(obj, out_list, title_ref):
    if isinstance(obj, dict):
        if not title_ref[0]:
            for tk in ("desc", "description", "title"):
                tv = obj.get(tk)
                if isinstance(tv, str) and tv.strip():
                    title_ref[0] = tv.strip()
                    break

        if "imagePost" in obj and isinstance(obj["imagePost"], dict):
            imgs = obj["imagePost"].get("images") or []
            if isinstance(imgs, list):
                for item in imgs:
                    if not isinstance(item, dict):
                        continue
                    for ck in ("imageURL", "displayImage"):
                        c = item.get(ck)
                        if isinstance(c, dict):
                            ulist = c.get("urlList") or []
                            if isinstance(ulist, list) and ulist:
                                for cand in reversed(ulist):
                                    if isinstance(cand, str) and cand.startswith("http"):
                                        if is_safe_media_url(cand) and cand not in out_list:
                                            out_list.append(cand)
                                            break

        for v in obj.values():
            _bpss_collect_carousel_from_obj(v, out_list, title_ref)
    elif isinstance(obj, list):
        for item in obj:
            _bpss_collect_carousel_from_obj(item, out_list, title_ref)

def _bpss_extract_carousel_solucion(url):
    resolved = _bpss_resolve_tiktok_url(url)
    photos = []
    title_ref = [""]
    last_reason = ""

    _url_low = (url or "").lower()
    _resolved_low = (resolved or "").lower()
    _looks_like_video = ("/video/" in _url_low) or ("/video/" in _resolved_low)
    _looks_like_photo = ("/photo/" in _url_low) or ("/photo/" in _resolved_low)
    if _looks_like_video and not _looks_like_photo:
        return safe_slug(title_ref[0], "bpss_tiktok_fotos"), [], "url de video, se omite deteccion de fotos"

    def add_img(candidate):
        if not isinstance(candidate, str):
            return
        c = candidate.replace("\\u002F", "/").replace("\\/", "/").replace("&amp;", "&").strip()
        if not c.startswith("http"):
            return
        low = c.lower()
        if any(bad in low for bad in ("avatar", "1652", "musically_maliva_obj/1652", ".mp4", ".mp3", ".m3u8", ".js", ".css")):
            return
        if is_safe_media_url(c) and c not in photos:
            photos.append(c)

    for target_u in (resolved,):
        if photos:
            break
        for hdrs in (UA_HEADERS, _BPSS_MOBILE_UA):
            if photos:
                break
            try:
                resp = requests.get(target_u, headers=hdrs, timeout=4, allow_redirects=True)
                if not resp.ok:
                    last_reason = f"TikTok respondio HTTP {resp.status_code}"
                    continue
                html_txt = resp.text or ""
                if not title_ref[0]:
                    m_t = re.search(r"<title[^>]*>(.*?)</title>", html_txt, flags=re.I | re.S)
                    if m_t:
                        tc = " ".join(m_t.group(1).split()).strip()
                        if tc and "tiktok" not in tc.lower():
                            title_ref[0] = tc

                for script_pat in (
                    r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
                    r'<script id="SIGI_STATE"[^>]*>(.*?)</script>',
                ):
                    m_s = re.search(script_pat, html_txt, flags=re.S)
                    if m_s:
                        try:
                            parsed = json.loads(m_s.group(1).strip())
                            _bpss_collect_carousel_from_obj(parsed, photos, title_ref)
                        except Exception:
                            pass
                    if photos:
                        break

                if not photos:
                    raw_matches = re.findall(r'https?:\\?/\\?/[^"\'<>\\s]+', html_txt)
                    for ru in raw_matches:
                        clean_u = ru.replace("\\/", "/").replace("\\u002F", "/").replace("&amp;", "&").strip('"\'')
                        low_u = clean_u.lower()
                        if any(ext in low_u for ext in (".jpeg", ".jpg", ".webp", ".png")):
                            if any(tag in low_u for tag in ("tos-useast", "tos-maliva", "p16-sign", "p19-sign", "p77-sign", "tiktokcdn")):
                                add_img(clean_u)
            except Exception as exc:
                last_reason = str(exc)

    if not photos:
        for target_u in (resolved,):
            if photos:
                break
            try:
                proc = subprocess.run(
                    ["gallery-dl", "--dump-json", "--no-download", target_u],
                    capture_output=True,
                    text=True,
                    timeout=6,
                )
                if proc.returncode == 0 and proc.stdout:
                    for line in proc.stdout.splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        if isinstance(obj, list) and len(obj) >= 2:
                            kind = obj[0]
                            payload = obj[1]
                            extra = obj[2] if len(obj) >= 3 else None
                            if kind == 2:
                                if isinstance(payload, str):
                                    add_img(payload)
                                if isinstance(extra, str):
                                    add_img(extra)
                                if isinstance(extra, dict):
                                    for k in ("url", "display_url", "image_url", "src"):
                                        add_img(extra.get(k))
                            elif isinstance(payload, dict) and not title_ref[0]:
                                for k in ("description", "title", "post_id"):
                                    if payload.get(k):
                                        title_ref[0] = str(payload.get(k))
                                        break
                elif proc.stderr and not last_reason:
                    last_reason = proc.stderr.strip().splitlines()[-1][:140]
            except Exception as exc:
                if not last_reason:
                    last_reason = str(exc)

    if not photos:
        try:
            import yt_dlp
            ydl_opts = _bpss_build_ydl_opts({"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "socket_timeout": 6})
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(resolved, download=False) or {}
            if not title_ref[0] and info.get("title"):
                title_ref[0] = str(info.get("title"))
            for entry in (info.get("entries") or []):
                if isinstance(entry, dict):
                    add_img(entry.get("url"))
                    add_img(entry.get("thumbnail"))
            for fmt in (info.get("formats") or []):
                if isinstance(fmt, dict):
                    ext = str(fmt.get("ext") or "").lower()
                    if ext in ("jpg", "jpeg", "png", "webp"):
                        add_img(fmt.get("url"))
        except Exception as exc:
            if not last_reason:
                last_reason = str(exc)

    final_title = safe_slug(title_ref[0], "bpss_tiktok_fotos")
    return final_title, photos, last_reason
# === BPSS_CAROUSEL_SOLUCION_END ===

# === BPSS_YDL_OPTS_HELPER_START ===
_BPSS_YDL_HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Referer": "https://www.tiktok.com/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}

def _bpss_build_ydl_opts(base_opts=None):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "retries": 3,
        "http_headers": dict(_BPSS_YDL_HEADERS),
    }
    if isinstance(base_opts, dict):
        opts.update(base_opts)
        if "http_headers" not in base_opts:
            opts["http_headers"] = dict(_BPSS_YDL_HEADERS)
    return opts
# === BPSS_YDL_OPTS_HELPER_END ===

@app.route("/")
def index():
    from flask import g as _gg
    import secrets as _sec
    _gg.csp_nonce = _sec.token_urlsafe(16)
    return render_template("index.html", csp_nonce=_gg.csp_nonce, gsv=os.environ.get("GOOGLE_SITE_VERIFICATION", ""), site_url=_BPSS_SITE, email=_BPSS_EMAIL, apk_version=_bpss_apk_version())


def _bpss_apk_version():
    """versionCode de la APK publicada en static/apk (0 si no se sabe)."""
    try:
        with open(os.path.join(app.root_path, "static", "apk", "version.txt"), encoding="ascii") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return 0


@app.route("/health")
def health():
    return jsonify({"ok": True, "service": "bpss-tiktoks"})


@app.route("/api/inspect", methods=["POST"])
def api_inspect():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not is_valid_tiktok_url(url):
        return jsonify({"ok": False, "error": "Ingresa un enlace valido de TikTok."}), 400

    title, photos, _err_reason = _bpss_extract_carousel_cached(url)

    if photos:
        return jsonify({
            "ok": True,
            "kind": "carousel" if len(photos) > 1 else "photo",
            "title": title,
            "count": len(photos),
            "photos": photos,
        })

    return jsonify({"ok": False, "error": "No se detectaron fotos ni carrusel en este enlace."}), 404


_BPSS_CAROUSEL_CACHE = {}

def _bpss_extract_carousel_cached(url):
    import time
    now = time.time()
    cached = _BPSS_CAROUSEL_CACHE.get(url)
    if cached and (now - cached[0]) < 90:
        return cached[1]
    result = _bpss_extract_carousel_solucion(url)
    for _k in [k for k, v in _BPSS_CAROUSEL_CACHE.items() if (now - v[0]) >= 90]:
        _BPSS_CAROUSEL_CACHE.pop(_k, None)
    if len(_BPSS_CAROUSEL_CACHE) > 40:
        _BPSS_CAROUSEL_CACHE.clear()
    _BPSS_CAROUSEL_CACHE[url] = (now, result)
    return result


@app.route("/api/download", methods=["POST"])
def api_download():
    _bpss_cleanup_tmp()
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    fmt = (data.get("format") or "video").strip().lower()

    if not is_valid_tiktok_url(url):
        return jsonify({"ok": False, "error": "Pega un enlace valido de TikTok."}), 400

    if fmt in ("photo", "photos", "carousel", "images"):
        title, photos, _err_reason = _bpss_extract_carousel_cached(url)
        if not photos:
            return jsonify({"ok": False, "error": "No se detectaron fotos ni carrusel en este enlace."}), 404
        clean_title = safe_slug(title, "bpss_tiktok_fotos")
        if len(photos) == 1:
            return jsonify({
                "ok": True,
                "kind": "photo",
                "title": clean_title,
                "count": 1,
                "photos": photos,
                "thumbnail": photos[0],
            })
        return jsonify({
            "ok": True,
            "kind": "carousel",
            "title": clean_title,
            "count": len(photos),
            "photos": photos,
            "thumbnail": photos[0],
        })
    job_id = uuid.uuid4().hex[:10]
    job_dir = os.path.join(TMP_WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)
    out_tmpl = os.path.join(job_dir, "media.%(ext)s")

    try:
        import yt_dlp
        if fmt == "audio":
            _ff_path = _bpss_get_ffmpeg_path()
            has_ffmpeg = bool(_ff_path)
            ydl_opts = _bpss_build_ydl_opts({
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "socket_timeout": 15,
                "retries": 2,
                "format": "bestaudio/best",
                "outtmpl": out_tmpl,
            })
            if has_ffmpeg:
                ydl_opts["ffmpeg_location"] = _ff_path
                ydl_opts["postprocessors"] = [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "320",
                }]
        else:
            ydl_opts = _bpss_build_ydl_opts({
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "socket_timeout": 15,
                "retries": 2,
                "format": "bestvideo+bestaudio/best",
                "format_sort": ["res", "fps", "vcodec:h264", "br"],  # COMPAT_REVISION_V1: mejor calidad disponible
                "merge_output_format": "mp4",
                "outtmpl": out_tmpl,
            })

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except Exception:
            if fmt == "audio":
                fallback_opts = {
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                    "format": "bestaudio/best",
                    "outtmpl": out_tmpl,
                }
            else:
                fallback_opts = {
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                    "format": "best[ext=mp4]/best",
                    "outtmpl": out_tmpl,
                }
            with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                info = ydl.extract_info(url, download=True)
        _info = info if isinstance(info, dict) else {}
        thumb_url = (_info.get("thumbnail") or "").strip()
        if not thumb_url and isinstance(_info.get("thumbnails"), list):
            for _t in reversed(_info["thumbnails"]):
                if isinstance(_t, dict) and (_t.get("url") or "").strip():
                    thumb_url = _t["url"].strip()
                    break
        title = safe_slug(_info.get("title") or "", "bpss_tiktok_" + ("audio" if fmt == "audio" else "video"))

        files_created = [
            os.path.join(job_dir, fn)
            for fn in os.listdir(job_dir)
            if os.path.isfile(os.path.join(job_dir, fn))
        ]
        if not files_created:
            shutil.rmtree(job_dir, ignore_errors=True)
            return jsonify({"ok": False, "error": "No se genero el archivo descargado."}), 404

        chosen_file = max(files_created, key=lambda p: os.path.getsize(p))
        ext = os.path.splitext(chosen_file)[1].lstrip(".").lower() or ("mp3" if fmt == "audio" else "mp4")
        download_name = f"{title}.{ext}"

        return jsonify({
            "ok": True,
            "kind": "audio" if fmt == "audio" else "video",
            "title": title,
            "ext": ext,
            "filename": download_name,
            "file_url": f"/api/file/{job_id}/{download_name}",
            "thumbnail": thumb_url,
        })
    except ModuleNotFoundError:
        shutil.rmtree(job_dir, ignore_errors=True)
        log.exception("Falta una dependencia en el servidor (ModuleNotFoundError)")
        return jsonify({"ok": False, "error": "Error de configuracion del servidor."}), 500
    except Exception:
        shutil.rmtree(job_dir, ignore_errors=True)
        log.exception("Error al descargar %s (formato=%s)", url, fmt)
        return jsonify({"ok": False, "error": "No se pudo descargar este contenido. Verifica el enlace e intenta de nuevo."}), 400


@app.route("/api/motion", methods=["POST"])
def api_motion():
    """Link de TikTok -> Motion Photo (JPG con video dentro) + MP4 corto de respaldo."""
    import tempfile
    from motion_photo import build_motion_photo, make_short_mp4, extract_cover_jpg

    _bpss_cleanup_tmp()
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not is_valid_tiktok_url(url):
        return jsonify({"ok": False, "error": "Pega un enlace valido de TikTok."}), 400

    ffmpeg_bin = _bpss_get_ffmpeg_path()
    if not ffmpeg_bin:
        return jsonify({"ok": False, "error": "ffmpeg no disponible en el servidor."}), 500

    work_dir = tempfile.mkdtemp(prefix="bpss_motion_")
    try:
        import yt_dlp
        out_tmpl = os.path.join(work_dir, "src.%(ext)s")
        # Intento 1: opciones simples de yt-dlp (las mismas del respaldo de /api/download).
        # Intento 2: opciones de la app (con sus cabeceras propias).
        intentos = [
            {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "format": "best[ext=mp4]/best",
                "outtmpl": out_tmpl,
            },
            _bpss_build_ydl_opts({
                "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                "merge_output_format": "mp4",
                "outtmpl": out_tmpl,
            }),
        ]
        info = None
        ultimo_error = None
        for opts in intentos:
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                ultimo_error = None
                break
            except Exception as exc_dl:
                ultimo_error = exc_dl
                for fn in os.listdir(work_dir):
                    if fn.startswith("src."):
                        try:
                            os.remove(os.path.join(work_dir, fn))
                        except OSError:
                            pass
        if ultimo_error is not None:
            raise ultimo_error
        info = info if isinstance(info, dict) else {}
        title = safe_slug(info.get("title") or "", "bpss_tiktok_motion")

        sources = [
            os.path.join(work_dir, fn)
            for fn in os.listdir(work_dir)
            if fn.startswith("src.") and os.path.isfile(os.path.join(work_dir, fn))
        ]
        if not sources:
            return jsonify({"ok": False, "error": "No se pudo descargar el video de este enlace."}), 404
        src = max(sources, key=os.path.getsize)

        short_mp4 = os.path.join(work_dir, "short.mp4")
        cover_jpg = os.path.join(work_dir, "cover.jpg")
        make_short_mp4(ffmpeg_bin, src, short_mp4, seconds=3)
        extract_cover_jpg(ffmpeg_bin, short_mp4, cover_jpg)

        with open(cover_jpg, "rb") as f_jpg:
            jpg_bytes = f_jpg.read()
        with open(short_mp4, "rb") as f_mp4:
            mp4_bytes = f_mp4.read()
        motion_bytes = build_motion_photo(jpg_bytes, mp4_bytes)

        motion_job = uuid.uuid4().hex[:10]
        mp4_job = uuid.uuid4().hex[:10]
        motion_name = title + "_motion.jpg"
        mp4_name = title + "_tiktok.mp4"
        for job, fname, payload in ((motion_job, motion_name, motion_bytes), (mp4_job, mp4_name, mp4_bytes)):
            job_dir = os.path.join(TMP_WORK_DIR, job)
            os.makedirs(job_dir, exist_ok=True)
            with open(os.path.join(job_dir, fname), "wb") as f_out:
                f_out.write(payload)

        return jsonify({
            "ok": True,
            "kind": "motion",
            "title": title,
            "motion_name": motion_name,
            "motion_url": f"/api/file/{motion_job}/{motion_name}",
            "mp4_name": mp4_name,
            "mp4_url": f"/api/file/{mp4_job}/{mp4_name}",
        })
    except ModuleNotFoundError:
        log.exception("Falta una dependencia o motion_photo.py en el servidor")
        return jsonify({"ok": False, "error": "Error de configuracion del servidor."}), 500
    except (ValueError, RuntimeError):
        log.exception("No se pudo armar la foto animada de %s", url)
        return jsonify({"ok": False, "error": "No se pudo armar la foto animada con este video."}), 500
    except Exception as exc_motion:
        log.exception("Error en /api/motion (%s)", url)
        if "Video not available" in str(exc_motion):
            msg = "TikTok no dejo descargar este enlace desde el servidor (puede ser una publicacion de fotos o estar restringida)."
        else:
            msg = "No se pudo procesar este enlace. Verifica el enlace e intenta de nuevo."
        return jsonify({"ok": False, "error": msg}), 400
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _motion_file_core(raw_path, audio_path, filename, start, seconds, loop_mode, cover_raw, work_dir, progress=None):
    """Hace todo el trabajo de la foto animada desde un archivo. Devuelve (dict, codigo_http).
    'progress(pct, etapa)' es opcional: informa el avance real a la barra de la pagina."""
    from motion_photo import (
        make_short_mp4, extract_cover_jpg, extract_embedded_mp4,
        make_loop_mp4, media_duration, write_motion_photo,
        probe_video, exact_frame_pair, extract_cover_exact,
    )

    MAX_LOOP = 120.0  # segundos maximos del bucle

    def prog(p, stage=None):
        if progress:
            try:
                progress(p, stage)
            except Exception:
                pass

    ffmpeg_bin = _bpss_get_ffmpeg_path()
    if not ffmpeg_bin:
        return {"ok": False, "error": "ffmpeg no disponible en el servidor."}, 500
    try:
        start = min(86400.0, max(0.0, float(start)))
        seconds = min(3.0, max(1.0, float(seconds)))
        loop_mode = (loop_mode or "clip").strip().lower()
        total = None
        if loop_mode not in ("clip", "audio"):
            total = min(MAX_LOOP, max(seconds, float(loop_mode)))
    except ValueError:
        return {"ok": False, "error": "Valores de inicio, duracion o bucle no validos."}, 400

    try:
        if os.path.getsize(raw_path) > 200 * 1024 * 1024:
            return {"ok": False, "error": "El archivo pesa mas de 200 MB."}, 413
        if audio_path and os.path.getsize(audio_path) > 50 * 1024 * 1024:
            return {"ok": False, "error": "El audio pesa mas de 50 MB."}, 413

        prog(2, "Revisando el archivo")
        if loop_mode == "audio":
            if not audio_path:
                return {"ok": False, "error": "Elige el archivo de audio para usar 'hasta que termine el audio'."}, 400
            audio_len = media_duration(ffmpeg_bin, audio_path)
            if not audio_len:
                return {"ok": False, "error": "No pude leer la duracion de ese audio. Prueba con otro archivo."}, 400
            total = min(MAX_LOOP, max(seconds, audio_len))
        elif loop_mode == "clip":
            total = seconds

        with open(raw_path, "rb") as f_raw:
            head = f_raw.read(2)
        src = raw_path
        if head == b"\xff\xd8":
            prog(3, "Sacando el video de la foto en movimiento")
            with open(raw_path, "rb") as f_raw:
                embedded = extract_embedded_mp4(f_raw.read())
            if not embedded:
                return {"ok": False, "error": "Esta foto no trae video dentro. Elige un video o una foto en movimiento."}, 400
            src = os.path.join(work_dir, "embedded.mp4")
            with open(src, "wb") as f_emb:
                f_emb.write(embedded)
            start = 0.0

        title = safe_slug(os.path.splitext(filename or "")[0], "bpss_foto_animada")
        short_mp4 = os.path.join(work_dir, "short.mp4")
        cover_jpg = os.path.join(work_dir, "cover.jpg")
        # PORTADA_EXACTA_V1: fotogramas exactos (mismo criterio que la vista previa del navegador)
        _p0 = _pc = _vinfo = None
        try:
            _cov_req = max(0.0, min(float(seconds) - 0.1, float(cover_raw or 0)))
        except Exception:
            _cov_req = 0.0
        try:
            prog(4, "Buscando el fotograma exacto")
            _vinfo = probe_video(ffmpeg_bin, src)
            _p0, _pc = exact_frame_pair(ffmpeg_bin, src, start, start + _cov_req, _vinfo)
        except Exception:
            log.exception("No se pudo fijar el fotograma exacto; se usa el metodo normal")
            _p0 = _pc = None
        prog(5, "Recortando el tramo en alta calidad")
        make_short_mp4(ffmpeg_bin, src, short_mp4, seconds=seconds, start=start,
                       first_pts=_p0, media_start=float((_vinfo or {}).get("start") or 0.0), vinfo=_vinfo,
                       on_progress=lambda f: prog(5 + 62 * f, "Recortando el tramo en alta calidad"))
        if not os.path.isfile(short_mp4) or os.path.getsize(short_mp4) < 1024:
            return {"ok": False, "error": "El inicio elegido queda fuera del video. Mueve el control hacia la izquierda."}, 400
        _bpss_clip_real = media_duration(ffmpeg_bin, short_mp4)
        if _bpss_clip_real and 0.3 < _bpss_clip_real < seconds:
            seconds = round(_bpss_clip_real, 2)
            if loop_mode == "clip":
                total = seconds

        final_mp4 = short_mp4
        if total > seconds + 0.05 or audio_path:
            final_mp4 = os.path.join(work_dir, "final.mp4")
            prog(68, "Armando el audio y la repeticion")
            try:
                make_loop_mp4(ffmpeg_bin, short_mp4, final_mp4, total, audio_path=audio_path,
                              on_progress=lambda f: prog(68 + 22 * f, "Armando el audio y la repeticion"))
                if not os.path.isfile(final_mp4) or os.path.getsize(final_mp4) < 1024:
                    raise RuntimeError("bucle vacio")
            except Exception:
                log.exception("Fallo el bucle; se entrega el clip sin bucle")
                final_mp4 = short_mp4
                total = seconds

        try:
            _cover_at = max(0.0, min(float(seconds) - 0.1, float(cover_raw or 0)))
        except Exception:
            _cover_at = 0.0
        _cover_us = int(_cover_at * 1000000)
        _cover_exacta = False
        prog(92, "Sacando la portada exacta")
        if _pc is not None and _p0 is not None:
            try:
                extract_cover_exact(ffmpeg_bin, src, cover_jpg, _pc, _vinfo)
                if os.path.isfile(cover_jpg) and os.path.getsize(cover_jpg) >= 500:
                    _cover_exacta = True
                    _cover_us = max(0, int(round((_pc - _p0) * 1000000)))
            except Exception:
                log.exception("Fallo la portada exacta; se usa el metodo normal")
        if not _cover_exacta:
            try:
                extract_cover_jpg(ffmpeg_bin, src, cover_jpg, at=start + _cover_at)
                if not os.path.isfile(cover_jpg) or os.path.getsize(cover_jpg) < 500:
                    raise RuntimeError("portada vacia")
            except Exception:
                extract_cover_jpg(ffmpeg_bin, short_mp4, cover_jpg, at=_cover_at)
        with open(cover_jpg, "rb") as f_jpg:
            jpg_bytes = f_jpg.read()

        prog(96, "Armando la foto animada")
        motion_job = uuid.uuid4().hex[:10]
        mp4_job = uuid.uuid4().hex[:10]
        motion_name = title + "_motion.jpg"
        mp4_name = title + "_tiktok.mp4"
        motion_dir = os.path.join(TMP_WORK_DIR, motion_job)
        mp4_dir = os.path.join(TMP_WORK_DIR, mp4_job)
        os.makedirs(motion_dir, exist_ok=True)
        os.makedirs(mp4_dir, exist_ok=True)
        write_motion_photo(jpg_bytes, final_mp4, os.path.join(motion_dir, motion_name), cover_us=_cover_us)
        shutil.copy2(final_mp4, os.path.join(mp4_dir, mp4_name))

        return {
            "ok": True,
            "kind": "motion",
            "title": title,
            "seconds_total": round(total, 1),
            "cover_s": round(_cover_us / 1000000.0, 3),
            "cover_exact": bool(_cover_exacta),
            "motion_name": motion_name,
            "motion_url": f"/api/file/{motion_job}/{motion_name}",
            "mp4_name": mp4_name,
            "mp4_url": f"/api/file/{mp4_job}/{mp4_name}",
        }, 200
    except ModuleNotFoundError:
        log.exception("Falta una dependencia o motion_photo.py en el servidor")
        return {"ok": False, "error": "Error de configuracion del servidor."}, 500
    except (ValueError, RuntimeError):
        log.exception("No se pudo armar la foto animada desde el archivo subido")
        return {"ok": False, "error": "No se pudo armar la foto animada con este archivo."}, 500
    except Exception:
        log.exception("Error en la foto animada desde archivo")
        return {"ok": False, "error": "No se pudo procesar este archivo. Intenta con otro."}, 400


@app.route("/api/motion-file", methods=["POST"])
def api_motion_file():
    """Version de una sola peticion (la pagina nueva usa /api/job/motion-file con barra de progreso real)."""
    import tempfile

    _bpss_cleanup_tmp()
    up = request.files.get("file")
    if not up or not up.filename:
        return jsonify({"ok": False, "error": "Elige un video o una foto en movimiento."}), 400
    work_dir = tempfile.mkdtemp(prefix="bpss_motion_")
    try:
        raw_path = os.path.join(work_dir, "upload.bin")
        up.save(raw_path)
        audio_path = None
        audio_up = request.files.get("audio")
        if audio_up and audio_up.filename:
            audio_path = os.path.join(work_dir, "audio.bin")
            audio_up.save(audio_path)
        data, http = _motion_file_core(raw_path, audio_path, up.filename, request.form.get("start", "0"),
                                       request.form.get("seconds", "3"), request.form.get("loop") or "clip",
                                       request.form.get("cover", "0"), work_dir)
        return jsonify(data), http
    except Exception:
        log.exception("Error en /api/motion-file")
        return jsonify({"ok": False, "error": "No se pudo procesar este archivo. Intenta con otro."}), 400
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


@app.route("/api/motion-source", methods=["POST"])
def api_motion_source():
    """Link de TikTok -> video completo (maxima calidad) para elegir el tramo en pantalla."""
    import tempfile

    _bpss_cleanup_tmp()
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not is_valid_tiktok_url(url):
        return jsonify({"ok": False, "error": "Pega un enlace valido de TikTok."}), 400

    work_dir = tempfile.mkdtemp(prefix="bpss_msrc_")
    try:
        import yt_dlp
        out_tmpl = os.path.join(work_dir, "src.%(ext)s")
        intentos = [
            {"quiet": True, "no_warnings": True, "noplaylist": True,
             "format": "bestvideo+bestaudio/best",
             "format_sort": ["res", "fps", "br"],  # CALIDAD_FUENTE_V1: la mayor resolucion y bitrate
             "merge_output_format": "mp4", "outtmpl": out_tmpl},
            {"quiet": True, "no_warnings": True, "noplaylist": True,
             "format": "best", "format_sort": ["res", "fps", "br"], "outtmpl": out_tmpl},
            _bpss_build_ydl_opts({"format": "best[ext=mp4]/best", "outtmpl": out_tmpl}),
        ]
        info = None
        ultimo_error = None
        for opts in intentos:
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                ultimo_error = None
                break
            except Exception as exc_dl:
                ultimo_error = exc_dl
                for fn in os.listdir(work_dir):
                    if fn.startswith("src."):
                        try:
                            os.remove(os.path.join(work_dir, fn))
                        except OSError:
                            pass
        if ultimo_error is not None:
            raise ultimo_error
        info = info if isinstance(info, dict) else {}
        title = safe_slug(info.get("title") or "", "bpss_tiktok")

        sources = [
            os.path.join(work_dir, fn) for fn in os.listdir(work_dir)
            if fn.startswith("src.") and os.path.isfile(os.path.join(work_dir, fn))
        ]
        if not sources:
            return jsonify({"ok": False, "error": "No se pudo descargar el video de este enlace."}), 404
        src = max(sources, key=os.path.getsize)

        job = uuid.uuid4().hex[:10]
        fname = title + "_fuente.mp4"
        job_dir = os.path.join(TMP_WORK_DIR, job)
        os.makedirs(job_dir, exist_ok=True)
        shutil.copyfile(src, os.path.join(job_dir, fname))
        return jsonify({
            "ok": True, "title": title, "video_name": fname,
            "video_url": f"/api/file/{job}/{fname}",
            "mb": round(os.path.getsize(src) / (1024 * 1024), 1),
        })
    except Exception as exc_src:
        log.exception("Error en /api/motion-source (%s)", url)
        if "Video not available" in str(exc_src):
            msg = "TikTok no dejo descargar este enlace desde el servidor (puede ser una publicacion de fotos o estar restringida)."
        else:
            msg = "No se pudo procesar este enlace. Verifica el enlace e intenta de nuevo."
        return jsonify({"ok": False, "error": msg}), 400
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


@app.route("/api/file/<job_id>/<filename>", methods=["GET"])
def api_file(job_id, filename):
    if not re.fullmatch(r"[a-f0-9]{10}", job_id):
        return jsonify({"ok": False, "error": "ID invalido"}), 400
    job_dir = os.path.join(TMP_WORK_DIR, job_id)
    if not os.path.isdir(job_dir):
        return jsonify({"ok": False, "error": "Archivo no disponible o expirado"}), 404

    candidates = [
        os.path.join(job_dir, fn)
        for fn in os.listdir(job_dir)
        if os.path.isfile(os.path.join(job_dir, fn))
    ]
    if not candidates:
        return jsonify({"ok": False, "error": "Archivo vacio"}), 404

    target_path = max(candidates, key=lambda p: os.path.getsize(p))
    clean_name = safe_slug(os.path.splitext(filename)[0], "bpss_tiktok") + os.path.splitext(target_path)[1]
    return send_file(target_path, as_attachment=True, download_name=clean_name)


@app.route("/api/photo-proxy", methods=["GET"])
def api_photo_proxy():
    img_url = (request.args.get("url") or "").strip()
    idx = (request.args.get("n") or "1").strip()
    if not is_safe_media_url(img_url):
        return jsonify({"ok": False, "error": "URL de imagen no permitida"}), 400
    try:
        r = _bpss_safe_get(img_url, UA_HEADERS, 8, check=is_safe_media_url)
        r.raise_for_status()
        ctype = r.headers.get("Content-Type") or "image/jpeg"
        ext = ".png" if "png" in ctype.lower() else (".webp" if "webp" in ctype.lower() else ".jpg")
        num_clean = re.sub(r"[^0-9]+", "", idx) or "1"
        fname = f"bpss_tiktok_foto_{num_clean}{ext}"
        return Response(
            r.content,
            content_type=ctype,
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    except Exception:
        log.exception("Error al proxy-descargar foto: %s", img_url)
        return jsonify({"ok": False, "error": "No se pudo descargar la foto."}), 502


@app.errorhandler(404)
def not_found(_err):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Ruta no encontrada"}), 404
    try:
        return render_template("404.html"), 404
    except Exception:
        return Response("Pagina no encontrada", status=404, mimetype="text/plain; charset=utf-8")


@app.route("/logo.png")
def serve_root_logo():
    logo_file = os.path.join(BASE_DIR, "logo.png")
    if os.path.isfile(logo_file):
        return send_file(logo_file, mimetype="image/png")
    return jsonify({"ok": False, "error": "Logo no encontrado"}), 404


@app.route("/robots.txt", methods=["GET"])
def robots_txt():
    body = "User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: " + _BPSS_SITE + "/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


# Verificacion de Google Search Console (debe estar en la raiz del sitio)
@app.route("/google110a1e6092696f4d.html", methods=["GET"])
def bpss_google_verificacion():
    return app.send_static_file("google110a1e6092696f4d.html")


# Clave de IndexNow (avisa a Bing y otros buscadores de paginas nuevas; la clave es publica)
_BPSS_INDEXNOW_KEY = "927c59e6d5a39f321ef8a448de823c91"


@app.route("/" + _BPSS_INDEXNOW_KEY + ".txt", methods=["GET"])
def bpss_indexnow_key():
    return Response(_BPSS_INDEXNOW_KEY, mimetype="text/plain")


@app.route("/sitemap.xml", methods=["GET"])
def sitemap_xml():
    items = "".join(
        "  <url>\n    <loc>%s%s</loc>\n    <lastmod>%s</lastmod>\n    <priority>%s</priority>\n  </url>\n" % (_BPSS_SITE, r, _BPSS_FECHA_ISO, p)
        for r, p in _bpss_urls_sitemap()
    )
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + items + '</urlset>\n'
    return Response(xml, mimetype="application/xml; charset=utf-8")


@app.route("/descargar-apk")
def descargar_apk():
    from flask import send_from_directory
    apk_dir = os.path.join(app.root_path, "static", "apk")
    return send_from_directory(
        apk_dir,
        "app-debug.apk",
        as_attachment=True,
        download_name="Bpss-TikToks.apk",
        mimetype="application/vnd.android.package-archive",
    )

# --- progreso real (tareas en segundo plano) ---
try:
    from progress_jobs import register_jobs
    register_jobs(app, _motion_file_core)
except Exception:  # si falta progress_jobs.py la web sigue funcionando como antes
    log.exception("No se pudo activar el progreso real")

# === SEGURIDAD_V1 (inicio) ===
import secrets as _secrets
import threading as _threading
from urllib.parse import urljoin as _urljoin
from flask import g as _g
from werkzeug.middleware.proxy_fix import ProxyFix as _ProxyFix

# Render pone un proxy delante: tomar la IP real del visitante (1 salto de confianza)
app.wsgi_app = _ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config["MAX_CONTENT_LENGTH"] = 260 * 1024 * 1024  # video 200 MB + audio 50 MB

_BPSS_RL = {}
_BPSS_RL_LOCK = _threading.Lock()


def _bpss_rate_rule(path, method):
    """(nombre, maximo, ventana_seg) o None. Los limites son por visitante (IP)."""
    if method == "POST" and (path.startswith("/api/job/") or path in (
            "/api/download", "/api/inspect", "/api/motion", "/api/motion-file", "/api/motion-source")):
        return ("trabajos", 20, 60)
    if path.startswith("/api/job/"):
        return ("sondeo", 900, 60)
    if path == "/api/photo-proxy":
        return ("imagenes", 240, 60)
    if path.startswith("/api/file/") or path == "/descargar-apk":
        return ("archivos", 90, 60)
    return None


@app.before_request
def _bpss_before():
    _g.csp_nonce = None
    rule = _bpss_rate_rule(request.path, request.method)
    if not rule:
        return None
    name, limit, window = rule
    now = _time.time()
    key = (request.remote_addr or "?", name)
    with _BPSS_RL_LOCK:
        if len(_BPSS_RL) > 5000:
            for k in [k for k, dq in _BPSS_RL.items() if not dq or now - dq[-1] > 120]:
                _BPSS_RL.pop(k, None)
        dq = _BPSS_RL.setdefault(key, [])
        while dq and now - dq[0] > window:
            dq.pop(0)
        if len(dq) >= limit:
            retry = int(window - (now - dq[0])) + 1
            resp = jsonify({"ok": False, "error": "Demasiadas solicitudes seguidas. Espera %d s e intenta otra vez." % retry})
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry)
            return resp
        dq.append(now)
    return None


@app.after_request
def _bpss_headers(resp):
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    nonce = getattr(_g, "csp_nonce", None)
    if nonce:
        h["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'nonce-%s'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; font-src 'self' data:; "
            "worker-src 'self' blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'" % nonce
        )
    else:
        h.setdefault("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'self'; object-src 'none'")
    if request.path.startswith("/api/") and "Cache-Control" not in h:
        h["Cache-Control"] = "no-store"
    return resp


@app.errorhandler(413)
def _bpss_413(_e):
    return jsonify({"ok": False, "error": "El archivo es demasiado grande."}), 413


@app.errorhandler(405)
def _bpss_405(_e):
    return jsonify({"ok": False, "error": "Metodo no permitido."}), 405


@app.errorhandler(500)
def _bpss_500(_e):
    return jsonify({"ok": False, "error": "Error interno. Intenta de nuevo."}), 500


_BPSS_IMG_EXTRA = ("byteimg.com", "ibyteimg.com", "tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com",
                   "tiktokv.com", "muscdn.com")


def _bpss_img_host_ok(u):
    try:
        p = urlparse(u)
        host = (p.hostname or "").lower().rstrip(".")
        if p.scheme not in ("http", "https") or not host or "@" in p.netloc:
            return False
        if any(host == s or host.endswith("." + s) for s in _BPSS_IMG_EXTRA):
            return True
        return bool(is_safe_media_url(u))
    except Exception:
        return False


def _bpss_safe_get(url, headers, timeout, max_bytes=30 * 1024 * 1024, check=None):
    """GET que revisa CADA redireccion (evita que un enlace permitido te mande a otro sitio)
    y corta si la respuesta es demasiado grande."""
    check = check or _bpss_img_host_ok
    cur = url
    for _ in range(4):
        if not check(cur):
            raise ValueError("host no permitido")
        r = requests.get(cur, headers=headers, timeout=timeout, allow_redirects=False, stream=True)
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            cur = _urljoin(cur, r.headers["Location"])
            r.close()
            continue
        r.raise_for_status()
        try:
            if int(r.headers.get("Content-Length") or 0) > max_bytes:
                raise ValueError("respuesta demasiado grande")
        except ValueError as exc:
            if "grande" in str(exc):
                r.close()
                raise
        buf = bytearray()
        for chunk in r.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > max_bytes:
                r.close()
                raise ValueError("respuesta demasiado grande")
        r._content = bytes(buf)
        r._content_consumed = True
        return r
    raise ValueError("demasiadas redirecciones")
# === SEGURIDAD_V1 (fin) ===

# === SEO_V2 (inicio) ===
# Paginas informativas, guias, contacto, datos estructurados y sitemap.
# Variables de entorno opcionales en Render:
#   SITE_URL        dominio publico, por ejemplo https://midominio.com  (por defecto el de onrender)
#   CONTACT_EMAIL   correo publico de contacto (activa la pagina /contacto)
import hashlib as _hashlib
import json as _json
from flask import render_template_string as _rts

_BPSS_SITE = (os.environ.get("SITE_URL") or "https://bpss-tiktoks.onrender.com").strip().rstrip("/")
_BPSS_EMAIL = (os.environ.get("CONTACT_EMAIL") or "").strip()
_BPSS_FECHA_ISO = "2026-12-26"
_BPSS_FECHA_ES = "26 de diciembre de 2026"

_BPSS_PAGE = """<!DOCTYPE html>
<html lang="es"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ titulo }} | Bpss TikToks</title>
<meta name="description" content="{{ desc }}">
<meta name="robots" content="index, follow, max-image-preview:large">
<meta name="theme-color" content="#0b1020">
<link rel="canonical" href="{{ site }}{{ ruta }}">
<link rel="icon" type="image/png" href="/static/logo-bp.png?v=4">
<link rel="manifest" href="/manifest.webmanifest">
<meta property="og:type" content="{{ og_tipo }}"><meta property="og:site_name" content="Bpss TikToks">
<meta property="og:title" content="{{ titulo }}"><meta property="og:description" content="{{ desc }}">
<meta property="og:url" content="{{ site }}{{ ruta }}"><meta property="og:locale" content="es_ES">
<meta property="og:image" content="{{ site }}/static/og-bpss.png"><meta name="twitter:card" content="summary_large_image">
{% for j in jsonld %}<script type="application/ld+json">{{ j|safe }}</script>
{% endfor %}<style>
*{box-sizing:border-box}
body{margin:0;background:#0b1020;color:#e5e7eb;font:17px/1.7 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header.h{border-bottom:1px solid #1c2740;background:#0d1426}
.hw{max-width:820px;margin:0 auto;padding:12px 18px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.brand{font-weight:800;color:#fff;text-decoration:none;font-size:18px}
.hw nav{display:flex;gap:14px;flex-wrap:wrap;margin-left:auto;font-size:15px}
main{max-width:820px;margin:0 auto;padding:26px 18px 56px}
h1{font-size:30px;line-height:1.2;margin:.3em 0 .5em;color:#fff}
h2{font-size:21px;margin:1.7em 0 .4em;color:#8db8ff;line-height:1.3}
h3{font-size:17px;margin:1.2em 0 .3em;color:#cbd5e1}
a{color:#8db8ff} p,li{color:#d5dbe6} ul,ol{padding-left:22px}
.crumbs{font-size:14px;color:#8a96ad;margin-bottom:4px}.crumbs a{text-decoration:none}
.meta{font-size:14px;color:#8a96ad;margin:-4px 0 18px}
.cta{margin:26px 0;padding:18px;border-radius:14px;background:#12203a;border:1px solid #223559;text-align:center}
.cta a.b{display:inline-block;margin-top:8px;padding:11px 22px;border-radius:999px;background:#1ed760;color:#06210f;font-weight:800;text-decoration:none}
.rel{margin-top:34px;padding-top:14px;border-top:1px solid #1c2740}
.rel ul{list-style:none;padding:0;margin:8px 0}.rel li{margin:6px 0}
.cards{display:grid;gap:12px;margin-top:14px}
.card{display:block;padding:14px 16px;border-radius:12px;background:#111a30;border:1px solid #1f2c4a;text-decoration:none}
.card b{display:block;color:#fff;font-size:17px;margin-bottom:2px}.card span{color:#9aa7c0;font-size:15px}
footer.f{border-top:1px solid #1c2740;background:#0d1426;font-size:14px;color:#8a96ad}
.fw{max-width:820px;margin:0 auto;padding:18px;display:flex;flex-direction:column;gap:10px}
.fl{display:flex;gap:14px;flex-wrap:wrap}
code{background:#16213a;padding:1px 6px;border-radius:6px;font-size:.92em;word-break:break-all}
@media (min-width:700px){h1{font-size:36px}}
</style></head><body>
<header class="h"><div class="hw"><a class="brand" href="/">Bpss TikToks</a>
<nav aria-label="Principal"><a href="/">Inicio</a><a href="/guias">Guías</a><a href="/ayuda">Ayuda</a>{% if email %}<a href="/contacto">Contacto</a>{% endif %}</nav></div></header>
<main>
<div class="crumbs"><a href="/">Inicio</a>{% for n,u in migas %} &rsaquo; <a href="{{ u }}">{{ n }}</a>{% endfor %}</div>
<h1>{{ titulo }}</h1>
{% if actualizado %}<p class="meta">Última actualización: {{ fecha_es }}</p>{% endif %}
{{ cuerpo|safe }}
{% if cta %}<div class="cta"><p><b>¿Listo para probarlo?</b><br>Es gratis y no necesitas cuenta.</p><a class="b" href="/">Abrir Bpss TikToks</a></div>{% endif %}
{% if relacionadas %}<div class="rel"><h2>Te puede interesar</h2><ul>{% for n,u in relacionadas %}<li><a href="{{ u }}">{{ n }}</a></li>{% endfor %}</ul></div>{% endif %}
</main>
<footer class="f"><div class="fw"><div class="fl"><a href="/">Inicio</a><a href="/guias">Guías</a><a href="/ayuda">Ayuda</a><a href="/acerca">Acerca de</a><a href="/apk">Aplicación Android</a>{% if email %}<a href="/contacto">Contacto</a>{% endif %}<a href="/privacidad">Privacidad</a><a href="/terminos">Términos</a></div>
<div>Bpss TikToks es independiente y no está afiliado a TikTok ni a ByteDance. Descarga solo contenido tuyo o con permiso.</div></div></footer>
</body></html>"""

_G = []   # guias: (slug, titulo, descripcion, cuerpo)

_G.append(("foto-animada-tiktok", "Cómo hacer una foto animada con un video de TikTok",
 "Aprende a convertir un tramo de 2 a 3 segundos de un video de TikTok en una foto animada (Motion Photo) y en un MP4 listo para publicar.",
 """<p>Una <b>foto animada</b> es una imagen que se mueve unos segundos. En Android se llama <i>Motion Photo</i>: es un archivo JPG que lleva dentro un pequeño video. En la galería parece una foto normal, pero al mantenerla pulsada o al abrirla se reproduce.</p>
<p>Con Bpss TikToks puedes crear una a partir de un enlace de TikTok o de un video que ya tengas en tu teléfono.</p>
<h2>Paso a paso</h2>
<ol>
<li>Abre <a href="/">Bpss TikToks</a> y entra en la sección <b>Animada</b>.</li>
<li>Pega el enlace del video de TikTok (en TikTok: <i>Compartir</i> → <i>Copiar enlace</i>) o pulsa <b>Desde mi galería</b> para elegir un video de tu teléfono.</li>
<li>Mueve el recuadro de la línea de tiempo para escoger el tramo. La animación dura entre 2 y 3 segundos.</li>
<li>Elige la <b>portada</b>: es el fotograma que se verá como imagen fija. Se guarda exactamente ese fotograma.</li>
<li>Pulsa crear y espera a que termine la barra de progreso.</li>
<li>Guarda la foto animada (JPG) y, si lo necesitas, el MP4.</li>
</ol>
<h2>Consejos para que quede bien</h2>
<ul>
<li><b>Elige un tramo con movimiento claro</b>: una sonrisa, el pelo con el viento, una cámara que gira despacio. Los tramos casi quietos se ven como una foto sin gracia.</li>
<li><b>Empieza el tramo un instante antes del momento importante</b>, para que la animación llegue a él y no empiece justo encima.</li>
<li><b>Usa el video original en la mejor calidad posible.</b> Un video de baja resolución dará una foto borrosa; la herramienta te avisa cuando el origen es pequeño.</li>
<li><b>Prefiere cortes sin cambios de plano</b>: un salto brusco dentro de 3 segundos se nota mucho.</li>
</ul>
<h2>¿Dónde se verá animada?</h2>
<p>El formato Motion Photo lo entienden la galería de Google Fotos en Android y la de varios fabricantes. En iPhone no es el mismo formato que las Live Photos de Apple, así que ahí conviene usar el MP4 que también se genera. Para más detalles lee <a href="/guias/motion-photo-que-es">qué es una Motion Photo</a>.</p>
<h2>Respeta el contenido de otras personas</h2>
<p>Crea fotos animadas solo con videos tuyos o con permiso de su autor. Si el video no es tuyo, pide permiso antes de publicarlo.</p>"""))

_G.append(("descargar-tiktok-sin-marca-de-agua", "Cómo guardar un video de TikTok sin marca de agua",
 "Guía para copiar el enlace de un video de TikTok y guardarlo en tu teléfono o computadora sin marca de agua, gratis y sin crear cuenta.",
 """<p>Muchos creadores quieren conservar una copia limpia de sus propios videos para editarlos o publicarlos en otras redes. Esta guía explica cómo hacerlo con Bpss TikToks, sin instalar nada y sin registrarte.</p>
<h2>Antes de empezar</h2>
<p>Usa esta herramienta solo con <b>videos tuyos o con permiso de su autor</b>. Si el video es de otra persona, la marca de agua tiene una razón: identifica su autoría. Quitarla para presentar el video como propio puede vulnerar sus derechos.</p>
<h2>Paso a paso</h2>
<ol>
<li>En TikTok abre el video y toca <b>Compartir</b>.</li>
<li>Elige <b>Copiar enlace</b>.</li>
<li>Abre <a href="/">Bpss TikToks</a> y pulsa <b>Pegar</b> (o pega el enlace en el campo).</li>
<li>Pulsa <b>Descargar</b>. Verás una barra de progreso real.</li>
<li>Cuando termine, guarda el video en tu dispositivo.</li>
</ol>
<h2>Qué calidad obtienes</h2>
<p>La herramienta intenta obtener la mejor calidad que TikTok ofrece públicamente para esa publicación. Si el creador subió el video en baja resolución, no se puede mejorar después: lo que se descarga nunca será mejor que el original publicado.</p>
<h2>Dónde queda guardado</h2>
<p>En Android el archivo suele aparecer en la carpeta <i>Descargas</i> del teléfono. En computadora, en la carpeta de descargas de tu navegador. Además, la pestaña <b>Descargas</b> de la aplicación recuerda lo último que bajaste en ese dispositivo.</p>
<h2>Si no funciona</h2>
<ul>
<li>Comprueba que el video sea <b>público</b>. Los videos privados o con restricciones no se pueden descargar.</li>
<li>Vuelve a copiar el enlace completo, sin recortarlo.</li>
<li>Si el servidor estaba inactivo, espera unos segundos y vuelve a intentarlo.</li>
</ul>
<p>Más soluciones en <a href="/guias/por-que-falla-una-descarga">por qué falla una descarga</a>.</p>"""))

_G.append(("descargar-mp3-de-tiktok", "Cómo sacar el audio MP3 de un video de TikTok",
 "Extrae el audio en MP3 de un video de TikTok propio o con permiso. Pasos, calidad del audio y consejos de uso responsable.",
 """<p>A veces solo necesitas el sonido: tu propia voz, una música que compusiste o un audio que grabaste. Bpss TikToks puede guardar el audio de una publicación como archivo <b>MP3</b>.</p>
<h2>Cómo hacerlo</h2>
<ol>
<li>Copia el enlace del video en TikTok (<i>Compartir</i> → <i>Copiar enlace</i>).</li>
<li>Pégalo en <a href="/">Bpss TikToks</a>.</li>
<li>Elige la opción de audio (MP3) y pulsa <b>Descargar</b>.</li>
<li>Guarda el archivo cuando termine el progreso.</li>
</ol>
<h2>Sobre la calidad</h2>
<p>El audio se toma de la propia publicación. TikTok ya comprime el sonido al subirlo, así que el MP3 nunca superará la calidad de lo que se publicó. Para voz y música de uso cotidiano es suficiente; si necesitas calidad de estudio, usa tu grabación original.</p>
<h2>Para qué sirve</h2>
<ul>
<li>Guardar una grabación tuya para usarla en un editor de video.</li>
<li>Reutilizar tu propio sonido o música en otro proyecto.</li>
<li>Tener una copia de seguridad de lo que publicaste.</li>
</ul>
<h2>Música y derechos de autor</h2>
<p>La música de otras personas está protegida. Que un audio se pueda descargar no significa que puedas publicarlo en otro sitio o usarlo en un video comercial. Para eso necesitas licencia o permiso del titular. Usa esta función con contenido propio o con autorización.</p>
<h2>Problemas habituales</h2>
<p>Si el enlace no funciona, comprueba que el video sea público y que hayas copiado el enlace completo. Consulta <a href="/guias/por-que-falla-una-descarga">por qué falla una descarga</a>.</p>"""))

_G.append(("motion-photo-que-es", "Qué es una Motion Photo y cómo se ve en tu teléfono",
 "Explicación sencilla de las Motion Photo (fotos en movimiento) de Android, cómo se diferencian de las Live Photos y de un GIF.",
 """<p>Una <b>Motion Photo</b> es una foto en movimiento. Técnicamente es un archivo JPG normal al que se le añade al final un video corto, junto con una etiqueta que indica dónde empieza ese video.</p>
<h2>Cómo funciona por dentro</h2>
<p>Los programas que no conocen el formato muestran solo la imagen fija. Los que sí lo conocen, como Google Fotos en Android y varias galerías de fabricantes, reproducen el video cuando abres la foto o la mantienes pulsada. Por eso la misma imagen se puede compartir con cualquiera: en el peor caso se ve como una foto común.</p>
<h2>Motion Photo, Live Photo y GIF</h2>
<ul>
<li><b>Motion Photo (Android):</b> un JPG con el video incluido dentro del mismo archivo.</li>
<li><b>Live Photo (iPhone):</b> son dos archivos relacionados, una imagen y un video MOV. Es un formato distinto.</li>
<li><b>GIF:</b> una animación en bucle sin sonido y con colores limitados. Pesa más y se ve peor.</li>
</ul>
<h2>La portada</h2>
<p>La portada es el fotograma que se muestra como imagen fija. En Bpss TikToks la eliges tú y se guarda exactamente ese fotograma, para que la imagen quieta sea la que querías.</p>
<h2>Por qué también se genera un MP4</h2>
<p>No todas las aplicaciones saben leer una Motion Photo. Redes sociales y mensajeros suelen aceptar un video normal pero no el video escondido dentro de un JPG. Por eso, junto a la foto animada se crea un MP4 con el mismo tramo, listo para subir.</p>
<h2>Cómo comprobar que funciona</h2>
<ol>
<li>Guarda la foto animada en tu teléfono Android.</li>
<li>Ábrela en Google Fotos o en la galería del fabricante.</li>
<li>Busca el indicador de movimiento o mantén pulsada la imagen.</li>
</ol>
<p>Si quieres crear una, sigue la guía de <a href="/guias/foto-animada-tiktok">cómo hacer una foto animada</a>.</p>"""))

_G.append(("tiktok-android-iphone-computadora", "Cómo descargar videos de TikTok en Android, iPhone y computadora",
 "Pasos para guardar videos de TikTok propios en Android, iPhone y computadora usando solo el navegador, sin instalar aplicaciones.",
 """<p>Bpss TikToks funciona desde el navegador, así que sirve igual en teléfono y en computadora. Solo cambia dónde queda guardado el archivo.</p>
<h2>En Android</h2>
<ol>
<li>En TikTok copia el enlace del video.</li>
<li>Abre <a href="/">Bpss TikToks</a> en Chrome, o instala la <a href="/apk">aplicación para Android</a>.</li>
<li>Pega el enlace y pulsa <b>Descargar</b>.</li>
<li>Guarda el archivo. Suele ir a la carpeta <i>Descargas</i> y aparece en la galería.</li>
</ol>
<h2>En iPhone</h2>
<ol>
<li>Copia el enlace en TikTok.</li>
<li>Abre Bpss TikToks en Safari.</li>
<li>Pega el enlace y descarga.</li>
<li>Safari mostrará el archivo en el gestor de descargas; desde ahí puedes guardarlo en <i>Archivos</i> o en <i>Fotos</i> con el botón de compartir.</li>
</ol>
<h2>En computadora</h2>
<ol>
<li>Copia el enlace desde la versión web de TikTok (botón <i>Compartir</i> o la barra de direcciones).</li>
<li>Pégalo en Bpss TikToks.</li>
<li>Descarga el video. Quedará en la carpeta de descargas de tu navegador.</li>
</ol>
<h2>Consejos</h2>
<ul>
<li>Si la descarga tarda al abrir la web, es porque el servidor estaba inactivo: espera unos segundos.</li>
<li>Para guardar solo el sonido, mira la guía del <a href="/guias/descargar-mp3-de-tiktok">audio MP3</a>.</li>
<li>Para crear una imagen en movimiento, mira la guía de <a href="/guias/foto-animada-tiktok">foto animada</a>.</li>
</ul>
<p>Recuerda: descarga solo contenido tuyo o con permiso de su autor.</p>"""))

_G.append(("por-que-falla-una-descarga", "Por qué falla una descarga de TikTok y cómo solucionarlo",
 "Causas habituales cuando un enlace de TikTok no se descarga: videos privados, enlaces incompletos, servidor inactivo y cambios de TikTok.",
 """<p>Si pegas un enlace y aparece un error, casi siempre se debe a una de estas causas. Revísalas en orden.</p>
<h2>1. El video es privado o tiene restricciones</h2>
<p>Solo se pueden obtener publicaciones <b>públicas</b>. Los videos privados, los que solo ven los amigos o los que el autor restringió por país o edad no se pueden descargar.</p>
<h2>2. El enlace está incompleto o es de otra página</h2>
<p>Copia el enlace con <i>Compartir → Copiar enlace</i>. Debe empezar por <code>https://</code> y ser de TikTok (por ejemplo <code>tiktok.com</code> o <code>vm.tiktok.com</code>). Si lo recortaste o pegaste dos veces, vuelve a copiarlo.</p>
<h2>3. El servidor estaba inactivo</h2>
<p>El servicio es gratuito y se duerme cuando nadie lo usa. La primera petición puede tardar unos segundos en despertarlo. Espera medio minuto y vuelve a intentarlo.</p>
<h2>4. Mucho uso en poco tiempo</h2>
<p>Para evitar abusos hay un límite de peticiones por minuto. Si lo superas verás un aviso: espera un poco y continúa.</p>
<h2>5. TikTok cambió algo</h2>
<p>De vez en cuando TikTok modifica sus sistemas y las herramientas de descarga tardan en adaptarse. Si ningún video funciona, probablemente sea esto; vuelve a intentarlo más tarde.</p>
<h2>6. El archivo es muy grande</h2>
<p>Los videos muy largos o pesados pueden superar el límite del servicio. Prueba con una publicación más corta.</p>
<h2>Si nada funciona</h2>
<p>Revisa la página de <a href="/ayuda">ayuda</a>{% if email %} o escríbenos desde <a href="/contacto">contacto</a>, indicando el enlace que falla (si es público) y el mensaje de error{% endif %}.</p>"""))

def _g_ruta(s):
    return "/guias/" + s

_BPSS_PAGINAS = {}   # ruta -> dict

def _reg(ruta, titulo, desc, cuerpo, tipo="WebPage", migas=None, cta=False, actualizado=False, faq=None, prio="0.5"):
    _BPSS_PAGINAS[ruta] = dict(titulo=titulo, desc=desc, cuerpo=cuerpo, tipo=tipo, migas=migas or [], cta=cta,
                              actualizado=actualizado, faq=faq or [], prio=prio)

_AYUDA_FAQ = [
 ("¿Cómo descargo un video, un MP3 o fotos de TikTok?", "Abre TikTok, toca Compartir y copia el enlace. En Bpss TikToks pégalo en la pantalla Descargar y pulsa el botón. Al terminar la barra de progreso podrás guardar el video, el audio MP3 o las fotos de la publicación."),
 ("¿Cómo creo una foto animada?", "En la pantalla Animada pega un enlace de TikTok o elige un video de tu galería. Mueve el recuadro para escoger un tramo de 2 a 3 segundos, elige la portada y pulsa crear. Obtienes una foto en movimiento (Motion Photo) y un MP4 listo para subir."),
 ("¿Es gratis?", "Sí. No necesitas cuenta ni registro."),
 ("¿Mis archivos se guardan en el servidor?", "Solo de forma temporal mientras se procesan; se borran solos a los pocos minutos. El historial de Mis descargas se guarda únicamente en tu dispositivo."),
 ("¿Por qué falla un enlace?", "Comprueba que el enlace sea público, completo y de TikTok. Las publicaciones privadas o restringidas no se pueden descargar. Si el servidor estaba inactivo, espera unos segundos y vuelve a intentarlo."),
 ("¿Puedo descargar el video de cualquier persona?", "Descarga solo contenido tuyo o que tengas permiso de usar. Respeta los derechos de autor y las normas de TikTok."),
]

def _faq_html():
    out = []
    for q, a in _AYUDA_FAQ:
        out.append("<h2>%s</h2><p>%s</p>" % (q, a))
    return "".join(out)

_reg("/ayuda", "Ayuda y preguntas frecuentes",
     "Respuestas rápidas: cómo descargar videos, MP3 y fotos de TikTok, cómo crear fotos animadas y qué hacer si un enlace falla.",
     _faq_html() + """<h2>Guías paso a paso</h2><p>Si prefieres una explicación más detallada, mira las <a href="/guias">guías</a>.</p>
<h2>Más información</h2><p>Lee la <a href="/privacidad">política de privacidad</a> y los <a href="/terminos">términos de uso</a>.{% if email %} Si necesitas algo más, escríbenos desde <a href="/contacto">contacto</a>.{% endif %}</p>""",
     tipo="FAQPage", migas=[("Ayuda", "/ayuda")], actualizado=True, faq=_AYUDA_FAQ, prio="0.7")

_reg("/privacidad", "Política de privacidad",
     "Qué datos trata Bpss TikToks: no pide cuenta, los archivos son temporales, no hay publicidad ni rastreadores y el historial queda en tu dispositivo.",
     """<p>Bpss TikToks es una herramienta gratuita. Esta página explica, en palabras simples, qué ocurre con tus datos.</p>
<h2>Lo que no hacemos</h2><p>No pedimos cuenta, correo ni contraseña. No vendemos datos. No mostramos publicidad de terceros ni usamos rastreadores de seguimiento.</p>
<h2>Lo que se procesa</h2><p>El enlace que pegas, o el archivo que eliges desde tu galería, se envía al servidor solo para generar tu descarga o tu foto animada. Los archivos temporales se eliminan automáticamente a los pocos minutos de crearse.</p>
<h2>Lo que queda en tu dispositivo</h2><p>El historial de Mis descargas y tus preferencias de la aplicación (por ejemplo tema, color o idioma) se guardan en el almacenamiento de tu navegador o de la aplicación, no en nuestro servidor. Puedes borrarlos con el botón de limpiar historial o borrando los datos del sitio en tu navegador. No usamos cookies de seguimiento ni de publicidad.</p>
<h2>Registros técnicos</h2><p>El proveedor de alojamiento (Render) puede guardar registros técnicos estándar, como la dirección IP y la hora de cada visita, por motivos de seguridad. El tiempo que los conserva lo define ese proveedor. Nosotros usamos la dirección IP solo en memoria, de forma temporal, para limitar abusos, y no la almacenamos.</p>
<h2>Servicios externos</h2><p>Los videos y fotos se obtienen desde los servidores públicos de TikTok. El uso de TikTok se rige por sus propias políticas.</p>
<h2>Tus derechos</h2><p>Como no pedimos cuenta ni datos personales, no hay una cuenta que exportar o eliminar.{% if email %} Si tienes dudas sobre privacidad, escríbenos desde <a href="/contacto">contacto</a>.{% endif %}</p>
<h2>Cambios</h2><p>Si esta política cambia, se actualizará en esta misma página y se modificará la fecha de arriba.</p>""",
     migas=[("Privacidad", "/privacidad")], actualizado=True, prio="0.3")

_reg("/terminos", "Términos de uso",
     "Condiciones de uso de Bpss TikToks: uso personal, respeto a los derechos de autor, sin garantías y cómo solicitar la retirada de contenido.",
     """<h2>Uso permitido</h2><p>Puedes usar Bpss TikToks para guardar contenido propio o contenido que tengas permiso de usar, por ejemplo con autorización escrita de su autor o con una licencia que lo permita. Eres responsable de respetar los derechos de autor, la privacidad de otras personas y las normas de TikTok.</p>
<h2>Uso no permitido</h2><p>No uses el servicio para vulnerar derechos de terceros, para hacerte pasar por el autor de un contenido ajeno, para automatizar descargas masivas ni para sobrecargar el servidor.</p>
<h2>Sin garantías</h2><p>El servicio se ofrece tal cual, sin garantías de disponibilidad ni de resultado. Puede dejar de funcionar si TikTok cambia sus sistemas. No nos hacemos responsables del uso que se haga del contenido descargado.</p>
<h2>Sin afiliación</h2><p>Bpss TikToks es independiente y no está afiliado, patrocinado ni respaldado por TikTok ni por ByteDance. TikTok es una marca de sus propietarios.</p>
<h2>Retirada de contenido</h2><p>Los videos no se alojan en este sitio: se procesan de forma temporal y se eliminan a los pocos minutos. Si crees que se usa contenido tuyo sin permiso, o que algo vulnera tus derechos, puedes pedir su retirada.</p>
{% if email %}<p>Escribe a <a href="mailto:{{ email }}">{{ email }}</a> (o desde <a href="/contacto">contacto</a>) e incluye: el enlace o la descripción del contenido, quién eres y por qué tienes derechos sobre él, y cómo podemos responderte. Revisaremos la solicitud lo antes posible y, si procede, bloquearemos ese contenido.</p>{% else %}<p>Escribe al propietario del sitio por los medios de contacto publicados en esta web, indicando el enlace o la descripción del contenido, quién eres y por qué tienes derechos sobre él.</p>{% endif %}
<h2>Cambios</h2><p>Podemos actualizar estos términos. La versión vigente es la publicada en esta página, con la fecha de arriba.</p>""",
     migas=[("Términos", "/terminos")], actualizado=True, prio="0.3")

_reg("/acerca", "Acerca de Bpss TikToks",
     "Qué es Bpss TikToks, qué hace, cómo funciona y por qué es gratis: una herramienta independiente para guardar contenido propio y crear fotos animadas.",
     """<p>Bpss TikToks es una herramienta web gratuita para guardar videos, audio MP3 y fotos de TikTok y para crear <b>fotos animadas</b> (Motion Photo) con el tramo y la portada que elijas.</p>
<h2>Qué la hace distinta</h2>
<ul>
<li><b>Foto animada con portada exacta:</b> el fotograma que eliges como portada es el que se guarda.</li>
<li><b>Sin cuenta y sin publicidad:</b> pegas el enlace y descargas.</li>
<li><b>Barra de progreso real</b> en las descargas y en la creación de fotos animadas.</li>
<li><b>También desde tu galería:</b> puedes elegir un video de tu teléfono y convertirlo en foto animada.</li>
<li><b>Aplicación para Android</b> opcional, además del uso desde el navegador.</li>
</ul>
<h2>Cómo cuidamos tus datos</h2><p>Los archivos son temporales y se borran solos. El historial queda en tu dispositivo. Más detalles en la <a href="/privacidad">política de privacidad</a>.</p>
<h2>Uso responsable</h2><p>La herramienta está pensada para contenido propio o con permiso. Lee los <a href="/terminos">términos de uso</a>.</p>
<h2>Independencia</h2><p>No estamos afiliados a TikTok ni a ByteDance.</p>
{% if email %}<h2>Contacto</h2><p>Puedes escribirnos desde la página de <a href="/contacto">contacto</a>.</p>{% endif %}""",
     migas=[("Acerca de", "/acerca")], cta=True, prio="0.5")

_reg("/guias", "Guías para descargar y crear fotos animadas de TikTok",
     "Guías paso a paso: guardar videos de TikTok, sacar el audio MP3, crear fotos animadas y solucionar errores de descarga.",
     "<p>Explicaciones sencillas, paso a paso, para sacar el máximo partido a Bpss TikToks.</p><div class=\"cards\">" +
     "".join('<a class="card" href="/guias/%s"><b>%s</b><span>%s</span></a>' % (s, t, d) for s, t, d, _ in _G) + "</div>",
     tipo="CollectionPage", migas=[("Guías", "/guias")], prio="0.8")

for _s, _t, _d, _c in _G:
    _reg(_g_ruta(_s), _t, _d, _c, tipo="Article", migas=[("Guías", "/guias"), (_t, _g_ruta(_s))], cta=True, actualizado=True, prio="0.7")

if _BPSS_EMAIL:
    _reg("/contacto", "Contacto",
         "Cómo contactar con Bpss TikToks: dudas, errores, privacidad y solicitudes de retirada de contenido.",
         """<p>Escríbenos a <a href="mailto:{{ email }}">{{ email }}</a>.</p>
<h2>Para ayudarte antes</h2><ul>
<li><b>Un error al descargar:</b> indica el enlace (si es público), qué pasó y el mensaje que viste.</li>
<li><b>Una solicitud de retirada de contenido:</b> incluye el enlace o la descripción, quién eres y por qué tienes derechos sobre él.</li>
<li><b>Una duda de privacidad:</b> consulta primero la <a href="/privacidad">política de privacidad</a>.</li></ul>
<p>Antes de escribir, quizá encuentres la respuesta en la <a href="/ayuda">ayuda</a>.</p>""",
         migas=[("Contacto", "/contacto")], prio="0.4")


def _bpss_apk_info():
    ruta = os.path.join(app.root_path, "static", "apk", "app-debug.apk")
    if not os.path.isfile(ruta):
        return None
    st = os.stat(ruta)
    cache = getattr(_bpss_apk_info, "_c", None)
    if cache and cache[0] == (st.st_size, int(st.st_mtime)):
        return cache[1]
    h = _hashlib.sha256()
    with open(ruta, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    info = dict(tam=round(st.st_size / 1048576.0, 1), sha=h.hexdigest(), fecha=_time.strftime("%Y-%m-%d", _time.gmtime(st.st_mtime)))
    _bpss_apk_info._c = ((st.st_size, int(st.st_mtime)), info)
    return info


def _bpss_render(ruta, cuerpo_extra=None):
    p = _BPSS_PAGINAS[ruta]
    cuerpo = _rts(p["cuerpo"], email=_BPSS_EMAIL) if "{%" in p["cuerpo"] or "{{" in p["cuerpo"] else p["cuerpo"]
    migas = p["migas"]
    url = _BPSS_SITE + ruta
    _items = [{"@type": "ListItem", "position": 1, "name": "Inicio", "item": _BPSS_SITE + "/"}]
    for i, (n, u) in enumerate(migas):
        _items.append({"@type": "ListItem", "position": i + 2, "name": n, "item": _BPSS_SITE + u})
    jl = [_json.dumps({"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": _items}, ensure_ascii=False)]
    if p["tipo"] == "FAQPage":
        jl.append(_json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in p["faq"]]}, ensure_ascii=False))
    elif p["tipo"] == "Article":
        jl.append(_json.dumps({"@context": "https://schema.org", "@type": "Article", "headline": p["titulo"], "description": p["desc"],
                               "inLanguage": "es", "mainEntityOfPage": url, "dateModified": _BPSS_FECHA_ISO, "datePublished": _BPSS_FECHA_ISO,
                               "image": _BPSS_SITE + "/static/og-bpss.png",
                               "author": {"@type": "Organization", "name": "Bpss TikToks", "url": _BPSS_SITE + "/"},
                               "publisher": {"@type": "Organization", "name": "Bpss TikToks", "url": _BPSS_SITE + "/"}}, ensure_ascii=False))
    jl = [j.replace("</", "<\\/") for j in jl]
    rel = []
    if p["tipo"] == "Article":
        rel = [(t, _g_ruta(s)) for s, t, _d, _c in _G if _g_ruta(s) != ruta][:3]
    return _rts(_BPSS_PAGE, titulo=p["titulo"], desc=p["desc"], ruta=ruta, cuerpo=cuerpo, site=_BPSS_SITE,
                og_tipo="article" if p["tipo"] == "Article" else "website", jsonld=jl, migas=migas, cta=p["cta"],
                actualizado=p["actualizado"], fecha_es=_BPSS_FECHA_ES, relacionadas=rel, email=_BPSS_EMAIL)


def _bpss_make_page(ruta):
    def _view():
        resp = Response(_bpss_render(ruta), mimetype="text/html")
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp
    _view.__name__ = "bpss_pagina_" + ruta.strip("/").replace("/", "_").replace("-", "_")
    return _view


for _ruta in _BPSS_PAGINAS:
    app.add_url_rule(_ruta, view_func=_bpss_make_page(_ruta), methods=["GET"])


@app.route("/apk", methods=["GET"])
def bpss_pagina_apk():
    info = _bpss_apk_info()
    if info:
        datos = ("<ul><li><b>Archivo:</b> Bpss-TikToks.apk</li><li><b>Tamaño:</b> %s MB</li><li><b>Fecha del archivo:</b> %s</li>"
                 "<li><b>Huella SHA-256:</b> <code>%s</code></li></ul>" % (info["tam"], info["fecha"], info["sha"]))
        boton = '<div class="cta"><a class="b" href="/descargar-apk">Descargar la aplicación (APK)</a></div>'
    else:
        datos = "<p>El archivo de la aplicación no está disponible en este momento.</p>"
        boton = ""
    cuerpo = ("<p>La aplicación para Android muestra Bpss TikToks en una ventana propia, sin barra del navegador. Es la misma web, empaquetada como aplicación.</p>" + boton +
              "<h2>Datos del archivo</h2>" + datos +
              "<p>Puedes comprobar que el archivo que descargaste es el mismo calculando su huella SHA-256 y comparándola con la de arriba.</p>"
              "<h2>Permisos</h2><p>La aplicación declara solo acceso a internet y al estado de la red. No pide acceso a contactos, ubicación, cámara ni micrófono.</p>"
              "<h2>Cómo instalarla</h2><ol><li>Descarga el archivo desde esta página.</li>"
              "<li>Ábrelo. Si Android lo pide, permite la instalación desde tu navegador (solo para esta instalación).</li>"
              "<li>Pulsa instalar. Después puedes volver a desactivar ese permiso.</li></ol>"
              "<p>Android avisará de que viene de fuera de Google Play: es normal en aplicaciones que se instalan desde un archivo. Si prefieres no instalar nada, usa la web desde el navegador.</p>")
    cat = dict(titulo="Aplicación para Android", desc="Descarga la aplicación de Bpss TikToks para Android: tamaño, huella SHA-256 para verificarla, permisos e instrucciones de instalación.",
               ruta="/apk", cuerpo=cuerpo, site=_BPSS_SITE, og_tipo="website", jsonld=[_json.dumps({
                   "@context": "https://schema.org", "@type": "SoftwareApplication", "name": "Bpss TikToks",
                   "operatingSystem": "Android", "applicationCategory": "MultimediaApplication",
                   "url": _BPSS_SITE + "/apk", "downloadUrl": _BPSS_SITE + "/descargar-apk",
                   "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"}}, ensure_ascii=False)], migas=[("Aplicación Android", "/apk")],
               cta=False, actualizado=False, fecha_es=_BPSS_FECHA_ES, relacionadas=[], email=_BPSS_EMAIL)
    resp = Response(_rts(_BPSS_PAGE, **cat), mimetype="text/html")
    resp.headers["Cache-Control"] = "public, max-age=600"
    return resp


@app.route("/manifest.webmanifest", methods=["GET"])
def bpss_manifest():
    data = {"name": "Bpss TikToks", "short_name": "Bpss TikToks", "description": "Descarga videos, MP3 y fotos de TikTok y crea fotos animadas.",
            "start_url": "/", "scope": "/", "display": "standalone", "background_color": "#070908", "theme_color": "#111827", "lang": "es",
            "icons": [{"src": "/static/logo-bp.png?v=4", "sizes": "any", "type": "image/png", "purpose": "any"}]}
    return Response(_json.dumps(data, ensure_ascii=False), mimetype="application/manifest+json")


def _bpss_urls_sitemap():
    rutas = [("/", "1.0")]
    for r, p in _BPSS_PAGINAS.items():
        rutas.append((r, p["prio"]))
    rutas.append(("/apk", "0.8"))
    return rutas


if os.environ.get("SITE_URL_REDIRECT") == "1" and os.environ.get("SITE_URL"):
    _bpss_host_oficial = _BPSS_SITE.split("://", 1)[-1]

    @app.before_request
    def _bpss_redirigir_dominio():
        if request.method in ("GET", "HEAD") and request.path != "/health" and not request.path.startswith("/api/") \
                and request.host != _bpss_host_oficial and request.host.endswith(".onrender.com"):
            from flask import redirect as _redir
            return _redir(_BPSS_SITE + request.full_path.rstrip("?"), code=301)
# === SEO_V2 (fin) ===

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
